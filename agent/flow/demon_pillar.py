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
3. 点击晶簇后右侧打开「马亚尔·永恒 追忆战」关卡列表。2026-12-26 起列表顶部
   新增了「追忆战 5 / 追忆战 ε」，δ 不再固定是第一行；选关规则改为：先 OCR
   所有含「马亚尔」+「追忆战」的行，再对每个标题尾部做难度 OCR（δ 直接命中；
   或按 5→ε→δ / γ 的上一行推断），可见行无法确定时向上滚动列表查找，仍无法
   确定则 fail-closed，绝不盲点其它难度。
4. 如果面板已打开但不是目标列表（例如误开其他区域），点左上角关闭按钮退回地图重试；
   认不出画面只等待不乱点（fail-closed），超过等待预算就失败交给页面回退。

该模块只做「导航到关卡列表并点击目标行」，选关后的助战选择、编队识别、自动战斗、
战后收尾由现有 pipeline 节点复用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from agent.flow.demon_tasks import SPEC_DELTA, DemonQuestSpec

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
#: 目标关卡标题关键字（各难度行都含这两个词，具体 δ 由尾部难度 OCR 判定）。
TARGET_TITLE_KEYWORDS = ("马亚尔", "追忆战")

#: 地图平移滑动序列（实测从默认 Lostbelt-No.1 滑到 No.3/No.4 可见）。
#: 每段格式 (x1, y1, x2, y2, duration_ms)；每次滑动后都会重新 OCR，见 No.3 即停。
PAN_SWIPES: tuple[tuple[int, int, int, int, int], ...] = (
    (900, 450, 500, 350, 400),  # S1
    (960, 540, 400, 300, 350),  # S2
    (960, 540, 400, 300, 350),  # S2 第二次
    (400, 520, 720, 280, 350),  # S3
)
#: 目标为 Lostbelt-No.4 / No.2 时的额外平移：旧序列滑完 No.3 居中、No.4 标签
#: 贴在左边缘只剩半截（04 号夹具 OCR 为 ``Deit-No.4``，x=0）；No.2 位于地图
#: 左下方，标准序列结束后也可能同样贴左边缘。继续向右拖动让标签进入视野，
#: 每次拖动后仍重新 OCR，识别到完整标签就停止，不硬记最终坐标。
PAN_SWIPES_NO4_EXTRA: tuple[tuple[int, int, int, int, int], ...] = (
    (360, 520, 760, 280, 350),
    (400, 520, 780, 300, 350),
)
#: 地图标签框左边缘至少离屏幕左侧这么远才认为没有被裁切、可以点击晶簇。
MIN_LABEL_X = 60
#: 点击 Lostbelt-No.3 晶簇时，从 OCR 标签框上沿向上偏移的像素（晶簇在标签上方）。
CLUSTER_OFFSET_Y = -70
#: 点击没打开面板时依次尝试的备用纵向偏移（仍落在同一晶簇内）。
CLUSTER_RETRY_OFFSETS = (-70, -95, -50)
#: 从标题行中心向下偏移到行的空白可点区域（避免点到标题文字/右侧推荐职阶图标）。
ROW_CLICK_OFFSET_Y = 40
#: 行点击横向位置：行内右侧空白处（用户录制时实际点击 x≈1060 命中 δ 行）。
ROW_CLICK_X = 1040
#: 同一行被 OCR 拆成多个文字框时（实机 β 行读成「阔边帽」+「·默示录追忆战β」
#: 两个框），相邻框水平间隙不超过该值且垂直重叠 ≥50% 就合并成一个逻辑标题行。
ROW_MERGE_GAP_PX = 60
ROW_MERGE_MIN_OVERLAP_RATIO = 0.5

