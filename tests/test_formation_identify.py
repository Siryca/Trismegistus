"""编队六槽位 / 头像匹配 / 礼装识别回归测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES = ROOT / "tests" / "fixtures" / "captures" / "formation"
USER_TEAM = FIXTURES / "06_user_team.png"
SUPPORT_SLOT5 = FIXTURES / "07_support_slot5.png"
EMPTY_SUPPORT = FIXTURES / "08_empty_support.png"
FULL_TEAM_SLOT3 = FIXTURES / "09_support_slot3_full_team.png"
IMAGE_ROOT = ROOT / "assets" / "resource" / "base" / "image"
CHALDEA = Path("G:/FGO_Auto/chaldea/userdata/game")
CE_INDEX = ROOT / "data" / "index" / "ce_face_index.npz"


def _has_cv2() -> bool:
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


needs_cv2 = unittest.skipUnless(_has_cv2(), "需要 cv2/numpy")
needs_data = unittest.skipUnless(
    CHALDEA.is_dir() and USER_TEAM.is_file() and CE_INDEX.is_file(),
    "需要 chaldea、编队截图和 ce_face_index.npz",
)


def _frame(path: Path):
    import cv2  # noqa: PLC0415

    image = cv2.imread(str(path))
    if image is None:
        raise AssertionError(f"读不到截图: {path}")
    if image.shape[1] != 1280 or image.shape[0] != 720:
        image = cv2.resize(image, (1280, 720), interpolation=cv2.INTER_AREA)
    return image


@needs_cv2
@needs_data
class TestFormationIdentify(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agent.data.servant_index import build_index
        from agent.vision.ce_face import CraftEssenceLibrary
        from agent.vision.servant_face import ServantFaceLibrary

        cls.index = build_index(CHALDEA, ROOT / "assets" / "resource" / "base" / "servant_names_cn.json")
        cls.faces = ServantFaceLibrary(IMAGE_ROOT)
        cls.ces = CraftEssenceLibrary()

    def test_six_fixed_slots_and_support_marker(self):
        from agent.vision.formation import read_slots

        slots = read_slots(_frame(USER_TEAM), IMAGE_ROOT)
        self.assertEqual(len(slots), 6)
        self.assertEqual([s.slot for s in slots], [1, 2, 3, 4, 5, 6])
        self.assertTrue(slots[2].is_support, "槽 3 应识别为助战位")
        self.assertEqual(slots[2].class_name, "UnBeast")
        self.assertEqual(
            [s.class_name for s in slots],
            ["Berserker", "Beast", "UnBeast", "Shielder", "Caster", "Rider"],
        )

    def test_identify_all_six_servants_and_ce(self):
        from agent.battle.formation_identify import identify_formation

        result = identify_formation(
            lambda: _frame(USER_TEAM),
            None,
            None,
            self.index,
            IMAGE_ROOT,
            face_library=self.faces,
            ce_library=self.ces,
        )
        self.assertEqual(
            result.servants,
            {
                1: "704300",
                2: "3300200",
                3: "4000100",
                4: "800100",
                5: "504400",
                6: "404300",
            },
        )
        self.assertEqual(
            result.craft_essences,
            {1: "9402090", 2: "9402830", 3: "9407480"},
        )

    def test_support_moved_to_slot_five(self):
        from agent.vision.formation import read_slots
        from agent.battle.formation_identify import identify_formation

        frame = _frame(SUPPORT_SLOT5)
        slots = read_slots(frame, IMAGE_ROOT)
        self.assertTrue(slots[4].is_support, "拖动后槽 5 应识别为助战位")
        self.assertFalse(slots[2].is_support)
        result = identify_formation(
            lambda: frame,
            None,
            None,
            self.index,
            IMAGE_ROOT,
            face_library=self.faces,
            ce_library=self.ces,
        )
        self.assertEqual(result.servants.get(5), "4000100")
        self.assertEqual(result.servants.get(3), "504400")
        # 配置变更页槽 5 的礼装不在当前向量库里（旧 ROI 偏位时曾误命中的 9405510 已废弃），
        # 识别不到时保持 fail-closed，不应写入错误礼装。
        self.assertNotIn(5, result.craft_essences)

    def test_user_team_ce_box_scores_are_high(self):
        """礼装裁剪框必须对齐卡面全幅：夹具 06 的三张礼装相似度应 >0.9 而不是旧版的 ~0.5。"""
        from agent.vision.formation import read_slots

        frame = _frame(USER_TEAM)
        slots = read_slots(frame, IMAGE_ROOT)
        expected = {1: (9402090, "圣夜晚餐"), 2: (9402830, "新的起始"), 3: (9407480, "来自ＮＦＦ的爱")}
        for slot_no, (ce_id, name) in expected.items():
            hit = self.ces.identify_card(frame, slots[slot_no - 1].ce_box)
            self.assertIsNotNone(hit)
            self.assertEqual(hit.ce_id, ce_id, name)
            self.assertTrue(hit.accepted)
            self.assertGreater(hit.score, 0.90, f"槽 {slot_no} 礼装相似度偏低: {hit.describe()}")
            self.assertGreater(hit.margin, 0.30, f"槽 {slot_no} 礼装 margin 过低: {hit.describe()}")

    def test_support_marker_slot3_and_sift_fallback(self):
        """真实队伍：+助战在 slot3；低纹理的陈宫(slot5) 走 SIFT 回退也能识别。"""
        from agent.vision.formation import read_slots

        frame = _frame(FULL_TEAM_SLOT3)
        slots = read_slots(frame, IMAGE_ROOT)
        self.assertEqual([s.is_support for s in slots], [False, False, True, False, False, False])
        self.assertEqual(
            [s.class_name for s in slots],
            ["Berserker", "Rider", "Berserker", "Beast", "Caster", "Archer"],
        )
        hit = self.faces.identify_card(
            frame, slots[4].card_box, candidate_ids=self.index.candidates("Caster")
        )
        self.assertIsNotNone(hit)
        self.assertEqual(hit.servant_id, "504400")
        self.assertTrue(hit.accepted)
        self.assertGreater(hit.score, 0.10, hit.describe())

    def test_support_hint_ids_override_ambiguous_class(self):
        """助战提示有精确 ID 时，即使职阶提示错成 Caster 也只认 704700。"""
        from agent.battle.formation_identify import identify_formation

        frame = _frame(FULL_TEAM_SLOT3)
        result = identify_formation(
            lambda: frame,
            None,
            None,
            self.index,
            IMAGE_ROOT,
            face_library=self.faces,
            ce_library=self.ces,
            class_overrides={3: "Caster"},
            servant_overrides={3: ("704700",)},
        )
        self.assertEqual(
            result.servants,
            {
                1: "704300",
                2: "404300",
                3: "704700",
                4: "4000100",
                5: "504400",
                6: "204100",
            },
        )

    def test_ambiguous_name_class_and_support_hint_builder(self) -> None:
        from types import SimpleNamespace

        from agent.custom.select_support import _support_hint_from_pick
        from agent.flow.support_select import (
            SupportCandidate,
            SupportEntry,
            _class_of,
            entry_matches,
        )

        self.assertIsNone(_class_of(("504500", "704700"), self.index))
        self.assertEqual(_class_of(("704700",), self.index), "Berserker")
        entry = SupportEntry(
            row_y=300,
            servant_ids=("504500", "704700"),
            servant_name="阿尔托莉雅·卡斯特",
            class_name=None,
        )
        cand = SupportCandidate(servant_ids=("704700",))
        self.assertTrue(entry_matches(entry, cand))
        slot = SimpleNamespace(slot_index=2, class_name="Berserker")
        hint_class, hint_ids = _support_hint_from_pick(entry, cand, slot, self.index)
        self.assertEqual(hint_class, "Berserker")
        self.assertEqual(hint_ids, ("704700",))

    def test_empty_support_slot_keeps_placeholder(self):
        from agent.vision.formation import read_slots

        slots = read_slots(_frame(EMPTY_SUPPORT), IMAGE_ROOT)
        self.assertEqual(len(slots), 6)
        self.assertTrue(slots[2].is_empty)
        self.assertTrue(slots[2].is_support, "空助战位应通过淡蓝卡背识别为支援位")
        self.assertEqual(slots[2].class_name, "")

    def test_missing_ce_index_is_fail_closed(self):
        from agent.vision.ce_face import CraftEssenceLibrary

        with self.assertRaises(FileNotFoundError):
            CraftEssenceLibrary(ROOT / "data" / "index" / "missing.npz")


if __name__ == "__main__":
    unittest.main()
