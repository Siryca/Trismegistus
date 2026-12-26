"""流程收尾：把游戏送回主界面（战斗结算 → 主界面）。

**为什么单独一个模块（ADR-014）**

之前每次实机跑完都停在结算页，下一轮又要手工点半天才能开始。
根因是「闭环」被切成了两段：

- `agent/battle/runtime.py` 识别到结算页就返回 `BattleResult.RESULT`，把退出结算页
  的责任甩给了 pipeline；
- 而 pipeline 里 `战斗-进入战斗` 的 `next` 是空的，`00_common.json` 里的「回主界面」
  链路虽然存在，却没人接。

于是从「进副本」到「回到主界面」这条流程没有终点，工具每跑一次就把状态留在半路。

**这里的定位**

这是**流程层**（flow），不属于战斗引擎：

- 战斗引擎只负责「打完这场」，到结算页即算它的事做完了；
- 收尾模块负责「把界面还原到出发点」，让每次运行前后的界面状态一致。

**实测出来的结算链路（2026-11-10）**

FGO 战斗结束不是一屏，而是连续 4 段，每段要点的地方不一样：

| 阶段 | 画面 | 判别特征 | 动作 |
| --- | --- | --- | --- |
| 1 | 「战斗结果」标题 + 从者立绘 | `battle/scene_result` 命中 1.000 | 点画面中央（"请点击游戏界面"） |
| 2 | 「获得经验值」面板 | 同上仍是 1.000（标题还在） | 点画面中央 |
| 3 | 「获得的战利品」面板 | `scene_result` 掉到 0.10 | 点右下白色「下一步」(1110,638) |
| 4 | 回到关卡列表（每日任务页） | `back.png` 命中 0.97 | 点左上「戻る」 |
| 5 | 迦勒底之门 → 主界面 | `main_ui.png` 命中 0.99 | 收工 |

注意 `back.png` 这个模板**不是箭头，是日文「戻る」**（FGO 中文版在左上角显示日文返回），
位置固定在 (85,40) 附近。靠它逐层退出，比写死坐标稳。

**fail-closed**

认不出的画面就**不点**，只等下一帧重来；超过步数上限就返回失败。
理由和 ADR-011 一样：在这个界面上乱点，点到「撤退」或「放弃」的代价远大于多等两秒。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from agent.battle.end_screens import (
    bond_levelup_tap_point,
    concept_essence_close_point,
    is_new_result_stage,
)
from agent.battle.perception import BattlePhase
from agent.flow.daily_config import DEFAULT_FRUIT, normalize_fruit
from agent.flow.refill_ap import TPL_RECOVER_TITLE, RefillAp, detect_recover_page
from agent.infra.runtime_settings import (
    DEFAULT_FRIEND_REQUEST,
    FRIEND_REQUEST_APPLY,
    FRIEND_REQUEST_REJECT,
)
from agent.vision.matcher import TemplateLibrary

# ---- 模板与 ROI（全部实测，见模块 docstring）----

#: 主界面锚点：左上角「通知」标签
TPL_MAIN_UI = "main_ui.png"
ROI_MAIN_UI = (40, 0, 140, 90)

#: 战斗结束后「是否向提供支援的玩家发送好友申请？」提示。
#: 旧收尾状态机没有这一屏，实机连点 12 次未识别后超时（2026-12-12）。
TPL_FRIEND_REQUEST = "battle/friend_request_zh.png"
ROI_FRIEND_REQUEST = (400, 150, 520, 120)
#: 提示下方两个按钮的固定中心（1280×720）：左「结束」、右「申请好友」。
FRIEND_REJECT_POINT = (320, 615)
FRIEND_APPLY_POINT = (960, 615)

#: 每日任务列表左上角的「关闭」（带菱形图标）。它既不是日文「戻る」也不是
#: 中文「◀ 返回」；打完一关回到列表后，只认后两者会卡在这里（2026-12-12 实机）。
TPL_DAILY_CLOSE = "chaldea_gate/daily_close_zh.png"
ROI_DAILY_CLOSE = (0, 0, 220, 100)

#: 左上角「戻る」按钮（FGO 中文版显示日文）。位置固定，非箭头形状。
TPL_BACK = "back.png"
#: 中文「◀ 返回」按钮：终章 Lostbelt 地图 / Ordeal Call 地图左上角用它，
#: 这两页 back.png 只有 0.45 左右，不认它会卡在关卡列表退回后的地图上。
TPL_BACK_ZH = "back_zh.png"
ROI_BACK = (40, 0, 140, 80)

#: 章节 / Ordeal Call 地球地图左上角的「⌂ 管理室」按钮（两个视觉变体）。
#: 胜利后从 Lostbelt 地图退回 Ordeal Call 地球地图时左上角没有「返回」，
#: back_zh 只有 0.557；点「管理室」会经加载页回到终端主界面（2026-12-25 实机）。
TPL_MYROOM = "btn_myroom_zh.png"
TPL_MYROOM_OC = "btn_myroom_oc_zh.png"
ROI_MYROOM = (0, 0, 280, 110)
MYROOM_MIN_SCORE = 0.92

#: 助战选择页右上角固定标记（连续出击后游戏会先进入这一页）。
TPL_SUPPORT_MARKER = "助战选择界面标记.png"
ROI_SUPPORT_MARKER = (980, 0, 320, 75)

#: 连续出击确认弹窗里「行动力 现在：X/Y」的 OCR 区域（1280×720）。
#: 实测 OCR 能整段读出 `行动力现在：126/139`；用于判断下一轮 AP 是否够用。
#: 不够时仍点「连续出击」：游戏会进入行动力回复页，由本收尾器用指定果实补
#: 体力，确认后直接进入下一轮助战选择页（连续战斗没有队伍确认页）。
REPEAT_AP_ROI = (460, 270, 380, 120)

#: 战斗内正在加载 / 已进入战斗的主画面标记：连续作战选完助战后若直接开战，
#: 用它判断已经离开助战页而不是卡在异常画面。
TPL_BATTLE_SCREEN = "battle/scene_main_battle.png"
ROI_BATTLE_SCREEN = (1000, 470, 260, 120)

#: 「战斗结果」大标题。只在结算的前两段命中，第三段（战利品面板）掉到 0.10。
TPL_RESULT = "battle/scene_result.png"

#: 结算第三段（战利品页）右下角的中文「下一步 ▶」按钮。
#: ⚠ 仓库里原有的 `battle/scene_postbattle.png` 是**日文「次へ」**，中文 UI 下只有 0.561，
#: 判别力不够（实测），所以另裁了中文版：1.000 vs 噪声 ≤0.485。
TPL_NEXT_BTN = "battle/btn_next_zh.png"
ROI_NEXT_BTN = (1000, 595, 280, 85)

#: 打完一关后 FGO 会问「是否连续进行同一关卡？」。
#: 用「连续出击」定位这个弹窗——它在别的页面不出现（1.000 vs ≤0.706）；
#: 弹窗里的「关闭」二字多处都有（只有 0.808），不能直接用来判定。
TPL_REPEAT_BTN = "battle/btn_cont_zh.png"
ROI_REPEAT_BTN = (700, 530, 250, 60)
#: 「连续出击」中心 →「关闭」中心的横向偏移（实测 800 → 400，差 400）
REPEAT_TO_CLOSE_DX = -400
#: 两个按钮的纵向一致（实测同为 560）
REPEAT_TO_CLOSE_DY = 0

#: 点击画面中央（推进「请点击游戏界面」这类全屏可点的提示）
TAP_CENTER = (640, 400)


class Screencap(Protocol):
    def __call__(self) -> "object | None": ...


@dataclass
class ReturnHomeResult:
    """收尾结果。"""

    ok: bool
    steps: int
    reason: str = ""
    trace: list[str] = field(default_factory=list)
    #: True = 已选择「连续出击」并停在下一轮助战选择页（不回主界面）。
    continued: bool = False


class ReturnHome:
    """把界面送回主界面。

    用法::

        rh = ReturnHome(dev.screencap, dev.click, library)
        result = rh.run()
        if not result.ok:
            print(result.reason, result.trace)

    参数
    ----
    screencap:
        截一帧。返回 ``None`` 表示截图失败（设备断开）。
    click:
        点击函数，签名 ``(x, y) -> bool``。
    library:
        模板库，用于识别主界面 / 返回键 / 结算标题。
    """

    def __init__(
        self,
        screencap: Screencap,
        click: Callable[[int, int], bool],
        library: TemplateLibrary,
        sleep: Callable[[float], None] | None = None,
        max_steps: int = 20,
        step_wait_s: float = 1.6,
        friend_request: str = DEFAULT_FRIEND_REQUEST,
        ocr: Any = None,
        continue_battles: bool = False,
        continue_ap_cost: int = 40,
        on_continue: Callable[[], None] | None = None,
        support_wait_attempts: int = 60,
        support_wait_s: float = 0.5,
        stop_probe: Callable[[], bool] | None = None,
        continue_fruit: str = DEFAULT_FRUIT,
        swipe: Callable[..., bool] | None = None,
    ) -> None:
        self._screencap = screencap
        self._click = click
        self._library = library
        self._sleep = sleep or (lambda _s: None)
        self._max_steps = max_steps
        self._step_wait_s = step_wait_s
        self._friend_request = (
            friend_request if friend_request in (FRIEND_REQUEST_REJECT, FRIEND_REQUEST_APPLY)
            else DEFAULT_FRIEND_REQUEST
        )
        # 终章 2.0 新结算画面的 OCR 识别器（MaaFWOcr 或离线替身）。
        # 可不传（旧单测 / 旧结算依赖模板即可）；生产由 auto_battle 注入。
        self._ocr = ocr
        # 连续作战：本轮之后还有下一轮时，连击弹窗选「连续出击」并停在下一轮
        # 助战选择页。AP 不足时不关闭弹窗，而是点连续出击进入行动力回复页，
        # 用 `continue_fruit` 指定的果实补体力，确认后直接等助战选择页出现。
        self._continue_battles = bool(continue_battles)
        self._continue_ap_cost = max(0, int(continue_ap_cost))
        self._on_continue = on_continue
        self._support_wait_attempts = max(1, int(support_wait_attempts))
        self._support_wait_s = max(0.0, float(support_wait_s))
        self._stop_probe = stop_probe
        self._continue_fruit = normalize_fruit(continue_fruit)
        self._swipe = swipe

    # ---- 判别 ----

    def _is_main_ui(self, frame) -> bool:
        return self._library.match(frame, TPL_MAIN_UI, roi=ROI_MAIN_UI).matched

    def _friend_request_action(self, frame) -> tuple[str, tuple[int, int]] | None:
        """战后好友申请提示：按设置返回「拒绝」或「申请」动作。"""
        hit = self._library.match(frame, TPL_FRIEND_REQUEST, roi=ROI_FRIEND_REQUEST)
        if not hit.matched:
            return None
        if self._friend_request == FRIEND_REQUEST_APPLY:
            return "friend_apply", FRIEND_APPLY_POINT
        return "friend_reject", FRIEND_REJECT_POINT

    def _back_button(self, frame) -> tuple[int, int] | None:
        """左上角「戻る / 返回」按钮的位置。命中才返回，否则 None。

        实机先认日文「戻る」；关卡列表关闭后回到 Lostbelt / Ordeal Call 地图，
        左上角是中文「◀ 返回」，需要再认 back_zh.png 才能逐层退回主界面。
        """
        for tpl in (TPL_BACK, TPL_BACK_ZH):
            hit = self._library.match(frame, tpl, roi=ROI_BACK)
            if hit.matched:
                return hit.center
        return None

    def _myroom_button(self, frame) -> tuple[int, int] | None:
        """章节 / Ordeal Call 地球地图左上角「管理室」按钮的中心。

        胜利后逐层退出到 Ordeal Call 地球地图时，左上角不是「返回」而是
        「管理室」（两个视觉变体）；点它经加载页回终端主界面。
        """
        for tpl in (TPL_MYROOM, TPL_MYROOM_OC):
            hit = self._library.match(frame, tpl, roi=ROI_MYROOM)
            if hit.matched and float(getattr(hit, "score", 1.0)) >= MYROOM_MIN_SCORE:
                return hit.center
        return None

    def _daily_close_button(self, frame) -> tuple[int, int] | None:
        """每日任务列表左上角「关闭」的位置。命中才返回，否则 None。"""
        hit = self._library.match(frame, TPL_DAILY_CLOSE, roi=ROI_DAILY_CLOSE)
        if not hit.matched:
            return None
        return hit.center

    def _in_result_screen(self, frame) -> bool:
        """是否还在「战斗结果」结算标题页（前两段）。"""
        return self._library.match(frame, TPL_RESULT).matched

    def _next_button(self, frame) -> tuple[int, int] | None:
        """结算第三段（战利品页）右下角「下一步」按钮的位置。

        用中文版文字模板定位，而不是靠亮度找白色长条——后者会把主界面右下也有的
        近白区域误判成按钮（实测主界面右下白色区域中心约 1101,645）。
        """
        hit = self._library.match(frame, TPL_NEXT_BTN, roi=ROI_NEXT_BTN)
        if not hit.matched:
            return None
        return hit.center

    def _repeat_button(self, frame) -> tuple[int, int] | None:
        """连续出击弹窗里「连续出击」按钮中心；不在弹窗返回 None。"""
        hit = self._library.match(frame, TPL_REPEAT_BTN, roi=ROI_REPEAT_BTN)
        if not hit.matched:
            return None
        return hit.center

    def _repeat_dialog(self, frame) -> tuple[int, int] | None:
        """「是否连续进行同一关卡？」弹窗里「关闭」按钮的位置。

        用「连续出击」按钮定位这个弹窗，再按固定横向偏移点左边的「关闭」。
        实测「连续出击」中心 (800,560)、「关闭」中心 (400,560)。

        为什么不直接识别「关闭」：这两个字在关卡列表、主界面等多处都出现，
        实测判别力只有 0.808，达不到可用阈值；「连续出击」是 1.000 vs ≤0.706。
        """
        hit = self._repeat_button(frame)
        if hit is None:
            return None
        x, y = hit
        return (x + REPEAT_TO_CLOSE_DX, y + REPEAT_TO_CLOSE_DY)

    def _is_support_page(self, frame) -> bool:
        """是否已到助战选择页（连续出击后的落地页）。"""
        try:
            hit = self._library.match(frame, TPL_SUPPORT_MARKER, roi=ROI_SUPPORT_MARKER)
        except Exception:  # noqa: BLE001
            return False
        return bool(getattr(hit, "matched", False))

    def _read_repeat_ap(self, frame) -> int | None:
        """从连续出击弹窗 OCR 读「行动力 现在：X/Y」的当前值；读不到返回 None。"""
        if self._ocr is None:
            return None
        try:
            binder = getattr(self._ocr, "with_frame", None)
            bound = binder(frame) if callable(binder) else self._ocr
            fn = getattr(bound, "items", None)
            if callable(fn):
                items = fn(REPEAT_AP_ROI) or []
            elif callable(bound):
                items = bound(frame, REPEAT_AP_ROI) or []
            else:
                return None
        except Exception:  # noqa: BLE001 - OCR 失败按读不到处理
            return None
        text = "".join(str(item[0]) for item in items if item)
        match = re.search(r"行动力[^\d]{0,6}(?:现在)?[^\d]{0,4}(\d{1,3})\s*/\s*(\d{1,3})", text)
        if not match:
            match = re.search(r"(\d{1,3})\s*/\s*(\d{1,3})", text)
        if not match:
            return None
        current, maximum = int(match.group(1)), int(match.group(2))
        if maximum <= 0 or maximum > 300 or current > maximum * 2:
            return None
        return current

    def _notify_continue(self) -> None:
        """通知上层：连续作战已就绪（下一轮从助战选择页继续）。"""
        if self._on_continue is not None:
            try:
                self._on_continue()
            except Exception:  # noqa: BLE001 - 回调异常不影响收尾结果
                pass

    def _wait_support_page(self) -> bool:
        """点「连续出击」后轮询等待助战选择页出现（加载可能数秒）。"""
        for _ in range(self._support_wait_attempts):
            if self._stop_probe is not None and self._stop_probe():
                return False
            self._sleep(self._support_wait_s)
            frame = self._screencap()
            if frame is not None and self._is_support_page(frame):
                return True
        return False

    def _is_recover_page(self, frame) -> bool:
        """当前帧是否为「行动力回复页」（模板优先 + OCR 标题/果实列表兜底）。"""
        return detect_recover_page(frame, self._library, self._ocr_read)

    def _ocr_read(self, frame, roi):
        """把 self._ocr（MaaFWOcr 或替身）适配为 ``(frame, roi) -> items`` 回调。"""
        if self._ocr is None:
            return []
        binder = getattr(self._ocr, "with_frame", None)
        bound = binder(frame) if callable(binder) else self._ocr
        fn = getattr(bound, "items", None)
        if callable(fn):
            return list(fn(roi) or [])
        if callable(bound):
            try:
                return list(bound(frame, roi) or [])
            except TypeError:
                return list(bound(roi) or [])
        return []

    def _refill_on_open_recover_page(
        self, frame, trace: list[str]
    ) -> tuple[bool, str]:
        """在已打开的行动力回复页用指定果实补体力（确认后不点关闭）。"""
        if self._ocr is None:
            return False, "未提供 OCR，无法在行动力回复页选择果实"
        helper = RefillAp(
            self._screencap,
            self._click,
            self._library,
            self._ocr_read,
            sleep=self._sleep,
            fruit=self._continue_fruit,
            swipe=self._swipe,
        )
        refill_trace: list[str] = []
        ok, reason = helper.use_on_open_recover_page(frame, refill_trace)
        for line in refill_trace:
            trace.append(f"[补体力] {line}")
        return ok, reason

    def _wait_continue_or_refill(
        self, trace: list[str]
    ) -> tuple[str, str]:
        """点「连续出击」后轮询：等助战选择页；若出现行动力回复页则自动补果实。

        Returns:
            ``(outcome, message)``：
            - ``"support"``：已到助战选择页（可能是无需补体力，或补体力后到达）；
            - ``"refill_failed"``：补体力失败（message 为原因）；
            - ``"stopped"``：收到停止信号；
            - ``"timeout"``：等待预算内两种页面都没出现（调用方继续外层循环）。
        """
        refilled = False
        for attempt in range(1, self._support_wait_attempts + 1):
            if self._stop_probe is not None and self._stop_probe():
                return "stopped", "收到停止信号，收尾中止"
            self._sleep(self._support_wait_s)
            frame = self._screencap()
            if frame is None:
                continue
            if self._is_support_page(frame):
                return (
                    "support",
                    "已使用果实补体力并进入助战选择页" if refilled else "",
                )
            if self._is_recover_page(frame) and not refilled:
                trace.append(
                    f"[{attempt}] 连续出击后进入行动力回复页，"
                    f"按设置使用{self._continue_fruit}补体力"
                )
                ok, reason = self._refill_on_open_recover_page(frame, trace)
                if not ok:
                    return "refill_failed", reason
                refilled = True
                trace.append(
                    f"[{attempt}] 已使用{self._continue_fruit}，等待自动进入助战选择页"
                    "（不点回复页关闭）"
                )
                continue
            if self._is_recover_page(frame) and refilled:
                # 已确认使用果实：不重复吃果实，也不点关闭，继续等游戏自动跳转。
                continue
        if refilled:
            return "refill_failed", "使用果实后未看到助战选择页（未点回复页关闭）"
        return "timeout", ""

    # ---- 状态机 ----

    def _decide(self, frame) -> tuple[str, tuple[int, int] | None]:
        """判断当前该做什么。

        顺序很重要：**先判主界面**，否则主界面上也存在的右下白元素会误导判断
        （实测主界面右下也有近白区域，中心约 1101,645）。

        返回 ``(动作名, 点击坐标)``，动作名用于日志。
        """
        if self._is_main_ui(frame):
            return "done", None

        # 连续作战已经点过「连续出击」，当前停在下一轮助战选择页：直接交给
        # 下一轮流程继续（别再按「返回」把页面退掉）。
        if self._continue_battles and self._is_support_page(frame):
            return "support_page", None

        # 连续作战 AP 不足：点击「连续出击」后游戏进入行动力回复页（或已在
        # 该页）。识别到就按设置使用果实补体力，确认后直接等待助战选择页；
        # 若体力足够则不会出现此页，后续直接走助战页分支（可跳过补体力）。
        if self._continue_battles and self._is_recover_page(frame):
            return "recover_refill", None

        # 战后好友申请提示：必须先点掉，否则后面的结算页永远不会出现
        friend = self._friend_request_action(frame)
        if friend is not None:
            return friend

        # 战后「牵绊等级提升」全屏页（含牵绊礼装奖励）：不能点画面中央，
        # 否则会点到中间的礼装卡面打开概念礼装详情页卡死；只点底部提示区。
        if self._ocr is not None:
            bond_point = bond_levelup_tap_point(self._ocr, frame)
            if bond_point is not None:
                return "bond_levelup", bond_point

        # 终章 2.0 新结算前 3 段（战斗结束 / 与从者的牵绊 / 获得经验值）：
        # 没有固定模板可复用，用 OCR 识别后点画面中央推进。
        if self._ocr is not None and is_new_result_stage(self._ocr, frame):
            return "tap_center", TAP_CENTER

        # 旧版结算前两段：标题还在，点画面中央推进
        if self._in_result_screen(frame):
            return "tap_center", TAP_CENTER

        # 连续作战弹窗：最后一轮点「关闭」回主界面；还有下一轮则点
        # 「连续出击」。是否有足够 AP 不在弹窗阶段预判——点进去后若出现
        # 行动力回复页再自动吃果实，体力足够时页面直接到助战选择页。
        repeat_button = self._repeat_button(frame)
        if repeat_button is not None:
            rx, ry = repeat_button
            close_point = (rx + REPEAT_TO_CLOSE_DX, ry + REPEAT_TO_CLOSE_DY)
            if not self._continue_battles:
                return "repeat_close", close_point
            return "repeat_continue", repeat_button

        # 战利品面板：点右下「下一步」
        btn = self._next_button(frame)
        if btn is not None:
            return "next_btn", btn

        # 每日任务列表：左上角「关闭」回迦勒底之门
        daily_close = self._daily_close_button(frame)
        if daily_close is not None:
            return "daily_close", daily_close

        # 章节 / Ordeal Call 地球地图：左上角是「管理室」而不是「返回」
        myroom = self._myroom_button(frame)
        if myroom is not None:
            return "myroom", myroom

        # 关卡列表等页面：点左上「戻る」逐层退出
        back = self._back_button(frame)
        if back is not None:
            return "back", back

        # 战后满羁绊解锁专属概念礼装时可能插入「概念礼装详情页」（可选页）：
        # 它左上角是「关闭」而不是「戻る」，上面各分支都认不出。命中时点关闭；
        # 这个页面不是每次结算都有，没识别到直接跳过，不等待也不影响正常收尾。
        if self._ocr is not None:
            ce_close = concept_essence_close_point(self._ocr, frame)
            if ce_close is not None:
                return "concept_essence_close", ce_close

        # 认不出 → 不点（fail-closed）
        return "unknown", None

    # 这一步是「可选的补充体力页」：只在识别到行动力回复页时执行；
# 若体力足够直接到了助战选择页，`_wait_continue_or_refill` 跳过补体力。
    def _continue_outcome_result(
        self, outcome: str, detail: str, step: int, trace: list[str]
    ) -> ReturnHomeResult | None:
        """把连续作战轮询结果转成收尾结果；timeout 返回 None 交给外层继续。"""
        if outcome == "timeout":
            return None
        if outcome == "stopped":
            return ReturnHomeResult(False, step, detail, trace)
        if outcome == "refill_failed":
            return ReturnHomeResult(
                False, step, f"连续作战补体力失败：{detail}", trace
            )
        if outcome == "support":
            tail = f"（{detail}）" if detail else ""
            trace.append(f"[{step}] 已进入助战选择页，等待下一轮继续{tail}")
            self._notify_continue()
            return ReturnHomeResult(
                True,
                step,
                f"已选择连续出击，进入助战选择页{tail}",
                trace,
                continued=True,
            )
        return None

    def run(self) -> ReturnHomeResult:
        """执行收尾，直到回到主界面。"""
        trace: list[str] = []
        for step in range(1, self._max_steps + 1):
            if self._stop_probe is not None and self._stop_probe():
                return ReturnHomeResult(False, step, "收到停止信号，收尾中止", trace)
            frame = self._screencap()
            if frame is None:
                return ReturnHomeResult(False, step, "截图失败（设备可能断开）", trace)

            action, point = self._decide(frame)
            if action == "done":
                trace.append(f"[{step}] 已在主界面，收工")
                return ReturnHomeResult(True, step, "已回到主界面", trace)
            if action == "support_page":
                trace.append(f"[{step}] 已到助战选择页（连续作战就绪）")
                self._notify_continue()
                return ReturnHomeResult(
                    True, step, "连续作战就绪：已到助战选择页", trace, continued=True
                )
            if action == "recover_refill":
                # 已经在行动力回复页（例如上一次轮询超时后下一帧才渲染出来）：
                # 直接走「识别到补体力页 → 用果实 → 等助战页」流程。
                trace.append(
                    f"[{step}] 检测到行动力回复页，按设置尝试使用"
                    f"{self._continue_fruit}补体力"
                )
                outcome, detail = self._wait_continue_or_refill(trace)
                result = self._continue_outcome_result(outcome, detail, step, trace)
                if result is not None:
                    return result
                trace.append(f"[{step}] 行动力回复页处理未完成，继续观察")
                continue
            if action == "unknown":
                # 认不出就不点，等下一帧看看是不是加载中
                trace.append(f"[{step}] 画面未识别，不点击")
                self._sleep(self._step_wait_s)
                continue

            assert point is not None
            self._click(*point)
            trace.append(f"[{step}] {action} @ {point}")
            if action in ("repeat_continue", "repeat_continue_refill"):
                outcome, detail = self._wait_continue_or_refill(trace)
                result = self._continue_outcome_result(outcome, detail, step, trace)
                if result is not None:
                    return result
                trace.append(f"[{step}] 点击连续出击后暂未看到助战选择页，继续等待")
                continue
            self._sleep(self._step_wait_s)

        return ReturnHomeResult(
            False,
            self._max_steps,
            f"{self._max_steps} 步内未回到主界面",
            trace,
        )


def build_return_home(
    screencap: Screencap,
    click: Callable[[int, int], bool],
    library: TemplateLibrary,
    sleep: Callable[[float], None] | None = None,
    friend_request: str | None = None,
    ocr: Any = None,
    continue_battles: bool = False,
    continue_ap_cost: int = 40,
    on_continue: Callable[[], None] | None = None,
    stop_probe: Callable[[], bool] | None = None,
    continue_fruit: str = DEFAULT_FRUIT,
    swipe: Callable[..., bool] | None = None,
) -> ReturnHome:
    """构造收尾器。生产与工具共用同一套逻辑。

    ``friend_request`` 不传时读用户设置（``config/runtime.json``，默认拒绝）。
    ``ocr`` 传入 MaaFWOcr（或离线替身）后，可识别终章 2.0 新结算画面。
    ``continue_battles=True`` 时非最终轮在连续出击弹窗点「连续出击」并停在
    下一轮助战选择页；AP 不足时改为在行动力回复页用 ``continue_fruit`` 补体力
    后直接进入助战选择页。``swipe`` 用于回复页列表滚动寻找果实行。
    """
    if friend_request is None:
        from agent.infra.runtime_settings import RuntimeSettingsStore  # noqa: PLC0415

        friend_request = RuntimeSettingsStore().load().friend_request
    return ReturnHome(
        screencap,
        click,
        library,
        sleep=sleep,
        friend_request=friend_request,
        ocr=ocr,
        continue_battles=continue_battles,
        continue_ap_cost=continue_ap_cost,
        on_continue=on_continue,
        stop_probe=stop_probe,
        continue_fruit=continue_fruit,
        swipe=swipe,
    )


__all__ = [
    "BattlePhase",
    "ReturnHome",
    "ReturnHomeResult",
    "build_return_home",
]