#: 关卡标题尾部难度符号的 OCR 裁剪参数：`(从标题框右边缘往左的像素, 裁剪宽度)`。
#: 2026-12-26 实机列表顶部新增「追忆战 5 / ε」后，δ 不再是最上方一行；整行 OCR
#: 又常把 5/ε 后缀漏掉。按标题框尾部裁 90/80px 再 OCR：5→V/S，ε→E/ε，δ→δ。
SUFFIX_OCR_VARIANTS: tuple[tuple[int, int], ...] = ((60, 90), (45, 80))
#: 顶部留 6px、底部多留 8px（δ 字形下缘靠近 OCR 行框底部，裁少了会被漏读）。
SUFFIX_OCR_TOP_PAD = 6
SUFFIX_OCR_BOTTOM_PAD = 8

#: 列表未看到 δ 时向上滚动（手指下滑 = 内容回到更早的行）查找。
PANEL_SCROLL_UP = (1080, 260, 1080, 540, 400)
#: 列表往下翻（手指上滑 = 露出更靠下的行，例如 γ 在 ε/δ 下方）。
PANEL_SCROLL_DOWN = (1080, 540, 1080, 260, 400)
PANEL_SCROLL_WAIT_S = 0.8
MAX_PANEL_SCROLL_UP = 3
MAX_PANEL_SCROLL_DOWN = 3

#: 补体力后等待关卡面板重新出现（行动力回复页退场动画/渲染延迟）。
POST_REFILL_ROW_ATTEMPTS = 8
POST_REFILL_ROW_WAIT_S = 0.4


class OcrFn:
    """OCR 协议：绑帧读取 ROI → ``[(text, (x, y, w, h)), ...]``。"""

    def __call__(self, frame: Any, roi: tuple[int, int, int, int]) -> list[tuple[str, tuple[int, int, int, int]]]: ...


def _norm(text: Any) -> str:
    """去掉空白并转大写，供 OCR 文本匹配（希腊字母后缀不稳定，不参与匹配）。"""
    return "".join(str(text).split()).upper()


#: 清理难度后缀 OCR 文本时要剔除的标题固定词/标点。
_DIFFICULTY_NOISE_TOKENS = (
    "马亚尔",
    "永恒",
    "旋涡",
    "漩涡",
    "剃刀",
    "刮刀",
    "阔边帽",
    "阔边",
    "宽边帽",
    "国边相",
    "国边",
    "默示录",
    "默示",
    "追忆战",
    "忆战",
    "追忆",
    "战",
    "·",
    "•",
    ".",
    ":",
    "：",
)


def difficulty_suffix(text: Any) -> str:
    """去掉「马亚尔·永恒 追忆战」标题词后，返回难度后缀 token（大写）。"""
    token = _norm(text)
    for noise in _DIFFICULTY_NOISE_TOKENS:
        token = token.replace(noise, "")
    return token


def classify_difficulty_text(text: Any) -> str:
    """把难度后缀 OCR 文本分类为 delta/epsilon/gamma/beta/five/unknown。

    OCR 对希腊字母的写法不稳定：δ 偶尔读成 8、ε 偶尔读成 E/8、β 偶尔读成 8，
    新关卡「旋涡·剃刀 追忆战 γ」在实机整行 OCR 里被读成 ``追忆战Y``（γ→Y）；
    这里只把明确可判的符号分类；8 等歧义字符返回 unknown，交给相邻行序推断。
    """
    token = difficulty_suffix(text)
    if not token:
        return "unknown"
    if "Δ" in token:
        return "delta"
    if "Ε" in token or "E" in token:
        return "epsilon"
    if "Γ" in token or "Y" in token or "Υ" in token:
        return "gamma"
    if "Β" in token or "B" in token:
        return "beta"
    if "Α" in token or "A" in token:
        return "alpha"
    if any(ch in token for ch in ("5", "S", "V")):
        return "five"
    return "unknown"


def _difficulty_suffix_roi(
    box: tuple[int, int, int, int], left_margin: int, width: int
) -> tuple[int, int, int, int]:
    """关卡标题框右侧尾部（「追忆战 X」的 X 附近）的 OCR ROI。"""
    x, y, w, h = box
    rx = max(0, x + w - int(left_margin))
    ry = max(0, y - SUFFIX_OCR_TOP_PAD)
    rw = max(1, int(width))
    rh = max(1, int(h) + SUFFIX_OCR_TOP_PAD + SUFFIX_OCR_BOTTOM_PAD)
    return (rx, ry, rw, rh)


