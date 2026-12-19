"""编队页从者/礼装识别：把固定 6 格映射到 servant_id / craft_essence_id。

旧方案
======
点格子进详情页、匹配 ``ServantStatus`` 立绘，只识前 3 格；单格 1.3~2s，
且依赖「开始任务」按钮判页面，队伍编制/配置变更页（按钮是「决定」）会判错。

新方案（2026-12-13 实机验证）
=============================
1. ``read_slots`` 固定读出 6 格、职阶、助战标记、空位；
2. ``ServantIndex.candidates(class_name)`` 只按职阶缩候选（**不用星级**：
   羁绊礼装图标会污染星数）；
3. ``ServantFaceLibrary`` 用 NarrowFigures 窄立绘做 ORB 匹配，6 格一次截屏
   直接识别，不需要点进详情页，也不依赖「开始任务」按钮；
4. ``CraftEssenceLibrary`` 对卡片 ``ce_box`` 做礼装卡面向量匹配，空位用
   饱和度门槛过滤。

识别结果全部 fail-closed：分数/margin/有效匹配数不过线就不写该格。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

#: 兼容旧调用方：详情页左上角关闭按钮（新流程不再点击）。
DETAIL_CLOSE = (15, 36)
#: 旧流程点击偏移（保留常量，tools/旧测试可能引用）。
SLOT_CLICK_DY = 120

Screencap = Callable[[], Any]
Click = Callable[[int, int], bool]
Sleeper = Callable[[float], None]


def _noop_sleep(_s: float) -> None:
    return None


@dataclass
class FormationServants:
    """编队识别结果。"""

    slots: list[Any]  # 完整 6 格 SlotInfo
    servants: dict[int, str] = field(default_factory=dict)
    craft_essences: dict[int, str] = field(default_factory=dict)

    def describe(self) -> str:
        parts: list[str] = []
        for slot in sorted(self.servants):
            parts.append(f"slot{slot}={self.servants[slot]}")
        for slot in sorted(self.craft_essences):
            parts.append(f"slot{slot}CE={self.craft_essences[slot]}")
        if not parts:
            parts.append("未识别到从者/礼装")
        return " ".join(parts)


def _as_candidate_ids(raw: Iterable[Any]) -> list[str]:
    out: list[str] = []
    for item in raw:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


def identify_formation(
    screencap: Screencap,
    click: Click | None,
    library: Any,
    index: Any,
    image_root: Any,
    *,
    sleep: Sleeper = _noop_sleep,
    slots_to_identify: tuple[int, ...] | None = None,
    templates: Any = None,
    face_library: Any = None,
    ce_library: Any = None,
    class_overrides: dict[int, str | None] | None = None,
    servant_overrides: dict[int, Iterable[Any]] | None = None,
    identify_ce: bool = True,
) -> FormationServants:
    """识别编队页。

    参数
    ----
    screencap:
        返回 BGR ndarray 的截图函数；只调用一次。
    click / sleep / templates:
        旧流程兼容参数，新流程不使用（保留签名避免破坏调用方）。
    library:
        ``ServantFaceLibrary``；若为 None 则用 ``face_library`` 或自建。
    index:
        ``ServantIndex``，用于按职阶取候选。
    image_root:
        图片资源根，``read_slots`` 用。
    slots_to_identify:
        要识别的槽位；默认 1..6。传 `()` 表示不识别从者。
    class_overrides:
        slot → 职阶覆盖（助战选择刚写入的职阶比编队徽章可信）。
    servant_overrides:
        slot → 已知从者 ID 候选（助战位刚选中的从者 ID 是精确约束，
        优先于职阶候选；避免同名多职阶/立绘被「+助战」徽章遮挡时 ORB 认错）。
    """
    from agent.vision.formation import read_slots  # noqa: PLC0415

    frame = screencap()
    if frame is None:
        raise RuntimeError("编队页截图失败")
    slots = read_slots(frame, image_root)
    if not slots:
        return FormationServants(slots=[], servants={}, craft_essences={})

    if face_library is None:
        face_library = library
    if face_library is None:
        from agent.vision.servant_face import ServantFaceLibrary  # noqa: PLC0415

        face_library = ServantFaceLibrary(image_root)

    if identify_ce and ce_library is None:
        try:
            from agent.vision.ce_face import CraftEssenceLibrary  # noqa: PLC0415

            ce_library = CraftEssenceLibrary()
        except Exception:  # noqa: BLE001 - 礼装库缺失不应阻断从者识别
            ce_library = None

    wanted = (
        tuple(range(1, 7))
        if slots_to_identify is None
        else tuple(sorted({int(s) for s in slots_to_identify if 1 <= int(s) <= 6}))
    )
    overrides = {int(k): v for k, v in (class_overrides or {}).items()}
    id_overrides = {
        int(k): shared_ids
        for k, raw_ids in (servant_overrides or {}).items()
        if (shared_ids := _as_candidate_ids(raw_ids or ()))
    }

    servants: dict[int, str] = {}
    craft_essences: dict[int, str] = {}
    for slot_no in wanted:
        info = slots[slot_no - 1]
        if getattr(info, "is_empty", False):
            continue

        if identify_ce and ce_library is not None:
            ce_hit = ce_library.identify_card(frame, info.ce_box)
            if ce_hit is not None and ce_hit.accepted:
                craft_essences[slot_no] = str(ce_hit.ce_id)

        class_name = getattr(info, "class_name", "")
        is_support = bool(getattr(info, "is_support", False))
        # 助战位：刚选完的精确从者 ID 优先（同名多职阶/「+助战」遮挡时也只认它）。
        support_ids = id_overrides.get(slot_no, []) if is_support else []
        # 助战提示只用于助战位；普通位保留编队页自己的职阶，避免旧提示串位。
        if class_name and is_support:
            class_name = overrides.get(slot_no) or class_name
        elif not class_name and is_support:
            class_name = overrides.get(slot_no) or ""
        if not class_name and not support_ids:
            continue
        candidates = list(support_ids) if support_ids else _as_candidate_ids(index.candidates(class_name))
        if not candidates:
            continue
        hit = face_library.identify_card(
            frame, info.card_box, candidate_ids=candidates
        )
        if hit is not None and hit.accepted:
            servants[slot_no] = str(hit.servant_id)

    return FormationServants(
        slots=slots, servants=servants, craft_essences=craft_essences
    )


__all__ = [
    "DETAIL_CLOSE",
    "FormationServants",
    "SLOT_CLICK_DY",
    "identify_formation",
]
