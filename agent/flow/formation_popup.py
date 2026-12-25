"""队伍确认页「编制限制」提示的识别与关闭。

终章 2.0 魔神柱战中，进入**没打过的关卡**时队伍确认页会弹出提示：

    标题：编制限制
    正文：在本关卡中，可最多选择6骑冠位从者进行编队
    按钮：关闭（底部中央白色胶囊）

该弹窗会盖住队伍确认页（右下「开始任务」模板分数跌破阈值），导致
``select_support`` 落点校验判为「既不在助战页也不在编队页」而失败，或因
识别不到「+助战」占位标记而卡住。

**识别方式（不硬记关卡/弹窗点位）**：对弹窗区域做 OCR，只有同时读到标题
关键词（编制限制 / 编成限制）和「关闭」按钮文本时才返回关闭按钮中心点；
读完关闭后等画面切换，再做后续编队页校验。认不出就不点（fail-closed）。
"""

from __future__ import annotations

from typing import Any, Callable

from agent.infra.logging import get_logger

log = get_logger("formation_popup")

#: 弹窗标题与关闭按钮所在区域（1280×720 归一化坐标）。
#: 覆盖从顶部标题到下方关闭按钮，同时避开顶部导航栏与底部菜单。
FORMATION_LIMIT_POPUP_ROI = (240, 40, 840, 650)

#: 标题关键词：中文服实测为「编制限制」；兼容可能的「编成限制」写法。
FORMATION_LIMIT_TITLE_KEYWORDS = ("编制限制", "编成限制")

#: 关闭按钮文本。
FORMATION_LIMIT_CLOSE_KEYWORD = "关闭"

#: 点完关闭后等待弹窗退场/编队页恢复的时长（秒）。
FORMATION_POPUP_CLOSE_WAIT_S = 0.8


def _compact(text: object) -> str:
    """去掉空白与常见的 OCR 冒号噪点，便于做关键词匹配。"""
    return "".join(str(text or "").split()).replace("：", "").replace(":", "")


def _read_ocr_items(
    ocr: Any,
    frame: Any,
    roi: tuple[int, int, int, int],
) -> list[tuple[str, tuple[int, int, int, int]]]:
    """读取 ROI 内的 OCR 文本段，兼容需绑帧的 MaaFWOcr 与离线替身。"""
    binder = getattr(ocr, "with_frame", None)
    bound = binder(frame) if callable(binder) else ocr
    items_fn = getattr(bound, "items", None)
    if not callable(items_fn):
        return []
    try:
        raw = items_fn(roi)
    except Exception:  # noqa: BLE001 - OCR 失败按未识别处理，绝不能乱点
        return []
    out: list[tuple[str, tuple[int, int, int, int]]] = []
    for item in raw or ():
        try:
            text, box = item
            x, y, w, h = (int(v) for v in box)
        except (TypeError, ValueError):
            continue
        clean = _compact(text)
        if clean:
            out.append((clean, (x, y, w, h)))
    return out


def find_formation_limit_popup(
    items: list[tuple[str, tuple[int, int, int, int]]],
) -> tuple[int, int] | None:
    """从 OCR 文本段中识别「编制限制」弹窗，返回关闭按钮中心点。

    必须同时命中标题关键词和「关闭」按钮，避免把编队页其它文字误判成弹窗。
    坐标取 OCR 返回的文本框中心（整帧坐标），不硬编码屏幕点位。
    """
    normalized: list[tuple[str, tuple[int, int, int, int]]] = []
    for text, box in items or ():
        clean = _compact(text)
        if clean:
            normalized.append((clean, box))
    if not normalized:
        return None
    all_text = "".join(text for text, _ in normalized)
    if not any(k in all_text for k in FORMATION_LIMIT_TITLE_KEYWORDS):
        return None
    for text, (x, y, w, h) in normalized:
        if FORMATION_LIMIT_CLOSE_KEYWORD in text:
            return (x + w // 2, y + h // 2)
    return None


def close_formation_limit_popup(
    frame: Any,
    *,
    ocr: Any,
    click: Callable[[int, int], Any],
    screencap: Callable[[], Any],
    sleep: Callable[[float], None],
    stop_probe: Callable[[], bool] | None = None,
    max_rounds: int = 2,
) -> tuple[Any, bool]:
    """若当前帧存在「编制限制」弹窗则点击关闭并等待新画面。

    返回 ``(最新帧, 是否点过关闭)``；检测到停止请求或截图失败时返回
    ``(None, 是否点过关闭)``，由调用方按停止/失败处理。
    """
    current = frame
    clicked = False
    for _ in range(max(1, int(max_rounds))):
        if current is None:
            return None, clicked
        if stop_probe is not None and stop_probe():
            return None, clicked
        items = _read_ocr_items(ocr, current, FORMATION_LIMIT_POPUP_ROI)
        point = find_formation_limit_popup(items)
        if point is None:
            return current, clicked
        if stop_probe is not None and stop_probe():
            return None, clicked
        log.info("检测到队伍确认页「编制限制」提示 → 点击关闭 @ %s", point)
        click(*point)
        clicked = True
        sleep(FORMATION_POPUP_CLOSE_WAIT_S)
        if stop_probe is not None and stop_probe():
            return None, clicked
        current = screencap()
    return current, clicked


__all__ = [
    "FORMATION_LIMIT_POPUP_ROI",
    "FORMATION_LIMIT_TITLE_KEYWORDS",
    "FORMATION_LIMIT_CLOSE_KEYWORD",
    "FORMATION_POPUP_CLOSE_WAIT_S",
    "find_formation_limit_popup",
    "close_formation_limit_popup",
]