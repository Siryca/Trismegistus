"""终章 2.0「魔神柱战」固定打法脚本与任务级指定助战测试。

覆盖：
- 两回合固定技能链顺序（光之高扬斯卡娅 1 技能补 NP → 攒 NP 出卡 → 第 2 回合
  3 号位 NP 满后的完整爆发技能链 → 红红绿 / 三红配卡）；
- 助战奥尔加玛丽指令卡的「+ 助战」标签识别（两张实机手牌夹具）；
- 选关后写入任务级指定助战候选与固定战斗脚本名；其它任务/失败时清空不串用。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MANIFEST = ROOT / "assets" / "resource" / "base" / "templates.json"
IMAGE_ROOT = ROOT / "assets" / "resource"
DEMON_FIXTURES = ROOT / "tests" / "fixtures" / "captures" / "demon-pillar"


def _has_cv2() -> bool:
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


needs_cv2 = unittest.skipUnless(_has_cv2(), "需要 cv2/numpy")


def _skills(koyanskaya_s1_available: bool = True, all_available: bool = True):
    from agent.battle.skills import SkillState

    out = []
    for servant_slot in (1, 2, 3):
        for index in (1, 2, 3):
            available = all_available
            if not all_available:
                available = not (servant_slot == 2 and index == 1)
            if servant_slot == 2 and index == 1 and not koyanskaya_s1_available:
                available = False
            out.append(
                SkillState(
                    servant_slot=servant_slot,
                    index=index,
                    available=available,
                )
            )
    return tuple(out)


def _state_skill(np_charged=(), *, skills="default"):
    from agent.battle.perception import BattlePhase, BattleState

    if skills == "default":
        skills = _skills()
    return BattleState(
        phase=BattlePhase.SKILL,
        skills=skills,
        np_charged=tuple(np_charged),
    )


def _hand(colors, support=()):
    from agent.battle.hand import Card, CardColor, HandState

    mapping = {"R": CardColor.BUSTER, "G": CardColor.QUICK, "B": CardColor.ARTS}
    cards = tuple(
        Card(slot=i, cx=0, color=mapping[c], is_support=(i in support))
        for i, c in enumerate(colors)
    )
    return HandState(cards=cards)


def _state_card(hand):
    from agent.battle.perception import BattlePhase, BattleState

    return BattleState(phase=BattlePhase.CARD, hand=hand)


class TestDemonPillarScript(unittest.TestCase):
    def test_burst_chain_exact_order(self):
        """第 2 回合 NP 满后的技能链必须逐条对应用户口述顺序。"""
        from agent.battle.demon_pillar_script import BURST_STEPS

        got = [
            (a.kind, a.slot, a.index, a.target, a.from_, a.to_) for a in BURST_STEPS
        ]
        self.assertEqual(
            got,
            [
                ("skill", 3, 3, "self", None, None),      # 3 号位奥尔加玛丽 3 技能
                ("skill", 2, 2, "slot3", None, None),     # 光之高扬斯卡娅 2 技能 → 3 号位
                ("skill", 2, 3, "slot3", None, None),     # 光之高扬斯卡娅 3 技能 → 3 号位
                ("order_change", None, None, None, 2, 4), # 御主技能 3 换人 2 号位 ⇄ 4 号位
                ("skill", 1, 2, "self", None, None),      # 1 号位奥尔加玛丽 2 技能
                ("skill", 1, 3, "self", None, None),      # 1 号位奥尔加玛丽 3 技能
                ("skill", 1, 1, "self", None, None),      # 1 号位奥尔加玛丽 1 技能
                ("skill", 2, 1, "self", None, None),      # 2 号位所罗门 1 技能
                ("skill", 2, 2, "self", None, None),      # 2 号位所罗门 2 技能
                ("skill", 3, 2, "self", None, None),      # 3 号位奥尔加玛丽 2 技能
                ("skill", 3, 1, "self", None, None),      # 3 号位奥尔加玛丽 1 技能
                ("master_skill", None, 1, None, None, None),  # 御主技能 1
            ],
        )
        self.assertEqual(len(BURST_STEPS), 12)

    def test_turn1_skill1_then_charge_cards(self):
        """第 1 回合：光之高扬斯卡娅 1 技能给 3 号位，然后出助战蓝 > 绿 > 红。"""
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_script import DemonPillarBattle, select_charge_slots

        script = DemonPillarBattle()
        plan = script.decide(_state_skill(), turn=1, context=BattleContext(done_skills=0))
        self.assertEqual(len(plan.actions), 1)
        a = plan.actions[0]
        self.assertEqual((a.kind, a.slot, a.index, a.target), ("skill", 2, 1, "slot3"))

        # 放完技能后本回合不再放技能，直接进入出卡
        plan2 = script.decide(_state_skill(), turn=1, context=BattleContext(done_skills=1))
        self.assertEqual([x.kind for x in plan2.actions], ["open_cards"])

        # 助战蓝卡(slot1) > 助战绿卡(slot4)，再补任意一张(slot0)
        hand = _hand(["G", "B", "G", "R", "G"], support={1, 4})
        self.assertEqual(select_charge_slots(hand), [1, 4, 0])
        plan3 = script.decide(_state_card(hand), turn=1, context=BattleContext(done_cards=0))
        self.assertEqual([x.kind for x in plan3.actions], ["card"] * 3)
        self.assertEqual([x.slot for x in plan3.actions], [1, 4, 0])

    def test_turn2_np_below_100_keeps_charging(self):
        """第 2 回合 3 号位 NP 未满：不放爆发链，继续按攒 NP 规则出卡。"""
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_script import DemonPillarBattle

        script = DemonPillarBattle()
        # 光之高扬斯卡娅 1 技能还在冷却（第 1 回合放过）
        state = _state_skill(np_charged=(), skills=_skills(koyanskaya_s1_available=False))
        plan = script.decide(state, turn=2, context=BattleContext(done_skills=0))
        self.assertEqual([x.kind for x in plan.actions], ["open_cards"])
        self.assertIsNone(script.burst_turn)

    def test_turn2_np_full_runs_full_burst_chain(self):
        """第 2 回合 3 号位 NP≥100%（实机 108%）：按 12 步固定链执行后出卡。"""
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_script import (
            BURST_STEPS,
            BURST_STEP_COUNT,
            DemonPillarBattle,
        )

        script = DemonPillarBattle()
        state = _state_skill(np_charged=(3,))
        plan = script.decide(state, turn=2, context=BattleContext(done_skills=0))
        self.assertEqual(script.burst_turn, 2)
        self.assertEqual(plan.actions, (BURST_STEPS[0],))

        for done in range(1, BURST_STEP_COUNT):
            plan = script.decide(state, turn=2, context=BattleContext(done_skills=done))
            self.assertEqual(plan.actions, (BURST_STEPS[done],), f"第 {done + 1} 步")

        plan_end = script.decide(
            state, turn=2, context=BattleContext(done_skills=BURST_STEP_COUNT)
        )
        self.assertEqual([x.kind for x in plan_end.actions], ["open_cards"])

        # 爆发出卡：红红绿（助战全卡），点击顺序红→红→绿
        hand = _hand(["R", "R", "B", "B", "G"], support={0, 1, 2, 3, 4})
        card_plan = script.decide(_state_card(hand), turn=2, context=BattleContext(done_cards=0))
        self.assertEqual([x.slot for x in card_plan.actions], [0, 1, 4])
        self.assertEqual([x.card_type for x in card_plan.actions], ["buster", "buster", "quick"])

        # 爆发回合之后（第 3 回合）不再放技能，直接按爆发出卡规则
        turn3 = script.decide(_state_skill(np_charged=()), turn=3, context=BattleContext(done_skills=0))
        self.assertEqual([x.kind for x in turn3.actions], ["open_cards"])

    def test_burst_started_after_charge_skill_does_not_skip_step0(self):
        """同一回合先放攒 NP 技能凑满 100%：爆发链要从第 1 步开始，不能跳过。"""
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_script import BURST_STEPS, DemonPillarBattle

        script = DemonPillarBattle()
        # 第 2 回合开始 NP 未满，技能可用 → 先放光之高扬斯卡娅 1 技能
        state0 = _state_skill(np_charged=())
        p0 = script.decide(state0, turn=2, context=BattleContext(done_skills=0))
        self.assertEqual((p0.actions[0].kind, p0.actions[0].slot, p0.actions[0].index), ("skill", 2, 1))

        # 技能补 NP 后同一回合 NP 满 → 从爆发第 1 步开始
        state1 = _state_skill(np_charged=(3,))
        p1 = script.decide(state1, turn=2, context=BattleContext(done_skills=1))
        self.assertEqual(p1.actions, (BURST_STEPS[0],))
        p2 = script.decide(state1, turn=2, context=BattleContext(done_skills=2))
        self.assertEqual(p2.actions, (BURST_STEPS[1],))

    def test_burst_card_pattern_priorities(self):
        """配卡组合：红红绿优先，其次三红；助战卡优先；点击顺序红>绿>蓝。"""
        from agent.battle.demon_pillar_script import select_burst_slots

        self.assertEqual(
            select_burst_slots(_hand(["R", "R", "B", "B", "G"], support={0, 1, 2, 3, 4})),
            [0, 1, 4],
            "红红绿优先于两红两蓝一绿中的其它组合",
        )
        self.assertEqual(
            select_burst_slots(_hand(["R", "R", "R", "B", "B"], support={0, 1, 2, 3, 4})),
            [0, 1, 2],
            "没有红红绿（无绿卡）时才选三红",
        )
        # 同时存在「红红绿」与「三红」时，红红绿优先
        self.assertEqual(
            select_burst_slots(_hand(["R", "R", "R", "B", "G"], support={0, 1, 2, 3, 4})),
            [0, 1, 4],
            "红红绿优先于三红",
        )
        # 3 张助战卡（红/绿/蓝）vs 非助战红卡：优先助战奥尔加玛丽的卡
        self.assertEqual(
            select_burst_slots(_hand(["R", "G", "B", "R", "G"], support={0, 1, 2})),
            [0, 1, 2],
        )

    def test_decide_delegates_to_custom_script(self):
        """decider.decide 必须把自定义脚本对象委托给它的 decide()。"""
        from agent.battle.decider import BattleContext, decide
        from agent.battle.demon_pillar_script import DemonPillarBattle

        plan = decide(_state_skill(), DemonPillarBattle(), turn=1, context=BattleContext(done_skills=0))
        self.assertEqual(plan.actions[0].kind, "skill")

    def test_turn1_without_skill_data_does_not_cast_blindly(self):
        """读不到技能 CD 时 fail-closed：不盲放 1 技能，直接进入出卡。"""
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_script import DemonPillarBattle

        plan = DemonPillarBattle().decide(
            _state_skill(skills=None), turn=1, context=BattleContext(done_skills=0)
        )
        self.assertEqual([x.kind for x in plan.actions], ["open_cards"])


@needs_cv2
class TestDemonPillarHandFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)

    def _frame(self, name: str):
        from agent.infra.imaging import load_image

        return load_image(str(DEMON_FIXTURES / name))

    def test_turn1_fixture_support_flags_and_charge_selection(self):
        from agent.battle.demon_pillar_script import select_charge_slots
        from agent.battle.hand import read_hand

        hand = read_hand(self._frame("11_turn1_cards.jpg"), self.lib)
        self.assertEqual(
            [c.color.value for c in hand.cards],
            ["quick", "arts", "quick", "buster", "quick"],
        )
        self.assertEqual(
            [c.is_support for c in hand.cards],
            [False, True, False, False, True],
            "第 1 回合只有 2/5 号卡带「+ 助战」标签（助战奥尔加玛丽）",
        )
        self.assertEqual(select_charge_slots(hand), [1, 4, 0])

    def test_turn2_fixture_support_flags_and_burst_selection(self):
        from agent.battle.demon_pillar_script import select_burst_slots
        from agent.battle.hand import read_hand

        hand = read_hand(self._frame("12_turn2_cards.jpg"), self.lib)
        self.assertEqual(
            [c.color.value for c in hand.cards],
            ["buster", "buster", "arts", "arts", "quick"],
        )
        self.assertEqual(
            [c.is_support for c in hand.cards],
            [True, True, True, True, True],
            "第 2 回合实机所有手牌均带「+ 助战」标签（被 buff 图标部分遮挡仍可识别）",
        )
        self.assertEqual(select_burst_slots(hand), [0, 1, 4], "红红绿")


class TestDemonPillarTaskSupportWiring(unittest.TestCase):
    def setUp(self):
        from agent.custom import context

        context.clear_task_support_candidates()
        context.clear_battle_script()

    def tearDown(self):
        from agent.custom import context

        context.clear_task_support_candidates()
        context.clear_battle_script()

    def _run_action(self, *, ok: bool = True, support_cfg=None):
        from agent.custom import context
        from agent.custom.select_demon_quest import SelectDemonQuestAction
        from agent.flow.task_support import TaskSupportConfig

        cfg = support_cfg or TaskSupportConfig()

        class _FakeNav:
            def run(self):
                return SimpleNamespace(
                    ok=ok,
                    trace=["trace"],
                    click_point=(1040, 228),
                    reason="" if ok else "找不到关卡行",
                )

        class _FakeOcr:
            def __init__(self, *_a, **_k):
                pass

            def with_frame(self, _frame):
                return self

            def items(self, _roi):
                return []

        fake_ctx = SimpleNamespace()
        with (
            mock.patch.object(
                context,
                "controller_adapters",
                return_value=(lambda: None, lambda x, y: True),
            ),
            mock.patch("agent.vision.ocr.MaaFWOcr", _FakeOcr),
            mock.patch(
                "agent.flow.demon_pillar.build_select_demon_quest",
                return_value=_FakeNav(),
            ),
            mock.patch(
                "agent.flow.task_support.TaskSupportStore.load",
                return_value=cfg,
            ),
        ):
            ok_out = SelectDemonQuestAction().run(fake_ctx, SimpleNamespace(custom_action_param=None))
        return ok_out

    def test_success_registers_task_support_and_battle_script(self):
        from agent.custom import context
        from agent.flow.task_support import TaskSupportConfig

        cfg = TaskSupportConfig(
            servant="U-奥尔加玛丽",
            servant_ids=("1000900",),
            ce="万华镜",
            ce_ids=("9400340",),
            friend="伊兰迪斯",
        )
        self.assertTrue(self._run_action(ok=True, support_cfg=cfg))
        self.assertEqual(context.take_task_support_candidates(), cfg.candidates())
        self.assertEqual(context.get_battle_script(), "demon_pillar")
        # 任务级指定助战候选应包含从者/礼装/好友，并带「去掉礼装」的降级候选
        cands = cfg.candidates()
        self.assertEqual(cands[0].get("player"), "伊兰迪斯")
        self.assertEqual(cands[0].get("servant"), "U-奥尔加玛丽")
        self.assertEqual(cands[0].get("ce"), "万华镜")
        self.assertEqual(len(cands), 2)

    def test_empty_task_support_falls_back_to_global(self):
        from agent.custom import context
        from agent.flow.task_support import TaskSupportConfig

        self.assertTrue(self._run_action(ok=True, support_cfg=TaskSupportConfig()))
        self.assertEqual(context.take_task_support_candidates(), [])
        self.assertEqual(context.get_battle_script(), "demon_pillar")

    def test_failure_leaves_no_battle_script_or_support_hint(self):
        from agent.custom import context
        from agent.flow.task_support import TaskSupportConfig, TaskSupportStore

        # 预先放入上一次残留状态，失败时应被清空且不再写入
        context.set_task_support_candidates([{"servant": "旧"}])
        context.set_battle_script("demon_pillar")
        self.assertFalse(self._run_action(ok=False, support_cfg=TaskSupportConfig(servant="摩根")))
        self.assertEqual(context.take_task_support_candidates(), [])
        self.assertEqual(context.get_battle_script(), "")

    def test_battle_script_context_set_get_clear(self):
        from agent.custom import context

        context.set_battle_script("demon_pillar")
        self.assertEqual(context.get_battle_script(), "demon_pillar")
        context.clear_battle_script()
        self.assertEqual(context.get_battle_script(), "")
        self.assertEqual(context.take_task_support_candidates(), [])


if __name__ == "__main__":
    unittest.main()