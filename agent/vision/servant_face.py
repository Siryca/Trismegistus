"""编队卡面头像匹配：用职阶候选 + ORB 卡面特征识别从者。

为什么用 ``NarrowFigures`` 而不是 ``Faces`` / ``ServantStatus``
============================================================
编队卡片顶部显示的是**窄立绘**（NarrowFigures，185x184 的胸像），
不是详情页立绘（ServantStatus，构图/缩放不同），也不是 158x158 的头像
（Faces，构图更紧）。用 NarrowFigures 做模板，卡面和模板是同一套素材，
ORB 对卡片上的职阶徽章/星级/技能条遮挡、以及游戏内缩放有较好的鲁棒性。

识别流程
--------
1. ``read_slots`` 给出 6 个固定槽位与每格职阶；
2. ``ServantIndex.candidates(class_name)`` 只按职阶缩候选（不用星级，
   羁绊礼装图标会污染星数）；
3. 在本库中对候选从者的所有灵基做 ORB 匹配，按从者聚合最高分；
4. top1 分数/领先第二名（margin）/good matches 同时过线才采信，否则
   fail-closed。单候选格（如唯一的 Shielder 玛修）用较低的门限，但仍
   要求至少 3 个 good match。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import numpy as np

#: 编队卡面模板目录
NARROW_DIR = "NarrowFigures"

#: ORB 参数。600 个特征点在 181x181 卡面上足够，且构建 2000+ 张图约 2~3s。
ORB_FEATURES = 600
ORB_FAST_THRESHOLD = 8
#: Lowe ratio test
MATCH_RATIO = 0.75
#: 单格识别门限（归一化 good matches / min(kp)）。
MIN_SCORE = 0.006
#: 第一名相对第二名的最小领先；单候选时 margin=score，自然满足。
MIN_MARGIN = 0.0015
#: 至少要有几个 good match 才允许采信（防止低纹理卡面靠偶然匹配蒙对）。
MIN_GOOD = 3
#: 查询卡面裁剪内缩，避开卡片边框/顶部标签。
CARD_INSET = 5

#: ORB 低置信时将同一候选集交给 SIFT 二次匹配。
#: 实测陈宫（504400）卡面线条平、被职阶徽章/星标遮挡，ORB 只有 ~0.017 分，
#: 容易漏识别；SIFT 对同一裁剪可得到 ~0.22 分、94 个 good match，余量充足。
ORB_FALLBACK_SCORE = 0.03
ORB_FALLBACK_MARGIN = 0.01
SIFT_FEATURES = 500
SIFT_MIN_SCORE = 0.08
SIFT_MIN_MARGIN = 0.03
SIFT_MIN_GOOD = 10


@dataclass(frozen=True)
class FaceHit:
    """一个编队卡面的头像匹配结果。"""

    servant_id: str
    variant: str
    score: float
    margin: float
    second_id: str
    second_score: float
    good: int
    card_box: tuple[int, int, int, int]
    accepted: bool = False

    def describe(self) -> str:
        verdict = "采信" if self.accepted else "unknown"
        return (
            f"{self.servant_id}/{self.variant} score={self.score:.4f} "
            f"margin={self.margin:.4f} good={self.good} "
            f"(次名 {self.second_id or '-'} {self.second_score:.4f}) → {verdict}"
        )


def _read_bgr(path: Path) -> Any:
    import cv2  # noqa: PLC0415

    raw = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    return raw


class ServantFaceLibrary:
    """窄立绘库：加载一次，按候选从者做 ORB 匹配。"""

    def __init__(
        self,
        image_root: Path | str,
        *,
        min_score: float = MIN_SCORE,
        min_margin: float = MIN_MARGIN,
        min_good: int = MIN_GOOD,
        orb_features: int = ORB_FEATURES,
    ) -> None:
        import cv2  # noqa: PLC0415

        self.image_root = Path(image_root)
        self.min_score = float(min_score)
        self.min_margin = float(min_margin)
        self.min_good = int(min_good)
        root = self.image_root / NARROW_DIR
        if not root.is_dir():
            raise FileNotFoundError(f"缺少编队卡面模板目录: {root}")

        self._orb = cv2.ORB_create(
            nfeatures=int(orb_features), fastThreshold=ORB_FAST_THRESHOLD
        )
        self._bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
        #: servant_id → [(ascension, keypoints, descriptors)]
        self._db: dict[str, list[tuple[str, Any, Any]]] = {}
        #: servant_id → [(ascension, 模板路径)]，供 SIFT 按需懒构建
        self._paths: dict[str, list[tuple[str, Path]]] = {}
        self._sift_engine: Any = None
        self._sift_matcher: Any = None
        self._sift_db: dict[str, list[tuple[str, Any, Any]]] = {}
        started = time.perf_counter()
        for path in sorted(root.glob("*.png")):
            stem = path.stem
            if not stem.startswith("f_"):
                continue
            body = stem[2:]
            if not body.isdigit():
                continue
            sid = str(int(body[:-1]))
            asc = str(int(body[-1]))
            self._paths.setdefault(sid, []).append((asc, path))
            image = _read_bgr(path)
            if image is None:
                continue
            kp, des = self._orb.detectAndCompute(
                cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), None
            )
            if des is None or not kp:
                continue
            self._db.setdefault(sid, []).append((asc, kp, des))
        self._build_ms = (time.perf_counter() - started) * 1000
        if not self._db:
            raise FileNotFoundError(f"{root} 下没有可用的编队卡面")

    def __len__(self) -> int:
        return len(self._db)

    @property
    def build_ms(self) -> float:
        return self._build_ms

    def servant_ids(self) -> list[str]:
        return sorted(self._db)

    def _query(self, frame: Any, box: tuple[int, int, int, int]) -> tuple[Any, Any]:
        import cv2  # noqa: PLC0415

        x, y, w, h = box
        x += CARD_INSET
        y += CARD_INSET
        w = max(1, w - CARD_INSET * 2)
        h = max(1, h - CARD_INSET * 2)
        crop = frame[y : y + h, x : x + w]
        if crop.size == 0:
            return None, None
        return self._orb.detectAndCompute(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), None)

    def identify_card(
        self,
        frame: Any,
        box: tuple[int, int, int, int],
        *,
        candidate_ids: Iterable[str | int] | None = None,
    ) -> FaceHit | None:
        """识别一张编队卡片。

        candidate_ids 为空或 None 时不做候选约束（很慢，诊断用）；
        给了候选且 ORB 低置信时，会用 SIFT 在同一候选集上二次匹配。
        """
        allowed: set[str] | None = None
        if candidate_ids is not None:
            allowed = set()
            for item in candidate_ids:
                text = str(item).strip()
                if not text:
                    continue
                try:
                    allowed.add(str(int(text)))
                except (TypeError, ValueError):
                    continue
            if not allowed:
                return None

        orb_hit = self._identify_orb(frame, box, allowed)
        low_orb = orb_hit is None or not orb_hit.accepted or (
            orb_hit.score < ORB_FALLBACK_SCORE
            or orb_hit.margin < ORB_FALLBACK_MARGIN
        )
        if allowed is not None and low_orb:
            try:
                sift_hit = self._identify_sift(frame, box, allowed)
            except Exception:  # noqa: BLE001 - 二次匹配异常时退回 ORB 结果
                sift_hit = None
            if sift_hit is not None and sift_hit.accepted:
                return sift_hit
            if orb_hit is None or not orb_hit.accepted:
                return sift_hit
        return orb_hit

    def _identify_orb(
        self,
        frame: Any,
        box: tuple[int, int, int, int],
        allowed: set[str] | None,
    ) -> FaceHit | None:
        """ORB 匹配（主识别器）。"""
        kp_q, des_q = self._query(frame, box)
        if des_q is None or kp_q is None or len(kp_q) < 8:
            return None

        per_servant: dict[str, tuple[float, str, int]] = {}
        for sid, items in self._db.items():
            if allowed is not None and sid not in allowed:
                continue
            best_score = 0.0
            best_variant = ""
            best_good = 0
            for asc, kp_t, des_t in items:
                matches = self._bf.knnMatch(des_q, des_t, k=2)
                good = [m for m, n in matches if m.distance < MATCH_RATIO * n.distance]
                denom = max(min(len(kp_q), len(kp_t)), 1)
                score = len(good) / denom
                if score > best_score or (score == best_score and len(good) > best_good):
                    best_score = float(score)
                    best_variant = asc
                    best_good = len(good)
            if best_score > 0:
                per_servant[sid] = (best_score, best_variant, best_good)

        if not per_servant:
            return None
        ranked = sorted(per_servant.items(), key=lambda item: -item[1][0])
        sid, (score, variant, good) = ranked[0]
        if len(ranked) > 1:
            second_id, (second_score, _, _) = ranked[1]
        else:
            second_id, second_score = "", 0.0

        margin = score - second_score
        accepted = (
            score >= self.min_score
            and good >= self.min_good
            and (len(ranked) == 1 or margin >= self.min_margin)
        )
        return FaceHit(
            servant_id=sid,
            variant=variant,
            score=score,
            margin=margin,
            second_id=second_id,
            second_score=second_score,
            good=good,
            card_box=box,
            accepted=accepted,
        )

    def _sift_items(self, sid: str) -> list[tuple[str, Any, Any]]:
        """按从者懒构建 SIFT 模板（只在实际回退时计算，避免拖慢启动）。"""
        if sid in self._sift_db:
            return self._sift_db[sid]
        import cv2  # noqa: PLC0415

        if self._sift_engine is None:
            self._sift_engine = cv2.SIFT_create(nfeatures=SIFT_FEATURES)
            self._sift_matcher = cv2.BFMatcher(cv2.NORM_L2)
        items: list[tuple[str, Any, Any]] = []
        for asc, path in self._paths.get(sid, []):
            image = _read_bgr(path)
            if image is None:
                continue
            kp, des = self._sift_engine.detectAndCompute(
                cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), None
            )
            if des is not None and kp:
                items.append((asc, kp, des))
        self._sift_db[sid] = items
        return items

    def _identify_sift(
        self,
        frame: Any,
        box: tuple[int, int, int, int],
        allowed: set[str],
    ) -> FaceHit | None:
        """SIFT 二次匹配：挽救低纹理/被遮挡卡面的漏识别与误识别。"""
        import cv2  # noqa: PLC0415

        if self._sift_engine is None:
            self._sift_engine = cv2.SIFT_create(nfeatures=SIFT_FEATURES)
            self._sift_matcher = cv2.BFMatcher(cv2.NORM_L2)
        x, y, w, h = box
        x += CARD_INSET
        y += CARD_INSET
        w = max(1, w - CARD_INSET * 2)
        h = max(1, h - CARD_INSET * 2)
        crop = frame[y : y + h, x : x + w]
        if crop.size == 0:
            return None
        kp_q, des_q = self._sift_engine.detectAndCompute(
            cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), None
        )
        if des_q is None or kp_q is None or len(kp_q) < 8:
            return None

        per_servant: dict[str, tuple[float, str, int]] = {}
        for sid in sorted(allowed):
            best_score = 0.0
            best_variant = ""
            best_good = 0
            for asc, kp_t, des_t in self._sift_items(sid):
                matches = self._sift_matcher.knnMatch(des_q, des_t, k=2)
                good = [m for m, n in matches if m.distance < MATCH_RATIO * n.distance]
                denom = max(min(len(kp_q), len(kp_t)), 1)
                score = len(good) / denom
                if score > best_score or (score == best_score and len(good) > best_good):
                    best_score = float(score)
                    best_variant = asc
                    best_good = len(good)
            if best_score > 0:
                per_servant[sid] = (best_score, best_variant, best_good)
        if not per_servant:
            return None

        ranked = sorted(per_servant.items(), key=lambda item: -item[1][0])
        sid, (score, variant, good) = ranked[0]
        if len(ranked) > 1:
            second_id, (second_score, _, _) = ranked[1]
        else:
            second_id, second_score = "", 0.0
        margin = score - second_score
        accepted = (
            score >= SIFT_MIN_SCORE
            and good >= SIFT_MIN_GOOD
            and (len(ranked) == 1 or margin >= SIFT_MIN_MARGIN)
        )
        return FaceHit(
            servant_id=sid,
            variant=variant,
            score=score,
            margin=margin,
            second_id=second_id,
            second_score=second_score,
            good=good,
            card_box=box,
            accepted=accepted,
        )


__all__ = [
    "CARD_INSET",
    "FaceHit",
    "MATCH_RATIO",
    "MIN_GOOD",
    "MIN_MARGIN",
    "MIN_SCORE",
    "NARROW_DIR",
    "ORB_FALLBACK_MARGIN",
    "ORB_FALLBACK_SCORE",
    "ORB_FEATURES",
    "ORB_FAST_THRESHOLD",
    "SIFT_FEATURES",
    "SIFT_MIN_GOOD",
    "SIFT_MIN_MARGIN",
    "SIFT_MIN_SCORE",
    "ServantFaceLibrary",
]
