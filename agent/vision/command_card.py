"""指令卡从者归属识别：用 ``CommandCards`` 透明立绘做 SIFT 特征匹配。

为什么需要这一层
----------------
``agent/battle/hand.py`` 原本只读卡色和右上角「+ 助战」标签：

- 卡色只能回答「红/蓝/绿」；
- 助战标签只能回答「是不是助战位（3 号位奥尔加玛丽）」；
- 魔神柱 γ/β 第三回合出卡规则要求「支援位奥尔加玛丽三色卡 >
  一号位奥尔加玛丽三色卡 > 其他指令卡」。此时 1 号位奥尔加玛丽与
  2 号位所罗门的指令卡都**不带**助战标签，必须识别头像归属才能排序。

为什么选 ``CommandCards`` 而不是 ``NarrowFigures``
--------------------------------------------------
``assets/resource/base/image/CommandCards/<servant_id>/card_servant_*.png``
是游戏指令卡上实际使用的透明底从者立绘（256x256），构图、比例与手牌
头像一致；而 ``NarrowFigures`` 是编队页的窄立绘，手牌尺寸下特征点过少，
实测区分度不足。当前只给魔神柱 γ/β 的候选从者（U-奥尔加玛丽 / 所罗门）
建库，避免加载全量 300+ 从者拖慢出卡阶段。

匹配与失败语义
--------------
每张手牌裁上半部头像区 → SIFT 特征 → 对候选从者全部灵基模板做 Lowe
ratio 匹配，按「good matches / 查询特征点数」取最高分。top1 必须同时
满足最低分、最低 good match 数与相对第二名的领先，否则返回 ``None``
（fail-closed：调用方把未知归属归入「其他」，不误判成 1 号位）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

import numpy as np

#: 指令卡从者立绘资源目录（位于 resource/base/image 下）
COMMAND_CARD_DIR = "CommandCards"

#: 手牌头像裁剪区域（1280x720 逻辑坐标，相对卡片中心 x）。
#: y 取卡片上半部：既覆盖完整头部/肩部，又避开下半部「力击/技击/迅击」
#: 彩色大字和底部宝具槽。
PORTRAIT_HALF_W = 95
PORTRAIT_Y0, PORTRAIT_Y1 = 385, 560

#: SIFT 参数：查询/模板统一 400 个特征点，实测单帧 5 张牌约 40ms。
SIFT_FEATURES = 400
#: Lowe ratio test 阈值（越小越严格）
MATCH_RATIO = 0.75
#: 识别门限：good matches / 查询特征点数；实测正确卡面 0.08~0.19，
#: 错误候选/被选中光效遮挡的杂卡 0.00~0.04。
MIN_SCORE = 0.04
#: 第一名相对第二名的最小领先；同名/同构图误匹配通常差距 < 0.015。
MIN_MARGIN = 0.015
#: 至少要有多少个 good matches 才允许采信。
MIN_GOOD = 8

#: 魔神柱 γ/β 第三回合候选从者：U-奥尔加玛丽（玩家/助战同 ID）、所罗门。
PLAYER_OLGA_SID = "4000100"
SOLOMON_SID = "2801200"
DEFAULT_CANDIDATE_IDS: tuple[str, ...] = (PLAYER_OLGA_SID, SOLOMON_SID)


class CommandCardLibrary:
    """指令卡从者立绘库：加载一次，按候选从者做 SIFT 头像匹配。"""

    def __init__(
        self,
        image_root: Path | str,
        candidate_ids: Iterable[str] = DEFAULT_CANDIDATE_IDS,
        *,
        min_score: float = MIN_SCORE,
        min_margin: float = MIN_MARGIN,
        min_good: int = MIN_GOOD,
    ) -> None:
        import cv2  # noqa: PLC0415

        self.image_root = Path(image_root)
        self.min_score = float(min_score)
        self.min_margin = float(min_margin)
        self.min_good = int(min_good)

        self._sift = cv2.SIFT_create(nfeatures=int(SIFT_FEATURES))
        self._bf = cv2.BFMatcher(cv2.NORM_L2, crossCheck=False)
        #: servant_id → [(模板文件名, keypoints, descriptors)]
        self._templates: dict[str, list[tuple[str, Any, Any]]] = {}

        root = self.image_root / COMMAND_CARD_DIR
        if not root.is_dir():
            raise FileNotFoundError(f"缺少指令卡从者立绘目录: {root}")

        for raw_sid in candidate_ids:
            sid = str(raw_sid).strip()
            if not sid:
                continue
            folder = root / sid
            if not folder.is_dir():
                continue
            entries: list[tuple[str, Any, Any]] = []
            for path in sorted(folder.glob("card_servant_*.png")):
                arr = cv2.imdecode(
                    np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_UNCHANGED
                )
                if arr is None or getattr(arr, "size", 0) == 0:
                    continue
                # PNG 是透明底 RGBA/BGRA；SIFT 只使用灰度纹理，透明像素
                # （黑色底）不参与匹配掩码，实测不影响识别。
                bgr = arr[:, :, :3] if arr.ndim == 3 and arr.shape[2] >= 3 else arr
                if bgr.ndim == 3:
                    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                else:
                    gray = bgr
                kp, des = self._sift.detectAndCompute(gray, None)
                if des is None or not kp:
                    continue
                entries.append((path.name, kp, des))
            if entries:
                self._templates[sid] = entries

        if not self._templates:
            raise FileNotFoundError(
                f"{root} 下没有可用的指令卡从者立绘（候选 {tuple(candidate_ids)!r}）"
            )

    def candidate_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._templates))

    def identify(self, frame: Any, cx: int) -> str | None:
        """识别手牌中位于 ``cx`` 的卡片归属，返回从者 ID；不确定返回 None。"""
        import cv2  # noqa: PLC0415

        try:
            height, width = frame.shape[:2]
        except Exception:  # noqa: BLE001 - 合成/空帧静默退化
            return None
        x0 = max(0, int(cx) - int(PORTRAIT_HALF_W))
        x1 = min(int(width), int(cx) + int(PORTRAIT_HALF_W))
        y0 = max(0, int(PORTRAIT_Y0))
        y1 = min(int(height), int(PORTRAIT_Y1))
        if x1 <= x0 or y1 <= y0:
            return None
        crop = frame[y0:y1, x0:x1]
        if getattr(crop, "size", 0) == 0:
            return None
        gray = (
            cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            if getattr(crop, "ndim", 2) == 3
            else crop
        )
        kp, des = self._sift.detectAndCompute(gray, None)
        if des is None or not kp or len(kp) < self.min_good:
            return None

        ranked: list[tuple[float, int, str]] = []
        query_count = max(1, len(kp))
        for sid, templates in self._templates.items():
            best_score = 0.0
            best_good = 0
            for _name, _tkp, tdes in templates:
                pairs = self._bf.knnMatch(des, tdes, k=2)
                good = 0
                for pair in pairs:
                    if len(pair) < 2:
                        continue
                    first, second = pair[0], pair[1]
                    if first.distance < MATCH_RATIO * second.distance:
                        good += 1
                score = good / query_count
                if score > best_score:
                    best_score = score
                    best_good = good
            ranked.append((best_score, best_good, sid))

        if not ranked:
            return None
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        best_score, best_good, best_sid = ranked[0]
        second_score = ranked[1][0] if len(ranked) > 1 else 0.0
        if best_good < self.min_good:
            return None
        if best_score < self.min_score:
            return None
        if best_score - second_score < self.min_margin:
            return None
        return best_sid


__all__ = [
    "COMMAND_CARD_DIR",
    "DEFAULT_CANDIDATE_IDS",
    "MATCH_RATIO",
    "MIN_GOOD",
    "MIN_MARGIN",
    "MIN_SCORE",
    "PLAYER_OLGA_SID",
    "PORTRAIT_HALF_W",
    "PORTRAIT_Y0",
    "PORTRAIT_Y1",
    "SIFT_FEATURES",
    "SOLOMON_SID",
    "CommandCardLibrary",
]