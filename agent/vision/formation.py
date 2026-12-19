"""编队页解析：定位 6 个固定槽位 → 读职阶/星数 → 候选约束。

编队页的槽位是**固定布局**：前排 3 格 + 后排 3 格，共 6 格。
助战位不是固定第 4 格，而是任意一格（由「+助战」标记判定），
甚至可能为空。此前按「识别到的职阶图标顺序」编号，一旦助战位为空
（图标缺失）后排就会整体前移；这里改为按固定槽位 x 坐标归一化。

流程：

    1. ClassIconLibrary 匹配职阶徽章，把每个命中映射到最近的固定槽位；
    2. find_support_slot 用「+助战」模板判定助战位（空位也保留）；
    3. rarity.count_stars 数星，仅作展示；识别候选只用职阶；
    4. 返回固定 6 个 SlotInfo，空槽位 is_empty=True。

卡片几何也在这里集中定义，供头像/礼装匹配复用，别处不要另写 ROI。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent.vision.class_icon import ClassHit, ClassIconLibrary
from agent.vision.rarity import count_stars

# ---------------------------------------------------------------- 固定几何（1280x720）

#: 6 个槽位的职阶徽章 x 中心（左→右，实测）。
#: 与 support_slot.SLOT_BADGE_X 保持一致；这里显式再导出，避免循环依赖。
SLOT_BADGE_X: tuple[int, ...] = (73, 273, 473, 688, 888, 1088)
#: 徽章 y 上沿、高度
SLOT_BADGE_Y = 168
SLOT_BADGE_H = 27
#: 卡片左上角 x（1280x720，实测）。前三格与后三格之间有一个 16px 的组间距。
CARD_LEFT: tuple[int, ...] = (54, 254, 454, 650, 850, 1050)
#: 卡片顶部 y；卡片可视宽度/高度
CARD_TOP = 151
CARD_WIDTH = 181
CARD_HEIGHT = 181
#: 卡片内「概念礼装缩略图」相对卡片左上角的 ROI（1280x720 队伍确认页实测）。
#: ⚠ 2026-12-19 修正：礼装卡面实际从 CARD_LEFT 向左 14px 处开始（40/240/440/636/836/1036），
#: 高 84px、宽 188px，必须完整覆盖卡面（含卡框）才能和 EquipFaces 对齐。
#: 旧值 (0, 295, 170, 77) 只截到卡面中右部，正确礼装相似度只有 ~0.5，容易误判成同色系礼装。
CE_BOX_REL = (-14, 284, 188, 84)
#: 槽位映射容差：真实徽章中心与固定中心最多差 20px；超过 60px 视为误命中。
SLOT_X_TOLERANCE = 60


@dataclass(frozen=True)
class SlotInfo:
    """编队页一个格子的解析结果。"""

    index: int  # 0-based，固定槽位，从左到右
    class_name: str  # 空槽位为 ""
    variant: str
    rarity: int | None  # None = 助战格/无星行/空槽
    box: tuple[int, int, int, int]  # 职阶徽章 box；空槽位为合成 box
    is_support: bool = False
    is_empty: bool = False
    class_score: float = 0.0

    @property
    def slot(self) -> int:
        """1-based 槽位号（对用户/配置展示）。"""
        return self.index + 1

    @property
    def card_box(self) -> tuple[int, int, int, int]:
        """卡片头像区域（x, y, w, h），用于头像匹配。"""
        x = CARD_LEFT[self.index]
        return (x, CARD_TOP, CARD_WIDTH, CARD_HEIGHT)

    @property
    def ce_box(self) -> tuple[int, int, int, int]:
        """卡片内概念礼装缩略图区域（x, y, w, h）。"""
        x, y, w, h = CE_BOX_REL
        left = CARD_LEFT[self.index]
        return (left + x, CARD_TOP + y, w, h)

    def describe(self) -> str:
        if self.is_empty:
            mark = "助战空位" if self.is_support else "空位"
            return f"[{self.slot}] {mark} box={self.box}"
        r = str(self.rarity) if self.rarity is not None else "?"
        mark = " 助战" if self.is_support else ""
        return (
            f"[{self.slot}] {self.class_name}/{self.variant} {r}星"
            f"{mark} box={self.box}"
        )


#: TemplateLibrary 缓存：read_slots 会被逐帧调用，不能每次读 41 张模板。
_template_cache: dict[str, Any] = {}


def _templates_for(image_root: Path | str) -> Any | None:
    root = Path(image_root)
    resource = root.parent.parent
    manifest = resource / "base" / "templates.json"
    if not manifest.is_file():
        return None
    key = str(resource)
    lib = _template_cache.get(key)
    if lib is None:
        try:
            from agent.vision.matcher import TemplateLibrary  # noqa: PLC0415

            lib = TemplateLibrary(manifest, resource)
        except Exception:  # noqa: BLE001 - 模板库异常不应阻断职阶识别
            return None
        _template_cache[key] = lib
    return lib


def _nearest_slot(center_x: int) -> int | None:
    """把徽章中心 x 映射到固定槽位；超出容差返回 None。"""
    best = min(range(len(SLOT_BADGE_X)), key=lambda i: abs(SLOT_BADGE_X[i] - center_x))
    if abs(SLOT_BADGE_X[best] - center_x) > SLOT_X_TOLERANCE:
        return None
    return best


def _looks_empty_support_card(frame: Any, index: int) -> bool:
    """判断一个无职阶徽章的格子是不是「支援」空位。

    队伍编制页的空助战位没有「+助战」小标签，而是一整张淡蓝色卡背，
    中央写着「支援」。用亮度/饱和度/蓝色占比做保守判断（只对空槽位调用，
    避免把浅蓝色从者卡误判成助战位）。
    """
    import cv2  # noqa: PLC0415

    x = CARD_LEFT[index]
    crop = frame[CARD_TOP : CARD_TOP + CARD_HEIGHT, x : x + CARD_WIDTH]
    if crop.size == 0:
        return False
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    hue = hsv[:, :, 0]
    saturation = hsv[:, :, 1]
    value = hsv[:, :, 2]
    blue = ((hue >= 90) & (hue <= 115) & (saturation >= 30)).mean()
    return (
        float(value.mean()) >= 205.0
        and float(saturation.mean()) <= 65.0
        and float(blue) >= 0.18
    )


def read_slots(
    frame: Any,
    image_root: Path | str,
    *,
    min_class_score: float = 0.85,
    templates: Any = None,
    detect_support: bool = True,
) -> list[SlotInfo]:
    """解析编队页，返回固定 6 个槽位（空助战位也保留）。

    Args:
        frame: 1280x720 BGR 帧（MaaFW post_screencap 的格式）。
        image_root: ``assets/resource/base/image``。
        templates: 可选的 TemplateLibrary；不传则从 resource 推断。
        detect_support: 是否找「+助战」标记。测试纯职阶检测时可关掉。
    """
    library = ClassIconLibrary(image_root)
    hits = library.detect(frame, min_score=min_class_score)

    by_slot: dict[int, ClassHit] = {}
    for hit in hits:
        index = _nearest_slot(hit.center[0])
        if index is None:
            continue
        old = by_slot.get(index)
        # 同一格多个 variant 命中时保留分数最高者。
        if old is None or hit.score > old.score:
            by_slot[index] = hit

    support_index: int | None = None
    if detect_support:
        if templates is None:
            templates = _templates_for(image_root)
        if templates is not None:
            try:
                from agent.vision.support_slot import find_support_slot  # noqa: PLC0415

                support = find_support_slot(frame, templates, image_root=image_root)
                if support is not None:
                    support_index = support.slot_index
            except Exception:  # noqa: BLE001 - 标记识别失败只影响 is_support
                support_index = None

    if support_index is None:
        # 队伍编制页的空助战位没有「+助战」标签，补一个淡蓝卡背判断。
        for i in range(6):
            if i not in by_slot and _looks_empty_support_card(frame, i):
                support_index = i
                break

    slots: list[SlotInfo] = []
    for i in range(6):
        hit = by_slot.get(i)
        if hit is None:
            # 合成一个与真实徽章同尺寸的 box，便于调用方统一取 click 点；
            # 空槽位不应该被点击，调用方必须检查 is_empty。
            box = (SLOT_BADGE_X[i] - 16, SLOT_BADGE_Y, 32, SLOT_BADGE_H)
            slots.append(
                SlotInfo(
                    index=i,
                    class_name="",
                    variant="",
                    rarity=None,
                    box=box,
                    is_support=(support_index == i),
                    is_empty=True,
                )
            )
            continue
        if support_index == i and _looks_empty_support_card(frame, i):
            # 助战位可能残留上一只的职阶徽章；卡面已经是淡蓝「支援」占位时，
            # 不能拿旧徽章去匹配头像，直接记为空的助战位。
            slots.append(
                SlotInfo(
                    index=i,
                    class_name="",
                    variant="",
                    rarity=None,
                    box=hit.box,
                    is_support=True,
                    is_empty=True,
                )
            )
            continue
        slots.append(
            SlotInfo(
                index=i,
                class_name=hit.class_name,
                variant=hit.variant,
                rarity=count_stars(frame, hit.box, image_root),
                box=hit.box,
                is_support=(support_index == i),
                is_empty=False,
                class_score=float(hit.score),
            )
        )
    return slots


def candidates_for(
    slot: SlotInfo,
    index: Any,
) -> list[int]:
    """一个格子对应的候选从者 id 列表。

    **不再使用星级**：编队卡片上的羁绊礼装金色图标会被星数模板误数，
    实测会把 4★ 读成 5★、3★ 读成 2★，从而把正确从者排除。职阶是稳定
    的，头像匹配负责在候选里做最终判别。
    """
    if slot.is_empty or not slot.class_name:
        return []
    return index.candidates(slot.class_name)


__all__ = [
    "CARD_HEIGHT",
    "CARD_LEFT",
    "CARD_TOP",
    "CARD_WIDTH",
    "CE_BOX_REL",
    "SLOT_BADGE_H",
    "SLOT_BADGE_X",
    "SLOT_BADGE_Y",
    "SLOT_X_TOLERANCE",
    "SlotInfo",
    "candidates_for",
    "read_slots",
]
