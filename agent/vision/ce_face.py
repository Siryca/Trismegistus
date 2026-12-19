"""概念礼装卡面识别。

编队卡片底部的礼装缩略图是图鉴 ``EquipFaces``（150x68）在游戏内缩放后的
版本。这里把图鉴卡面离线压成 64x29 的零均值单位向量，运行时对卡片
``ce_box`` 做同样的降采样并算余弦相似度。

空礼装位是深灰色卡背，整体饱和度明显低于装备了礼装的卡面；先用饱和度
门槛过滤，避免空位靠灰纹理蒙到某个礼装。装备了低饱和礼装时宁可
fail-closed，也不返回错误图鉴号。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import numpy as np

from agent.data.ce_face_index import load_ce_face_index

CE_VECTOR_WIDTH = 64
CE_VECTOR_HEIGHT = 29
#: 空礼装位（灰色卡背）实测饱和度 20~28，装备礼装 45+；取 32 留余量。
MIN_SATURATION = 32.0
#: 正确礼装相似度 0.86~0.99，错误最高约 0.70；阈值取 0.80 并配合 margin。
#: 2026-12-19 修正 CE_BOX_REL 对齐后从 0.45/0.02 收紧，避免近似卡面误采信。
MIN_SCORE = 0.80
MIN_MARGIN = 0.10


@dataclass(frozen=True)
class CEHit:
    ce_id: int
    score: float
    margin: float
    second_id: int
    second_score: float
    saturation: float
    accepted: bool
    box: tuple[int, int, int, int]

    def describe(self) -> str:
        verdict = "采信" if self.accepted else "unknown"
        return (
            f"CE {self.ce_id} score={self.score:.3f} margin={self.margin:.3f} "
            f"sat={self.saturation:.0f} (次名 {self.second_id or '-'} "
            f"{self.second_score:.3f}) → {verdict}"
        )


def _vector(crop: Any) -> tuple[np.ndarray, float] | None:
    import cv2  # noqa: PLC0415

    if crop is None or crop.size == 0:
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    saturation = float(hsv[:, :, 1].mean())
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(
        gray, (CE_VECTOR_WIDTH, CE_VECTOR_HEIGHT), interpolation=cv2.INTER_AREA
    ).astype(np.float32)
    gray -= gray.mean()
    norm = float(np.linalg.norm(gray))
    if norm < 1e-6:
        return None
    return (gray / norm).reshape(-1), saturation


class CraftEssenceLibrary:
    """礼装卡面向量库。"""

    def __init__(
        self,
        path: Path | str | None = None,
        *,
        min_score: float = MIN_SCORE,
        min_margin: float = MIN_MARGIN,
        min_saturation: float = MIN_SATURATION,
    ) -> None:
        payload = load_ce_face_index(path)
        if payload is None:
            raise FileNotFoundError(
                "缺少 data/index/ce_face_index.npz；"
                "请运行 tools/build_ce_face_index.py 构建"
            )
        ids, faces = payload
        self._ids = np.asarray(ids, dtype=np.int64)
        self._faces = np.asarray(faces, dtype=np.float32).reshape(
            len(self._ids), CE_VECTOR_HEIGHT * CE_VECTOR_WIDTH
        )
        self.min_score = float(min_score)
        self.min_margin = float(min_margin)
        self.min_saturation = float(min_saturation)

    def __len__(self) -> int:
        return len(self._ids)

    def identify_card(
        self,
        frame: Any,
        box: tuple[int, int, int, int],
    ) -> CEHit | None:
        x, y, w, h = box
        crop = frame[y : y + h, x : x + w]
        parsed = _vector(crop)
        if parsed is None:
            return None
        query, saturation = parsed
        if saturation < self.min_saturation:
            return None
        scores = self._faces @ query
        order = np.argsort(-scores)
        top = int(order[0])
        second = int(order[1]) if len(order) > 1 else -1
        score = float(scores[top])
        second_score = float(scores[second]) if second >= 0 else 0.0
        margin = score - second_score
        accepted = score >= self.min_score and margin >= self.min_margin
        return CEHit(
            ce_id=int(self._ids[top]),
            score=score,
            margin=margin,
            second_id=int(self._ids[second]) if second >= 0 else 0,
            second_score=second_score,
            saturation=saturation,
            accepted=accepted,
            box=box,
        )

    def identify_boxes(
        self, frame: Any, boxes: Iterable[tuple[int, int, int, int]]
    ) -> list[CEHit | None]:
        return [self.identify_card(frame, box) for box in boxes]


__all__ = [
    "CE_VECTOR_HEIGHT",
    "CE_VECTOR_WIDTH",
    "CEHit",
    "CraftEssenceLibrary",
    "MIN_MARGIN",
    "MIN_SATURATION",
    "MIN_SCORE",
]