def classify_row_difficulty(ocr: OcrFn | None, frame: Any, box: tuple[int, int, int, int]) -> str:
    """对单个关卡行的标题尾部做 OCR，判断难度符号（未知返回 unknown）。"""
    for left_margin, width in SUFFIX_OCR_VARIANTS:
        roi = _difficulty_suffix_roi(box, left_margin, width)
        texts = "".join(str(text) for text, _box in _safe_items(ocr, frame, roi))
        kind = classify_difficulty_text(texts)
        if kind != "unknown":
            return kind
    return "unknown"


#: 魔神柱面板里难度的固定上下顺序（截图实测：从上到下 5 → ε → δ → γ → β → α；
#: 2026-12-26 实机 Lostbelt-No.2「阔边帽·默示录」面板在 β 下方新增 α）。
_DIFFICULTY_ORDER: tuple[str, ...] = (
    "five",
    "epsilon",
    "delta",
    "gamma",
    "beta",
    "alpha",
)
_DIFFICULTY_LABELS = {
    "delta": "δ",
    "epsilon": "ε",
    "gamma": "γ",
    "beta": "β",
    "alpha": "α",
    "five": "5",
    "unknown": "?",
}


def choose_target_row(
    ocr: OcrFn | None,
    frame: Any,
    rows: list[tuple[int, int, int, int]],
    *,
    target: str = "delta",
    trace: list[str] | None = None,
) -> tuple[tuple[int, int, int, int] | None, str]:
    """从可见行里挑出目标难度行，返回 ``(row_box, 判定依据)``；无法确定返回 None。

    判定优先级：
    1. 尾部 OCR 直接读到目标难度（如 δ / γ，γ 兼容 OCR 误读的 ``Y``）；
    2. 同行列表另有可识别难度 → 按固定上下顺序（5→ε→δ→γ→β）换算目标行，
       仅当换算出的行确实在当前可见列表里（且不是已识别的其它难度）才采用；
    3. 所有行都读不到后缀：只有唯一一行时选它；多行且无法辨认时返回 None
       （fail-closed，宁可滚动/回退重试也不点错难度）；
    4. 读到了明确难度却推不出目标行 → 返回 None（交给滚动/重试继续查找）。
    """
    kinds = [classify_row_difficulty(ocr, frame, box) for box in rows]
    if trace is not None and kinds:
        trace.append(
            "可见关卡行难度："
            + "，".join(
                f"{i + 1}={_DIFFICULTY_LABELS.get(kind, kind)}"
                for i, kind in enumerate(kinds)
            )
        )
    target_label = _DIFFICULTY_LABELS.get(target, target)
    for index, kind in enumerate(kinds):
        if kind == target:
            return rows[index], f"尾部 OCR 识别到 {target_label}"
    if target in _DIFFICULTY_ORDER:
        target_pos = _DIFFICULTY_ORDER.index(target)
        # 参考行优先级：旧 δ 保持历史顺序（ε → γ → 5），γ 用 δ → ε → 5 → β，
        # β 用相邻的 γ / α（β 第五个难度，上邻 γ、下邻 α）。
        priority = {
            "delta": ("epsilon", "gamma", "five", "beta", "alpha"),
            "gamma": ("delta", "epsilon", "five", "beta", "alpha"),
            "beta": ("gamma", "alpha", "delta", "epsilon", "five"),
        }.get(target, _DIFFICULTY_ORDER)
        for ref_kind in priority:
            for index, kind in enumerate(kinds):
                if kind != ref_kind:
                    continue
                pos = _DIFFICULTY_ORDER.index(kind)
                target_index = index + (target_pos - pos)
                if not (0 <= target_index < len(rows)):
                    continue
                if kinds[target_index] not in ("unknown", target):
                    continue
                ref_label = _DIFFICULTY_LABELS.get(kind, kind)
                offset = target_index - index
                if offset == 1:
                    basis = f"{ref_label} 的下一行"
                elif offset > 1:
                    basis = f"{ref_label} 的下{'两' if offset == 2 else '三'}行"
                else:
                    basis = f"{ref_label} 的上一行"
                return rows[target_index], basis
    if kinds and all(kind == "unknown" for kind in kinds):
        if len(rows) == 1:
            return rows[0], "仅一行目标行"
        return None, "所有行难度后缀未能识别（拒绝盲点最上方行）"
    return None, f"可见行无法确定 {target_label} 位置"


