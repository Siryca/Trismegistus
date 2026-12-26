"""回归测试：技能点击被过场吞掉时必须重试，不能直接推进 done_skills（0.19.7）。

2026-12-26 19:32 实机：旋涡γ 第一回合开局 / 第二回合转场时，技能图标点击落在
战斗入场或回合横幅动画上被吞；runtime 已把 ``done_skills += 1``，脚本下一步
直接出卡或换人，诸葛孔明二技能 / 三技能 / 一技能全部没有释放。

修复口径：点下从者技能后，下一帧若仍是 SKILL 阶段且该技能图标仍可用
（未进 CD），说明点击没生效——回退 ``done_skills`` 并重新下发同一个技能；
目标技能要等「请选择对象」遮罩等待守卫超时后才判定点击被吞。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.battle import coords  # noqa: E402
from agent.battle.decider import Action, ActionPlan  # noqa: E402

MANIFEST = ROOT / "assets/resource/base/templates.json"
IMAGE_ROOT = ROOT / "assets/resource"


def _skill_states(*overrides: tuple[int, int, bool]):
    """构造 3×3 技能状态；overrides 为 (slot, index, available)。"""
    overrides_map = {
        (int(slot), int(index)): bool(available)
        for slot, index, available in overrides
    }
    from agent.battle.skills import SkillState  # noqa: PLC0415

    return tuple(
        SkillState(
            servant_slot=slot,
            index=index,
            available=overrides_map.get((slot, index), True),
        )
        for slot in (1, 2, 3)
        for index in (1, 2, 3)
    )


class _TwoStepSkillPlan:
    """依次执行给定技能动作，全部完成后点攻击进入出卡。"""

    def __init__(self, steps):
        self.steps = tuple(steps)

    def decide(self, state, turn=0, servant_map=None, skill_config=None, context=None):
        done = int(getattr(context, "done_skills", 0) or 0)
        if done < len(self.steps):
            return ActionPlan(actions=(self.steps[done],), note=f"技能 {done + 1}")
        return ActionPlan(actions=(Action(kind="open_cards"),), note="出卡")


class TestSkillClickConfirmRetry(unittest.TestCase):
    def _lib(self):
        from agent.vision.matcher import TemplateLibrary  # noqa: PLC0415

        return TemplateLibrary(MANIFEST, IMAGE_ROOT)

    def test_non_target_skill_is_retried_until_cooldown_appears(self):
        """王一一回合场景：孔明 2 技能第一下被入场动画吞掉，第二下成功才出卡。"""
        from agent.battle.perception import BattlePhase, BattleState  # noqa: PLC0415
        from agent.battle.runtime import BattleRuntime  # noqa: PLC0415

        plan = _TwoStepSkillPlan(
            [Action(kind="skill", slot=2, index=2, target="self")]
        )
        skill_xy = coords.SERVANT_SKILL_CLICK[(2, 2)]
        state = {"skill_clicks": 0, "cast": False, "attacks": 0, "frames": 0}
        events: list[tuple[str, object]] = []

        def click(x, y):
            if (x, y) == skill_xy:
                state["skill_clicks"] += 1
                # 第一下被战斗入场动画吞掉；第二下才真正释放并进入 CD。
                if state["skill_clicks"] >= 2:
                    state["cast"] = True
            elif (x, y) == coords.ATTACK_BTN:
                state["attacks"] += 1
            return True

        def fake_perceive(frame, library, ocr=None):
            state["frames"] += 1
            if state["attacks"]:
                return BattleState(phase=BattlePhase.CARD)
            skills = _skill_states((2, 2, not state["cast"]))
            return BattleState(phase=BattlePhase.SKILL, skills=skills)

        def sink(ev):
            events.append((getattr(ev, "type", ""), getattr(ev, "value", None)))

        rt = BattleRuntime(
            lambda: object(),
            click,
            self._lib(),
            max_turns=3,
            sleep=lambda _s: None,
            plan=plan,
            event_sink=sink,
            stop_probe=lambda: state["attacks"] > 0 or state["frames"] > 80,
        )
        with mock.patch("agent.battle.runtime.perceive", fake_perceive):
            rt.run()

        self.assertEqual(
            state["skill_clicks"],
            2,
            "第一下被吞后必须重试孔明 2 技能，实际点击次数不对",
        )
        self.assertEqual(state["attacks"], 1, "技能确认释放后应只点一次攻击进入出卡")
        types = [kind for kind, _ in events]
        self.assertIn("skill_retry", types, "日志必须记录技能点击被吞后的重试事件")
        self.assertIn("wait_skill_confirm", types)
        retry_values = [val for kind, val in events if kind == "skill_retry"]
        self.assertEqual(retry_values, ["2#2"])

    def test_targeted_skill_is_retried_after_popup_timeout(self):
        """第二回合场景：孔明 3 技能成功后，孔明 1 技能第一下被吞；不能跳过它去放后续技能。"""
        from agent.battle.perception import BattlePhase, BattleState  # noqa: PLC0415
        from agent.battle.runtime import BattleRuntime  # noqa: PLC0415

        plan = _TwoStepSkillPlan(
            [
                Action(kind="skill", slot=2, index=1, target="slot3"),
                Action(kind="skill", slot=3, index=3, target="self"),
            ]
        )
        skill1_xy = coords.SERVANT_SKILL_CLICK[(2, 1)]
        skill2_xy = coords.SERVANT_SKILL_CLICK[(3, 3)]
        target_xy = coords.TARGET_SELECT_PORTRAIT[3]
        order: list[str] = []
        state = {
            "skill1_clicks": 0,
            "cast1": False,
            "target_clicked": False,
            "cast2": False,
            "frames": 0,
        }
        events: list[tuple[str, object]] = []

        def click(x, y):
            if (x, y) == skill1_xy:
                order.append("skill1")
                state["skill1_clicks"] += 1
                # 第一下在回合转场里被吞；第二下才弹出「请选择对象」。
                if state["skill1_clicks"] >= 2:
                    state["cast1"] = True
            elif (x, y) == target_xy:
                order.append("target")
                state["target_clicked"] = True
            elif (x, y) == skill2_xy:
                order.append("skill2")
                state["cast2"] = True
            return True

        def fake_perceive(frame, library, ocr=None):
            state["frames"] += 1
            if state["cast2"]:
                return BattleState(phase=BattlePhase.RESULT)
            if state["cast1"] and not state["target_clicked"]:
                return BattleState(phase=BattlePhase.TARGET_SELECT)
            skills = _skill_states(
                (2, 1, not state["cast1"]),
                (3, 3, not state["cast2"]),
            )
            return BattleState(phase=BattlePhase.SKILL, skills=skills)

        def sink(ev):
            events.append((getattr(ev, "type", ""), getattr(ev, "value", None)))

        rt = BattleRuntime(
            lambda: object(),
            click,
            self._lib(),
            max_turns=3,
            sleep=lambda _s: None,
            plan=plan,
            event_sink=sink,
            stop_probe=lambda: state["cast2"] or state["frames"] > 120,
        )
        with mock.patch("agent.battle.runtime.perceive", fake_perceive):
            rt.run()

        self.assertEqual(
            order,
            ["skill1", "skill1", "target", "skill2"],
            f"孔明 1 技能被吞后应先重试并选目标，不能跳过打后续技能：{order}",
        )
        self.assertEqual(state["skill1_clicks"], 2)
        self.assertEqual(state["cast2"], True)
        retry_values = [
            val for kind, val in events if kind == "skill_retry"
        ]
        self.assertEqual(retry_values, ["2#1"])


if __name__ == "__main__":
    unittest.main()