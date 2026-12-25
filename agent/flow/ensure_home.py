"""流程导航：把界面送到**主界面**（不管当前在哪）。

**为什么需要它**

主线闭环的起点必须是主界面，但实机起点是不可控的：

| 起点 | 现象 |
| --- | --- |
| 冷启动 | 蓝色从者信息页 → FGO 标题页 → 若干公告弹窗 |
| 游戏已在跑 | 可能停在迦勒底之门 / 每日任务 / 编队页 |
| 上次跑崩了 | 停在结算页或某个子页面 |

所以「进副本」之前必须先把界面归位。以前这件事散落在 pipeline 的
`登录调度`（只管冷启动）和 `回主界面`（只管点返回）两段里，
而且**两段都是终点**——点完就没了，后面接不上（这就是「任务入口缺失」的一部分原因）。

**这个模块是两者合体**：一条状态机，从任意画面走到主界面为止。

**fail-closed**

认不出的画面**不点**，只等下一帧。理由和 ADR-011/013/014 一致：
在这个界面上乱点，点到「撤退」「放弃」「购买」的代价远大于多等两秒。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from agent.vision.matcher import TemplateLibrary

# ---- 模板与 ROI（全部实测，见 templates.json 的 measured 字段）----

#: 主界面锚点：左上角「通知」标签
TPL_MAIN_UI = "main_ui.png"
ROI_MAIN_UI = (40, 0, 140, 90)

#: 冷启动第一页（蓝色从者信息页）底部的「请点击游戏界面」
TPL_SPLASH = "login/请点击游戏界面.png"
ROI_SPLASH = (300, 520, 680, 190)

#: FGO 标题页底部的「点击屏幕」（旧版白字主题）
TPL_TITLE = "login/点击屏幕.png"
ROI_TITLE = (480, 555, 320, 100)

#: 终章 2.0 白底标题页的「点击屏幕」（小字号灰字；只裁文字，不含背景）
TPL_TITLE_2_0 = "login/点击屏幕_2.0.png"
ROI_TITLE_2_0 = (560, 510, 160, 70)

#: 章节 / Ordeal Call 地球地图左上角「⌂ 管理室」按钮（两个视觉变体）。
#: 这两个地图没有「返回」按钮，旧归位在这里只会空转认不出；点管理室会经
#: 加载页回终端主界面（2026-12-25 实机）。
TPL_MYROOM = "btn_myroom_zh.png"
TPL_MYROOM_OC = "btn_myroom_oc_zh.png"
ROI_MYROOM = (0, 0, 280, 110)
MYROOM_MIN_SCORE = 0.92

#: 标题页备用锚点：左下「清除缓存」按钮（永久 UI，不随剧情/背景变化）
TPL_CLEAR_CACHE = "login/清除缓存.png"
ROI_CLEAR_CACHE = (0, 540, 240, 90)

#: 公告页（「游戏公告」全屏页）顶部标题文字：固定 UI，轮播图/正文天天变，
#: **不拿内容做匹配**；与右上角「×」一起构成公告页的判据（用户 2026-12-19：
#: 公告页只需要识别顶部「游戏公告」的名字和关闭按钮，内容会经常换）。
TPL_ANN_TITLE = "login/公告标题.png"
ROI_ANN_TITLE = (480, 0, 320, 70)

#: 公告/弹窗右上角的关闭按钮
TPL_CLOSE = "login/公告关闭.png"
#: 网页活动弹窗（游玩指引/最新情报）右上角的「×」——**另一个视觉变体**
#:
#: ⚠ 「×」有两个变体，公告那个模板在网页弹窗上只有 0.8527（低于 0.9），
#: 实机归位会卡在这个弹窗上 45 步、整条主线失败。
#: 两个模板各自 0.9，靠「任选其一命中」覆盖——不要靠调低阈值兼容变体。
TPL_CLOSE_WEB = "login/弹窗关闭_网页.png"
ROI_CLOSE = (1180, 0, 100, 80)

#: 左上角「戻る」按钮（FGO 中文版在**关卡列表类**页面显示日文返回）
TPL_BACK = "back.png"
ROI_BACK = (40, 0, 140, 80)

#: 左上角中文「◀ 返回」按钮（**编队页 / 助战选择页**）
#:
#: ⚠ 中文「返回」和日文「戻る」是**两个不同的模板**，不能混用：
#: 迦勒底之门 / 每日任务列表 / 关卡列表 → 日文「戻る」（back.png，实测 0.9695）；
#: 编队页 / 助战选择页 → 中文「◀ 返回」（本模板，实测 1.0000）。
#: 只认 back.png 的话，跑崩停在编队页时归位会 30 步全部「画面未识别」——
#: 那里根本没有日文「戻る」（2026-11-10 实机踩到）。
TPL_BACK_ZH = "back_zh.png"

#: 每日任务列表左上角的「关闭」（带菱形图标）。它既不是日文「戻る」也不是
#: 中文「◀ 返回」；打完一关回到列表后，只认后两者会卡在这里（2026-12-12 实机）。
TPL_DAILY_CLOSE = "chaldea_gate/daily_close_zh.png"
ROI_DAILY_CLOSE = (0, 0, 220, 100)

#: 体力合成相关弹窗（2026-12-12 国服实机抓帧）：
#: 行动力回复页 / 青铜树苗兑换页没有左上角返回，只有底部「关闭」「取消」。
#: 不先关掉这三类页面，归位状态机会在「认不出 → 不点」里空转到 45 步。
TPL_STAMINA_DONE = "stamina/done_title_zh.png"
ROI_STAMINA_DONE = (480, 180, 340, 100)
TPL_STAMINA_DONE_CLOSE = "stamina/close_btn_zh.png"
ROI_STAMINA_DONE_CLOSE = (520, 540, 300, 110)
TPL_STAMINA_EXCHANGE_CANCEL = "stamina/cancel_btn_zh.png"
ROI_STAMINA_EXCHANGE_CANCEL = (380, 540, 180, 110)
TPL_STAMINA_RECOVER_CLOSE = "stamina/close_recover_btn_zh.png"
ROI_STAMINA_RECOVER_CLOSE = (500, 560, 300, 100)

#: 终端居中弹窗（登录奖励 / 风暴罐上限提示……）底部中央的白色胶囊「关闭」按钮。
#: ⚠ 它同样**盖在主界面上**，而且左上角「通知」仍露在弹窗外面（main_ui 0.993）：
#: 不先判它，归位会把弹窗当成主界面直接返回。2026-12-17 实机冷启动踩到：
#: 实测关掉一层又弹一层（连续登录奖励 → 开幕纪念登录奖励 → 风暴罐上限提示 → 网页活动）。
#: 标题内容天天变，按钮位置固定在 (639,565)，变体实测 0.9999~1.0000。
TPL_CENTER_POPUP_CLOSE = "login/弹窗关闭_底部.png"
ROI_CENTER_POPUP_CLOSE = (470, 510, 340, 120)

#: 标题页推进点击点（点画面中央，不点「清除缓存」按钮本身）
TAP_CENTER = (640, 600)


class Screencap(Protocol):
    def __call__(self) -> "object | None": ...


@dataclass
class EnsureHomeResult:
    """归位结果。

    `stop_kind` 为空表示「没停」（成功或单纯超步），为 `hard`/`soft` 时是
    安全停止。为什么把它从 reason 字符串里拆出来：GUI 要靠它决定是否给
    「继续」按钮——硬停不能继续，只能人工处理后重启任务（ADR-003）。
    """

    ok: bool
    steps: int
    reason: str = ""
    trace: list[str] = field(default_factory=list)
    stop_kind: str = ""
    screenshot: str = ""


class EnsureHome:
    """把界面送回主界面。

    参数同 `ReturnHome` / `EnterDailyQuest`：screencap / click / library / sleep。
    """

    def __init__(
        self,
        screencap: Screencap,
        click: Callable[[int, int], bool],
        library: TemplateLibrary,
        sleep: Callable[[float], None] | None = None,
        max_steps: int = 45,
        step_wait_s: float = 1.5,
        confirm_main_frames: int = 2,
        confirm_main_wait_s: float = 1.5,
        guard: Any | None = None,
    ) -> None:
        self._screencap = screencap
        self._click = click
        self._library = library
        self._sleep = sleep or (lambda _s: None)
        self._max_steps = max_steps
        self._step_wait_s = step_wait_s
        #: 主界面「稳定确认」：2026-12-19 14:51 实机，归位看到主界面的同一秒就返回
        #: 「已在主界面」，0.5s 后游戏才把「游戏公告」弹出来——后续的确认节点只认
        #: main_ui 连续 20s 全部 miss（公告页上 main_ui 只有 0.31）→ 任务失败。
        #: 所以看到主界面后先隔 confirm_main_wait_s 再复核一帧，连续
        #: confirm_main_frames 次仍在主界面才算归位完成；期间弹出公告/弹窗就继续关。
        self._confirm_main_frames = max(1, int(confirm_main_frames))
        self._confirm_main_wait_s = max(0.0, float(confirm_main_wait_s))
        #: 可选的安全守卫（ADR-003）。它只负责「停不停」，导航仍由 _decide 决定：
        #: 守卫命中危险模板 → 硬停；连续认不出超时 → 软停并落截图。
        self._guard = guard

    # ---- 判别 ----

    def _hit(self, frame, tpl: str, roi: tuple[int, int, int, int]):
        return self._library.match(frame, tpl, roi=roi)

    def _decide(self, frame) -> tuple[str, tuple[int, int] | None]:
        """判断当前在哪、下一步点什么。

        **顺序要紧**：体力合成弹窗 / 终端居中弹窗（登录奖励等）必须先判，它们盖在主界面上，
        但左上角「通知」仍露在外面，先判 main_ui 会把弹窗误当成主界面。
        这些弹窗都只提供底部关闭/取消，和左上角返回的 ROI 不重叠，所以放最前面安全。
        之后才是主界面和「返回」——主界面必须先于返回判，避免在主界面上点返回。
        """
        # 1) 体力合成相关页面：这些是**盖在主界面上的弹窗**。
        #    左上角「通知」在主界面和弹窗背后都可见，main_ui 会误判成已归位，
        #    所以必须先于 main_ui 判断并关掉。顺序按「最上层弹窗优先」。
        done = self._hit(frame, TPL_STAMINA_DONE, ROI_STAMINA_DONE)
        if done.matched:
            close = self._hit(frame, TPL_STAMINA_DONE_CLOSE, ROI_STAMINA_DONE_CLOSE)
            if close.matched:
                # 模板锚点 [560,572,165,50] 偏按钮下沿，中心 y=599 落在描边上，
                # 实机点击不生效（2026-12-12 成功弹窗关不掉）。按钮实际中心约
                # (640,552)，这里用固定点击点，不再用 close.center。
                return "stamina_done_close", (640, 552)
            return "unknown", None

        cancel = self._hit(frame, TPL_STAMINA_EXCHANGE_CANCEL, ROI_STAMINA_EXCHANGE_CANCEL)
        if cancel.matched:
            return "stamina_exchange_cancel", cancel.center

        recover_close = self._hit(
            frame, TPL_STAMINA_RECOVER_CLOSE, ROI_STAMINA_RECOVER_CLOSE
        )
        if recover_close.matched:
            # 行动力回复页「关闭」按钮实际中心约 (640,616)，模板中心 y=599
            # 虽在按钮内，但贴近上沿；固定到中心更稳。
            return "stamina_recover_close", (640, 616)

        # 1.5) 终端居中弹窗（登录奖励 / 风暴罐上限提示……）：冷启动 / 每日首次进终端后
        #      出现，同样盖在主界面上。「连续登录奖励」「开幕纪念登录奖励」等标题
        #      内容天天变，底部中央的白色胶囊「关闭」按钮位置固定（实测 639,565）。
        #      必须先于 main_ui 判断；关掉一层可能还有下一层，下一轮循环会继续抓。
        center_popup = self._hit(frame, TPL_CENTER_POPUP_CLOSE, ROI_CENTER_POPUP_CLOSE)
        if center_popup.matched:
            return "center_popup_close", center_popup.center

        # 2) 终点：主界面
        if self._hit(frame, TPL_MAIN_UI, ROI_MAIN_UI).matched:
            return "done", None

        # 3) 公告页（「游戏公告」全屏页）：只认顶部固定标题 + 右上角「×」关闭按钮，
        #    轮播图/正文天天变，不参与匹配。
        if self._hit(frame, TPL_ANN_TITLE, ROI_ANN_TITLE).matched:
            for tag, tpl in (("close_popup", TPL_CLOSE), ("close_web_popup", TPL_CLOSE_WEB)):
                close = self._hit(frame, tpl, ROI_CLOSE)
                if close.matched:
                    return tag, close.center
            # 标题在（确实是公告页）但找不到关闭按钮 → fail-closed，不乱点
            return "unknown", None

        # 3b) 其他带右上角「×」的弹窗（网页活动 / 回归奖励 / 补偿……内容天天变，
        #     × 按钮固定）。两个视觉变体都要试：公告弹窗 / 网页活动弹窗
        for tag, tpl in (("close_popup", TPL_CLOSE), ("close_web_popup", TPL_CLOSE_WEB)):
            close = self._hit(frame, tpl, ROI_CLOSE)
            if close.matched:
                return tag, close.center

        # 3) 冷启动第一页：从者信息页
        splash = self._hit(frame, TPL_SPLASH, ROI_SPLASH)
        if splash.matched:
            return "splash", splash.center

        # 4) FGO 标题页（旧版白字模板 / 终章 2.0 白底小字号模板）
        title = self._hit(frame, TPL_TITLE, ROI_TITLE)
        if title.matched:
            return "title", title.center
        title_2_0 = self._hit(frame, TPL_TITLE_2_0, ROI_TITLE_2_0)
        if title_2_0.matched:
            # 点屏幕中央而不是模板命中文字本身，避免任何误触；标题页整屏可点。
            return "title_center", TAP_CENTER

        # 5) 标题页备用锚点：命中说明在标题页，但要点画面中央（避开按钮本身）
        if self._hit(frame, TPL_CLEAR_CACHE, ROI_CLEAR_CACHE).matched:
            return "title_center", TAP_CENTER

        # 6) 任意子页面：点左上「返回」逐层退出。
        #    中文「◀ 返回」（编队页/助战页）和日文「戻る」（关卡列表类页面）
        #    是两个模板，两个都要试。
        daily_close = self._hit(frame, TPL_DAILY_CLOSE, ROI_DAILY_CLOSE)
        if daily_close.matched:
            return "daily_close", daily_close.center
        # 章节 / Ordeal Call 地球地图：左上角是「管理室」而不是「返回」。
        for tpl in (TPL_MYROOM, TPL_MYROOM_OC):
            try:
                myroom = self._hit(frame, tpl, ROI_MYROOM)
            except Exception:  # noqa: BLE001 - 模板异常按未命中处理
                myroom = None
            if (
                myroom is not None
                and myroom.matched
                and float(getattr(myroom, "score", 1.0)) >= MYROOM_MIN_SCORE
            ):
                return "myroom", myroom.center
        back_zh = self._hit(frame, TPL_BACK_ZH, ROI_BACK)
        if back_zh.matched:
            return "back_zh", back_zh.center
        back = self._hit(frame, TPL_BACK, ROI_BACK)
        if back.matched:
            return "back", back.center

        # 认不出 → 不点（fail-closed）
        return "unknown", None

    def run(self) -> EnsureHomeResult:
        """执行归位，直到回到主界面。"""
        from agent.infra.errors import SafetyStop, SoftStop  # noqa: PLC0415

        trace: list[str] = []
        last_page: str | None = None
        unknown_in_a_row = 0
        done_streak = 0
        # 45 步 × 1.5s ≈ 67s：冷启动的白加载页就要 ≈20~25s（实测抓帧），
        # 加上「蓝色从者信息页 → 标题页 → 公告」三次点击的等待，30 步只剩几秒余量，太紧。
        for step in range(1, self._max_steps + 1):
            frame = self._screencap()
            if frame is None:
                return EnsureHomeResult(False, step, "截图失败（设备可能断开）", trace)

            # 安全守卫先过一遍：它可能抛两档停止，这里**收敛成结果**而不是让
            # 异常穿透——MaaFW 的 Custom Action 只认 True/False，穿透会让用户
            # 只看到「任务失败」，看不到停在哪个画面、截图在哪。
            decision = None
            if self._guard is not None:
                try:
                    decision = self._guard.observe(frame)
                except SafetyStop as exc:
                    trace.append(f"[{step}] 硬停：{exc.reason}" + (f" [{exc.template}]" if exc.template else ""))
                    return EnsureHomeResult(
                        False, step, f"硬停：{exc.reason}", trace, stop_kind="hard"
                    )
                except SoftStop as exc:
                    where = f"，截图 {exc.screenshot}" if exc.screenshot else ""
                    trace.append(f"[{step}] 软停：{exc.reason}{where}")
                    return EnsureHomeResult(
                        False,
                        step,
                        f"软停：{exc.reason}",
                        trace,
                        stop_kind="soft",
                        screenshot=exc.screenshot or "",
                    )
                if decision.page:
                    last_page = decision.page

            action, point = self._decide(frame)
            # 统一页面识别库已经知道这是「标题页」，但归位自身没有对应模板动作时，
            # 用固定文案锚点（点击屏幕文字/2.0 模板）补上推进动作，避免守卫识别成功、
            # 归位却空转 45 步（2026-12-21 终章 2.0 实机日志）。
            if (
                action == "unknown"
                and decision is not None
                and decision.ok
                and decision.page == "login_title"
            ):
                action, point = "title_center", TAP_CENTER
            if action == "done":
                done_streak += 1
                if done_streak >= self._confirm_main_frames:
                    trace.append(f"[{step}] 已在主界面")
                    return EnsureHomeResult(True, step, "已在主界面", trace)
                # 2026-12-19 实机：主界面出现后约 0.5s 才弹出「游戏公告」。看到主界面
                # 先别收工——隔一下再抓一帧复核；弹出了公告就接着关，然后重新确认。
                trace.append(
                    f"[{step}] 看到主界面，{self._confirm_main_wait_s:g}s 后复核"
                    "（防登录后公告延迟弹出）"
                )
                self._sleep(self._confirm_main_wait_s)
                continue
            done_streak = 0
            if action == "unknown":
                unknown_in_a_row += 1
                note = ""
                if decision is not None and decision.ok:
                    # 守卫认得这一页，但导航没有对应动作——这是「导航缺口」，
                    # 不是「认不出」。分开记，才知道该补哪一段流程。
                    note = f"（守卫识别为 {decision.page}，但没有对应导航）"
                trace.append(f"[{step}] 画面未识别，不点击{note}")
                self._sleep(self._step_wait_s)
                continue

            unknown_in_a_row = 0
            assert point is not None
            self._click(*point)
            trace.append(f"[{step}] {action} @ {point}")
            self._sleep(self._step_wait_s)

        reason = f"{self._max_steps} 步内未回到主界面"
        if unknown_in_a_row:
            reason += f"（末段连续 {unknown_in_a_row} 步未识别"
            reason += f"，最后已知页面 {last_page}）" if last_page else "）"
        return EnsureHomeResult(False, self._max_steps, reason, trace)


def build_ensure_home(
    screencap: Screencap,
    click: Callable[[int, int], bool],
    library: TemplateLibrary,
    sleep: Callable[[float], None] | None = None,
    guard: Any | None = None,
    *,
    confirm_main_frames: int = 2,
    confirm_main_wait_s: float = 1.5,
) -> EnsureHome:
    """构造归位器。生产与工具共用同一套逻辑。"""
    return EnsureHome(
        screencap,
        click,
        library,
        sleep=sleep,
        guard=guard,
        confirm_main_frames=confirm_main_frames,
        confirm_main_wait_s=confirm_main_wait_s,
    )


__all__ = [
    "EnsureHome",
    "EnsureHomeResult",
    "build_ensure_home",
]