def choose_delta_row(
    ocr: OcrFn | None,
    frame: Any,
    rows: list[tuple[int, int, int, int]],
    trace: list[str] | None = None,
) -> tuple[tuple[int, int, int, int] | None, str]:
    """从可见行里挑出 δ 行（旧任务兼容入口，等价 ``choose_target_row(target='delta')``）。"""
    return choose_target_row(ocr, frame, rows, target="delta", trace=trace)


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


def find_lostbelt_label(
    items: list[tuple[str, tuple[int, int, int, int]]],
    lostbelt_no: int = 3,
) -> tuple[int, int, int, int] | None:
    """在地图 OCR 结果里找 ``Lostbelt-No.N`` 标签框。

    OCR 偶尔会漏掉开头 L（``oelt-No.3`` / ``Deit-No.4``）或只返回 ``-No.4``；
    因此只要求规范化文本里出现 ``NO.N``（后面不能再跟数字，避免误匹配 No.13），
    并且该文本块里带 Lostbelt 的残片或就是以 ``-NON`` 结尾。返回整帧坐标 box。
    """
    number = int(lostbelt_no)
    pattern = re.compile(rf"NO\.?{number}(?!\d)")
    fragments = (
        "LOSTBELT",
        "OELT",
        "LOSTBE",
        "DEIT",
        "BELT",
        f"NO.{number}",
        f"-NO{number}",
    )
    for text, box in items:
        t = _norm(text)
        if not pattern.search(t):
            continue
        if any(k in t for k in fragments):
            try:
                return tuple(int(v) for v in box)  # type: ignore[return-value]
            except (TypeError, ValueError):
                continue
    return None


def find_lostbelt_no3_label(
    items: list[tuple[str, tuple[int, int, int, int]]],
) -> tuple[int, int, int, int] | None:
    """旧任务兼容入口：在地图上找 ``Lostbelt-No.3`` 标签框。"""
    return find_lostbelt_label(items, 3)


