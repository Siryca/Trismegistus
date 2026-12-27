"""指令卡从者归属识别（CommandCards SIFT）回归测试。

使用实机第三回合截图夹具 ``13_turn3_selected.jpg``（1280x720，已选 2 张
宝具卡 + 第三张行动卡）：可见下排手牌槽位 0/2/3 为所罗门、槽位 1 为奥尔加
玛丽（1 号位），槽位 4 被「行动三」大圆标遮挡无法判断 → fail-closed None。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IMAGE_ROOT = ROOT / "assets" / "resource"
FIXTURE = (
    ROOT / "tests" / "fixtures" / "captures" / "demon-pillar" / "13_turn3_selected.jpg"
)


class TestCommandCardOwner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import cv2
        import numpy as np

        cls.cv2 = cv2
        cls.np = np
        from agent.vision.command_card import CommandCardLibrary

        cls.library = CommandCardLibrary(IMAGE_ROOT / "base" / "image")
        cls.frame = cv2.imdecode(
            np.fromfile(str(FIXTURE), dtype=np.uint8), cv2.IMREAD_COLOR
        )

    def test_default_candidates_are_olga_and_solomon(self):
        from agent.vision.command_card import (
            PLAYER_OLGA_SID,
            SOLOMON_SID,
        )

        self.assertEqual(
            self.library.candidate_ids(), tuple(sorted((PLAYER_OLGA_SID, SOLOMON_SID)))
        )

    def test_identify_owner_on_turn3_selected_fixture(self):
        from agent.battle.hand import CARD_CX
        from agent.vision.command_card import PLAYER_OLGA_SID, SOLOMON_SID

        got = [self.library.identify(self.frame, cx) for cx in CARD_CX]
        self.assertEqual(
            got[:4],
            [SOLOMON_SID, PLAYER_OLGA_SID, SOLOMON_SID, SOLOMON_SID],
            f"槽位 0/2/3 应识别为所罗门，槽位 1 为奥尔加玛丽，实际 {got}",
        )
        self.assertIsNone(got[4], "被行动三遮挡的槽位应 fail-closed 返回 None")

    def test_read_hand_populates_owner_sid_only_with_owner_library(self):
        from agent.battle.hand import read_hand
        from agent.vision.command_card import PLAYER_OLGA_SID, SOLOMON_SID

        plain = read_hand(self.frame)
        self.assertTrue(all(c.owner_sid == "" for c in plain.cards))
        with_owner = read_hand(self.frame, owner_library=self.library)
        by_slot = {c.slot: c for c in with_owner.cards}
        self.assertEqual(by_slot[0].owner_sid, SOLOMON_SID)
        self.assertEqual(by_slot[1].owner_sid, PLAYER_OLGA_SID)
        self.assertEqual(by_slot[3].owner_sid, SOLOMON_SID)
        # 槽位 2 卡色被绿圈遮挡判 UNKNOWN → 不调用头像识别，避免无谓开销
        self.assertEqual(by_slot[2].owner_sid, "")

    def test_read_hand_skips_owner_matching_for_support_cards(self):
        from agent.battle.hand import read_hand

        class _OwnerSpy:
            def __init__(self):
                self.calls = []

            def identify(self, frame, cx):
                self.calls.append(cx)
                return "4000100"

        class _TemplateSpy:
            def __contains__(self, name):
                return True

            def match(self, frame, tpl, roi=None):
                # 槽位 1 视为带「+ 助战」标签（roi x0=358 对应 CARD_CX[1]-30）
                x0 = int(roi[0]) if roi else -1
                return type("Hit", (), {"matched": x0 == 358})()

        spy = _OwnerSpy()
        hand = read_hand(self.frame, library=_TemplateSpy(), owner_library=spy)
        self.assertTrue(hand.cards[1].is_support)
        self.assertNotIn(388, spy.calls, "助战卡已有 is_support 标记，不应再跑头像识别")

    def test_missing_command_cards_dir_raises(self):
        from agent.vision.command_card import CommandCardLibrary

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                CommandCardLibrary(Path(tmp))

    def test_owner_constants_agree_with_gamma_script(self):
        from agent.battle.demon_pillar_gamma_script import PLAYER_OLGA_SID as GAMMA_SID
        from agent.vision.command_card import PLAYER_OLGA_SID

        self.assertEqual(GAMMA_SID, PLAYER_OLGA_SID)


if __name__ == "__main__":
    unittest.main()