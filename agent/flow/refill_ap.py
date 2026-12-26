"""行动力不足时用指定果实补体力（每日任务 / 刷量子本选关的前置动作）。

支持四种果实（用户 2026-12-19 要求可选）：黄金果实 / 白银果实 / 青铜果实 /
赤铜果实。默认黄金果实（账号里最充裕的 100% 回复道具，2026-12-12 实机 869 个）。
不碰圣晶石，也不自动选择更贵的回复方式。

流程（2026-12-12 标定黄金果实链路，2026-12-19 扩成按名称定位 + 可多次使用）：

    主界面/每日列表点行动力「+」→ 行动力回复页
    → 在回复页列表里用 OCR 找**指定果实的名字**（当前屏没有就向下滚，最多 N 屏）
    → 点果实行标题（x=640, y=OCR 框中心）→ 确认弹窗「是否执行？」
    → 点「决定」（820,570）→ 点底部「关闭」（640,616）
    → 回原页面重新读 AP；**仍不足就再来一轮**（白银/青铜/赤铜果实回复量
       小于 100% 时一次可能补不满），最多 `max_uses` 次，仍不足则失败。

为什么按 OCR 名称找行而不是给每种果实写死坐标：
    回复页是可滚动的道具列表（2026-12-12 截图里首屏只露出圣晶石 / 黄金果实 /
    白银果实，青铜 / 赤铜在下面），而且活动/新道具会改变行的位置。按名称定位
    与选关一样不依赖固定点位；2026-12-19 用真实 OCR 模型对截图实测，
    「黄金果实 (454,273,118,38) / 白银果实 (458,424,113,33)」都能连同坐标读出。

为什么不在 `select_daily` 里直接点：选关需要先知道 AP，补体力又要离开列表；
拆成独立类后，选关逻辑只依赖一个 `refill(required) -> bool` 回调，失败不会
误点关卡。

连续作战专用入口：`:meth:`RefillAp.use_on_open_recover_page`` 用于「连续出击
AP 不足 → 游戏已跳到行动力回复页」的场景——只选果实并确认「决定」，**不点**
底部关闭，由 `ReturnHome` 等待游戏自动进入下一轮助战选择页（2026-12-26 新流程）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, Sequence

from agent.flow.daily_config import (
    DEFAULT_FRUIT,
    FRUIT_CHOICES,
    normalize_fruit,
)
from agent.flow.daily_roi import read_ap as read_ap_roi
from agent.vision.matcher import TemplateLibrary

#: 行动力条左侧的「+」
AP_PLUS = (165, 690)

#: 行动力回复页标题（已有模板，国服）
TPL_RECOVER_TITLE = "stamina/recover_title_zh.png"

#: 黄金果实行中心（2026-12-12 实机标定；行高约 165，点在文字区）。
#: 现在按 OCR 名称定位，点 (640, 名称框中心 y)，黄金果实的实测点仍是这个位置。
GOLD_ROW = (640, 285)

#: 果实行点击点的 x（列表中部空白区，与 GOLD_ROW 的 x 一致，落在整行可点区）。
FRUIT_CLICK_X = 640

#: 回复页里「果实名称」列的 OCR 区域（1280×720，2026-12-19 用真实 OCR 实测：
#: 黄金果实 / 白银果实 / 圣晶石名称框都落在这里，框坐标是整帧坐标）。
ROI_FRUIT_LIST = (430, 110, 320, 460)

#: 行动力回复页标题/副标题的 OCR 兜底区域（2026-12-26 实机新版回复页：
#: 标题「行动力回复」约 (541,68,139,32)，副标题「消耗道具回复行动力」在其下方；
#: 旧模板 stamina/recover_title_zh.png 是旧版标题样式，新版页面可能只匹配到
#: 0.43~0.49，因此不能只靠模板，模板未命中时必须用 OCR 识别标题/副标题）。
ROI_RECOVER_TITLE_OCR = (360, 20, 560, 180)
#: 标题/副标题 OCR 关键词（兼容 OCR 把「回复」读成「回量」、「道具」读成「通具」）。
RECOVER_TITLE_MARKERS = (
    "行动力回复",
    "行动力回",
    "回复行动力",
    "回量行动力",
    "行动力恢復",
    "行动力恢复",
    "消耗道具回复",
)


def _ocr_items(ocr: Any, frame: Any, roi: tuple[int, int, int, int]) -> list[Any]:
    """把多种 OCR 适配器统一读成 ``[(text, box), ...]``；异常/空返回空列表。"""
    if ocr is None or frame is None:
        return []
    try:
        binder = getattr(ocr, "with_frame", None)
        bound = binder(frame) if callable(binder) else ocr
        fn = getattr(bound, "items", None)
        if callable(fn):
            return list(fn(roi) or [])
        if callable(bound):
            try:
                return list(bound(frame, roi) or [])
            except TypeError:
                return list(bound(roi) or [])
    except Exception:  # noqa: BLE001 - OCR 异常按未识别处理
        return []
    return []


def detect_recover_page(frame: Any, library: Any, ocr: Any = None) -> bool:
    """判断当前帧是否为「行动力回复页」（模板优先 + OCR 兜底）。

    2026-12-26 实机连续作战 AP 不足：点击「连续出击」后游戏会进入新版
    行动力回复页（标题「行动力回复」+ 副标题「消耗道具回复行动力」，列表含
    圣晶石 / 黄金果实 / 白银果实等），但旧模板 ``stamina/recover_title_zh.png``
    在新版页面上匹配分只有 0.43~0.49（阈值 0.9），导致收尾器认不出页面而卡死。
    这里保留模板快速路径，模板未命中时再用 OCR 读标题/副标题；标题 OCR 失败时
    再以「果实列表至少两行」作为兜底信号（回复页独有的列表布局）。
    """
    if library is not None:
        try:
            if library.match(frame, TPL_RECOVER_TITLE).matched:
                return True
        except Exception:  # noqa: BLE001 - 模板缺失/匹配异常走 OCR 兜底
            pass
    if ocr is None:
        return False
    title_items = _ocr_items(ocr, frame, ROI_RECOVER_TITLE_OCR)
    title_text = "".join(_compact(str(t)) for t, _b in title_items)
    if title_text and any(marker in title_text for marker in RECOVER_TITLE_MARKERS):
        return True
    list_items = _ocr_items(ocr, frame, ROI_FRUIT_LIST)
    list_text = "".join(_compact(str(t)) for t, _b in list_items)
    hits = sum(
        1 for name in (*FRUIT_CHOICES, "圣晶石") if _compact(name) in list_text
    )
    return hits >= 2

#: 回复页列表向下滚一屏的起止点（x 取列表中部，避开右侧滚动条）。
RECOVER_SWIPE_DOWN = ((640, 520), (640, 220))

#: 最多向下滚几屏找指定果实（首屏能见 2~3 行，列表共约 4~5 行，留足余量）。
DEFAULT_MAX_FRUIT_SCROLLS = 4

#: 一次补体力最多连续用几次果实（白银 +50% / 青铜 / 赤铜回复更少，可能需要多次；
#: 同时防读不到 AP 变化时死循环）。
DEFAULT_MAX_FRUIT_USES = 10

#: 确认弹窗文字区。只读「是否执行？」，不读按钮，避免把按钮上的
#: 「决定」当成已经出现弹窗的证据。
CONFIRM_ROI = (400, 240, 480, 220)

#: 确认弹窗「决定」按钮中心（实机标定，两个按钮：取消 430 / 决定 820）
CONFIRM_OK = (820, 570)

#: 回复页底部「关闭」按钮中心（与体力合成收尾同一个点）
RECOVER_CLOSE = (640, 616)

#: 点「决定」后轮询确认弹窗消失（等待使用道具动画/网络返回）的轮数与间隔。
#: 2026-12-26 实机：吃果实后 1.5s 直接点「关闭」偶尔落在确认弹窗/动画里被吞，
#: 行动力回复页没关掉就回到选关，导致「补体力后找不到关卡行」。
CLOSE_AFTER_CONFIRM_ATTEMPTS = 10
CLOSE_AFTER_CONFIRM_WAIT_S = 0.35
#: 点「关闭」后验证回复页确实退出；未退出就重试（最多几次）。
RECOVER_CLOSE_ATTEMPTS = 3
RECOVER_CLOSE_VERIFY_S = 0.5


class Screencap(Protocol):
    """截图：返回一帧 ndarray，设备断开返回 None。"""

    def __call__(self) -> Any | None: ...


class Click(Protocol):
    """点击 (x, y)；返回是否点击成功。"""

    def __call__(self, x: int, y: int) -> bool: ...


class Ocr(Protocol):
    """读一个 ROI，返回 [(text, (x, y, w, h)), ...]，box 是整帧坐标。"""

    def __call__(
        self, frame: Any, roi: tuple[int, int, int, int]
    ) -> list[tuple[str, tuple[int, int, int, int]]]: ...


class Swipe(Protocol):
    """滑动 (x1, y1, x2, y2, duration_ms)；返回是否滑动成功。"""

    def __call__(self, x1: int, y1: int, x2: int, y2: int, duration: int = 400) -> bool: ...


@dataclass
class RefillResult:
    """一次补体力的结果：补前/补后 AP、用了几次果实与逐步 trace。"""

    ok: bool
    reason: str = ""
    ap_before: int | None = None
    ap_after: int | None = None
    trace: list[str] = field(default_factory=list)
    #: 本次补体力实际使用果实的次数
    uses: int = 0


def _compact(text: str) -> str:
    """去掉所有空白，避免 OCR 在汉字之间插入空格导致匹配失败。"""
    return "".join(str(text).split())


def find_fruit_row(
    items: Sequence[tuple[str, tuple[int, int, int, int]]],
    fruit: str,
) -> tuple[str, tuple[int, int, int, int]] | None:
    """从回复页 OCR 结果里找指定果实的名称行；多条命中取最靠上的。"""
    key = _compact(fruit)
    if not key:
        return None
    hits = [
        (str(text), tuple(box))
        for text, box in items
        if key in _compact(str(text))
    ]
    if not hits:
        return None
    return min(hits, key=lambda item: (item[1][1], item[1][0]))


class RefillAp:
    """用指定果实把 AP 补到至少 `required`（AP 不够时可连续吃多个）。"""

    def __init__(
        self,
        screencap: Screencap,
        click: Click,
        library: TemplateLibrary,
        ocr: Ocr,
        *,
        sleep: Callable[[float], None] = time.sleep,
        fruit: str = DEFAULT_FRUIT,
        swipe: Swipe | None = None,
        recover_wait_attempts: int = 8,
        recover_wait_s: float = 0.4,
        max_uses: int = DEFAULT_MAX_FRUIT_USES,
        max_fruit_scrolls: int = DEFAULT_MAX_FRUIT_SCROLLS,
    ) -> None:
        """注入 IO；fruit 是四种果实之一；swipe 用于滚动回复页列表寻找果实行。"""
        self._screencap = screencap
        self._click = click
        self._library = library
        self._ocr = ocr
        self._sleep = sleep
        self._fruit = normalize_fruit(fruit)
        self._swipe = swipe
        self._recover_wait_attempts = max(1, int(recover_wait_attempts))
        self._recover_wait_s = max(0.0, float(recover_wait_s))
        self._max_uses = max(1, int(max_uses))
        self._max_fruit_scrolls = max(0, int(max_fruit_scrolls))

    @property
    def fruit(self) -> str:
        """当前指定果实的名字。"""
        return self._fruit

    def read_ap(self, frame: Any) -> int | None:
        """读当前 AP：宽 ROI → 左侧窄 ROI → 纯数字窄 ROI 依次兜底。

        2026-12-26 05:50 实机：宽 ROI 把「行动力27/140」读成「行动力27140」
        （丢斜杠）导致补体力前读 AP 失败而误停任务；统一走 daily_roi.read_ap
        的多 ROI + 无斜杠唯一还原逻辑，OCR 异常时返回 None（fail-closed）。
        """
        try:
            return read_ap_roi(self._ocr, frame)
        except Exception:  # noqa: BLE001
            return None

    def _recover_open(self, frame: Any) -> bool:
        """这一帧是不是「行动力回复页」（模板或 OCR 标题/果实列表兜底）。"""
        if TPL_RECOVER_TITLE not in self._library:
            raise RuntimeError(f"行动力回复页模板 {TPL_RECOVER_TITLE!r} 未注册")
        return detect_recover_page(frame, self._library, self._ocr)

    def _wait_recover(self, trace: list[str]) -> Any | None:
        """点「+」后轮询行动力回复页是否出现；出现返回该帧，超时/异常返回 None。"""
        for _ in range(self._recover_wait_attempts):
            self._sleep(self._recover_wait_s)
            frame = self._screencap()
            if frame is None:
                continue
            try:
                if self._recover_open(frame):
                    return frame
            except Exception as exc:  # noqa: BLE001
                trace.append(f"回复页识别异常：{exc}")
                return None
        return None

    def _confirm_visible(self, frame: Any) -> bool:
        """确认弹窗是否可见：只看「是否执行 / 是否確認」文字，不把按钮文字当证据。"""
        try:
            text = "".join(t for t, _box in self._ocr(frame, CONFIRM_ROI))
        except Exception:  # noqa: BLE001
            return False
        compact = "".join(text.split())
        return "是否执行" in compact or "是否確認" in compact

    def _find_fruit_box(
        self, frame: Any, trace: list[str]
    ) -> tuple[int, int, int, int] | None:
        """在回复页当前屏 OCR 找指定果实名称；找不到就下滚一屏再看（最多 N 屏）。"""
        current = frame
        for attempt in range(self._max_fruit_scrolls + 1):
            try:
                items = self._ocr(current, ROI_FRUIT_LIST)
            except Exception as exc:  # noqa: BLE001
                trace.append(f"回复页 OCR 异常：{exc}")
                items = []
            row = find_fruit_row(items, self._fruit)
            if row is not None:
                trace.append(f"找到果实行：{row[0]} @ {row[1]}")
                return tuple(row[1])
            if attempt >= self._max_fruit_scrolls or self._swipe is None:
                return None
            (x1, y1), (x2, y2) = RECOVER_SWIPE_DOWN
            try:
                swiped = bool(self._swipe(x1, y1, x2, y2, 400))
            except Exception:  # noqa: BLE001
                swiped = False
            if not swiped:
                trace.append("回复页列表滚动失败")
                return None
            trace.append(f"回复页当前屏没有「{self._fruit}」，下滚 1 屏再找")
            self._sleep(0.8)
            current = self._screencap()
            if current is None:
                return None
        return None

    def use_on_open_recover_page(
        self,
        frame: Any,
        trace: list[str] | None = None,
    ) -> tuple[bool, str]:
        """行动力回复页已经打开时用指定果实补一次，确认后**不点底部关闭**。

        连续作战时 AP 不足：在「是否连续进行同一关卡？」弹窗点「连续出击」会
        直接进入行动力回复页；选果实 → 确认「决定」后游戏自动进入下一轮助战
        选择页，不再点回复页的关闭按钮（用户 2026-12-26 实机流程）。这里只
        负责定位果实、确认并等待确认弹窗消失；页面跳转由调用方等待并校验。

        Returns:
            ``(ok, reason)``；trace 会追加到传入的列表。
        """
        lines = trace if trace is not None else []
        if frame is None:
            return False, "行动力回复页截图失败"
        box = self._find_fruit_box(frame, lines)
        if box is None:
            return False, f"回复页找不到指定果实：{self._fruit}"
        point = (FRUIT_CLICK_X, int(box[1]) + int(box[3]) // 2)
        if not self._click(*point):
            return False, f"点击{self._fruit}失败"
        lines.append(f"点击〈{self._fruit}〉行 @ {point}")
        self._sleep(0.8)
        confirm_frame = self._screencap()
        if confirm_frame is None:
            return False, "确认弹窗截图失败"
        if not self._confirm_visible(confirm_frame):
            return False, "未识别到「是否执行？」确认弹窗，已停止（未点决定）"
        lines.append(f"已识别{self._fruit}确认弹窗")
        if not self._click(*CONFIRM_OK):
            return False, "点击「决定」失败"

        confirm_closed = False
        for _ in range(CLOSE_AFTER_CONFIRM_ATTEMPTS):
            self._sleep(CLOSE_AFTER_CONFIRM_WAIT_S)
            after = self._screencap()
            if after is None:
                return False, "补体力后截图失败"
            if not self._confirm_visible(after):
                confirm_closed = True
                break
        if not confirm_closed:
            return False, "使用果实后确认弹窗未消失"
        lines.append(f"已使用{self._fruit}，等待进入助战选择页（不点回复页关闭）")
        return True, ""

    def _use_once(self, trace: list[str]) -> tuple[bool, str, int | None]:
        """执行一次「开回复页 → 找果实 → 确认 → 关闭 → 读 AP」。

        返回 (ok, 失败原因, 补后 AP)。
        """
        if not self._click(*AP_PLUS):
            return False, "点击行动力「+」失败", None

        frame = self._wait_recover(trace)
        if frame is None:
            return False, "未进入行动力回复页", None
        trace.append("已进入行动力回复页")

        box = self._find_fruit_box(frame, trace)
        if box is None:
            return False, f"回复页找不到指定果实：{self._fruit}", None
        point = (FRUIT_CLICK_X, int(box[1]) + int(box[3]) // 2)
        if not self._click(*point):
            return False, f"点击{self._fruit}失败", None
        trace.append(f"点击〈{self._fruit}〉行 @ {point}")
        self._sleep(0.8)
        frame = self._screencap()
        if frame is None:
            return False, "确认弹窗截图失败", None
        if not self._confirm_visible(frame):
            return False, "未识别到「是否执行？」确认弹窗，已停止（未点决定）", None
        trace.append(f"已识别{self._fruit}确认弹窗")

        if not self._click(*CONFIRM_OK):
            return False, "点击「决定」失败", None

        # 等确认弹窗真正消失再点关闭：使用道具后 FGO 会播动画/短暂卡顿，
        # 固定 1.5s 偶尔不够；关闭点击被吞会把行动力回复页留在屏幕上。
        frame = None
        confirm_closed = False
        for _ in range(CLOSE_AFTER_CONFIRM_ATTEMPTS):
            self._sleep(CLOSE_AFTER_CONFIRM_WAIT_S)
            frame = self._screencap()
            if frame is None:
                return False, "补体力后截图失败", None
            if not self._confirm_visible(frame):
                confirm_closed = True
                break
        if not confirm_closed:
            return False, "使用果实后确认弹窗未消失，无法关闭行动力回复页", None

        # 回复后回到行动力回复页；点底部关闭回原页面，并验证回复页真的退出。
        closed = False
        for attempt in range(1, RECOVER_CLOSE_ATTEMPTS + 1):
            if not self._click(*RECOVER_CLOSE):
                return False, "关闭行动力回复页失败", None
            self._sleep(RECOVER_CLOSE_VERIFY_S)
            frame = self._screencap()
            if frame is None:
                return False, "补体力后截图失败", None
            try:
                still_open = self._recover_open(frame)
            except Exception as exc:  # noqa: BLE001
                return False, f"识别行动力回复页异常：{exc}", None
            if not still_open:
                closed = True
                break
            trace.append(
                f"点击关闭后仍在行动力回复页（{attempt}/{RECOVER_CLOSE_ATTEMPTS}），重试关闭"
            )
        if not closed:
            return False, "无法关闭行动力回复页（已重试点击关闭）", None

        ap_after: int | None = None
        for _ in range(3):
            frame = self._screencap()
            if frame is None:
                return False, "补体力后截图失败", None
            ap_after = self.read_ap(frame)
            if ap_after is not None:
                break
            self._sleep(0.4)
        trace.append(f"使用{self._fruit}后 AP={ap_after}")
        if ap_after is None:
            return False, "补体力后读不到 AP，无法确认是否成功", None
        return True, "", ap_after

    def run(self, required: int) -> bool:
        """``refill`` 的布尔简写（给 select_fixed_quest 的 refill 回调注入用）。"""
        result = self.refill(required)
        return result.ok

    def refill(self, required: int) -> RefillResult:
        """补到 required；已够时直接成功，不消耗任何道具。

        AP 不足时按指定果实补，一次没补满就再吃一个，最多 max_uses 次。
        """
        trace: list[str] = []
        frame = self._screencap()
        if frame is None:
            return RefillResult(False, "截图失败（设备可能断开）", trace=trace)

        ap_before = self.read_ap(frame)
        if ap_before is None:
            return RefillResult(False, "读不到当前行动力，拒绝补体力", trace=trace)
        trace.append(f"补体力前 AP={ap_before}，目标={required}，指定果实={self._fruit}")
        if ap_before >= required:
            return RefillResult(
                True, f"AP 已够（{ap_before}≥{required}）", ap_before, ap_before, trace
            )

        ap = ap_before
        uses = 0
        while ap < required and uses < self._max_uses:
            ok, reason, ap_after = self._use_once(trace)
            if not ok:
                return RefillResult(
                    False, reason, ap_before=ap_before, ap_after=ap, trace=trace, uses=uses
                )
            uses += 1
            assert ap_after is not None
            ap = ap_after

        if ap < required:
            return RefillResult(
                False,
                f"补体力后 AP 仍不足（{ap}<{required}，已用{self._fruit} {uses} 次）",
                ap_before,
                ap,
                trace,
                uses,
            )
        times = "" if uses == 1 else f" ×{uses}"
        return RefillResult(
            True,
            f"已用{self._fruit}{times}补到 {ap}",
            ap_before,
            ap,
            trace,
            uses,
        )


def build_refill_ap(
    screencap: Screencap,
    click: Click,
    library: TemplateLibrary,
    ocr: Ocr,
    *,
    sleep: Callable[[float], None] = time.sleep,
    fruit: str = DEFAULT_FRUIT,
    swipe: Swipe | None = None,
    max_uses: int = DEFAULT_MAX_FRUIT_USES,
) -> RefillAp:
    """构造 RefillAp（生产与单测共用的入口）。"""
    return RefillAp(
        screencap,
        click,
        library,
        ocr,
        sleep=sleep,
        fruit=fruit,
        swipe=swipe,
        max_uses=max_uses,
    )


__all__ = [
    "AP_PLUS",
    "CONFIRM_OK",
    "CONFIRM_ROI",
    "DEFAULT_MAX_FRUIT_SCROLLS",
    "DEFAULT_MAX_FRUIT_USES",
    "FRUIT_CLICK_X",
    "GOLD_ROW",
    "RECOVER_CLOSE",
    "RECOVER_SWIPE_DOWN",
    "ROI_FRUIT_LIST",
    "ROI_RECOVER_TITLE_OCR",
    "RefillAp",
    "RefillResult",
    "TPL_RECOVER_TITLE",
    "build_refill_ap",
    "detect_recover_page",
    "find_fruit_row",
]