def _merge_line_items(
    items: list[tuple[str, tuple[int, int, int, int]]],
) -> list[tuple[str, tuple[int, int, int, int]]]:
    """把同一视觉行被 OCR 拆开的相邻文字框合并为一个逻辑标题框。

    实机 2026-12-26 Lostbelt-No.2「阔边帽·默示录 追忆战 β」面板 OCR 输出：
    ``("阔边帽", (777,260,63,20))`` 与 ``("·默示录追忆战β", (830,259,158,22))``
    是两个独立框；不合并的话 ``title_matches``（要求同时含「追忆战」与标题关键词）
    永远匹配不到 β 行。这里只合并**同一视觉行**且水平相邻（间隙 -30~60px）的
    文字框，不把左侧「上次执行」、右侧「等级 / 推荐职阶 / 击破次数」并进标题。
    """
    parsed: list[tuple[str, [int, int, int, int]]] = []
    for text, box in items:
        try:
            x, y, w, h = (int(v) for v in box)
        except (TypeError, ValueError):
            continue
        if w <= 0 or h <= 0:
            continue
        parsed.append((str(text), [x, y, w, h]))
    if not parsed:
        return []
    parsed.sort(key=lambda item: (item[1][1] + item[1][3] / 2.0, item[1][0]))

    # 先按垂直重叠聚成视觉行（同一行各 OCR 框的中心 y 可能差几到十几像素）。
    rows: list[list[tuple[str, [int, int, int, int]]]] = []
    row_centers: list[float] = []
    row_heights: list[float] = []
    for text, box in parsed:
        cy = box[1] + box[3] / 2.0
        placed = False
        for row_index, row in enumerate(rows):
            tolerance = max(8.0, min(box[3], row_heights[row_index]) * 0.65)
            if abs(cy - row_centers[row_index]) <= tolerance:
                row.append((text, box))
                row_heights[row_index] = max(row_heights[row_index], float(box[3]))
                placed = True
                break
        if not placed:
            rows.append([(text, box)])
            row_centers.append(cy)
            row_heights.append(float(box[3]))

    merged: list[tuple[str, tuple[int, int, int, int]]] = []
    for row in rows:
        row.sort(key=lambda item: item[1][0])
        current_text, current_box = row[0]
        current_text = str(current_text)
        current_box = list(current_box)
        for text, box in row[1:]:
            gap = box[0] - (current_box[0] + current_box[2])
            if -30 <= gap <= ROW_MERGE_GAP_PX:
                nx0 = min(current_box[0], box[0])
                ny0 = min(current_box[1], box[1])
                nx1 = max(current_box[0] + current_box[2], box[0] + box[2])
                ny1 = max(current_box[1] + current_box[3], box[1] + box[3])
                current_text = current_text + str(text)
                current_box = [nx0, ny0, nx1 - nx0, ny1 - ny0]
            else:
                merged.append((current_text, tuple(current_box)))  # type: ignore[arg-type]
                current_text = str(text)
                current_box = list(box)
        merged.append((current_text, tuple(current_box)))  # type: ignore[arg-type]
    return merged


