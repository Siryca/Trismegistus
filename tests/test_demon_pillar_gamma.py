"""旋涡·剃刀 追忆战 γ（第四个难度）任务固化回归测试。

覆盖：
- 新关卡规格：Lostbelt-No.4 标签识别、旋涡·剃刀标题筛选、γ 难度 OCR（兼容 Y）
  与固定行序换算、向下滚动查找 γ、标签被左边缘裁切时继续平移；
- 固定三回合战斗脚本：回合 1 孔明 2 技 + 攒 NP；回合 2 12 步技能链 + 支援宝具
  与支援红卡；回合 3 所罗门 3 技 + 固定所罗门宝具 + 支援位/1 号位奥尔加玛丽/
  其他指令卡分级（红>蓝>绿）；回合 4 起三红优先；
- 宝具卡选中标签 OCR（10+slot token）与旧任务行为兼容；
- 多魔神柱任务配置独立存储、队列展开、GUI 右栏设置与日志/任务规格接线。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IMAGE_ROOT = ROOT / "assets" / "resource"


def _hand(colors, support=(), owners=None):
    from agent.battle.hand import Card, CardColor, HandState

    owners = owners or {}
    mapping = {"R": CardColor.BUSTER, "G": CardColor.QUICK, "B": CardColor.ARTS}
    return HandState(
        cards=tuple(
            Card(
                slot=i,
                cx=0,
                color=mapping[c],
                is_support=(i in support),
                owner_sid=str(owners.get(i, "")),
            )
            for i, c in enumerate(colors)
        )
    )


def _card_state(hand):
    from agent.battle.perception import BattlePhase, BattleState

    return BattleState(phase=BattlePhase.CARD, hand=hand)


def _skill_state(np_charged=()):
    from agent.battle.perception import BattlePhase, BattleState

    return BattleState(phase=BattlePhase.SKILL, np_charged=tuple(np_charged))


class TestDemonGammaNavigationAndSelection(unittest.TestCase):
    def test_spec_gamma_and_target_title_matching(self):
        from agent.flow.demon_tasks import (
            SPEC_GAMMA,
            resolve_demon_spec,
            spec_for_battle_script,
            spec_for_entry,
        )

        self.assertEqual(SPEC_GAMMA.lostbelt_no, 4)
        self.assertEqual(SPEC_GAMMA.difficulty, "gamma")
        self.assertEqual(SPEC_GAMMA.difficulty_symbol, "γ")
        self.assertTrue(SPEC_GAMMA.title_matches("旋涡·剃刀追忆战Y"))
        self.assertTrue(SPEC_GAMMA.title_matches("旋涡·剃刀追忆战δ"))
        self.assertFalse(SPEC_GAMMA.title_matches("马亚尔·永恒追忆战δ"))
        self.assertEqual(resolve_demon_spec({"quest": "gamma"}), SPEC_GAMMA)
        self.assertEqual(spec_for_entry(SPEC_GAMMA.entry), SPEC_GAMMA)
        self.assertEqual(
            spec_for_battle_script("demon_pillar_gamma"), SPEC_GAMMA
        )
        self.assertEqual(resolve_demon_spec(None).key, "delta")

    def test_classify_gamma_from_y_and_keep_eight_unknown(self):
        import agent.flow.demon_pillar as dp

        self.assertEqual(dp.classify_difficulty_text("旋涡·剃刀追忆战Y"), "gamma")
        self.assertEqual(dp.classify_difficulty_text("追忆战y"), "gamma")
        self.assertEqual(dp.classify_difficulty_text("旋涡·剃刀追忆战δ"), "delta")
        self.assertEqual(dp.classify_difficulty_text("旋涡·剃刀追忆战8"), "unknown")

    def test_find_lostbelt_no4_label_accepts_clipped_ocr_variant(self):
        import agent.flow.demon_pillar as dp

        box = dp.find_lostbelt_label(
            [("Deit-No.4", (0, 390, 129, 21)), ("Lostbelt-No.3", (490, 375, 215, 39))],
            4,
        )
        self.assertEqual(box, (0, 390, 129, 21))
        self.assertIsNone(
            dp.find_lostbelt_label([("Lostbelt-No.14", (0, 390, 129, 21))], 4)
        )
        self.assertIsNone(dp.find_lostbelt_no3_label([("Deit-No.4", (0, 390, 129, 21))]))

    def test_find_target_rows_and_select_gamma(self):
        import agent.flow.demon_pillar as dp
        from agent.flow.demon_tasks import SPEC_GAMMA

        items = [
            ("旋涡·剃刀追忆战ε", (777, 187, 174, 22)),
            ("旋涡·剃刀追忆战δ", (778, 376, 172, 19)),
            ("旋涡·剃刀追忆战Y", (778, 563, 173, 21)),
            ("马亚尔·永恒追忆战δ", (778, 120, 172, 19)),
        ]
        rows = dp.find_target_rows(items, SPEC_GAMMA)
        self.assertEqual(rows, [(777, 187, 174, 22), (778, 376, 172, 19), (778, 563, 173, 21)])

        suffix = {
            "gamma_panel": {187: "追忆战ε", 376: "追忆战δ", 563: "追忆战Y"},
        }

        def ocr(frame, roi):
            if roi == dp.ROI_QUEST_PANEL:
                return items
            if roi == dp.ROI_AP_READOUT:
                return [("行动力 168/140", (179, 660, 130, 26))]
            for y, text in suffix["gamma_panel"].items():
                # 尾部 ROI 的 y 大约覆盖标题框上下，按标题框 y 区分
                if roi[1] <= y + 30 and roi[1] + roi[3] >= y:
                    return [(text, (roi[0], y, roi[2], 20))]
            return []

        clicks: list[tuple[int, int]] = []
        sel = dp.SelectDemonQuest(
            lambda: "gamma_panel",
            lambda x, y: clicks.append((x, y)) or True,
            ocr,
            sleep=lambda _s: None,
            spec=SPEC_GAMMA,
        )
        result = sel.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.row_box, (778, 563, 173, 21))
        self.assertEqual(clicks, [dp.row_click_point((778, 563, 173, 21))])
        self.assertTrue(any("γ" in line for line in result.trace))

    def test_gamma_uses_neighbor_row_when_suffix_missing(self):
        import agent.flow.demon_pillar as dp
        from agent.flow.demon_tasks import SPEC_GAMMA

        rows = [(778, 187, 174, 22), (778, 376, 172, 19), (778, 563, 173, 21)]

        def ocr(_frame, roi):
            y = (roi[1] + roi[3] // 2)
            if 180 <= y <= 230:
                return [("追忆战E", (roi[0], 187, roi[2], 20))]
            if 360 <= y <= 420:
                return [("追忆战δ", (roi[0], 376, roi[2], 20))]
            if 540 <= y <= 610:
                return [("", (roi[0], 563, roi[2], 20))]
            return []

        box, basis = dp.choose_target_row(ocr, "f", rows, target="gamma")
        self.assertEqual(box, rows[2])
        self.assertIn("δ 的下一行", basis)

    def test_gamma_scrolls_down_when_gamma_not_visible(self):
        import agent.flow.demon_pillar as dp
        from agent.flow.demon_tasks import SPEC_GAMMA

        frames = {
            "top": [
                ("旋涡·剃刀追忆战", (778, 187, 174, 22)),
                ("旋涡·剃刀追忆战", (778, 376, 172, 19)),
            ],
            "bottom": [
                ("旋涡·剃刀追忆战", (778, 187, 174, 22)),
                ("旋涡·剃刀追忆战", (778, 376, 172, 19)),
                ("旋涡·剃刀追忆战Y", (778, 563, 173, 21)),
            ],
        }
        suffix = {
            "top": {187: "追忆战E", 376: "追忆战δ"},
            "bottom": {187: "追忆战E", 376: "追忆战δ", 563: "追忆战Y"},
        }
        state = {"frame": "top"}
        swipes: list[tuple] = []
        clicks: list[tuple[int, int]] = []

        def ocr(frame, roi):
            if roi == dp.ROI_QUEST_PANEL:
                return frames[frame]
            if roi == dp.ROI_AP_READOUT:
                return [("行动力 100/140", (179, 660, 130, 26))]
            center_y = roi[1] + roi[3] // 2
            for y, text in suffix[frame].items():
                if abs(center_y - y) < 60:
                    return [(text, (roi[0], y, roi[2], 20))]
            return []

        def swipe(x1, y1, x2, y2, duration=400):
            swipes.append((x1, y1, x2, y2, duration))
            state["frame"] = "bottom"
            return True

        sel = dp.SelectDemonQuest(
            lambda: state["frame"],
            lambda x, y: clicks.append((x, y)) or True,
            ocr,
            sleep=lambda _s: None,
            swipe=swipe,
            spec=SPEC_GAMMA,
        )
        result = sel.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(swipes, [dp.PANEL_SCROLL_DOWN])
        self.assertEqual(result.row_box, (778, 563, 173, 21))

    def test_goto_lostbelt_no4_pans_until_label_not_clipped(self):
        import agent.flow.demon_pillar as dp
        from agent.flow.demon_tasks import SPEC_GAMMA

        state = {"frame": "map", "swipes": 0}
        swipes: list[tuple] = []
        clicks: list[tuple[int, int]] = []

        class _Miss:
            matched = False
            center = (0, 0)
            score = 0.0

        class _Lib:
            def match(self, frame, tpl, roi=None):
                return _Miss()

        def swipe(x1, y1, x2, y2, duration=400):
            swipes.append((x1, y1, x2, y2, duration))
            state["swipes"] += 1
            return True

        def click(x, y):
            clicks.append((x, y))
            state["frame"] = "panel"
            return True

        panel_items = [
            ("旋涡·剃刀追忆战ε", (777, 187, 174, 22)),
            ("旋涡·剃刀追忆战δ", (778, 376, 172, 19)),
            ("旋涡·剃刀追忆战Y", (778, 563, 173, 21)),
        ]

        def ocr(frame, roi):
            if frame == "panel":
                if roi == dp.ROI_QUEST_PANEL:
                    return panel_items
                return []
            if roi == dp.ROI_MAP_TITLE:
                return [("人理诈称天球 马里斯·迦勒底亚斯", (500, 10, 400, 30))]
            if roi == dp.ROI_MAP_AREA:
                if state["swipes"] >= len(dp.PAN_SWIPES) + 1:
                    return [("Lostbelt-No.4", (450, 390, 200, 30))]
                if state["swipes"] >= len(dp.PAN_SWIPES):
                    return [("Deit-No.4", (0, 390, 129, 21))]
                return []
            return []

        nav = dp.GotoDemonPillar(
            lambda: state["frame"],
            click,
            _Lib(),
            ocr,
            swipe=swipe,
            sleep=lambda _s: None,
            spec=SPEC_GAMMA,
        )
        result = nav.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(len(swipes), len(dp.PAN_SWIPES) + 1)
        self.assertEqual(swipes[4], dp.PAN_SWIPES_NO4_EXTRA[0])
        # 不能点击被裁切的 x=0 标签；应在向右平移后点完整标签中心上方晶簇
        self.assertEqual(clicks, [(550, 320)])
        self.assertTrue(any("裁切" in line for line in result.trace))

    def test_gamma_pipeline_and_interface_registered(self):
        from agent.flow.page_gate import TASK_RESTART_NODE
        from agent.flow.demon_tasks import TASK_ENTRY_GAMMA

        gamma = json.loads(
            (IMAGE_ROOT / "base" / "pipeline" / "85_demon_pillar_gamma.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(gamma[TASK_ENTRY_GAMMA]["next"], ["魔神柱γ-续战入口"])
        entry = gamma["魔神柱γ-续战入口"]
        self.assertEqual(entry["action"]["param"]["custom_action"], "demon_run_entry")
        self.assertEqual(
            entry["action"]["param"]["custom_action_param"], {"quest": "gamma"}
        )
        self.assertEqual(
            gamma["魔神柱γ-选关卡"]["action"]["param"]["custom_action_param"],
            {"quest": "gamma"},
        )
        self.assertEqual(gamma["魔神柱γ-选关卡"]["next"], ["助战-选择", "战斗-识别出战从者"])
        self.assertEqual(TASK_RESTART_NODE[TASK_ENTRY_GAMMA], "魔神柱γ-归位")

        data = json.loads((ROOT / "interface.json").read_text(encoding="utf-8"))
        task = next(t for t in data["task"] if t.get("entry") == TASK_ENTRY_GAMMA)
        self.assertEqual(task["name"], "魔神柱战·旋涡γ")
        self.assertTrue(task.get("features"))
        self.assertTrue(any("三回合" in f or "第2回合" in f for f in task["features"]))
        self.assertEqual(data["version"], "0.19.10")


class TestDemonGammaBattleScript(unittest.TestCase):
    def test_turn1_waver_skill2_then_charge_cards(self):
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_gamma_script import DemonPillarGammaBattle

        script = DemonPillarGammaBattle()
        plan = script.decide(_skill_state(), turn=1, context=BattleContext(done_skills=0))
        self.assertEqual(len(plan.actions), 1)
        a = plan.actions[0]
        self.assertEqual((a.kind, a.slot, a.index), ("skill", 2, 2))
        plan2 = script.decide(_skill_state(), turn=1, context=BattleContext(done_skills=1))
        self.assertEqual([x.kind for x in plan2.actions], ["open_cards"])

        hand = _hand(["G", "B", "G", "R", "G"], support={1, 4})
        card_plan = script.decide(_card_state(hand), turn=1, context=BattleContext(done_cards=0))
        self.assertEqual([x.slot for x in card_plan.actions], [1, 4, 0])
        self.assertEqual([x.card_type for x in card_plan.actions], ["arts", "quick", "quick"])

    def test_turn2_exact_12_step_chain_and_open_cards(self):
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_gamma_script import (
            TURN2_STEPS,
            TURN2_STEP_COUNT,
            DemonPillarGammaBattle,
        )

        got = [
            (a.kind, a.slot, a.index, a.target, a.from_, a.to_) for a in TURN2_STEPS
        ]
        self.assertEqual(
            got,
            [
                ("skill", 2, 3, "self", None, None),       # 孔明 3 技能
                ("skill", 2, 1, "slot3", None, None),      # 孔明 1 技能 → 支援奥尔加玛丽
                ("order_change", None, None, None, 2, 4),  # 御主换人 2⇄4
                ("skill", 3, 3, "self", None, None),       # 支援奥尔加玛丽 3 技能
                ("skill", 3, 2, "self", None, None),       # 支援奥尔加玛丽 2 技能
                ("skill", 2, 1, "self", None, None),       # 所罗门 1 技能
                ("skill", 2, 2, "self", None, None),       # 所罗门 2 技能
                ("skill", 1, 2, "self", None, None),       # 1 号位奥尔加玛丽 2 技能
                ("skill", 1, 3, "self", None, None),       # 1 号位奥尔加玛丽 3 技能
                ("skill", 1, 1, "self", None, None),       # 1 号位奥尔加玛丽 1 技能
                ("skill", 3, 1, "self", None, None),       # 支援奥尔加玛丽 1 技能
                ("master_skill", None, 1, None, None, None),  # 御主技能 1
            ],
        )
        self.assertEqual(TURN2_STEP_COUNT, 12)
        self.assertGreaterEqual(TURN2_STEPS[1].delay_s, 3.0)

        script = DemonPillarGammaBattle()
        state = _skill_state(np_charged=())  # 固定链不依赖 NP 读数
        for done in range(TURN2_STEP_COUNT):
            plan = script.decide(state, turn=2, context=BattleContext(done_skills=done))
            self.assertEqual(plan.actions, (TURN2_STEPS[done],), f"第 {done + 1} 步")
        end = script.decide(
            state, turn=2, context=BattleContext(done_skills=TURN2_STEP_COUNT)
        )
        self.assertEqual([x.kind for x in end.actions], ["open_cards"])

    def test_turn2_np_plus_two_support_buster_cards(self):
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_gamma_script import DemonPillarGammaBattle

        script = DemonPillarGammaBattle()
        # 支援卡：slot1=红、slot3=蓝、slot4=红；外加非支援卡 slot0/2
        hand = _hand(["G", "R", "G", "B", "R"], support={1, 3, 4})
        state = _card_state(hand)
        state.np_charged = (3,)
        plan = script.decide(
            state,
            turn=2,
            context=BattleContext(done_cards=0),
        )
        self.assertEqual([a.kind for a in plan.actions], ["np", "card", "card"])
        self.assertEqual(plan.actions[0].slot, 3)
        self.assertEqual([a.slot for a in plan.actions[1:]], [1, 4], "应选两张支援红卡")

        # NP 未满/读不到：不盲点宝具，仍选 3 张支援指令卡（红>蓝>绿）
        hand2 = _hand(["G", "R", "G", "B", "R"], support={1, 3, 4})
        state = _card_state(hand2)
        state.np_charged = ()
        plan2 = script.decide(state, turn=2, context=BattleContext(done_cards=0))
        self.assertEqual([a.kind for a in plan2.actions], ["card", "card", "card"])
        self.assertEqual([a.slot for a in plan2.actions], [1, 4, 3])

    def test_turn3_solomon_skill3_and_fixed_solomon_np_plus_support_cards(self):
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_gamma_script import DemonPillarGammaBattle

        script = DemonPillarGammaBattle()
        plan = script.decide(_skill_state(), turn=3, context=BattleContext(done_skills=0))
        a = plan.actions[0]
        self.assertEqual((a.kind, a.slot, a.index), ("skill", 2, 3))
        plan_end = script.decide(
            _skill_state(), turn=3, context=BattleContext(done_skills=1)
        )
        self.assertEqual([x.kind for x in plan_end.actions], ["open_cards"])

        hand = _hand(
            ["G", "B", "G", "G", "R"],
            support={1, 4},
            owners={0: "4000100", 2: "2801200", 3: "2801200"},
        )
        state = _card_state(hand)
        state.np_charged = (2,)
        card_plan = script.decide(state, turn=3, context=BattleContext(done_cards=0))
        self.assertEqual([x.kind for x in card_plan.actions], ["np", "card", "card"])
        self.assertEqual(
            card_plan.actions[0].slot, 2, "第三回合固定使用所罗门（2号位）宝具卡"
        )
        self.assertEqual(
            [x.slot for x in card_plan.actions[1:]], [4, 1], "支援红卡 > 支援蓝卡"
        )

    def test_turn3_support_np_never_selected_even_when_charged(self):
        """支援位宝具满槽也不选；只固定使用所罗门宝具，未满则直接补 3 张指令卡。"""
        from agent.battle.demon_pillar_gamma_script import build_turn3_actions

        hand = _hand(
            ["G", "B", "G", "G", "R"],
            support={1, 4},
            owners={0: "4000100", 2: "2801200", 3: "2801200"},
        )
        actions = build_turn3_actions(hand, (1, 3))
        self.assertEqual(
            [(a.kind, a.slot) for a in actions],
            [("card", 4), ("card", 1), ("card", 0)],
            "支援位宝具(3)/一号位宝具(1)都不选；支援红 > 支援蓝 > 1号位奥尔加玛丽绿",
        )

    def test_turn3_card_priority_full_order(self):
        """所罗门宝具 > 支援位三色卡 > 一号位奥尔加玛丽三色卡 > 其他指令卡。"""
        from agent.battle.demon_pillar_gamma_script import (
            PLAYER_OLGA_SID,
            build_turn3_actions,
        )

        # 五张牌同时覆盖三个归属层级 + 不同卡色：支援绿卡最优先，其次 1 号位
        # 红/蓝卡；所罗门红卡虽然也是红卡，但归属层级在最后。
        hand = _hand(
            ["R", "B", "G", "R", "G"],
            support={2},
            owners={
                0: "2801200",
                1: PLAYER_OLGA_SID,
                3: PLAYER_OLGA_SID,
                4: "2801200",
            },
        )
        # 所罗门宝具占 1 个位置：剩余 2 张 = 支援绿 > 1号位红
        actions = build_turn3_actions(hand, (2,))
        self.assertEqual(
            [(a.kind, a.slot) for a in actions],
            [("np", 2), ("card", 2), ("card", 3)],
            "所罗门宝具 > 支援绿卡 > 1号位红卡；1号位蓝卡与所罗门红卡让位",
        )
        # 无宝具时取 3 张：支援绿 > 1号位红 > 1号位蓝（仍压过其他红卡）
        actions_no_np = build_turn3_actions(hand, ())
        self.assertEqual(
            [(a.kind, a.slot) for a in actions_no_np],
            [("card", 2), ("card", 3), ("card", 1)],
            "支援位 > 一号位（红>蓝）> 其他（所罗门红卡）",
        )

    def test_turn3_support_cards_buster_over_arts_over_quick_over_player_olga(self):
        from agent.battle.demon_pillar_gamma_script import build_turn3_actions

        # 3 张支援卡（绿/蓝/红）+ 2 张一号位奥尔加玛丽红卡：先按红>蓝>绿
        # 取满 3 张支援卡，即使 1 号位红卡颜色更优也不能插队。
        hand = _hand(
            ["G", "B", "R", "R", "R"],
            support={0, 1, 2},
            owners={3: "4000100", 4: "4000100"},
        )
        actions = build_turn3_actions(hand, ())
        self.assertEqual(
            [a.slot for a in actions], [2, 1, 0],
            "支援红 > 支援蓝 > 支援绿，优先于 1 号位红卡",
        )

    def test_turn3_player_olga_red_blue_green_beats_other_cards(self):
        from agent.battle.demon_pillar_gamma_script import build_turn3_actions

        # 1 号位奥尔加玛丽绿/蓝/红三色齐全，混有两张所罗门红/蓝卡：
        # 1 号位三色卡全部排在其他指令卡之前，并在层级内按红>蓝>绿排序。
        hand = _hand(
            ["R", "G", "B", "R", "B"],
            support=(),
            owners={
                0: "2801200",
                1: "4000100",
                2: "4000100",
                3: "4000100",
                4: "2801200",
            },
        )
        # 无宝具占位时三张 1 号位卡全部入选，红 > 蓝 > 绿
        actions = build_turn3_actions(hand, ())
        self.assertEqual(
            [(a.kind, a.slot) for a in actions],
            [("card", 3), ("card", 2), ("card", 1)],
            "1号位红 > 1号位蓝 > 1号位绿（均优先于所罗门红/蓝卡）",
        )
        # 有宝具占位时只取 2 张：1 号位红 > 1 号位蓝，1 号位绿让位
        actions_np = build_turn3_actions(hand, (2,))
        self.assertEqual(
            [(a.kind, a.slot) for a in actions_np],
            [("np", 2), ("card", 3), ("card", 2)],
            "所罗门宝具 + 1号位红 > 1号位蓝",
        )

    def test_turn3_unknown_owner_falls_back_to_other_by_color(self):
        from agent.battle.demon_pillar_gamma_script import build_turn3_actions

        # 归属识别失败（owner_sid 为空）时不猜 1 号位，按「其他」内部
        # 红>蓝>绿排序；支援卡仍凭 +助战 标签优先。
        hand = _hand(["R", "B", "G", "G", "R"], support={4})
        actions = build_turn3_actions(hand, ())
        self.assertEqual(
            [(a.kind, a.slot) for a in actions],
            [("card", 4), ("card", 0), ("card", 1)],
            "支援红 > 其他红 > 其他蓝",
        )

    def test_turn3_decide_uses_solomon_np_and_owner_priority(self):
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_gamma_script import DemonPillarGammaBattle

        hand = _hand(
            ["R", "B", "G", "R", "G"],
            support={2},
            owners={0: "2801200", 1: "4000100", 3: "4000100", 4: "2801200"},
        )
        script = DemonPillarGammaBattle()
        state = _card_state(hand)
        state.np_charged = (2,)
        plan = script.decide(state, turn=3, context=BattleContext(done_cards=0))
        self.assertEqual(
            [(a.kind, a.slot) for a in plan.actions],
            [("np", 2), ("card", 2), ("card", 3)],
            "所罗门宝具 + 支援绿卡 + 一号位红卡",
        )
        self.assertIn("所罗门宝具", plan.note)

    def test_turn4_cleanup_prefers_three_busters_then_fallback(self):
        from agent.battle.demon_pillar_script import select_burst_slots
        from agent.battle.decider import BattleContext
        from agent.battle.demon_pillar_gamma_script import (
            DemonPillarGammaBattle,
            select_cleanup_slots,
        )

        # 3 张非支援红卡 + 支援绿蓝：仍优先三红（用户：三红卡 > 其他）
        hand = _hand(["R", "G", "R", "B", "R"], support={1, 3})
        self.assertEqual(select_cleanup_slots(hand), [0, 2, 4])

        # 红卡不足 3 张：回退旧 select_burst_slots
        hand2 = _hand(["R", "G", "B", "R", "G"], support={0, 3})
        self.assertEqual(select_cleanup_slots(hand2), select_burst_slots(hand2))

        script = DemonPillarGammaBattle()
        plan = script.decide(_skill_state(), turn=4, context=BattleContext(done_skills=0))
        self.assertEqual([x.kind for x in plan.actions], ["open_cards"])
        card_plan = script.decide(
            _card_state(hand), turn=4, context=BattleContext(done_cards=0)
        )
        self.assertEqual([x.slot for x in card_plan.actions], [0, 2, 4])


class TestSelectedNpCardSafety(unittest.TestCase):
    def test_selected_card_slots_recognizes_top_np_label_as_10_plus_slot(self):
        from agent.battle.hand import (
            CARD_SELECTED_OCR_ROI,
            NP_SELECTED_OCR_ROI,
            selected_card_slots,
        )

        class Ocr:
            def with_frame(self, frame):
                return self

            def items(self, roi):
                if tuple(roi) == tuple(CARD_SELECTED_OCR_ROI):
                    return [
                        ("行动二", (584, 490, 106, 39)),
                        ("行动三", (1074, 474, 144, 63)),
                    ]
                if tuple(roi) == tuple(NP_SELECTED_OCR_ROI):
                    return [("既行动奶", (761, 180, 187, 69))]
                return []

        # 下排 2 张（slot2/4）+ 上排 3 号位宝具（10+3=13）
        self.assertEqual(selected_card_slots(object(), Ocr()), (2, 4, 13))


class TestDemonGammaConfigQueueAndGui(unittest.TestCase):
    def test_config_store_per_entry_and_describe_label(self):
        from agent.flow.demon_pillar_config import (
            DemonPillarConfig,
            DemonPillarConfigStore,
            TASK_ENTRY,
            TASK_ENTRY_GAMMA,
            is_infinite_for_entry,
            runs_for_entry,
        )

        with tempfile.TemporaryDirectory() as tmp:
            gamma_store = DemonPillarConfigStore(
                Path(tmp) / "gamma.json", entry=TASK_ENTRY_GAMMA
            )
            delta_store = DemonPillarConfigStore(Path(tmp) / "delta.json")
            self.assertEqual(gamma_store.entry, TASK_ENTRY_GAMMA)
            self.assertEqual(delta_store.entry, TASK_ENTRY)
            gamma_store.set(DemonPillarConfig(runs=6, fruit="白银果实", infinite=True))
            delta_store.set(DemonPillarConfig(runs=2))
            self.assertIn("旋涡·剃刀 追忆战 γ", gamma_store.describe())
            self.assertIn("白银果实", gamma_store.describe())
            self.assertEqual(runs_for_entry(TASK_ENTRY_GAMMA, gamma_store), 6)
            self.assertTrue(is_infinite_for_entry(TASK_ENTRY_GAMMA, gamma_store))
            self.assertEqual(runs_for_entry(TASK_ENTRY, delta_store), 2)
            self.assertFalse(is_infinite_for_entry(TASK_ENTRY, delta_store))

    def test_expand_queue_and_infinite_label_support_gamma(self):
        from agent.flow.demon_pillar_config import (
            INFINITE_QUEUE_SUFFIX,
            TASK_ENTRY,
            TASK_ENTRY_GAMMA,
            is_infinite_queue_label,
        )
        from app.client import expand_task_queue

        tasks = [("魔神柱战·旋涡γ", TASK_ENTRY_GAMMA), ("魔神柱战", TASK_ENTRY)]
        out = expand_task_queue(
            tasks,
            demon_configs={
                TASK_ENTRY_GAMMA: (3, False),
                TASK_ENTRY: (2, False),
            },
        )
        self.assertEqual(
            out,
            [
                ("魔神柱战·旋涡γ（第 1/3 次）", TASK_ENTRY_GAMMA),
                ("魔神柱战·旋涡γ（第 2/3 次）", TASK_ENTRY_GAMMA),
                ("魔神柱战·旋涡γ（第 3/3 次）", TASK_ENTRY_GAMMA),
                ("魔神柱战（第 1/2 次）", TASK_ENTRY),
                ("魔神柱战（第 2/2 次）", TASK_ENTRY),
            ],
        )
        out_inf = expand_task_queue(
            tasks,
            demon_configs={TASK_ENTRY_GAMMA: (1, True), TASK_ENTRY: (1, False)},
        )
        self.assertEqual(
            out_inf[0],
            (f"魔神柱战·旋涡γ{INFINITE_QUEUE_SUFFIX}", TASK_ENTRY_GAMMA),
        )
        self.assertTrue(
            is_infinite_queue_label(
                f"魔神柱战·旋涡γ{INFINITE_QUEUE_SUFFIX}", TASK_ENTRY_GAMMA
            )
        )

    def test_task_worker_continuous_next_flag_for_gamma(self):
        from unittest.mock import patch

        import app.window as window
        from agent.flow.demon_tasks import TASK_ENTRY_GAMMA

        seen: list[tuple[str, bool | None]] = []

        class FakeRunner:
            def __init__(self, device, region="cn", on_node=None):
                self.stopping = False

            def prepare(self):
                return True, "ok"

            def run(self, entry, **kwargs):
                seen.append((entry, kwargs.get("continuous_next")))
                return True, "成功"

            def stop(self):
                pass

        with patch.object(window, "AutomationRunner", FakeRunner):
            worker = window.TaskWorker(
                None,
                [
                    ("魔神柱战·旋涡γ（第 1/2 次）", TASK_ENTRY_GAMMA),
                    ("魔神柱战·旋涡γ（第 2/2 次）", TASK_ENTRY_GAMMA),
                ],
                "cn",
            )
            worker.run()
        self.assertEqual(seen, [(TASK_ENTRY_GAMMA, True), (TASK_ENTRY_GAMMA, False)])

    def test_apply_task_support_uses_requested_entry(self):
        from agent.custom import context as actx
        from agent.custom.select_demon_quest import apply_demon_task_support
        from agent.flow.demon_tasks import TASK_ENTRY_GAMMA
        from agent.flow.task_support import TaskSupportConfig, TaskSupportStore

        actx.clear_task_support_candidates()
        cfg = TaskSupportConfig(servant="U-奥尔加玛丽", friend="心随清")
        with mock.patch.object(TaskSupportStore, "load", return_value=cfg) as load:
            apply_demon_task_support(TASK_ENTRY_GAMMA)
        load.assert_called_once_with(TASK_ENTRY_GAMMA)
        self.assertEqual(actx.take_task_support_candidates(), cfg.candidates())
        actx.clear_task_support_candidates()

    def test_task_page_shows_and_saves_gamma_settings_independently(self):
        try:
            from PySide6.QtWidgets import QApplication
        except Exception:  # noqa: BLE001
            self.skipTest("需要 PySide6")
        from agent.flow.daily_config import DailyQuestConfigStore
        from agent.flow.demon_pillar_config import (
            DemonPillarConfigStore,
            TASK_ENTRY,
            TASK_ENTRY_GAMMA,
        )
        from agent.flow.task_support import TaskSupportStore
        from agent.version import APP_VERSION
        from app.client import TaskSpec
        from app.window import TaskPage

        app = QApplication.instance() or QApplication([])  # noqa: F841
        with tempfile.TemporaryDirectory() as tmp:
            page = TaskPage()
            page._daily_store = DailyQuestConfigStore(Path(tmp) / "daily.json")
            page._demon_store = DemonPillarConfigStore(Path(tmp) / "delta.json")
            page._demon_gamma_store = DemonPillarConfigStore(
                Path(tmp) / "gamma.json", entry=TASK_ENTRY_GAMMA
            )
            page._support_store = TaskSupportStore(Path(tmp) / "support.json")
            page.load(
                [
                    TaskSpec(name="魔神柱战", label="魔神柱战", entry=TASK_ENTRY),
                    TaskSpec(
                        name="魔神柱战·旋涡γ",
                        label="魔神柱战·旋涡γ",
                        entry=TASK_ENTRY_GAMMA,
                    ),
                ]
            )
            page.list.clearSelection()
            page.list.item(1).setSelected(True)
            self.assertFalse(page._demon_box.isHidden())
            self.assertFalse(page._demon_support_box.isHidden())
            page._demon_runs.setValue(4)
            idx = page._demon_fruit.findData("白银果实")
            page._demon_fruit.setCurrentIndex(idx)
            saved_gamma = DemonPillarConfigStore(
                Path(tmp) / "gamma.json", entry=TASK_ENTRY_GAMMA
            ).load()
            saved_delta = DemonPillarConfigStore(Path(tmp) / "delta.json").load()
            self.assertEqual(saved_gamma.runs, 4)
            self.assertEqual(saved_gamma.fruit, "白银果实")
            self.assertEqual(saved_delta.runs, 1, "旧 δ 任务配置不应被 γ 修改")
            self.assertEqual(page.demon_config(TASK_ENTRY_GAMMA), (4, False))
            self.assertEqual(page.demon_config(TASK_ENTRY), (1, False))
            self.assertIn("旋涡·剃刀 追忆战 γ", page._demon_status.text())
            # 切回旧任务：回填它自己的配置（初始默认），不串用 γ 的设置
            page.list.clearSelection()
            page.list.item(0).setSelected(True)
            self.assertEqual(page._demon_runs.value(), 1)
            self.assertEqual(page._demon_fruit.currentData(), "黄金果实")
            self.assertEqual(APP_VERSION, "0.19.10")


if __name__ == "__main__":
    unittest.main()