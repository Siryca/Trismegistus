"""手牌识别：出卡阶段下排 5 张指令卡的卡色（红/蓝/绿）。

设计要点（源自对 MAA 思路的借鉴 + 对 FGO 实机截图的像素验证）：

1. 卡片位置**基本固定**——5 张卡扇形排列，中心 x 分别约 140/390/640/890/1140
   （间距 250px）。手牌在选卡时会滑动，但中心 x 不变，所以用**固定位置**而非
   动态分割。动态分割（颜色列直方图找间隙）对相邻同色卡失效：两红卡之间没有
   颜色间隙，会把两张卡并成一段。

2. 颜色判定只用卡片**中部放射状图案**（y500~640，约占卡片垂直 40%~75%）——
   卡片顶部是从者立绘（彩色、会变）、底部是伤害数字预览，都不能用。中部放射
   图案是纯色、稳定，HSV 色调判定干净（红 0.71~0.78 / 蓝 0.66~0.77 占主导）。

3. 只在本层读颜色，不点屏幕、不决策（三层纪律）。是否处于出卡阶段由调用方
   先用 perceive_phase 判定；本模块在非出卡画面会因彩色像素不足返回空手牌。

FGO 三色指令卡：
- 红 = 力击 / Buster  → hue 0°/180° 附近
- 蓝 = 技击 / Arts    → hue 90°~135°
- 绿 = 迅击 / Quick   → hue 45°~90°
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

import numpy as np


class CardColor(str, Enum):
    """指令卡颜色（卡色 = 攻击属性，不是从者归属）。"""

    BUSTER = "buster"   # 红 / 力击
    ARTS = "arts"       # 蓝 / 技击
    QUICK = "quick"     # 绿 / 迅击
    UNKNOWN = "unknown"


# 5 张卡的中心 x（1280×720 逻辑坐标，实测质心标定）。扇形排列、间距约 250px。
# 实测彩色像素质心：(139, 387, 635, 905, 1171)，取整并与 MaaFgo CARD_ROI 中心对齐。
CARD_CX: tuple[int, ...] = (140, 388, 640, 905, 1160)
# 每张卡颜色采样半宽（中心 ±100px，覆盖卡片中部放射图案，避开两侧邻卡）。
CARD_HALF_W = 100
# 手牌颜色采样行范围（卡片中部放射图案，避开顶部立绘与底部数字）。
HAND_Y0, HAND_Y1 = 500, 640
# 饱和度 / 明度下限：过滤灰色描边、暗背景、立绘灰调。
MIN_SAT = 80
MIN_VAL = 80
# 主导色占比下限：低于此值视为「无卡 / 不确定」（手牌可能不满 5 张）。
MIN_DOMINANT = 0.35
# 每张卡最少需要的彩色像素，低于则判 unknown。
MIN_COLOR_PX = 200

#: 助战从者的指令卡右上角会显示「+ 助战」白色标签（2026-12-24 实机录制确认）。
#: 场上存在两名同名 U-奥尔加玛丽时，靠头像无法区分 1 号位与助战位 3 号位，
#: 但助战卡自带该标签，可直接判定归属；模板与阈值见 templates.json。
SUPPORT_TAG_TPL = "battle/support_card_tag_zh.png"
#: 每张指令卡搜索助战标签的窗口：相对卡片中心 x 偏移 -30~+135、y 385~460。
SUPPORT_TAG_DX0, SUPPORT_TAG_DX1 = -30, 135
SUPPORT_TAG_Y0, SUPPORT_TAG_Y1 = 385, 460

#: 出卡阶段已选中卡片的 OCR 区域（整排手牌，y 380~720）。
#: 被选中的卡会出现圆形「行动一 / 行动二 / 行动三」标签；2026-12-26 实机
#: 07:29/11:32 排查时用真实 OCR 验证可读出「行动一」「行动」等文本。
CARD_SELECTED_OCR_ROI = (0, 380, 1280, 340)
#: 出卡阶段上方宝具卡区域的已选中标签 OCR ROI（2026-12-26 实机截图实测：
#: 3 号位支援奥尔加玛丽宝具被选中后「行动一」标签框约 (761,180,187,69)）。
NP_SELECTED_OCR_ROI = (250, 120, 780, 190)
#: ``selected_card_slots`` 里宝具卡槽位的编码偏移（返回 10+slot，如 3 号位=13），
#: 与下排指令卡槽位 0~4 区分，供 runtime 取消选中时调用 select_np。
NP_SLOT_TOKEN_BASE = 10


@dataclass(frozen=True)
class Card:
    """一张指令卡。slot 为 0~4（左→右），cx 为卡片中心 x。"""

    slot: int
    cx: int
    color: CardColor
    dominant_ratio: float = 0.0
    #: 是否带「+ 助战」标签（属于助战从者的指令卡）。仅当 read_hand 收到
    #: TemplateLibrary 时才识别；旧调用方/离线合成默认 False。
    is_support: bool = False
    #: 卡片归属从者 ID（如 ``4000100`` = U-奥尔加玛丽，``2801200`` = 所罗门）。
    #: 仅当 read_hand 传入 ``owner_library``（CommandCardLibrary）且该卡不是
    #: 助战卡时才尝试识别；识别不确定时留空字符串（fail-closed，不猜归属）。
    owner_sid: str = ""

    @property
    def is_buster(self) -> bool:
        return self.color is CardColor.BUSTER

    @property
    def is_arts(self) -> bool:
        return self.color is CardColor.ARTS

    @property
    def is_quick(self) -> bool:
        return self.color is CardColor.QUICK

    def describe(self) -> str:
        mark = "+助战" if self.is_support else ""
        owner = f"[{self.owner_sid}]" if self.owner_sid else ""
        return f"slot{self.slot}@{self.cx}={self.color.value}{mark}{owner}"


@dataclass(frozen=True)
class HandState:
    """一次手牌读取结果。cards 按 slot 升序。"""

    cards: tuple[Card, ...]

    @property
    def count(self) -> int:
        return len([c for c in self.cards if c.color is not CardColor.UNKNOWN])

    def colors(self) -> list[CardColor]:
        return [c.color for c in self.cards]

    def describe(self) -> str:
        return " ".join(c.describe() for c in self.cards) if self.cards else "(空手牌)"


def _dominant_hue(hue: np.ndarray) -> tuple[str, float] | None:
    """在已筛出「饱和+亮」像素的 hue 数组上，返回 (主色, 占比)。

    主色 ∈ {R,G,B}；占比 = 主色像素 / 全部像素。像素太少返回 None。
    """
    n = len(hue)
    if n < MIN_COLOR_PX:
        return None
    red = int(((hue < 15) | (hue > 165)).sum())
    green = int(((hue >= 45) & (hue < 90)).sum())
    blue = int(((hue >= 90) & (hue < 135)).sum())
    best = max(red, green, blue)
    if best == 0:
        return None
    ratio = best / n
    if ratio < MIN_DOMINANT:
        return None
    if best == red:
        return "R", ratio
    if best == green:
        return "G", ratio
    return "B", ratio


def _support_tag_hits(frame: Any, library: Any) -> list[bool]:
    """检测 5 张手牌各自是否带「+ 助战」标签；模板缺失/异常时全部 False。"""
    flags = [False] * len(CARD_CX)
    if library is None:
        return flags
    try:
        if SUPPORT_TAG_TPL not in library:
            return flags
        height, width = frame.shape[:2]
    except Exception:  # noqa: BLE001 - 离线假 frame / 缺库时静默退化
        return flags
    for slot, cx in enumerate(CARD_CX):
        x0 = max(0, cx + SUPPORT_TAG_DX0)
        x1 = min(width, cx + SUPPORT_TAG_DX1)
        y0 = min(height, SUPPORT_TAG_Y0)
        y1 = min(height, SUPPORT_TAG_Y1)
        if x1 <= x0 or y1 <= y0:
            continue
        try:
            hit = library.match(frame, SUPPORT_TAG_TPL, roi=(x0, y0, x1 - x0, y1 - y0))
            flags[slot] = bool(hit.matched)
        except Exception:  # noqa: BLE001 - 单张卡模板异常不阻断读牌
            continue
    return flags


def selected_card_slots(frame: Any, ocr: Any = None) -> tuple[int, ...] | None:
    """用 OCR 识别当前已经选中的指令卡/宝具卡（无法判断返回 None）。

    为什么需要它：runtime 执行完 3 次选卡点击后只看内部计数 done_cards=3，
    如果点击被出卡入场动画/卡顿吞掉（2026-12-26 11:32 实机：连点 3 张全被吞，
    画面 0 张选中），内部计数仍为 3，就会一直打印「已选满 3 张指令卡，等待攻击」
    直到 1200 步超时。这里在等待超过宽限期后用 OCR 校验真实选中状态，
    未选中/未满时交给 runtime 重选。

    识别信号：选中卡上的「行动一 / 行动二 / 行动三」标签（OCR 偶尔只读出
    「行动」或把「动」读成「動」，按核心词「行动/行動」匹配）：
    - 下排指令卡：文字框中心 x 归到最近的手牌中心（CARD_CX），返回槽位 0~4；
    - 上排宝具卡（2026-12-26 新脚本会选支援位宝具）：文字框中心 x 归到最近
      宝具卡槽位，返回 ``10 + slot``（如 3 号位宝具=13），供 runtime 取消时
      调用 ``executor.select_np(slot)`` 而不是当成下排卡点击。
    """
    if ocr is None:
        return None
    try:
        binder = getattr(ocr, "with_frame", None)
        bound = binder(frame) if callable(binder) else ocr
        fn = getattr(bound, "items", None)

        def _read_roi(roi: tuple[int, int, int, int]) -> list[Any] | None:
            if callable(fn):
                return list(fn(roi) or [])
            if callable(bound):
                try:
                    return list(bound(frame, roi) or [])
                except TypeError:
                    return list(bound(roi) or [])
            return None

        card_items = _read_roi(CARD_SELECTED_OCR_ROI)
        if card_items is None:
            return None
        try:
            np_items = _read_roi(NP_SELECTED_OCR_ROI) or []
        except Exception:  # noqa: BLE001 - 宝具标签可选用，读失败不影响下排校验
            np_items = []
    except Exception:  # noqa: BLE001 - OCR 异常时按无法判断处理
        return None

    tokens: set[int] = set()
    for item in card_items:
        try:
            text, box = item
        except (TypeError, ValueError):
            continue
        compact = "".join(str(text).split())
        if "行动" not in compact and "行動" not in compact:
            continue
        try:
            x, _y, w, _h = (int(float(v)) for v in box)
        except (TypeError, ValueError):
            continue
        cx = x + w / 2
        slot = min(range(len(CARD_CX)), key=lambda i: abs(CARD_CX[i] - cx))
        tokens.add(slot)

    if np_items:
        from agent.battle.coords import NP_CARD_CLICK_BY_SLOT  # noqa: PLC0415

        np_slots = sorted(NP_CARD_CLICK_BY_SLOT)
        for item in np_items:
            try:
                text, box = item
            except (TypeError, ValueError):
                continue
            compact = "".join(str(text).split())
            if "行动" not in compact and "行動" not in compact:
                continue
            try:
                x, _y, w, h = (int(float(v)) for v in box)
            except (TypeError, ValueError):
                continue
            # 只认上方宝具卡区域内的标签（下排手牌 y 通常 440+），避免某些
            # OCR 实现忽略 ROI 时把下排「行动」标签误当宝具卡选中。
            if _y + h / 2 >= 330:
                continue
            cx = x + w / 2
            slot = min(
                np_slots,
                key=lambda i: abs(NP_CARD_CLICK_BY_SLOT[i][0] - cx),
            )
            tokens.add(NP_SLOT_TOKEN_BASE + int(slot))
    return tuple(sorted(tokens))


def _card_owner_sid(frame: Any, cx: int, owner_library: Any) -> str:
    """识别手牌头像归属；库缺失、异常或不确定时返回空字符串（fail-closed）。"""
    if owner_library is None:
        return ""
    try:
        sid = owner_library.identify(frame, cx)
    except Exception:  # noqa: BLE001 - 单张头像识别失败不阻断读牌
        return ""
    return str(sid or "")


def read_hand(
    frame: Any,
    library: Any = None,
    owner_library: Any = None,
) -> HandState:
    """读取出卡阶段下排 5 张指令卡的卡色与归属。

    - 传入 ``library``（TemplateLibrary）时识别每张卡右上角的「+ 助战」标签；
    - 再传入 ``owner_library``（CommandCardLibrary）时，对非助战且卡色有效
      的卡片识别从者归属（如 1 号位奥尔加玛丽 vs 所罗门）；助战卡归属
      已有 ``is_support`` 标记，跳过头像匹配以节省时间。

    非出卡画面（技能面板 / 主界面等）会因彩色像素不足，逐张判为 UNKNOWN。
    """
    import cv2  # noqa: PLC0415

    roi = frame[HAND_Y0:HAND_Y1, :]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    h = hsv[:, :, 0].astype(int)
    s = hsv[:, :, 1].astype(int)
    v = hsv[:, :, 2].astype(int)
    sat = (s >= MIN_SAT) & (v >= MIN_VAL)
    support_flags = _support_tag_hits(frame, library)

    cards: list[Card] = []
    for slot, cx in enumerate(CARD_CX):
        x0 = max(0, cx - CARD_HALF_W)
        x1 = min(roi.shape[1], cx + CARD_HALF_W)
        hue = h[:, x0:x1][sat[:, x0:x1]]
        got = _dominant_hue(hue)
        if got is None:
            color = CardColor.UNKNOWN
            ratio = 0.0
        else:
            label, ratio = got
            color = {"R": CardColor.BUSTER, "G": CardColor.QUICK, "B": CardColor.ARTS}[label]
        owner_sid = ""
        if (
            owner_library is not None
            and color is not CardColor.UNKNOWN
            and not support_flags[slot]
        ):
            owner_sid = _card_owner_sid(frame, cx, owner_library)
        cards.append(
            Card(
                slot=slot,
                cx=cx,
                color=color,
                dominant_ratio=ratio,
                is_support=support_flags[slot],
                owner_sid=owner_sid,
            )
        )
    return HandState(cards=tuple(cards))