def find_target_rows(
    items: list[tuple[str, tuple[int, int, int, int]]],
    spec: DemonQuestSpec | None = None,
) -> list[tuple[int, int, int, int]]:
    """找出右侧列表面板里属于目标魔神柱的行标题框，按 y 从小到大排序。

    默认仍按旧任务「马亚尔·永恒 追忆战」筛选；新任务传 ``spec=SPEC_GAMMA``
    则按「旋涡·剃刀 追忆战」的标题关键词筛选，``spec=SPEC_BETA`` 按
    「阔边帽·默示录 追忆战」筛选。先把同一行被 OCR 拆开的相邻文字框合并
    （见 ``_merge_line_items``），再匹配关键词。列表顺序可能随活动增删，
    这里只返回所有目标行，具体难度行由 ``choose_target_row`` 结合尾部 OCR
    与相邻行序确定，不能简单取最上方或最下方一行。
    """
    quest_spec = spec or SPEC_DELTA
    rows: list[tuple[int, int, int, int]] = []
    for text, box in _merge_line_items(items):
        if not quest_spec.title_matches(str(text)):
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
        spec: DemonQuestSpec | None = None,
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
        self._spec = spec or SPEC_DELTA
        # Lostbelt-No.4 / No.2 在旧 4 段平移后可能仍贴在左边缘，需要额外向右拖动
        # 让标签进入视野；旧 No.3 保持原来的 4 段序列，避免测试/旧行为漂移。
        # 每滑一次都会先重新 OCR，若目标标签中途已经完整可见就提前停止，不硬记坐标。
        self._pan_swipes = (
            PAN_SWIPES + PAN_SWIPES_NO4_EXTRA
            if self._spec.lostbelt_no in (2, 4)
            else PAN_SWIPES
        )
        self._lostbelt_label = f"Lostbelt-No.{self._spec.lostbelt_no}"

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

            # 1) 右侧面板是否已是目标魔神柱关卡列表？
            panel_items = _safe_items(self._ocr, frame, ROI_QUEST_PANEL)
            target_rows = find_target_rows(panel_items, self._spec)
            if target_rows:
                trace.append(
                    f"[{step}] 已打开「{self._spec.quest_label}」面板（{len(target_rows)} 行）"
                )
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
                label = find_lostbelt_label(map_items, self._spec.lostbelt_no)
                if label is not None and int(label[0]) >= MIN_LABEL_X:
                    x, y, w, _h = label
                    cx = x + w // 2
                    offset = CLUSTER_RETRY_OFFSETS[min(cluster_attempts, len(CLUSTER_RETRY_OFFSETS) - 1)]
                    cy = y + offset
                    self._click(cx, cy)
                    cluster_attempts += 1
                    trace.append(
                        f"[{step}] 终章地图 → 点 {self._lostbelt_label} 晶簇 @ ({cx}, {cy})"
                        f"（标签 {x},{y}，第 {cluster_attempts} 次）"
                    )
                    self._sleep(self._step_wait_s)
                    continue
                if label is not None:
                    trace.append(
                        f"[{step}] {self._lostbelt_label} 标签被左边缘裁切"
                        f"（x={label[0]}），继续平移让目标区域完整进入视野"
                    )

                # 地图可见但 OCR 还没读到晶簇标签：先等地图稳定两帧再开始滑动
                if map_waits < 2:
                    map_waits += 1
                    trace.append(f"[{step}] 终章地图已到，等待地图稳定（{map_waits}/2）")
                    self._sleep(self._step_wait_s)
                    continue

                # 当前屏幕没看到目标标签 → 按录制实测序列平移地图（每滑一次都重新识别）
                if self._swipe is not None and swipes_done < len(self._pan_swipes):
                    x1, y1, x2, y2, dur = self._pan_swipes[swipes_done]
                    self._swipe(x1, y1, x2, y2, dur)
                    swipes_done += 1
                    trace.append(
                        f"[{step}] 地图看不到 {self._lostbelt_label} → 平移"
                        f"（{swipes_done}/{len(self._pan_swipes)}）"
                        f" ({x1},{y1})→({x2},{y2})"
                    )
                    self._sleep(self._swipe_wait_s)
                    continue

                trace.append(
                    f"[{step}] 已滑动 {swipes_done} 次仍找不到 {self._lostbelt_label} 晶簇"
                )
                return DemonNavResult(
                    False, step, f"终章地图上找不到 {self._lostbelt_label}", trace
                )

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
    """在目标魔神柱关卡面板里定位指定难度行并点击。

    默认目标仍是旧任务「马亚尔·永恒 追忆战 δ」；传 ``spec=SPEC_GAMMA`` 时
    定位「旋涡·剃刀 追忆战 γ」。对每个可见目标行做标题尾部 OCR 判定难度
    （直接命中，或按固定行序 5→ε→δ→γ→β 从相邻已识别行换算）；可见行无法
    确定时按 spec 配置的方向滚动列表查找（δ 向上、γ 先向下再向上），仍无法
    确定就 fail-closed 不点任何行，避免误进其它难度。

    AP 不足时通过注入的 ``refill(required) -> bool`` 回调吃果实补体力
    （由 Custom Action 接到 ``RefillAp``，按本任务设置里的指定果实）；补完后
    轮询等待关卡面板恢复并重读行动力，确认足够再点击。
    """

    def __init__(
        self,
        screencap: Callable[[], Any],
        click: Callable[[int, int], bool],
        ocr: OcrFn | None,
        *,
        sleep: Callable[[float], None] | None = None,
        refill: Callable[[int], bool] | None = None,
        swipe: Callable[..., bool] | None = None,
        max_scroll_up: int = MAX_PANEL_SCROLL_UP,
        max_scroll_down: int = MAX_PANEL_SCROLL_DOWN,
        spec: DemonQuestSpec | None = None,
    ) -> None:
        self._screencap = screencap
        self._click = click
        self._ocr = ocr
        self._sleep = sleep or (lambda _s: None)
        self._refill = refill
        self._swipe = swipe
        self._max_scroll_up = max(0, int(max_scroll_up))
        self._max_scroll_down = max(0, int(max_scroll_down))
        self._spec = spec or SPEC_DELTA

    def _read_rows(self, frame: Any) -> list[tuple[int, int, int, int]]:
        """读右侧关卡面板当前可见的目标魔神柱行标题框。"""
        items = _safe_items(self._ocr, frame, ROI_QUEST_PANEL)
        return find_target_rows(items, self._spec)

    def _wait_rows_after_refill(
        self, trace: list[str]
    ) -> tuple[Any | None, list[tuple[int, int, int, int]]]:
        """补体力后轮询等待关卡面板重新可见（行动力回复页退场需要时间）。"""
        frame = None
        rows: list[tuple[int, int, int, int]] = []
        for attempt in range(POST_REFILL_ROW_ATTEMPTS):
            frame = self._screencap()
            if frame is None:
                return None, []
            rows = self._read_rows(frame)
            if rows:
                return frame, rows
            if attempt + 1 < POST_REFILL_ROW_ATTEMPTS:
                self._sleep(POST_REFILL_ROW_WAIT_S)
        trace.append(
            f"补体力后等待 {POST_REFILL_ROW_ATTEMPTS} 次仍未读到关卡行"
            "（行动力回复页可能未关闭）"
        )
        return frame, rows

    def _next_scroll_direction(self, counts: dict[str, int]) -> str | None:
        """按规格配置的滚动顺序返回下一个还能滚的方向；都到上限返回 None。"""
        limits = {"up": self._max_scroll_up, "down": self._max_scroll_down}
        for direction in self._spec.scroll_directions:
            if counts.get(direction, 0) < limits.get(direction, 0):
                return direction
        return None

    def run(self) -> DemonSelectResult:
        """OCR 关卡列表 → 定位目标难度行 → 点击行内空白处。"""
        trace: list[str] = []
        spec = self._spec
        symbol = spec.difficulty_symbol
        ap_cost = int(spec.ap_cost)
        frame = self._screencap()
        if frame is None:
            return DemonSelectResult(False, "截图失败（设备可能断开）", trace=trace)
        rows = self._read_rows(frame)
        if not rows:
            return DemonSelectResult(
                False, f"面板里找不到「{spec.quest_label}」关卡行", trace=trace
            )
        # 行动力不足时先按指定果实补体力，再重读面板；读不到按原流程继续
        # （调用方仍会在点关后由游戏自己校验 AP）。
        ap = parse_ap(_safe_items(self._ocr, frame, ROI_AP_READOUT))
        if ap is not None and ap < ap_cost:
            if self._refill is None:
                return DemonSelectResult(
                    False,
                    f"行动力不足：当前 AP={ap}，目标关卡需要 {ap_cost}（未提供补体力）",
                    trace=trace,
                )
            trace.append(f"行动力不足（{ap}<{ap_cost}），尝试吃果实补体力")
            try:
                refilled = bool(self._refill(ap_cost))
            except Exception as exc:  # noqa: BLE001 - 补体力异常按失败处理
                trace.append(f"补体力异常：{exc}")
                refilled = False
            if not refilled:
                return DemonSelectResult(
                    False,
                    f"行动力不足（{ap}<{ap_cost}）且补体力失败",
                    trace=trace,
                )
            frame, rows = self._wait_rows_after_refill(trace)
            if frame is None:
                return DemonSelectResult(False, "补体力后截图失败（设备可能断开）", trace=trace)
            if not rows:
                return DemonSelectResult(
                    False, f"补体力后找不到「{spec.quest_label}」关卡行", trace=trace
                )
            ap2 = parse_ap(_safe_items(self._ocr, frame, ROI_AP_READOUT))
            trace.append(f"补体力后 AP={ap2 if ap2 is not None else '?'}")
            if ap2 is not None and ap2 < ap_cost:
                return DemonSelectResult(
                    False,
                    f"补体力后行动力仍不足（{ap2}<{ap_cost}）",
                    trace=trace,
                )

        # 定位目标难度行：尾部 OCR 判难度；可见行推不出时按 spec 配置方向滚动。
        box: tuple[int, int, int, int] | None = None
        basis = ""
        scroll_counts = {"up": 0, "down": 0}
        while True:
            box, basis = choose_target_row(
                self._ocr, frame, rows, target=spec.difficulty, trace=trace
            )
            if box is not None:
                break
            direction = self._next_scroll_direction(scroll_counts)
            if self._swipe is None or direction is None:
                break
            if direction == "down":
                x1, y1, x2, y2, duration = PANEL_SCROLL_DOWN
                direction_cn = "向下"
            else:
                x1, y1, x2, y2, duration = PANEL_SCROLL_UP
                direction_cn = "向上"
            try:
                swiped = bool(self._swipe(x1, y1, x2, y2, duration))
            except Exception:  # noqa: BLE001 - 滑动异常按失败处理
                swiped = False
            if not swiped:
                trace.append(f"{direction_cn}滚动关卡列表失败，终止查找 {symbol}")
                break
            scroll_counts[direction] += 1
            self._sleep(PANEL_SCROLL_WAIT_S)
            frame = self._screencap()
            if frame is None:
                return DemonSelectResult(
                    False, f"滚动查找 {symbol} 后截图失败（设备可能断开）", trace=trace
                )
            rows = self._read_rows(frame)
            if not rows:
                return DemonSelectResult(
                    False, f"滚动后找不到「{spec.quest_label}」关卡行", trace=trace
                )
            limit = (
                self._max_scroll_down if direction == "down" else self._max_scroll_up
            )
            trace.append(
                f"当前可见行无法确定 {symbol} → {direction_cn}滚动关卡列表"
                f"（{scroll_counts[direction]}/{limit}）"
            )
        if box is None:
            return DemonSelectResult(
                False,
                f"无法确定 {symbol} 难度关卡行（拒绝点选其它难度，请检查列表是否改版）",
                trace=trace,
            )
        point = row_click_point(box)
        ok = self._click(*point)
        trace.append(
            f"目标关卡行 {symbol}（依据：{basis}）: box={box} → 点击 @ {point}"
            f"（{'成功' if ok else '失败'}）"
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
    spec: DemonQuestSpec | None = None,
) -> GotoDemonPillar:
    """构造进本导航器；``spec`` 指定目标魔神柱关卡（默认旧马亚尔 δ）。"""
    return GotoDemonPillar(
        screencap, click, library, ocr, swipe=swipe, sleep=sleep, spec=spec
    )


