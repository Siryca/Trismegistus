"""智能通关阶段一：数据模型、离线仿真、多策略规划与桥接测试。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.smart import (  # noqa: E402
    BattleSimulator,
    CraftEssenceSpec,
    Effect,
    EnemySpec,
    PartyMember,
    QuestSpec,
    ServantProfile,
    SimulationError,
    SkillSpec,
    SmartAction,
    SmartCard,
    SmartScenario,
    Strategy,
    WaveSpec,
    candidate_to_battle_actions,
    format_report,
    plan_candidates,
)
from agent.battle.hand import CardColor  # noqa: E402


def _servant(
    servant_id: int = 1,
    name: str = "测试从者",
    atk: float = 10000,
    hp: float = 10000,
    cards: tuple[str, ...] = ("buster",) * 5,
    skills: tuple[SkillSpec, ...] = (),
    *,
    np_type: str = "single",
    np_base: float = 300,
    np_growth: float = 50,
    np_gain: float = 20,
) -> ServantProfile:
    return ServantProfile(
        id=servant_id,
        name=name,
        atk=atk,
        hp=hp,
        cards=tuple(CardColor(c) for c in cards),
        np_type=np_type,
        np_multiplier_base=np_base,
        np_multiplier_growth=np_growth,
        np_gain_per_card=np_gain,
        skills=skills,
    )


def _scenario(
    party: tuple[PartyMember, ...],
    waves: tuple[WaveSpec, ...],
    *,
    max_turns: int = 2,
    hands: tuple[tuple[SmartCard, ...], ...] = (),
    seed: int = 1,
) -> SmartScenario:
    return SmartScenario(
        name="测试场景",
        party=party,
        quest=QuestSpec(name="测试关卡", waves=waves),
        max_turns=max_turns,
        seed=seed,
        hands=hands,
    )


def _buster_hand(count: int = 5, owner: int = 1) -> tuple[SmartCard, ...]:
    return tuple(
        SmartCard(slot=i, owner_slot=owner, color=CardColor.BUSTER)
        for i in range(count)
    )


class TestSmartModels(unittest.TestCase):
    def test_sample_scenario_json_roundtrip_and_validation(self):
        raw = json.loads(
            (ROOT / "assets" / "smart" / "sample_scenario.json").read_text(
                encoding="utf-8"
            )
        )
        scenario = SmartScenario.from_dict(raw)
        self.assertEqual(len(scenario.party), 3)
        self.assertEqual(len(scenario.quest.waves), 2)
        roundtrip = SmartScenario.from_dict(scenario.to_dict())
        self.assertEqual(roundtrip.name, scenario.name)
        self.assertEqual(roundtrip.max_turns, scenario.max_turns)
        hand = scenario.hand_for_turn(1)
        self.assertEqual(len(hand), 5)
        self.assertEqual([c.slot for c in hand], [0, 1, 2, 3, 4])
        # 同 seed 同回合必须可复现
        self.assertEqual(
            [c.to_dict() for c in scenario.hand_for_turn(2)],
            [c.to_dict() for c in scenario.hand_for_turn(2)],
        )

    def test_invalid_scenarios_are_rejected(self):
        servant = _servant()
        with self.assertRaises(ValueError):
            SmartScenario(
                name="bad",
                party=(),
                quest=QuestSpec(name="q", waves=(WaveSpec(enemies=(EnemySpec(1, "e", 100),)),)),
            ).validate()
        with self.assertRaises(ValueError):
            SmartScenario(
                name="bad",
                party=(PartyMember(slot=1, servant=servant),),
                quest=QuestSpec(name="q", waves=()),
            ).validate()
        with self.assertRaises(ValueError):
            SmartScenario(
                name="bad",
                party=(PartyMember(slot=1, servant=_servant(cards=("buster",) * 4)),),
                quest=QuestSpec(
                    name="q",
                    waves=(WaveSpec(enemies=(EnemySpec(1, "e", 100),)),),
                ),
            ).validate()

    def test_effect_skill_level_scaling_and_colors(self):
        effect = Effect(kind="atk_up", value=20, per_level=1, duration=2)
        self.assertEqual(effect.value_at(1), 20)
        self.assertEqual(effect.value_at(10), 29)
        self.assertEqual(effect.value_at(1), 20, "等级低于 1 时按 1 级")
        self.assertEqual(
            Effect.from_dict({"kind": "card_up", "value": 15, "card": "红"}).card,
            CardColor.BUSTER,
        )
        with self.assertRaises(ValueError):
            Effect.from_dict({"kind": "atk_up", "value": 10, "card": "无此颜色"})


class TestBattleSimulator(unittest.TestCase):
    def test_card_damage_card_color_first_bonus_and_positions(self):
        servant = PartyMember(slot=1, servant=_servant())
        sim = BattleSimulator(
            _scenario((servant,), (WaveSpec(enemies=(EnemySpec(1, "木桩", 1_000_000),)),))
        )
        state = sim.initial_state()
        enemy = state.enemies[0]
        s = state.servant(1)
        assert s is not None
        # Buster 首卡加成 + 卡位补正（1.0 / 1.1 / 1.2）
        d0 = sim.card_damage(s, CardColor.BUSTER, 0, CardColor.BUSTER, enemy)
        d1 = sim.card_damage(s, CardColor.BUSTER, 1, CardColor.BUSTER, enemy)
        d2 = sim.card_damage(s, CardColor.BUSTER, 2, CardColor.BUSTER, enemy)
        self.assertAlmostEqual(d0, 20000.0, places=3)
        self.assertAlmostEqual(d1, 22000.0, places=3)
        self.assertAlmostEqual(d2, 24000.0, places=3)
        # 首卡不是 Buster 时没有 +0.5 首卡加成
        arts_first = sim.card_damage(s, CardColor.BUSTER, 0, CardColor.ARTS, enemy)
        self.assertAlmostEqual(arts_first, 15000.0, places=3)
        # 最低伤害口径是独立仿真器（0.9 倍）
        low_sim = BattleSimulator(
            _scenario((servant,), (WaveSpec(enemies=(EnemySpec(1, "木桩", 1_000_000),)),)),
            damage_scale=0.9,
        )
        low_state = low_sim.initial_state()
        self.assertAlmostEqual(
            low_sim.card_damage(
                low_state.servant(1), CardColor.BUSTER, 0, CardColor.BUSTER, low_state.enemies[0]
            ),
            18000.0,
            places=3,
        )

    def test_skills_buffs_def_down_and_cooldown(self):
        skills = (
            SkillSpec(
                index=1,
                cooldown=2,
                target="self",
                effects=(Effect("atk_up", 20, per_level=1, duration=1),),
            ),
            SkillSpec(
                index=2,
                cooldown=2,
                target="self",
                effects=(Effect("card_up", 20, duration=1, card=CardColor.ARTS),),
            ),
        )
        servant = PartyMember(slot=1, servant=_servant(skills=skills), skill_levels=(10, 1, 1))
        sim = BattleSimulator(
            _scenario((servant,), (WaveSpec(enemies=(EnemySpec(1, "木桩", 1_000_000),)),))
        )
        state = sim.initial_state()
        s = state.servant(1)
        enemy = state.enemies[0]
        assert s is not None
        base_buster = sim.card_damage(s, CardColor.BUSTER, 0, CardColor.BUSTER, enemy)
        sim.apply_skill(state, sim.available_skills(state)[0])
        # 10 级技能：20 + 1×9 = 29%
        self.assertAlmostEqual(
            sim.card_damage(s, CardColor.BUSTER, 0, CardColor.BUSTER, enemy),
            base_buster * 1.29,
            places=3,
        )
        # 技能进入冷却后不可再次使用
        self.assertEqual(s.cooldowns[0], 2)
        self.assertNotIn((1, 1), [(u.slot, u.index) for u in sim.available_skills(state)])
        # 2 技能只加蓝卡性能
        sim.apply_skill(state, type(sim.available_skills(state)[0])(slot=1, index=2))
        buster = sim.card_damage(s, CardColor.BUSTER, 0, CardColor.BUSTER, enemy)
        arts = sim.card_damage(s, CardColor.ARTS, 0, CardColor.ARTS, enemy)
        self.assertAlmostEqual(buster, base_buster * 1.29, places=3)
        self.assertGreater(arts, 10000.0 * 1.29)

        # 敌方降防
        debuff_skill = SkillSpec(
            index=3,
            cooldown=2,
            target="all_enemies",
            effects=(Effect("def_down", 20, duration=1),),
        )
        servant2 = PartyMember(slot=1, servant=_servant(skills=(debuff_skill,)))
        sim2 = BattleSimulator(
            _scenario((servant2,), (WaveSpec(enemies=(EnemySpec(1, "木桩", 1_000_000),)),))
        )
        st2 = sim2.initial_state()
        before = sim2.card_damage(
            st2.servant(1), CardColor.BUSTER, 0, CardColor.BUSTER, st2.enemies[0]
        )
        sim2.apply_skill(st2, type(sim2.available_skills(st2)[0])(slot=1, index=3))
        after = sim2.card_damage(
            st2.servant(1), CardColor.BUSTER, 0, CardColor.BUSTER, st2.enemies[0]
        )
        self.assertAlmostEqual(after, before * 1.2, places=3)

    def test_ce_np_charge_np_level_and_assist_rejection(self):
        ce = CraftEssenceSpec(id=1, name="初始NP", effects=(Effect("np_charge", 50),))
        member = PartyMember(slot=1, servant=_servant(np_base=300, np_growth=50), np_level=2, ce=ce)
        sim = BattleSimulator(
            _scenario((member,), (WaveSpec(enemies=(EnemySpec(1, "木桩", 5_000_000),)),))
        )
        state = sim.initial_state()
        s = state.servant(1)
        assert s is not None
        self.assertAlmostEqual(s.np, 50.0)
        self.assertFalse(sim.can_use_np(state, 1))
        # CE + 一个 50NP 充能技能 → 100NP 可用
        charge = SkillSpec(index=1, cooldown=5, target="self", effects=(Effect("np_charge", 50),))
        member2 = PartyMember(
            slot=1,
            servant=_servant(skills=(charge,), np_base=300, np_growth=50),
            np_level=2,
            ce=ce,
        )
        sim2 = BattleSimulator(
            _scenario((member2,), (WaveSpec(enemies=(EnemySpec(1, "木桩", 5_000_000),)),))
        )
        st2 = sim2.initial_state()
        sim2.apply_skill(st2, sim2.available_skills(st2)[0])
        self.assertAlmostEqual(st2.servant(1).np, 100.0)
        self.assertTrue(sim2.can_use_np(st2, 1))
        self.assertAlmostEqual(st2.servant(1).member.servant.np_multiplier_at(2), 3.5)

        # 辅助宝具即使 100NP 也不能当伤害宝具放
        assist_member = PartyMember(
            slot=1,
            servant=_servant(np_type="assist", np_base=300),
            ce=ce,
        )
        assist_sim = BattleSimulator(
            _scenario((assist_member,), (WaveSpec(enemies=(EnemySpec(1, "木桩", 10000),)),))
        )
        assist_state = assist_sim.initial_state()
        assist_state.servant(1).np = 100
        self.assertFalse(assist_sim.can_use_np(assist_state, 1))

    def test_attack_validation_wave_progress_and_counterattack(self):
        servant = PartyMember(slot=1, servant=_servant(atk=10000, hp=10000))
        hand = _buster_hand()
        scenario = _scenario(
            (servant,),
            (
                WaveSpec(enemies=(EnemySpec(1, "A", 10000, atk=0),)),
                WaveSpec(enemies=(EnemySpec(2, "B", 20000, atk=0),)),
            ),
            max_turns=2,
            hands=(hand, hand),
        )
        sim = BattleSimulator(scenario)
        state = sim.initial_state()
        cards = [
            SmartAction(kind="card", hand_slot=i, owner_slot=1, card_type="buster")
            for i in range(3)
        ]
        # 重复手牌槽位非法
        with self.assertRaises(SimulationError):
            sim.execute_turn(state, [cards[0], cards[0], cards[1]])
        outcome = sim.execute_turn(state, cards)
        self.assertFalse(outcome.win)
        self.assertTrue(outcome.wave_cleared)
        self.assertEqual(state.wave_index, 1)
        self.assertEqual(state.turn, 2)
        self.assertEqual(state.enemies[0].hp, 20000)
        # 第二回合击杀 B → 通关
        outcome2 = sim.execute_turn(state, cards)
        self.assertTrue(outcome2.win)

        # 手牌匹配校验：卡色/归属不匹配、NP 不满均拒绝
        sim2 = BattleSimulator(
            _scenario((servant,), (WaveSpec(enemies=(EnemySpec(1, "木桩", 1_000_000),)),))
        )
        st = sim2.initial_state()
        bad_color = [
            SmartAction(kind="card", hand_slot=i, owner_slot=1, card_type="arts")
            for i in range(3)
        ]
        with self.assertRaises(SimulationError):
            sim2.execute_turn(st, bad_color)
        bad_owner = [
            SmartAction(kind="card", hand_slot=i, owner_slot=2, card_type="buster")
            for i in range(3)
        ]
        with self.assertRaises(SimulationError):
            sim2.execute_turn(st, bad_owner)
        with self.assertRaises(SimulationError):
            sim2.execute_turn(
                st,
                [
                    SmartAction(kind="np", slot=1),
                    SmartAction(kind="card", hand_slot=0, owner_slot=1, card_type="buster"),
                    SmartAction(kind="card", hand_slot=1, owner_slot=1, card_type="buster"),
                ],
            )
        # 技能不能在出卡后执行
        with self.assertRaises(SimulationError):
            sim2.execute_turn(
                st,
                [
                    SmartAction(kind="card", hand_slot=0, owner_slot=1, card_type="buster"),
                    SmartAction(kind="card", hand_slot=1, owner_slot=1, card_type="buster"),
                    SmartAction(kind="skill", slot=1, index=1),
                ],
            )

        # 敌方反击：未击杀敌人时扣减从者 HP 并记录事件
        counter_scenario = _scenario(
            (servant,),
            (WaveSpec(enemies=(EnemySpec(1, "重击手", 1_000_000, atk=5000),)),),
        )
        counter_sim = BattleSimulator(counter_scenario)
        cstate = counter_sim.initial_state()
        out = counter_sim.execute_turn(
            cstate,
            [
                SmartAction(kind="card", hand_slot=0, owner_slot=1, card_type="buster"),
                SmartAction(kind="card", hand_slot=1, owner_slot=1, card_type="buster"),
                SmartAction(kind="card", hand_slot=2, owner_slot=1, card_type="buster"),
            ],
            hand,
        )
        self.assertFalse(out.win)
        self.assertEqual(cstate.servant(1).hp, 5000.0)
        self.assertTrue(any(e.event == "enemy_attack" for e in out.events))

        # 反击致死 → lost（多回合连续挨打）
        st2 = counter_sim.initial_state()
        for _ in range(2):
            if st2.servant(1).alive:
                out2 = counter_sim.execute_turn(
                    st2,
                    [
                        SmartAction(kind="card", hand_slot=0, owner_slot=1, card_type="buster"),
                        SmartAction(kind="card", hand_slot=1, owner_slot=1, card_type="buster"),
                        SmartAction(kind="card", hand_slot=2, owner_slot=1, card_type="buster"),
                    ],
                    hand,
                )
                if out2.lost:
                    break
        self.assertFalse(st2.servant(1).alive)


class TestSmartPlanner(unittest.TestCase):
    def _tradeoff_scenario(self) -> SmartScenario:
        """4 个 +20% 加攻技能：全开可 1T 击杀（7 操作），不开技能 2T（6 操作）。

        敌方 HP=110000：
        - 3 张红卡无 Buff = 10000×(1.5+0.5)×(1+1.1+1.2) = 66000
        - 4 个 +20% 技能叠满 = 66000×1.8 = 118800 ≥ 110000 → 1T
        - 0.9 最低伤害 = 106920 < 110000 → 最稳定必须准备 2T
        """
        skills = (
            SkillSpec(
                index=1,
                cooldown=5,
                target="all_allies",
                effects=(Effect("atk_up", 20, duration=1),),
            ),
            SkillSpec(
                index=2,
                cooldown=5,
                target="all_allies",
                effects=(Effect("atk_up", 20, duration=1),),
            ),
        )
        party = (
            PartyMember(slot=1, servant=_servant(1, "一号", skills=skills)),
            PartyMember(slot=2, servant=_servant(2, "二号", skills=skills)),
        )
        hand = _buster_hand()
        return _scenario(
            party,
            (WaveSpec(enemies=(EnemySpec(1, "110K木桩", 110000),)),),
            max_turns=2,
            hands=(hand, hand),
        )

    def test_planner_produces_multiple_strategy_candidates(self):
        scenario = self._tradeoff_scenario()
        report = plan_candidates(
            scenario,
            beam_width=3,
            skill_breadth=4,
            skill_limit=6,
            expansions_per_path=3,
        )
        self.assertEqual(
            [c.strategy for c in report.candidates],
            [
                Strategy.FASTEST,
                Strategy.STABLE,
                Strategy.FEWEST_TURNS,
                Strategy.LOW_OPS,
                Strategy.BALANCED,
            ],
        )
        by_strategy = {c.strategy: c for c in report.candidates}
        fastest = by_strategy[Strategy.FASTEST]
        self.assertEqual(fastest.metrics.turns, 1)
        self.assertGreaterEqual(fastest.metrics.skill_uses, 4)
        self.assertEqual(fastest.metrics.operations, fastest.metrics.skill_uses + 3)
        self.assertFalse(fastest.metrics.guaranteed_win)

        stable = by_strategy[Strategy.STABLE]
        self.assertTrue(stable.metrics.guaranteed_win)
        self.assertEqual(stable.metrics.turns, 2)

        fewest = by_strategy[Strategy.FEWEST_TURNS]
        self.assertEqual(fewest.metrics.turns, 1)

        low_ops = by_strategy[Strategy.LOW_OPS]
        self.assertEqual(low_ops.metrics.turns, 2)
        self.assertEqual(low_ops.metrics.skill_uses, 0)
        self.assertEqual(low_ops.metrics.operations, 6)
        self.assertLess(
            low_ops.metrics.operations,
            fastest.metrics.operations,
            "低操作候选应比最速候选操作更少",
        )

        # 所有候选都可在正常口径下通关，且 guaranteed_win 与 0.9x 复算一致
        for candidate in report.candidates:
            flat = BattleSimulator(scenario)
            self.assertTrue(flat.simulate(candidate.turns).win)
            low = BattleSimulator(scenario, damage_scale=0.9).simulate(candidate.turns)
            self.assertEqual(candidate.metrics.guaranteed_win, low.win)
            self.assertTrue(candidate.summary_lines())
            self.assertTrue(candidate.title)
            # 桥接到现有 Action：3 张出卡/回合，动作可转换
            converted = candidate_to_battle_actions(candidate)
            self.assertEqual(len(converted), len(candidate.turns))
            for turn, actions in zip(candidate.turns, converted):
                self.assertEqual(len(actions), len(turn.actions))
                for item in actions:
                    self.assertIn(item.kind, {"skill", "np", "card"})

        text = format_report(report)
        self.assertIn("最速方案", text)
        self.assertIn("最稳定方案", text)

    def test_no_plan_returns_warning_instead_of_fake_plan(self):
        party = (PartyMember(slot=1, servant=_servant(atk=10000)),)
        scenario = _scenario(
            party,
            (WaveSpec(enemies=(EnemySpec(1, "超高血量", 10_000_000),)),),
            max_turns=1,
        )
        report = plan_candidates(scenario)
        self.assertEqual(report.candidates, ())
        self.assertTrue(report.warnings)
        self.assertIn("未找到可行方案", format_report(report))

    def test_sample_scenario_plans_and_cli_json(self):
        from tools.smart_plan import main as cli_main

        scenario_path = ROOT / "assets" / "smart" / "sample_scenario.json"
        scenario = SmartScenario.from_dict(
            json.loads(scenario_path.read_text(encoding="utf-8"))
        )
        report = plan_candidates(scenario, strategies=(Strategy.FASTEST, Strategy.STABLE))
        self.assertEqual(len(report.candidates), 2)
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli_main(["--scenario", str(scenario_path), "--json", "--strategy", "fastest"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["scenario"], scenario.name)
        self.assertTrue(payload["candidates"])
        self.assertEqual(payload["candidates"][0]["strategy"], "fastest")

    def test_app_main_smart_plan_cli_without_qt_or_device(self):
        from app.main import _run_smart_plan

        scenario_path = str(ROOT / "assets" / "smart" / "sample_scenario.json")
        out = io.StringIO()
        with redirect_stdout(out):
            code = _run_smart_plan(scenario_path, "fastest,stable", as_json=True)
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(
            [c["strategy"] for c in payload["candidates"]], ["fastest", "stable"]
        )
        with redirect_stdout(io.StringIO()):
            self.assertEqual(_run_smart_plan("不存在的文件.json"), 2)
            self.assertEqual(_run_smart_plan(scenario_path, "unknown"), 2)
        # 窗口化 exe 推荐走 --smart-out 写文件，不依赖 stdout
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "report.json"
            self.assertEqual(
                _run_smart_plan(scenario_path, "low_ops", True, str(out_path)), 0
            )
            payload = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["candidates"][0]["strategy"], "low_ops")


if __name__ == "__main__":
    unittest.main()