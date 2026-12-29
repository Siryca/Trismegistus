"""智能通关实机执行适配器测试（阶段 3A）。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.battle.hand import Card, CardColor, HandState  # noqa: E402
from agent.battle.perception import BattlePhase, BattleState
from agent.battle.skills import SkillState
from agent.smart import SmartScenario, Strategy
from agent.smart.config import SmartBattleSelectionStore
from agent.smart.live import SmartAdaptiveBattle, map_live_hand
from agent.smart.search import choose_attacks_for_hand
from agent.smart.simulator import BattleSimulator

SAMPLE = ROOT / "assets" / "smart" / "sample_scenario.json"


def _load_sample() -> SmartScenario:
    return SmartScenario.from_dict(json.loads(SAMPLE.read_text(encoding="utf-8")))


def _live_skills(all_available: bool = True) -> tuple[SkillState, ...]:
    return tuple(
        SkillState(servant_slot=slot, index=index, available=all_available)
        for slot in (1, 2, 3)
        for index in (1, 2, 3)
    )


def _hand_cards() -> tuple[Card, ...]:
    # 5 张卡：1 号位玩家奥尔加玛丽、2 号位所罗门、3 号位助战奥尔加玛丽
    owners = ("4000100", "2801200", "4000100", "2801200", "4000100")
    supports = (False, False, True, False, True)
    colors = (
        CardColor.BUSTER,
        CardColor.ARTS,
        CardColor.BUSTER,
        CardColor.ARTS,
        CardColor.QUICK,
    )
    return tuple(
        Card(
            slot=slot,
            cx=100 + slot * 200,
            color=colors[slot],
            is_support=supports[slot],
            owner_sid=owners[slot],
        )
        for slot in range(5)
    )


class TestLiveHandMapping(unittest.TestCase):
    def test_maps_player_and_support_duplicate_servant_by_flag(self) -> None:
        scenario = _load_sample()
        mapped = map_live_hand(HandState(cards=_hand_cards()), scenario)
        self.assertIsNotNone(mapped)
        by_slot = {card.slot: card for card in mapped or ()}
        self.assertEqual(by_slot[0].owner_slot, 1)
        self.assertEqual(by_slot[1].owner_slot, 2)
        self.assertEqual(by_slot[2].owner_slot, 3)  # 助战位
        self.assertEqual(by_slot[4].owner_slot, 3)

    def test_missing_owner_or_unknown_color_fails_closed(self) -> None:
        scenario = _load_sample()
        cards = list(_hand_cards())
        cards[1] = Card(slot=1, cx=300, color=CardColor.ARTS, owner_sid="")
        self.assertIsNone(map_live_hand(HandState(cards=tuple(cards)), scenario))
        cards = list(_hand_cards())
        cards[2] = Card(
            slot=2,
            cx=500,
            color=CardColor.UNKNOWN,
            is_support=True,
            owner_sid="4000100",
        )
        self.assertIsNone(map_live_hand(HandState(cards=tuple(cards)), scenario))

    def test_duplicate_same_identity_without_support_disambiguation_fails(self) -> None:
        scenario = _load_sample()
        # 助战卡指向 3 号位，但编队两个同名从者都不带 is_support 标记时拒绝猜测。
        party = tuple(
            member.__class__(
                slot=member.slot,
                servant=member.servant,
                skill_levels=member.skill_levels,
                np_level=member.np_level,
                ce=member.ce,
                is_support=False,
            )
            for member in scenario.party
        )
        raw = scenario.to_dict()
        raw["party"] = [m.to_dict() for m in party]
        ambiguous = SmartScenario.from_dict(raw)
        self.assertIsNone(map_live_hand(HandState(cards=_hand_cards()), ambiguous))


class TestSmartAdaptiveBattle(unittest.TestCase):
    def test_skill_plan_follows_offline_actions_and_then_adapts_cards(self) -> None:
        scenario = _load_sample()
        battle = SmartAdaptiveBattle(scenario, Strategy.BALANCED)
        self.assertFalse(battle.fallback_reason)
        offline = battle._offline  # type: ignore[attr-defined]
        self.assertIsNotNone(offline)
        planned_skills = [
            action
            for action in offline.turns[0].actions
            if action.kind == "skill"
        ]
        self.assertTrue(planned_skills, "示例场景均衡方案第一回合应含技能")

        skill_state = BattleState(
            phase=BattlePhase.SKILL,
            skills=_live_skills(),
            np_charged=(),
        )
        for done, expected in enumerate(planned_skills):
            plan = battle.decide(
                skill_state,
                turn=1,
                context=SimpleNamespace(done_skills=done, done_cards=0),
            )
            self.assertEqual(len(plan.actions), 1)
            self.assertEqual(plan.actions[0].kind, "skill")
            self.assertEqual(plan.actions[0].slot, expected.slot)
            self.assertEqual(plan.actions[0].index, expected.index)
        plan = battle.decide(
            skill_state,
            turn=1,
            context=SimpleNamespace(done_skills=len(planned_skills), done_cards=0),
        )
        self.assertEqual([a.kind for a in plan.actions], ["open_cards"])

        card_state = BattleState(
            phase=BattlePhase.CARD,
            hand=HandState(cards=_hand_cards()),
            np_charged=(),
        )
        # 用与示例场景固定手牌不同的真实手牌：应实时按活体手牌重选出卡。
        selected = []
        for done in range(3):
            plan = battle.decide(
                card_state,
                turn=1,
                context=SimpleNamespace(done_skills=len(planned_skills), done_cards=done),
            )
            self.assertEqual(len(plan.actions), 1)
            action = plan.actions[0]
            self.assertEqual(action.kind, "card")
            selected.append(action)
        self.assertEqual(len({int(a.slot or 0) for a in selected}), 3)
        live_colors = {card.slot: card.color.value for card in _hand_cards()}
        for action in selected:
            self.assertEqual(action.card_type, live_colors[int(action.slot or 0)])
        # 重试/回退（done_cards 回 0）应返回同一套动作，不重新随机。
        again = battle.decide(
            card_state,
            turn=1,
            context=SimpleNamespace(done_skills=len(planned_skills), done_cards=0),
        )
        self.assertEqual(again.actions[0].slot, selected[0].slot)
        self.assertEqual(again.actions[0].card_type, selected[0].card_type)

        # 回合推进：进入第 2 回合后内部状态从上一回合出卡结果续接，不触发回退。
        turn2 = battle.decide(
            skill_state,
            turn=2,
            context=SimpleNamespace(done_skills=0, done_cards=0),
        )
        self.assertEqual(battle.prepared_turn, 2)
        self.assertNotIn("通用启发式", battle.fallback_reason)
        self.assertEqual(len(turn2.actions), 1)

    def test_unmapped_live_hand_falls_back_to_generic_decider(self) -> None:
        scenario = _load_sample()
        battle = SmartAdaptiveBattle(scenario, Strategy.BALANCED)
        cards = list(_hand_cards())
        cards[0] = Card(slot=0, cx=100, color=CardColor.BUSTER, owner_sid="")
        card_state = BattleState(
            phase=BattlePhase.CARD,
            hand=HandState(cards=tuple(cards)),
            np_charged=(),
        )
        plan = battle.decide(
            card_state,
            turn=1,
            servant_map={},
            skill_config=None,
            context=SimpleNamespace(done_skills=0, done_cards=0),
        )
        self.assertIn("通用启发式", battle.fallback_reason)
        self.assertIsNotNone(plan)
        # 通用启发式仍能给出合法动作（不会返回空计划卡死）。
        self.assertIsInstance(plan.actions, tuple)

    def test_choose_attacks_for_hand_respects_live_hand(self) -> None:
        scenario = _load_sample()
        sim = BattleSimulator(scenario)
        state = sim.initial_state()
        mapped = map_live_hand(HandState(cards=_hand_cards()), scenario)
        assert mapped is not None
        attacks = choose_attacks_for_hand(sim, state, mapped, Strategy.BALANCED)
        self.assertIsNotNone(attacks)
        assert attacks is not None
        self.assertEqual(len(attacks), 3)
        self.assertTrue(all(a.kind in ("card", "np") for a in attacks))


class TestAutoBattleSmartTeamCheck(unittest.TestCase):
    def test_team_mapping_must_match_scenario_frontline(self) -> None:
        from agent.custom.auto_battle import smart_team_matches

        scenario = _load_sample()
        ok, reason = smart_team_matches(
            scenario, {1: "4000100", 2: "2801200", 3: "4000100"}
        )
        self.assertTrue(ok, reason)
        ok, reason = smart_team_matches(
            scenario, {1: "4000100", 2: "504500", 3: "4000100"}
        )
        self.assertFalse(ok)
        self.assertIn("2 号位", reason)
        ok, reason = smart_team_matches(scenario, {})
        self.assertFalse(ok)
        self.assertIn("缺少实机编队", reason)


class TestSmartBattleSelectionStore(unittest.TestCase):
    def test_selection_roundtrip_and_corrupt_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smart_plan_selected.json"
            store = SmartBattleSelectionStore(path)
            self.assertIsNone(store.load())
            scenario = _load_sample()
            store.save(scenario, Strategy.FASTEST, title="最速方案")
            loaded = store.load()
            self.assertIsNotNone(loaded)
            assert loaded is not None
            loaded_scenario, strategy, title = loaded
            self.assertEqual(strategy, Strategy.FASTEST)
            self.assertEqual(title, "最速方案")
            self.assertEqual(loaded_scenario.name, scenario.name)
            self.assertEqual(len(loaded_scenario.party), len(scenario.party))
            self.assertEqual(loaded_scenario.party[2].is_support, True)

            path.write_text("{bad json", encoding="utf-8")
            self.assertIsNone(store.load())


if __name__ == "__main__":
    unittest.main()