def build_select_demon_quest(
    screencap: Callable[[], Any],
    click: Callable[[int, int], bool],
    ocr: OcrFn | None,
    *,
    sleep: Callable[[float], None] | None = None,
    refill: Callable[[int], bool] | None = None,
    swipe: Callable[..., bool] | None = None,
    spec: DemonQuestSpec | None = None,
) -> SelectDemonQuest:
    """构造选关器；``refill`` 为 AP 不足补体力回调，``spec`` 指定目标魔神柱关卡。"""
    return SelectDemonQuest(
        screencap,
        click,
        ocr,
        sleep=sleep,
        refill=refill,
        swipe=swipe,
        spec=spec,
    )


__all__ = [
    "CLUSTER_OFFSET_Y",
    "MIN_LABEL_X",
    "PANEL_CLOSE_FALLBACK",
    "PANEL_SCROLL_DOWN",
    "PANEL_SCROLL_UP",
    "PAN_SWIPES",
    "PAN_SWIPES_NO4_EXTRA",
    "ROI_QUEST_PANEL",
    "DemonNavResult",
    "DemonSelectResult",
    "GotoDemonPillar",
    "SelectDemonQuest",
    "build_goto_demon_pillar",
    "build_select_demon_quest",
    "choose_delta_row",
    "choose_target_row",
    "classify_difficulty_text",
    "classify_row_difficulty",
    "difficulty_suffix",
    "find_lostbelt_label",
    "find_lostbelt_no3_label",
    "find_target_rows",
    "is_lostbelt_map",
    "is_panel_open",
    "parse_ap",
    "row_click_point",
]