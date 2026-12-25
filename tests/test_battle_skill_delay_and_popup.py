"""回归测试：编制限制弹窗关闭 + 技能动画等待（2026-12-25 实机反馈）。

1. 进入未通关魔神柱关卡时，队伍确认页会弹「编制限制」提示，
   需要 OCR 识别标题+关闭按钮并点击关闭后再继续编队校验。
2. 光之高扬斯卡娅 2 技能动画较长，目标选择点击后必须等待 3 秒
   再进入下一步，否则紧接着的 3 技能点击会被动画吞掉。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.battle import coords  # noqa: E402
from agent.battle.decider import Action, ActionPlan  # noqa: E402
from agent.flow.formation_popup import (  # noqa: E402
    close_formation_limit_popup,
    find_formation_limit_popup,
)


class TestFormationLimitPopup(unittest.TestCase):
    def _items(self):
        # 取自 2026-12-25 实机 7ae9df74 截图的 OCR 输出（1280×720 归一化坐标）
        return [
            ("编制限制", (560, 76, 155, 42)),
            ("在本关卡中", (522, 318, 199, 43)),
            ("可最多选择6骑冠位从者进行编队", (362, 358, 551, 40)),
            ("关闭", (596, 577, 82, 46)),
        ]

    def test_detects_title_and_close_button_center(self):
        point = find_formation_limit_popup(self._items())
        self.assertEqual(point, (596 + 82 // 2, 577 + 46 // 2))

    def test_no_popup_without_title(self):
        items = [t for t in self._items() if "编制限制" not in t[0]]
        self.assertIsNone(find_formation_limit_popup(items))

    def test_no_popup_without_close_button(self):
        items = [t for t in self._items() if "关闭" not in t[0]]
        self.assertIsNone(find_formation_limit_popup(items))

    def test_closes_popup_and_returns_new_frame(self):
        frames = iter([object(), "after-frame"])
        clicks: list[tuple[int, int]] = []
        sleeps: list[float] = []

        class FakeOcr:
            def with_frame(self, frame):
                return self

            def items(self, roi):
                # 关闭后弹窗消失：第二次检查不再返回弹窗文本
                return self.items_list if not clicks else []

        ocr = FakeOcr()
        ocr.items_list = self._items()
        new_frame, clicked = close_formation_limit_popup(
            frames.__next__(),
            ocr=ocr,
            click=lambda x, y: clicks.append((x, y)),
            screencap=lambda: next(frames),
            sleep=sleeps.append,
        )
        self.assertTrue(clicked)
        self.assertEqual(clicks, [(637, 600)])
        self.assertEqual(new_frame, "after-frame")
        self.assertTrue(sleeps)

    def test_stop_probe_prevents_click(self):
        clicks: list[tuple[int, int]] = []

        class FakeOcr:
            def with_frame(self, frame):
                return self

            def items(self, roi):
                return self._items()

        new_frame, clicked = close_formation_limit_popup(
            object(),
            ocr=FakeOcr(),
            click=lambda x, y: clicks.append((x, y)),
            screencap=lambda: object(),
            sleep=lambda _s: None,
            stop_probe=lambda: True,
        )
        self.assertIsNone(new_frame)
        self.assertFalse(clicked)
        self.assertEqual(clicks, [])


class _DelayPlan:
    """光之高扬斯卡娅 2/3 技能都带目标选择和 3 秒动画延迟，随后换人 2→4。"""

    steps = (
        Action(kind="skill", slot=2, index=2, target="slot3", delay_s=3.0),
        Action(kind="skill", slot=2, index=3, target="slot3", delay_s=3.0),
        Action(kind="order_change", from_=2, to_=4),
    )

    def decide(self, state, turn, servant_map, skill_config, context):
        done = context.done_skills
        if done < len(self.steps):
            return ActionPlan(actions=(self.steps[done],), expect_phase="skill")
        return ActionPlan(actions=(Action(kind="open_cards"),), expect_phase="card")


class TestSkillAnimationDelay(unittest.TestCase):
    def test_koyanskaya_skill2_has_animation_delay(self):
        from agent.battle.demon_pillar_script import (
            KOYANSKAYA_SKILL2_ANIMATION_WAIT_S,
            KOYANSKAYA_SKILL3_ANIMATION_WAIT_S,
            BURST_STEPS,
        )

        self.assertGreaterEqual(KOYANSKAYA_SKILL2_ANIMATION_WAIT_S, 3.0)
        self.assertGreaterEqual(KOYANSKAYA_SKILL3_ANIMATION_WAIT_S, 3.0)
        # BURST_STEPS 索引 1 = 光之高扬斯卡娅 2 技能，索引 2 = 3 技能
        self.assertEqual(BURST_STEPS[1].slot, 2)
        self.assertEqual(BURST_STEPS[1].index, 2)
        self.assertGreaterEqual(BURST_STEPS[1].delay_s, 3.0)
        self.assertEqual(BURST_STEPS[2].slot, 2)
        self.assertEqual(BURST_STEPS[2].index, 3)
        self.assertGreaterEqual(BURST_STEPS[2].delay_s, 3.0)
        # 下一步是御主换人 2⇄4
        self.assertEqual(BURST_STEPS[3].kind, "order_change")
        self.assertEqual((BURST_STEPS[3].from_, BURST_STEPS[3].to_), (2, 4))

    def test_runtime_waits_after_target_click_before_next_skill(self):
        from unittest import mock

        import numpy as np

        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.runtime import BattleRuntime
        from agent.battle.skills import SkillState
        from agent.vision.matcher import TemplateLibrary

        manifest = ROOT / "assets/resource/base/templates.json"
        image_root = ROOT / "assets/resource"
        lib = TemplateLibrary(manifest, image_root)

        timeline: list[tuple[str, object]] = []
        # 第 2 帧故意仍是 SKILL（模拟「请选择对象」遮罩还没弹完的延迟帧）：
        # runtime 不能在这里抢点 3 技能，必须等 TARGET_SELECT 点完目标并等 3 秒。
        # 两个带目标技能都要等，之后才允许执行御主换人 2→4。
        phases = [BattlePhase.SKILL, BattlePhase.SKILL,
                  BattlePhase.TARGET_SELECT,
                  BattlePhase.SKILL, BattlePhase.TARGET_SELECT,
                  BattlePhase.SKILL]
        cursor = [0]
        skills = tuple(
            SkillState(servant_slot=s, index=i, available=True)
            for s in (1, 2, 3) for i in (1, 2, 3)
        )

        def fake_perceive(frame, library, ocr=None):
            i = min(cursor[0], len(phases) - 1)
            cursor[0] += 1
            return BattleState(
                phase=phases[i],
                skills=skills if phases[i] == BattlePhase.SKILL else None,
            )

        rt = BattleRuntime(
            lambda: np.zeros((8, 8, 3), dtype=np.uint8),
            lambda x, y: timeline.append(("click", (x, y))) or True,
            lib,
            max_turns=5,
            sleep=lambda s: timeline.append(("sleep", float(s))),
            plan=_DelayPlan(),
            stop_probe=lambda: cursor[0] > len(phases),
        )
        with mock.patch("agent.battle.runtime.perceive", fake_perceive):
            rt.run()

        click_k2 = ("click", coords.SERVANT_SKILL_CLICK[(2, 2)])
        click_target = ("click", coords.TARGET_SELECT_PORTRAIT[3])
        click_k3 = ("click", coords.SERVANT_SKILL_CLICK[(2, 3)])
        idx_k2 = timeline.index(click_k2)
        idx_target1 = timeline.index(click_target, idx_k2 + 1)
        idx_k3 = timeline.index(click_k3, idx_target1 + 1)
        idx_target2 = timeline.index(click_target, idx_k3 + 1)
        # 第三个动作是换人：必须等第二次目标点击后的 3 秒动画结束才点御主菜单
        click_menu = ("click", coords.MASTER_SKILL_MENU_BTN)
        idx_order_change = timeline.index(click_menu, idx_target2 + 1)
        # 遮罩延迟帧期间不能抢点 3 技能（k2 之后、目标点击之前不应出现 k3）
        early_k3 = [
            i for i, item in enumerate(timeline)
            if item == click_k3 and i < idx_target1
        ]
        self.assertEqual(early_k3, [], "目标遮罩未弹出前不应点击 3 技能")
        sleeps_after_target1 = [
            value for kind, value in timeline[idx_target1:idx_k3] if kind == "sleep"
        ]
        self.assertIn(3.0, sleeps_after_target1,
                      f"2 技能目标点完必须等 3 秒再点 3 技能，实际 {sleeps_after_target1}")
        sleeps_after_target2 = [
            value for kind, value in timeline[idx_target2:idx_order_change]
            if kind == "sleep"
        ]
        self.assertIn(3.0, sleeps_after_target2,
                      f"3 技能目标点完必须等 3 秒再点换人，实际 {sleeps_after_target2}")
        # 换人点击序列完整：菜单 → 御主技能3 → 2 号位 → 4 号位 → 确认
        self.assertIn(("click", coords.MASTER_SKILL_CLICK[coords.ORDER_CHANGE_SKILL_INDEX]),
                      timeline[idx_order_change:])
        self.assertIn(("click", coords.ORDER_CHANGE_MEMBER[2]),
                      timeline[idx_order_change:])
        self.assertIn(("click", coords.ORDER_CHANGE_MEMBER[4]),
                      timeline[idx_order_change:])
        self.assertIn(("click", coords.ORDER_CHANGE_CONFIRM_BTN),
                      timeline[idx_order_change:])


if __name__ == "__main__":
    unittest.main()