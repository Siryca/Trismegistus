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

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from agent.battle.end_screens import is_new_result_stage
from agent.battle.perception import BattlePhase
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

    def _repeat_dialog(self, frame) -> tuple[int, int] | None:
        """「是否连续进行同一关卡？」弹窗里「关闭」按钮的位置。

        用「连续出击」按钮定位这个弹窗，再按固定横向偏移点左边的「关闭」。
        实测「连续出击」中心 (800,560)、「关闭」中心 (400,560)。

        为什么不直接识别「关闭」：这两个字在关卡列表、主界面等多处都出现，
        实测判别力只有 0.808，达不到可用阈值；「连续出击」是 1.000 vs ≤0.706。
        """
        hit = self._library.match(frame, TPL_REPEAT_BTN, roi=ROI_REPEAT_BTN)
        if not hit.matched:
            return None
        x, y = hit.center
        return (x + REPEAT_TO_CLOSE_DX, y + REPEAT_TO_CLOSE_DY)

    # ---- 状态机 ----

    def _decide(self, frame) -> tuple[str, tuple[int, int] | None]:
        """判断当前该做什么。

        顺序很重要：**先判主界面**，否则主界面上也存在的右下白元素会误导判断
        （实测主界面右下也有近白区域，中心约 1101,645）。

        返回 ``(动作名, 点击坐标)``，动作名用于日志。
        """
        if self._is_main_ui(frame):
            return "done", None

        # 战后好友申请提示：必须先点掉，否则后面的结算页永远不会出现
        friend = self._friend_request_action(frame)
        if friend is not None:
            return friend

        # 终章 2.0 新结算前 3 段（战斗结束 / 与从者的牵绊 / 获得经验值）：
        # 没有固定模板可复用，用 OCR 识别后点画面中央推进。
        if self._ocr is not None and is_new_result_stage(self._ocr, frame):
            return "tap_center", TAP_CENTER

        # 旧版结算前两段：标题还在，点画面中央推进
        if self._in_result_screen(frame):
            return "tap_center", TAP_CENTER

        # 连续出击确认弹窗：点「关闭」退出（收尾不连续刷）
        close = self._repeat_dialog(frame)
        if close is not None:
            return "repeat_close", close

        # 战利品面板：点右下「下一步」
        btn = self._next_button(frame)
        if btn is not None:
            return "next_btn", btn

        # 每日任务列表：左上角「关闭」回迦勒底之门
        daily_close = self._daily_close_button(frame)
        if daily_close is not None:
            return "daily_close", daily_close

        # 关卡列表等页面：点左上「戻る」逐层退出
        back = self._back_button(frame)
        if back is not None:
            return "back", back

        # 认不出 → 不点（fail-closed）
        return "unknown", None

    def run(self) -> ReturnHomeResult:
        """执行收尾，直到回到主界面。"""
        trace: list[str] = []
        for step in range(1, self._max_steps + 1):
            frame = self._screencap()
            if frame is None:
                return ReturnHomeResult(False, step, "截图失败（设备可能断开）", trace)

            action, point = self._decide(frame)
            if action == "done":
                trace.append(f"[{step}] 已在主界面，收工")
                return ReturnHomeResult(True, step, "已回到主界面", trace)
            if action == "unknown":
                # 认不出就不点，等下一帧看看是不是加载中
                trace.append(f"[{step}] 画面未识别，不点击")
                self._sleep(self._step_wait_s)
                continue

            assert point is not None
            self._click(*point)
            trace.append(f"[{step}] {action} @ {point}")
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
) -> ReturnHome:
    """构造收尾器。生产与工具共用同一套逻辑。

    ``friend_request`` 不传时读用户设置（``config/runtime.json``，默认拒绝）。
    ``ocr`` 传入 MaaFWOcr（或离线替身）后，可识别终章 2.0 新结算画面。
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
    )


__all__ = [
    "BattlePhase",
    "ReturnHome",
    "ReturnHomeResult",
    "build_return_home",
]
