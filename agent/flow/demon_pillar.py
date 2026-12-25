"""终章 2.0「魔神柱战」刷关的进本导航与选关（目标：马亚尔·永恒 追忆战δ）。

流程（2026-12-24 按实机录制轨迹固化）
--------------------------------------
1. 主界面 / Ordeal Call 地图：识别并点击「终章」横幅（``demon_pillar/终章入口.png``，
   两页同一模板均命中 1.0）。两次点击都会进入加载，最终落到 Lostbelt 地图
   （每次从主界面进入都会重置回 Lostbelt-No.1）。
2. Lostbelt 地图：OCR 顶部标题「人理诈称天球 马里斯·迦勒底亚斯」确认已在终章地图；
   在整张地图 OCR 找 ``Lostbelt-No.3`` 标签，点击标签上方约 70px 的晶簇中心。
   默认在 No.1 时按录制时实测的 4 段滑动序列平移地图，滑完每次都会重新 OCR，
   一旦看见 No.3 就停止滑动——**不硬记关卡/晶簇固定坐标**。
3. 点击晶簇后右侧打开「马亚尔·永恒 追忆战」关卡列表。列表按 δ / γ / β 自上而下
   固定顺序排列；OCR 对末尾希腊字母识别不稳定（δ 常漏读、β 偶被读成 8），三行
   视觉模板又互相高度相似，因此选关规则是：**右侧面板里所有同时含「马亚尔」+
   「追忆战」的 OCR 行中，取 y 最小的那一行（最上方）**，即 δ。
4. 如果面板已打开但不是目标列表（例如误开其他区域），点左上角关闭按钮退回地图重试；
   认不出画面只等待不乱点（fail-closed），超过等待预算就失败交给页面回退。

该模块只做「导航到关卡列表并点击目标行」，选关后的助战选择、编队识别、自动战斗、
战后收尾由现有 pipeline 节点复用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

# ---- 常量（全部在 1280×720 归一坐标下实测）----

#: 主界面 / Ordeal Call 地图上的「终章」入口横幅。
TPL_TITLE_BANNER = "demon_pillar/终章入口.png"
ROI_TITLE_BANNER = (600, 100, 680, 360)

#: Lostbelt / Ordeal Call 地图左上角中文「◀ 返回」（面板打开时是「关闭」，用 back.png）。
TPL_BACK = "back.png"
TPL_BACK_ZH = "back_zh.png"
ROI_TOP_LEFT = (40, 0, 140, 80)
#: 确认面板已打开时左上角「关闭」按钮的兜底落点（模板没命中时也安全，只用于关闭列表）。
PANEL_CLOSE_FALLBACK = (72, 44)

#: Lostbelt 地图顶部标题 ROI（OCR 读作「人理诈称天球马里斯·迦勒底亚斯」）。
ROI_MAP_TITLE = (480, 0, 800, 70)
#: 整张地图区域（找 Lostbelt-No.3 晶簇标签）。
ROI_MAP_AREA = (160, 80, 1120, 620)
#: 右侧关卡列表面板 ROI（δ/γ/β 三行都在其中，列表可滚动所以给整列）。
ROI_QUEST_PANEL = (620, 80, 660, 600)
#: 面板左下角「行动力 XX/140」ROI（OCR 实测框 [179,660,130,26]）。
ROI_AP_READOUT = (165, 645, 180, 48)
#: 目标关卡 δ 的 AP 消耗。
TARGET_AP_COST = 40

#: 面板已打开的判据关键字（面板里的固定文案，任何关卡列表都有）。
PANEL_KEYWORDS = ("追忆战", "编制需符合要求", "AP40", "击破次数")
#: 目标关卡标题关键字（δ/γ/β 三行都含这两个词，靠行序取最上方的 δ）。
TARGET_TITLE_KEYWORDS = ("马亚尔", "追忆战")

#: 地图平移滑动序列（实测从默认 Lostbelt-No.1 滑到 No.3/No.4 可见）。
#: 每段格式 (x1, y1, x2, y2, duration_ms)；每次滑动后都会重新 OCR，见 No.3 即停。
PAN_SWIPES: tuple[tuple[int, int, int, int, int], ...] = (
    (900, 450, 500, 350, 400),  # S1
    (960, 540, 400, 300, 350),  # S2
    (960, 540, 400, 300, 350),  # S2 第二次
    (400, 520, 720, 280, 350),  # S3
)
#: 点击 Lostbelt-No.3 晶簇时，从 OCR 标签框上沿向上偏移的像素（晶簇在标签上方）。
CLUSTER_OFFSET_Y = -70
#: 点击没打开面板时依次尝试的备用纵向偏移（仍落在同一晶簇内）。
CLUSTER_RETRY_OFFSETS = (-70, -95, -50)
#: 从标题行中心向下偏移到行的空白可点区域（避免点到标题文字/右侧推荐职阶图标）。
ROW_CLICK_OFFSET_Y = 40
#: 行点击横向位置：行内右侧空白处（用户录制时实际点击 x≈1060 命中 δ 行）。
ROW_CLICK_X = 1040


class OcrFn:
    """OCR 协议：绑帧读取 ROI → ``[(text, (x, y, w, h)), ...]``。"""

    def __call__(self, frame: Any, roi: tuple[int, int, int, int]) -> list[tuple[str, tuple[int, int, int, int]]]: ...


def _norm(text: Any) -> str:
    """去掉空白并转大写，供 OCR 文本匹配（希腊字母后缀不稳定，不参与匹配）。"""
    return "".join(str(text).split()).upper()


def _safe_items(ocr: OcrFn | None, frame: Any, roi: tuple[int, int, int, int]) -> list[tuple[str, tuple[int, int, int, int]]]:
    """读 OCR；任何异常返回空列表（调用方按「未识别」处理，不乱点）。"""
    if ocr is None:
        return []
    try:
        return list(ocr(frame, roi) or [])
    except Exception:  # noqa: BLE001 - OCR 异常不该把任务栈打崩
        return []


def _texts(items: list[tuple[str, tuple[int, int, int, int]]]) -> str:
    return "".join(_norm(text) for text, _box in items)


def is_lostbelt_map(items: list[tuple[str, tuple[int, int, int, int]]]) -> bool:
    """顶部标题是否是终章 Lostbelt 地图（「人理诈称天球 马里斯·迦勒底亚斯」）。"""
    text = _texts(items)
    return any(k in text for k in ("马里斯", "迦勒底亚斯", "人理诈称"))


def is_panel_open(items: list[tuple[str, tuple[int, int, int, int]]]) -> bool:
    """右侧是否已打开某个关卡列表面板（不要求是目标面板）。"""
    text = _texts(items)
    return any(k in text for k in PANEL_KEYWORDS)


def find_lostbelt_no3_label(items: list[tuple[str, tuple[int, int, int, int]]]) -> tuple[int, int, int, int] | None:
    """在地图 OCR 结果里找 ``Lostbelt-No.3`` 标签框。

    OCR 偶尔会漏掉开头 L（``oelt-No.3``）或只返回 ``-No.3``；因此只要求
    规范化文本里出现 ``NO.3``（后面不能再跟数字，避免误匹配 No.13），并且
    该文本块里带 Lostbelt 的残片或就是以 ``-NO.3`` 结尾。返回整帧坐标 box。
    """
    pattern = re.compile(r"NO\.?3(?!\d)")
    for text, box in items:
        t = _norm(text)
        if not pattern.search(t):
            continue
        if any(k in t for k in ("LOSTBELT", "OELT", "LOSTBE", "NO.3", "-NO3")):
            try:
                return tuple(int(v) for v in box)  # type: ignore[return-value]
            except (TypeError, ValueError):
                continue
    return None


def find_target_rows(
    items: list[tuple[str, tuple[int, int, int, int]]],
) -> list[tuple[int, int, int, int]]:
    """找出右侧列表面板里「马亚尔·永恒 追忆战」的行标题框，按 y 从小到大排序。

    δ / γ / β 三行 OCR 文本几乎一样（δ 漏读、β 读成 8），视觉模板互相 >0.95，
    唯一稳定的是列表顺序固定 δ→γ→β；因此返回按 y 排序后的列表，调用方取第一行。
    """
    rows: list[tuple[int, tuple[int, int, int, int]]] = []
    for text, box in items:
        t = _norm(text)
        if not all(k in t for k in TARGET_TITLE_KEYWORDS):
            continue
        try:
            x, y, w, h = (int(v) for v in box)
        except (TypeError, ValueError):
            continue
        rows.append((y, (x, y, w, h)))
    rows.sort(key=lambda item: item[0])
    return [box for _y, box in rows]


def row_click_point(box: tuple[int, int, int, int]) -> tuple[int, int]:
    """把目标行标题框换算成该行内的可点击坐标（行右侧空白处）。"""
    _x, y, _w, h = box
    return (ROW_CLICK_X, max(0, min(700, y + h // 2 + ROW_CLICK_OFFSET_Y)))


def parse_ap(items: list[tuple[str, tuple[int, int, int, int]]]) -> int | None:
    """从面板左下角 OCR 结果解析当前行动力；读不到返回 None（不阻断选关）。

    只认两种形态：带「行动力」前缀的文本（实机 OCR 输出），或整段只剩
    ``57/140`` 这种纯数字分数（ROI 裁在左下角 AP 区，不会把「等级138/190」混进来）。
    """
    text = "".join(str(item[0]) for item in items)
    match = re.search(r"行动力[^\d]{0,6}(\d{1,3})", text)
    if not match:
        compact = text.strip()
        if re.fullmatch(r"\d{1,3}\s*/\s*\d{2,3}", compact):
            match = re.match(r"(\d{1,3})", compact)
    if not match:
        return None
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return None


@dataclass
class DemonNavResult:
    """进本导航结果。"""

    ok: bool
    steps: int
    reason: str = ""
    trace: list[str] = field(default_factory=list)


@dataclass
class DemonSelectResult:
    """选关结果。"""

    ok: bool
    reason: str = ""
    row_box: tuple[int, int, int, int] | None = None
    click_point: tuple[int, int] | None = None
    trace: list[str] = field(default_factory=list)


class GotoDemonPillar:
    """从任意初始界面（主界面 / Ordeal Call 地图 / Lostbelt 地图 / 面板）路由到目标关卡面板。"""

    def __init__(
        self,
        screencap: Callable[[], Any],
        click: Callable[[int, int], bool],
        library: Any,
        ocr: OcrFn | None,
        *,
        swipe: Callable[..., bool] | None = None,
        sleep: Callable[[float], None] | None = None,
        max_steps: int = 40,
        step_wait_s: float = 1.2,
        swipe_wait_s: float = 1.1,
        unknown_wait_s: float = 1.2,
        max_unknown: int = 25,
    ) -> None:
        self._screencap = screencap
        self._click = click
        self._library = library
        self._ocr = ocr
        self._swipe = swipe
        self._sleep = sleep or (lambda _s: None)
        self._max_steps = max_steps
        self._step_wait_s = step_wait_s
        self._swipe_wait_s = swipe_wait_s
        self._unknown_wait_s = unknown_wait_s
        self._max_unknown = max_unknown

    def _top_left_close_point(self, frame: Any) -> tuple[int, int]:
        """面板打开时左上角关闭按钮位置：优先模板命中，否则用面板左上角固定落点。"""
        for tpl in (TPL_BACK, TPL_BACK_ZH):
            try:
                hit = self._library.match(frame, tpl, roi=ROI_TOP_LEFT)
            except Exception:  # noqa: BLE001
                hit = None
            if hit is not None and getattr(hit, "matched", False):
                return tuple(int(v) for v in hit.center)  # type: ignore[return-value]
        return PANEL_CLOSE_FALLBACK

    def run(self) -> DemonNavResult:
        """主循环：每轮截图识别当前状态 → 执行一步动作，直到右侧出现目标关卡面板。"""
        trace: list[str] = []
        unknown = 0
        swipes_done = 0
        cluster_attempts = 0
        map_waits = 0
        prev_stage = ""

        for step in range(1, self._max_steps + 1):
            frame = self._screencap()
            if frame is None:
                return DemonNavResult(False, step, "截图失败（设备可能断开）", trace)

            # 1) 右侧面板是否已是目标「马亚尔·永恒 追忆战」列表？
            panel_items = _safe_items(self._ocr, frame, ROI_QUEST_PANEL)
            target_rows = find_target_rows(panel_items)
            if target_rows:
                trace.append(f"[{step}] 已打开「马亚尔·永恒 追忆战」面板（{len(target_rows)} 行）")
                return DemonNavResult(True, step, "已到魔神柱关卡面板", trace)

            # 2) 面板打开但不是目标列表（误开其它区域/其它 boss）→ 关闭退回地图
            if is_panel_open(panel_items):
                unknown = 0
                point = self._top_left_close_point(frame)
                self._click(*point)
                trace.append(f"[{step}] 面板不是目标关卡 → 点左上角关闭 @ {point}")
                self._sleep(self._step_wait_s)
                cluster_attempts = 0
                map_waits = 0
                prev_stage = "panel_close"
                continue

            # 3) Lostbelt 地图（顶部标题命中）
            top_items = _safe_items(self._ocr, frame, ROI_MAP_TITLE)
            if is_lostbelt_map(top_items):
                unknown = 0
                if prev_stage != "lostbelt_map":
                    map_waits = 0
                    cluster_attempts = 0
                prev_stage = "lostbelt_map"
                map_items = _safe_items(self._ocr, frame, ROI_MAP_AREA)
                label = find_lostbelt_no3_label(map_items)
                if label is not None:
                    x, y, w, _h = label
                    cx = x + w // 2
                    offset = CLUSTER_RETRY_OFFSETS[min(cluster_attempts, len(CLUSTER_RETRY_OFFSETS) - 1)]
                    cy = y + offset
                    self._click(cx, cy)
                    cluster_attempts += 1
                    trace.append(
                        f"[{step}] 终章地图 → 点 Lostbelt-No.3 晶簇 @ ({cx}, {cy})"
                        f"（标签 {x},{y}，第 {cluster_attempts} 次）"
                    )
                    self._sleep(self._step_wait_s)
                    continue

                # 地图可见但 OCR 还没读到晶簇标签：先等地图稳定两帧再开始滑动
                if map_waits < 2:
                    map_waits += 1
                    trace.append(f"[{step}] 终章地图已到，等待地图稳定（{map_waits}/2）")
                    self._sleep(self._step_wait_s)
                    continue

                # 当前屏幕没看到 No.3 → 按录制实测序列平移地图（每滑一次都重新识别）
                if self._swipe is not None and swipes_done < len(PAN_SWIPES):
                    x1, y1, x2, y2, dur = PAN_SWIPES[swipes_done]
                    self._swipe(x1, y1, x2, y2, dur)
                    swipes_done += 1
                    trace.append(
                        f"[{step}] 地图看不到 No.3 → 平移（{swipes_done}/{len(PAN_SWIPES)}）"
                        f" ({x1},{y1})→({x2},{y2})"
                    )
                    self._sleep(self._swipe_wait_s)
                    continue

                trace.append(f"[{step}] 已滑动 {swipes_done} 次仍找不到 Lostbelt-No.3 晶簇")
                return DemonNavResult(False, step, "终章地图上找不到 Lostbelt-No.3", trace)

            # 4) 主界面 / Ordeal Call 地图：点「终章」入口横幅
            try:
                hit = self._library.match(frame, TPL_TITLE_BANNER, roi=ROI_TITLE_BANNER)
            except Exception:  # noqa: BLE001
                hit = None
            if hit is not None and getattr(hit, "matched", False):
                unknown = 0
                x, y = (int(v) for v in hit.center)
                self._click(x, y)
                trace.append(f"[{step}] 识别到「终章」入口 → 点击 @ ({x}, {y})")
                self._sleep(self._step_wait_s)
                prev_stage = "entry_clicked"
                continue

            # 5) 加载/转场/未知画面：只等待不点击（fail-closed）
            unknown += 1
            prev_stage = "unknown"
            trace.append(f"[{step}] 未识别画面，等待（{unknown}/{self._max_unknown}）")
            if unknown >= self._max_unknown:
                return DemonNavResult(False, step, f"连续 {unknown} 帧未识别画面（fail-closed）", trace)
            self._sleep(self._unknown_wait_s)

        return DemonNavResult(False, self._max_steps, f"{self._max_steps} 步内未到达魔神柱关卡面板", trace)


class SelectDemonQuest:
    """在已打开的「马亚尔·永恒 追忆战」面板里点击最上方一行（δ）。

    AP < 40 时通过注入的 ``refill(required) -> bool`` 回调吃果实补体力
    （由 Custom Action 接到 ``RefillAp``，按魔神柱设置里的指定果实）；补完后
    重新读面板与行动力，确认足够再点击，避免点进 AP 回复弹窗或误点。
    """

    def __init__(
        self,
        screencap: Callable[[], Any],
        click: Callable[[int, int], bool],
        ocr: OcrFn | None,
        *,
        sleep: Callable[[float], None] | None = None,
        refill: Callable[[int], bool] | None = None,
    ) -> None:
        self._screencap = screencap
        self._click = click
        self._ocr = ocr
        self._sleep = sleep or (lambda _s: None)
        self._refill = refill

    def run(self) -> DemonSelectResult:
        """OCR 右列表 → 取最上方「马亚尔·永恒 追忆战」行 → 点击行内空白处。"""
        trace: list[str] = []
        frame = self._screencap()
        if frame is None:
            return DemonSelectResult(False, "截图失败（设备可能断开）", trace=trace)
        items = _safe_items(self._ocr, frame, ROI_QUEST_PANEL)
        rows = find_target_rows(items)
        if not rows:
            return DemonSelectResult(False, "面板里找不到「马亚尔·永恒 追忆战」关卡行", trace=trace)
        # 行动力不足时先按指定果实补体力，再重读面板；读不到按原流程继续
        # （调用方仍会在点关后由游戏自己校验 AP）。
        ap = parse_ap(_safe_items(self._ocr, frame, ROI_AP_READOUT))
        if ap is not None and ap < TARGET_AP_COST:
            if self._refill is None:
                return DemonSelectResult(
                    False,
                    f"行动力不足：当前 AP={ap}，目标关卡需要 {TARGET_AP_COST}（未提供补体力）",
                    trace=trace,
                )
            trace.append(f"行动力不足（{ap}<{TARGET_AP_COST}），尝试吃果实补体力")
            try:
                refilled = bool(self._refill(TARGET_AP_COST))
            except Exception as exc:  # noqa: BLE001 - 补体力异常按失败处理
                trace.append(f"补体力异常：{exc}")
                refilled = False
            if not refilled:
                return DemonSelectResult(
                    False,
                    f"行动力不足（{ap}<{TARGET_AP_COST}）且补体力失败",
                    trace=trace,
                )
            frame = self._screencap()
            if frame is None:
                return DemonSelectResult(False, "补体力后截图失败（设备可能断开）", trace=trace)
            items = _safe_items(self._ocr, frame, ROI_QUEST_PANEL)
            rows = find_target_rows(items)
            if not rows:
                return DemonSelectResult(
                    False, "补体力后找不到「马亚尔·永恒 追忆战」关卡行", trace=trace
                )
            ap2 = parse_ap(_safe_items(self._ocr, frame, ROI_AP_READOUT))
            trace.append(f"补体力后 AP={ap2 if ap2 is not None else '?'}")
            if ap2 is not None and ap2 < TARGET_AP_COST:
                return DemonSelectResult(
                    False,
                    f"补体力后行动力仍不足（{ap2}<{TARGET_AP_COST}）",
                    trace=trace,
                )
        box = rows[0]
        point = row_click_point(box)
        ok = self._click(*point)
        trace.append(
            f"目标关卡行（最上方 δ）: box={box} → 点击 @ {point}（{'成功' if ok else '失败'}）"
        )
        self._sleep(0.6)
        return DemonSelectResult(bool(ok), "" if ok else "点击关卡行失败", box, point, trace)


def build_goto_demon_pillar(
    screencap: Callable[[], Any],
    click: Callable[[int, int], bool],
    library: Any,
    ocr: OcrFn | None,
    *,
    swipe: Callable[..., bool] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> GotoDemonPillar:
    """构造进本导航器。"""
    return GotoDemonPillar(screencap, click, library, ocr, swipe=swipe, sleep=sleep)


def build_select_demon_quest(
    screencap: Callable[[], Any],
    click: Callable[[int, int], bool],
    ocr: OcrFn | None,
    *,
    sleep: Callable[[float], None] | None = None,
    refill: Callable[[int], bool] | None = None,
) -> SelectDemonQuest:
    """构造选关器。``refill`` 为 AP 不足时的补体力回调（返回是否补成功）。"""
    return SelectDemonQuest(screencap, click, ocr, sleep=sleep, refill=refill)


__all__ = [
    "CLUSTER_OFFSET_Y",
    "PANEL_CLOSE_FALLBACK",
    "PAN_SWIPES",
    "ROI_QUEST_PANEL",
    "DemonNavResult",
    "DemonSelectResult",
    "GotoDemonPillar",
    "SelectDemonQuest",
    "build_goto_demon_pillar",
    "build_select_demon_quest",
    "find_lostbelt_no3_label",
    "find_target_rows",
    "is_lostbelt_map",
    "is_panel_open",
    "parse_ap",
    "row_click_point",
]