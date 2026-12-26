"""每日任务列表的公共 ROI 与「行动力」读数解析。

**谁在用**

- `agent/flow/select_fixed_quest.py`：每日任务 / 量子本选关前读当前 AP，
  AP 不足就调 `refill` 补体力；
- `agent/flow/refill_ap.py`：黄金果实补体力前后读 AP 确认。

**为什么单独成文件**

这些常量与 `parse_ap` 以前放在 `agent/flow/select_daily.py`（旧的「按 AP 自动挑
可打难度」选择器，0.8.0 起已不被任务调用）。0.13.0 删掉那个过期选择器后，
把仍被上面两处共用的 ROI 与解析收敛到这里，避免为了几个常量保留整个旧模块。
"""

from __future__ import annotations

import re
from typing import Any, Sequence

#: OCR 区域：每日任务列表右侧整列（x=640 起，避开左侧立绘；y=100~700）。
ROI_DAILY_LIST = (640, 100, 640, 600)

#: 行动力读数区域：主界面 / 每日列表左下「行动力 35/140」。
#: 2026-12-12 实机 OCR 实测：
#:   - `(180,645,240,55)` → `行动力38/140`（0.990）
#:   - 只切数字 `(235,655,100,35)` → `38/140`（0.990）
#: 宽 ROI 更耐列表滚动 / 底部遮挡；解析只用正则取第一段「数字/数字」。
ROI_AP = (180, 645, 240, 55)

#: 窄 ROI 兜底：宽 ROI 把标签读花时再试一次。
ROI_AP_TIGHT = (235, 655, 100, 35)

#: 更窄的左侧 AP 条兜底（终章关卡列表左下实测框 [177,660,133,25]）：
#: 2026-12-26 05:50 实机宽 ROI `(180,645,240,55)` 把「行动力27/140」读成
#: 「行动力27140」（丢斜杠）并混入右侧噪声 `0/9`；把右边界收到 345 避开噪声、
#: 左边界扩到 165 保住完整「行动力」标签，可稳定读出带斜杠的读数。
ROI_AP_NARROW = (165, 645, 180, 48)

#: OCR 结果的形状：[(text, (x, y, w, h)), ...]，box 是整帧坐标。
OcrItems = Sequence[tuple[str, tuple[int, int, int, int]]]


def _valid_ap(current: int, maximum: int) -> int | None:
    """校验一对 (当前/上限)：上限 1~300，允许果实溢出但不超过上限两倍。

    例：35/140 合法；176/140 合法（黄金果实溢出）；140/35 非法（等级误读）。
    """
    if maximum <= 0 or maximum > 300:
        return None
    if current > maximum * 2:
        return None
    return current


def _split_no_slash_ap(digits: str) -> int | None:
    """OCR 把「行动力27/140」的斜杠丢掉时，从纯数字串里还原当前 AP。

    只在带「行动力」前缀时使用；枚举所有切分点，要求唯一的合法 (当前, 上限)
    切分，避免把 100140 这类有歧义的串猜错（歧义直接返回 None，fail-closed）。
    """
    candidates: set[int] = set()
    for i in range(1, len(digits)):
        left, right = digits[:i], digits[i:]
        if not left or not right or right.startswith("0"):
            continue
        try:
            current, maximum = int(left), int(right)
        except ValueError:
            continue
        if _valid_ap(current, maximum) is not None:
            candidates.add(current)
    return next(iter(candidates)) if len(candidates) == 1 else None


def _parse_ap_text(text: str) -> int | None:
    """解析单块 OCR 文本（不拼接其它噪声音频块）。"""
    t = "".join(str(text).split())
    if not t:
        return None
    match = re.search(r"(\d{1,3})/(\d{1,3})", t)
    if match is not None:
        return _valid_ap(int(match.group(1)), int(match.group(2)))
    # 「行动力27140」：仅带行动力前缀、且唯一可切分时才接受（27/140）
    loose = re.search(r"行动力[^\d]*(\d{3,6})", t)
    if loose is not None:
        return _split_no_slash_ap(loose.group(1))
    return None


def parse_ap(items: OcrItems) -> int | None:
    """从 AP ROI 的 OCR 结果里取当前行动力（读不到返回 None）。

    逐块解析 OCR 文本，不把 ROI 里的其它噪声块（如右侧「0/9」）拼进数字串：
    OCR 可能返回 `35/140`、`行动力35/140`、`行动力27140`（丢斜杠）或带噪声的
    多个片段。分母是当前上限（≤300，排除等级 137/190 的误读）；分子允许
    大于分母——黄金果实会把 AP 补到 `176/140` 这样的溢出态，这是合法的。
    """
    for text, _box in items:
        ap = _parse_ap_text(str(text))
        if ap is not None:
            return ap
    return None


def read_ap(
    ocr: Any, frame: Any, ap_roi: tuple[int, int, int, int] = ROI_AP
) -> int | None:
    """读当前 AP：先用给定（宽）ROI，失败退到窄 ROI 兜底；都失败返回 None。

    OCR 抛异常视为「这一次读不到」而不是任务失败——补体力本身也会再读一次 AP，
    读不到时由调用方 fail-closed（不补体力）。
    """
    rois = [ap_roi]
    for fallback in (ROI_AP_NARROW, ROI_AP_TIGHT):
        if fallback not in rois:
            rois.append(fallback)
    for roi in rois:
        try:
            ap = parse_ap(ocr(frame, roi))
        except Exception:  # noqa: BLE001 - AP 读失败不能把整轮选关打死
            continue
        if ap is not None:
            return ap
    return None


__all__ = [
    "ROI_AP",
    "ROI_AP_NARROW",
    "ROI_AP_TIGHT",
    "ROI_DAILY_LIST",
    "parse_ap",
    "read_ap",
]