"""战斗感知测试：阶段判定。

用 8 张真实战斗截图（CARD 5 张 / SKILL 3 张）验证两个阶段指示灯无歧义。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MANIFEST = ROOT / "assets" / "resource" / "base" / "templates.json"
IMAGE_ROOT = ROOT / "assets" / "resource"

# (截图相对路径, 期望阶段)
CASES = [
    ("tests/fixtures/captures/20261108-141607/battle.png", "card"),
    ("tests/fixtures/captures/20261108-143000/battle.png", "card"),
    ("tests/fixtures/captures/20261108-154000/battle_card.png", "card"),
    ("tests/fixtures/captures/20261108-161000/battle_card.png", "card"),
    ("tests/fixtures/captures/20261108-200041/battle.png", "card"),
    ("tests/fixtures/captures/20261108-154000/battle_skill.png", "skill"),
    ("tests/fixtures/captures/20261108-161000/battle_skill.png", "skill"),
    ("tests/fixtures/captures/20261108-200224/battle_skill.png", "skill"),
]


def _has_cv2() -> bool:
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


needs_cv2 = unittest.skipUnless(_has_cv2(), "需要 cv2/numpy")


@needs_cv2
class TestPerceivePhase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)

    def test_phase_discriminates_all_captures(self):
        from agent.battle.perception import perceive_phase
        from agent.infra.imaging import load_image

        for rel, expect in CASES:
            frame = load_image(str(ROOT / rel))
            state = perceive_phase(frame, self.lib)
            self.assertEqual(state.phase.value, expect, f"{rel}: 期望 {expect}，实际 {state.phase.value}")

    def test_result_page_detected(self):
        """战斗结果页要判成 result，否则 runtime 永远不知道打完了。

        此前 BattlePhase.RESULT 只有枚举没有模板 —— 枚举是摆设，循环空转。
        """
        from agent.battle.perception import perceive_phase
        from agent.infra.imaging import load_image

        frame = load_image(str(ROOT / "tests/fixtures/captures/v3-result.png"))
        self.assertEqual(perceive_phase(frame, self.lib).phase.value, "result")

    def test_result_template_does_not_fire_on_home(self):
        """主界面顶部同样是亮色 UI，但结果标题不出现，不能误判。"""
        from agent.battle.perception import perceive_phase
        from agent.infra.imaging import load_image

        frame = load_image(str(ROOT / "tests/fixtures/captures/20261108-200041/home.png"))
        self.assertEqual(perceive_phase(frame, self.lib).phase.value, "other")

    def test_home_is_other(self):
        """主界面不是战斗，两个指示灯都不该命中 → OTHER。"""
        from agent.battle.perception import perceive_phase
        from agent.infra.imaging import load_image

        frame = load_image(str(ROOT / "tests/fixtures/captures/20261108-200041/home.png"))
        state = perceive_phase(frame, self.lib)
        self.assertEqual(state.phase.value, "other")


@needs_cv2
class TestTargetSelectPhase(unittest.TestCase):
    """「请选择对象」遮罩必须被识别成独立阶段。

    不识别的话，技能弹出目标选择后循环把它当 other，一直空等到超时
    （实机复现：伊吹2 弹遮罩，80 次循环全在 other，最后只能人工点掉）。
    """

    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)

    def test_target_overlay_detected(self):
        from agent.battle.perception import perceive_phase
        from agent.infra.imaging import load_image

        frame = load_image(str(ROOT / "tests/fixtures/captures/v3-target-select.png"))
        self.assertEqual(perceive_phase(frame, self.lib).phase.value, "target_select")

    def test_normal_battle_not_target_select(self):
        from agent.battle.perception import perceive_phase
        from agent.infra.imaging import load_image

        frame = load_image(str(ROOT / "tests/fixtures/captures/v3-wave2-skill.png"))
        self.assertEqual(perceive_phase(frame, self.lib).phase.value, "skill")


@needs_cv2
class TestReadHand(unittest.TestCase):
    """手牌识别：出卡阶段 5 张卡的卡色（红/蓝/绿）。"""

    # 卡色基准：由列颜色直方图 + HSV 主导色双重验证得出
    HAND_CASES = [
        ("tests/fixtures/captures/20261108-141607/battle.png", "BRRRB"),
        ("tests/fixtures/captures/20261108-143000/battle.png", "RBBRB"),
        ("tests/fixtures/captures/20261108-161000/battle_card.png", "RBBRB"),
        ("tests/fixtures/captures/20261108-200041/battle.png", "RRBBB"),
    ]

    def _color_str(self, hand) -> str:
        return "".join({"buster": "R", "arts": "B", "quick": "G", "unknown": "?"}[c.color.value] for c in hand.cards)

    def test_read_hand_matches_known_cards(self):
        from agent.battle.hand import read_hand
        from agent.infra.imaging import load_image

        for rel, expect in self.HAND_CASES:
            frame = load_image(str(ROOT / rel))
            got = self._color_str(read_hand(frame))
            self.assertEqual(got, expect, f"{rel}: 期望 {expect}，实际 {got}")

    def test_read_hand_returns_five_cards(self):
        from agent.battle.hand import read_hand
        from agent.infra.imaging import load_image

        frame = load_image(str(ROOT / "tests/fixtures/captures/20261108-161000/battle_card.png"))
        hand = read_hand(frame)
        self.assertEqual(len(hand.cards), 5)
        self.assertEqual(hand.count, 5)

    def test_card_enum_maps_to_types(self):
        from agent.battle.hand import CardColor

        self.assertEqual(CardColor.BUSTER.value, "buster")
        self.assertEqual(CardColor.ARTS.value, "arts")
        self.assertEqual(CardColor.QUICK.value, "quick")


def _make_hand(colors: str) -> object:
    """构造 HandState：'R'=buster, 'B'=arts, 'G'=quick。"""
    from agent.battle.hand import Card, CardColor, HandState

    m = {"R": CardColor.BUSTER, "B": CardColor.ARTS, "G": CardColor.QUICK}
    cxs = (140, 388, 640, 905, 1160)
    cards = tuple(Card(slot=i, cx=cxs[i], color=m[c], dominant_ratio=0.8) for i, c in enumerate(colors))
    return HandState(cards=cards)


@needs_cv2
class TestDecideCards(unittest.TestCase):
    """启发式选卡：同色三连优先，否则 Buster>Arts>Quick。"""

    def test_chain_priority_picks_arts_triple(self):
        from agent.battle.decider import decide
        from agent.battle.perception import BattlePhase, BattleState

        state = BattleState(phase=BattlePhase.CARD, hand=_make_hand("RBBRB"))
        plan = decide(state)
        # B(arts) 有 3 张 → 选 slot1,2,4 三张 arts
        self.assertEqual([a.card_type for a in plan.actions], ["arts", "arts", "arts"])
        self.assertEqual([a.slot for a in plan.actions], [1, 2, 4])

    def test_chain_priority_prefers_buster_over_arts(self):
        from agent.battle.decider import decide
        from agent.battle.perception import BattlePhase, BattleState

        # R(3张) 和 B(2张) → 选 buster 三连
        state = BattleState(phase=BattlePhase.CARD, hand=_make_hand("RRRBB"))
        plan = decide(state)
        self.assertEqual([a.card_type for a in plan.actions], ["buster", "buster", "buster"])

    def test_no_triple_falls_back_to_priority(self):
        from agent.battle.decider import decide
        from agent.battle.perception import BattlePhase, BattleState

        # 无任何同色 3 连 → 按 Buster>Arts>Quick 补足 3 张
        state = BattleState(phase=BattlePhase.CARD, hand=_make_hand("RRBBG"))
        plan = decide(state)
        self.assertEqual(len(plan.actions), 3)
        self.assertEqual(plan.actions[0].card_type, "buster")

    def test_skill_phase_without_cd_data_opens_cards(self):
        """技能阶段拿不到 CD 数据时，不放技能但要进攻击——空计划会死等。

        旧断言是「输出空计划」，实机证明那等于卡死（见 ADR-007 § 三.4）。
        """
        from agent.battle.decider import decide
        from agent.battle.perception import BattlePhase, BattleState

        state = BattleState(phase=BattlePhase.SKILL)
        plan = decide(state)
        self.assertEqual([a.kind for a in plan.actions], ["open_cards"])


class TestDecideCardsWithNp(unittest.TestCase):
    """出卡阶段：能放宝具就先放宝具，再补两张卡（宝具算一张，凑满 3 张自动开打）。

    宝具卡坐标还在验证中（coords.NP_CARD_CLICK_VERIFIED=False），这里临时打开
    开关来单独验证**决策逻辑**；坐标本身由 select_np 的测试守。
    """

    def setUp(self):
        from agent.battle import coords

        self._coords = coords
        self._saved = coords.NP_CARD_CLICK_VERIFIED
        coords.NP_CARD_CLICK_VERIFIED = True

    def tearDown(self):
        self._coords.NP_CARD_CLICK_VERIFIED = self._saved

    def _state(self, charged, colors="RRBBG"):
        from agent.battle.perception import BattlePhase, BattleState

        return BattleState(phase=BattlePhase.CARD, hand=_make_hand(colors), np_charged=charged)

    def test_np_goes_first_with_two_cards(self):
        from agent.battle.decider import decide

        plan = decide(self._state((2,)))
        kinds = [a.kind for a in plan.actions]
        self.assertEqual(kinds, ["np", "card", "card"], "宝具 + 2 张卡，凑满 3 张")
        np_action = plan.actions[0]
        self.assertEqual((np_action.slot, np_action.index, np_action.np_charged), (2, 1, 1))

    def test_two_charged_np_uses_index_by_order(self):
        """两人 NP 满时，靠前槽位是第 1 张宝具卡（卡位置随张数变，索引必须对）。"""
        from agent.battle.decider import decide

        plan = decide(self._state((2, 3)))
        np_action = plan.actions[0]
        self.assertEqual((np_action.slot, np_action.index, np_action.np_charged), (2, 1, 2))

    def test_only_one_np_per_turn(self):
        """用户定的规则：一回合只用一张宝具卡，剩下两张用普通卡。

        三人全满时也只能出 1 个 np 动作——多张宝具卡位置各不相同，
        一次点错的代价远大于多打一回合。
        """
        from agent.battle.decider import decide

        plan = decide(self._state((1, 2, 3)))
        self.assertEqual(sum(1 for a in plan.actions if a.kind == "np"), 1, "只允许一张宝具卡")
        self.assertEqual(len(plan.actions), 3, "宝具 1 张 + 普通卡 2 张")
        self.assertEqual(plan.actions[0].np_charged, 3)

    def test_no_np_keeps_three_cards(self):
        from agent.battle.decider import decide

        plan = decide(self._state(()))
        self.assertEqual([a.kind for a in plan.actions], ["card", "card", "card"])


class TestExecutor(unittest.TestCase):
    """执行层：ActionPlan → 坐标点击（mock clicker 断言坐标）。"""

    def test_select_card_hits_correct_coords(self):
        from agent.battle.executor import Executor
        from agent.battle import coords

        clicks: list[tuple[int, int]] = []

        def mock_click(x, y):
            clicks.append((x, y))
            return True

        ex = Executor(mock_click)
        ex.select_card(1)  # 手牌槽位 1 → 第 2 张卡
        self.assertEqual(clicks, [coords.CARD_CLICK[2]])

    def test_execute_plan_records_actions(self):
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import Executor, execute

        plan = ActionPlan(
            actions=(
                Action(kind="card", slot=0, card_type="buster"),
                Action(kind="card", slot=1, card_type="arts"),
                Action(kind="card", slot=2, card_type="arts"),
            ),
            expect_phase="next",
        )
        clicks: list[tuple[int, int]] = []

        def mock_click(x, y):
            clicks.append((x, y))
            return True

        executed = execute(Executor(mock_click), plan)
        self.assertEqual(len(executed), 3)
        self.assertEqual(len(clicks), 3)

    def test_no_dangerous_operations(self):
        """安全红线：executor 不提供令咒/氪金/抽卡入口。"""
        from agent.battle.executor import Executor

        ex = Executor(lambda x, y: True)
        for forbidden in ("use_command_seal", "revive", "summon", "refill_ap"):
            self.assertFalse(hasattr(ex, forbidden), f"executor 不应暴露 {forbidden}")

    def test_order_change_clicks_full_sequence(self):
        """换人：开面板 → 换人服 3 号技能 → 首发 → 候补 → 决定。"""
        from agent.battle import coords
        from agent.battle.executor import Executor

        clicks: list[tuple[int, int]] = []
        ex = Executor(lambda x, y: clicks.append((x, y)) or True)
        ex.order_change(2, 5)
        self.assertEqual(
            clicks,
            [
                coords.MASTER_SKILL_MENU_BTN,
                coords.MASTER_SKILL_CLICK[coords.ORDER_CHANGE_SKILL_INDEX],
                coords.ORDER_CHANGE_MEMBER[2],
                coords.ORDER_CHANGE_MEMBER[5],
                coords.ORDER_CHANGE_CONFIRM_BTN,
            ],
        )

    def test_order_change_rejects_invalid_slots(self):
        """只允许首发 1~3 换候补 4~6；越界或同位必须在点击前报错。"""
        from agent.battle.executor import Executor

        ex = Executor(lambda x, y: True)
        for from_slot, to_slot in ((0, 5), (4, 5), (2, 2), (2, 3), (2, 7)):
            with self.assertRaises(ValueError):
                ex.order_change(from_slot, to_slot)

    def test_execute_order_change_records_action(self):
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import Executor, execute

        clicks: list[tuple[int, int]] = []
        plan = ActionPlan(actions=(Action(kind="order_change", from_=1, to_=6),))
        executed = execute(Executor(lambda x, y: clicks.append((x, y)) or True), plan)
        self.assertEqual(executed, ["order_change@1->6"])
        self.assertEqual(len(clicks), 5)


class TestBattleRuntime(unittest.TestCase):
    """回合循环：停止 / 超时 / 出卡驱动（mock 截图 + 点击）。"""

    def _make_runtime(self, frames, *, stop_after=0, max_turns=3):
        from agent.battle.runtime import BattleRuntime
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        clicks: list[tuple[int, int]] = []
        calls = [0]

        def screencap():
            i = min(calls[0], len(frames) - 1)
            calls[0] += 1
            return frames[i]

        def click(x, y):
            clicks.append((x, y))
            return True

        rt = BattleRuntime(
            screencap, click, lib, max_turns=max_turns,
            stop_probe=(lambda: calls[0] > stop_after) if stop_after else None,
        )
        return rt, clicks, calls

    def test_stop_signal_aborts(self):
        from agent.infra.imaging import load_image

        frame = load_image(str(ROOT / "tests/fixtures/captures/20261108-161000/battle_card.png"))
        rt, clicks, _ = self._make_runtime([frame], stop_after=1)
        outcome = rt.run()
        self.assertEqual(outcome.result.value, "aborted")

    def test_card_phase_drives_card_selection(self):
        from agent.infra.imaging import load_image

        frame = load_image(str(ROOT / "tests/fixtures/captures/20261108-161000/battle_card.png"))
        rt, clicks, _ = self._make_runtime([frame], max_turns=2)
        outcome = rt.run()
        self.assertEqual(outcome.result.value, "timeout")
        self.assertGreater(outcome.turns, 0, "出卡阶段应至少推进 1 回合")
        self.assertGreater(len(clicks), 0, "应执行了选卡点击")


class TestRuntimeStallGuard(unittest.TestCase):
    """未知画面不能空转到 10 分钟。

    2026-12-12 审查：perceive 目前不产生 DEFEAT（战败模板未标定），
    真战败会落到 other，一直空转到 max_steps=1200（约 10 分钟）。
    这道保护让它在连续 N 步未识别后提前返回，并说明原因。
    """

    def test_unknown_phase_stops_early(self):
        from unittest import mock

        import numpy as np

        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.runtime import BattleRuntime
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        rt = BattleRuntime(
            lambda: np.zeros((8, 8, 3), dtype=np.uint8),
            lambda x, y: True,
            lib,
            max_turns=40,
            max_stall_steps=5,
        )
        with mock.patch(
            "agent.battle.runtime.perceive",
            lambda *a, **k: BattleState(phase=BattlePhase.OTHER),
        ):
            outcome = rt.run()

        self.assertEqual(outcome.result.value, "timeout")
        self.assertIn("未识别", outcome.note)
        self.assertIn("5", outcome.note)


class TestDefeatProbe(unittest.TestCase):
    """战败兜底：模板未标定时用 OCR 把 LOSE 从 OTHER 里分出来。"""

    def test_keywords_hit_and_normal_screen_miss(self):
        from agent.battle.defeat import DEFEAT_ROI, looks_like_defeat
        from agent.vision.ocr import StaticOcr

        hit = StaticOcr({DEFEAT_ROI: "战斗不能"})
        self.assertTrue(looks_like_defeat(hit, None))
        miss = StaticOcr({DEFEAT_ROI: "攻击"})
        self.assertFalse(looks_like_defeat(miss, None))

    def test_runtime_returns_lose_without_waiting_stall_guard(self):
        from unittest import mock

        import numpy as np

        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.runtime import BattleRuntime
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        calls = [0]

        def screencap():
            calls[0] += 1
            return np.zeros((8, 8, 3), dtype=np.uint8)

        rt = BattleRuntime(
            screencap,
            lambda x, y: True,
            lib,
            max_turns=40,
            max_stall_steps=120,
            defeat_after=3,
            defeat_probe=lambda frame: True,
        )
        with mock.patch(
            "agent.battle.runtime.perceive",
            lambda *a, **k: BattleState(phase=BattlePhase.OTHER),
        ):
            outcome = rt.run()

        self.assertEqual(outcome.result.value, "lose")
        self.assertIn("战败", outcome.note)
        self.assertLessEqual(calls[0], 4, "命中战败后应立即退出，不等 120 步保护")

    def test_runtime_keeps_timeout_when_probe_misses(self):
        from unittest import mock

        import numpy as np

        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.runtime import BattleRuntime
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        rt = BattleRuntime(
            lambda: np.zeros((8, 8, 3), dtype=np.uint8),
            lambda x, y: True,
            lib,
            max_turns=40,
            max_stall_steps=5,
            defeat_after=2,
            defeat_probe=lambda frame: False,
        )
        with mock.patch(
            "agent.battle.runtime.perceive",
            lambda *a, **k: BattleState(phase=BattlePhase.OTHER),
        ):
            outcome = rt.run()

        self.assertEqual(outcome.result.value, "timeout")
        self.assertIn("未识别", outcome.note)


@needs_cv2
class TestDecideSkills(unittest.TestCase):
    """技能释放：按从者配置顺序 + CD 状态。"""

    def _skill_state(self, available: dict[tuple[int, int], bool]):
        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.skills import SkillState

        skills = tuple(
            SkillState(servant_slot=s, index=i, available=available.get((s, i), True))
            for s in (1, 2, 3)
            for i in (1, 2, 3)
        )
        return BattleState(phase=BattlePhase.SKILL, skills=skills)

    def test_one_skill_per_step(self):
        """每步只放一个技能：连放多个会被技能动画吞掉（实机 9 连点只成 1 个）。"""
        from agent.battle.decider import decide

        state = self._skill_state({})  # 全部可用
        plan = decide(state)
        self.assertEqual(len(plan.actions), 1)
        self.assertEqual((plan.actions[0].slot, plan.actions[0].index), (1, 1))

    def test_cd_filters_out_unavailable(self):
        from agent.battle.decider import decide

        # 从者1技能1 CD 中 → 下一步应挑 (1,2)，跳过 CD 的那个
        state = self._skill_state({(1, 1): False})
        plan = decide(state)
        slots = [(a.slot, a.index) for a in plan.actions]
        self.assertNotIn((1, 1), slots, "CD 中的技能不应释放")
        self.assertEqual(slots, [(1, 2)])

    def test_config_order_is_respected(self):
        from agent.battle.decider import decide
        from agent.battle.skill_config import SkillConfigStore

        import tempfile
        from pathlib import Path

        store = SkillConfigStore(Path(tempfile.mkdtemp()) / "x.json")
        store.set_order("2500100", (1, 3, 2))  # 从者1 顺序 1→3→2
        state = self._skill_state({(1, 1): False})  # 技能1 CD 中
        plan = decide(state, servant_map={1: "2500100"}, skill_config=store)
        # 配置顺序 1→3→2，1 号 CD 中 → 这一步应挑 3 号（顺序生效 → 不是 2 号）
        servant1 = [(a.slot, a.index) for a in plan.actions if a.slot == 1]
        self.assertEqual(servant1, [(1, 3)])

    def test_unconfigured_servant_defaults(self):
        from agent.battle.decider import decide
        from agent.battle.skill_config import SkillConfigStore

        import tempfile
        from pathlib import Path

        store = SkillConfigStore(Path(tempfile.mkdtemp()) / "x.json")
        state = self._skill_state({})
        plan = decide(state, servant_map={1: "999999"}, skill_config=store)
        # 未配置从者 → 默认 (1,2,3)，这一步取 1
        servant1 = [a.index for a in plan.actions if a.slot == 1]
        self.assertEqual(servant1, [1])


class TestDecisionModel(unittest.TestCase):
    """决策数据模型：Action / ActionPlan 契约（docs/05 §4.3）。"""

    def test_action_fields_by_kind(self):
        from agent.battle.decider import Action

        skill = Action(kind="skill", slot=1, index=2, target="self")
        self.assertEqual(skill.kind, "skill")
        self.assertEqual(skill.index, 2)

        np_ = Action(kind="np", slot=1)
        self.assertEqual(np_.slot, 1)

        card = Action(kind="card", card_type="buster")
        self.assertEqual(card.card_type, "buster")

    def test_actionplan_expect_phase(self):
        from agent.battle.decider import Action, ActionPlan

        plan = ActionPlan(actions=(Action(kind="np", slot=1),), expect_phase="card")
        self.assertEqual(plan.expect_phase, "card")
        self.assertIn("np", plan.describe())


class TestDecideWavePlan(unittest.TestCase):
    """wave 方案：新波次放宝具 / 残留波次补伤害 / 波次未知 fail-closed（ADR-005）。"""

    def _wave_plan(self):
        from agent.battle.plan import load

        return load({
            "schema_version": 1,
            "name": "3T 速刷",
            "formation": {"servants": [{"slot": 1, "id": 1, "name": "x"}]},
            "waves": [
                {"wave": 1, "actions": [{"type": "np", "slot": 1}]},
                {"wave": 2, "actions": [{"type": "np", "slot": 2}]},
            ],
        })

    def _card_state(self):
        from agent.battle.perception import BattlePhase, BattleState

        return BattleState(phase=BattlePhase.CARD, hand=_make_hand("RRBBB"))

    def test_fresh_wave_fires_np(self):
        from agent.battle.decider import BattleContext, decide

        plan = self._wave_plan()
        state = self._card_state()
        ctx = BattleContext(wave=1, wave_np_fired=frozenset())
        result = decide(state, plan, turn=1, context=ctx)
        kinds = [a.kind for a in result.actions]
        self.assertIn("np", kinds)
        self.assertIn("第 1 波", result.note)

    def test_leftover_wave_plays_cards_only(self):
        from agent.battle.decider import BattleContext, decide

        plan = self._wave_plan()
        state = self._card_state()
        ctx = BattleContext(wave=1, wave_np_fired=frozenset({1}))
        result = decide(state, plan, turn=2, context=ctx)
        self.assertTrue(all(a.kind == "card" for a in result.actions))
        self.assertIn("残留", result.note)

    def test_unknown_wave_fails_closed(self):
        from agent.battle.decider import decide

        plan = self._wave_plan()
        state = self._card_state()
        result = decide(state, plan, turn=1, context=None)
        # 波次未知 → 不放方案宝具，退回启发式（出卡阶段选卡）
        self.assertTrue(all(a.kind == "card" for a in result.actions))


class TestDecideCombination(unittest.TestCase):
    """方案未覆盖回合退回启发式，且透传 skill_config（修复缺口 2）。"""

    def test_undefined_turn_falls_back_with_skill_config(self):
        import tempfile
        from pathlib import Path

        from agent.battle.decider import decide
        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.plan import load
        from agent.battle.skill_config import SkillConfigStore
        from agent.battle.skills import SkillState

        plan = load({
            "schema_version": 1,
            "name": "only turn1",
            "formation": {"servants": [{"slot": 1, "id": 1, "name": "x"}]},
            "turns": [{"turn": 1, "actions": [{"type": "skill", "slot": 1, "index": 1}]}],
        })
        skills = tuple(
            SkillState(servant_slot=s, index=i, available=True)
            for s in (1, 2, 3)
            for i in (1, 2, 3)
        )
        state = BattleState(phase=BattlePhase.SKILL, skills=skills)

        store = SkillConfigStore(Path(tempfile.mkdtemp()) / "x.json")
        store.set_order("2500100", (1, 3, 2))

        # turn=3 未定义 → 退回启发式，skill_config 应生效（从者1 顺序 1→3→2）
        # 每步只放一个：取配置顺序里的第一个 = (1,1)
        result = decide(state, plan, turn=3, servant_map={1: "2500100"}, skill_config=store)
        servant1 = [(a.slot, a.index) for a in result.actions if a.slot == 1]
        self.assertEqual(servant1, [(1, 1)])
        self.assertEqual(len(result.actions), 1, "一次只放一个技能")


class TestPlanOneActionPerStep(unittest.TestCase):
    """方案路径：一次只下发一个动作（实机发现一次全下发会把点击打在遮罩上）。"""

    def _plan(self):
        from agent.battle.plan import load

        return load({
            "schema_version": 1,
            "name": "4skills",
            "formation": {"servants": [{"slot": 1, "id": 1, "name": "x"}]},
            "turns": [{"turn": 1, "actions": [
                {"type": "skill", "slot": 1, "index": 1},
                {"type": "skill", "slot": 1, "index": 2},
                {"type": "skill", "slot": 1, "index": 3},
                {"type": "skill", "slot": 2, "index": 1},
            ]}],
        })

    def _state(self):
        from agent.battle.perception import BattlePhase, BattleState

        return BattleState(phase=BattlePhase.SKILL)

    def test_first_step_emits_single_action(self):
        from agent.battle.decider import decide

        plan = decide(self._state(), self._plan(), 1)
        self.assertEqual(len(plan.actions), 1, "一次只下发一个动作")
        self.assertEqual((plan.actions[0].slot, plan.actions[0].index), (1, 1))

    def test_progress_advances_one_by_one(self):
        from agent.battle.decider import BattleContext, decide

        seen = []
        for done in range(4):
            ctx = BattleContext(done_skills=done)
            plan = decide(self._state(), self._plan(), 1, None, None, ctx)
            seen.append((plan.actions[0].slot, plan.actions[0].index))
        self.assertEqual(seen, [(1, 1), (1, 2), (1, 3), (2, 1)])

    def test_exhausted_plan_falls_back_to_heuristic(self):
        from agent.battle.decider import BattleContext, decide

        ctx = BattleContext(done_skills=4)
        plan = decide(self._state(), self._plan(), 1, None, None, ctx)
        self.assertNotEqual(plan.note, "", "动作用完后应退回启发式")
        self.assertTrue(plan.actions, "启发式仍应给出动作")


@needs_cv2
class TestReturnHome(unittest.TestCase):
    """流程收尾：把界面送回主界面（ADR-014）。

    之前每次实机跑完都停在结算页，下一轮又要手工导航半天。
    这里用真实结算帧锁住状态机的每一步判定。
    """

    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        cls.dir = ROOT / "tests/fixtures/captures/return-home"

    def _frame(self, name):
        from agent.infra.imaging import load_image

        return load_image(str(self.dir / name))

    def _decide(self, name):
        from agent.flow.return_home import ReturnHome

        rh = ReturnHome(lambda: None, lambda x, y: True, self.lib)
        return rh._decide(self._frame(name))

    def test_result_title_taps_center(self):
        """结算第一段（战斗结果标题）：点画面中央。"""
        action, point = self._decide("01_result_title.png")
        self.assertEqual(action, "tap_center")
        self.assertEqual(point, (640, 400))

    def test_exp_page_taps_center(self):
        """结算第二段（获得经验值）：标题仍在，同样点中央。"""
        action, _ = self._decide("02_exp.png")
        self.assertEqual(action, "tap_center")

    def test_loot_page_clicks_next_button(self):
        """结算第三段（战利品）：点右下角中文「下一步」。"""
        action, point = self._decide("03_loot.png")
        self.assertEqual(action, "next_btn")
        self.assertIsNotNone(point)
        # 按钮文字带在 x1000~1280 / y595~680，中心应落在这一带
        self.assertTrue(1000 <= point[0] <= 1280, f"x={point[0]}")
        self.assertTrue(595 <= point[1] <= 680, f"y={point[1]}")

    def test_quest_list_clicks_back(self):
        """每日任务列表页：左上角是「关闭」，不是「戻る」。"""
        action, point = self._decide("04_quest_list.png")
        self.assertEqual(action, "daily_close")
        self.assertTrue(point[0] < 200 and point[1] < 100, f"应在左上角，实际 {point}")

    def test_repeat_confirm_clicks_close(self):
        """「是否连续进行同一关卡？」弹窗：点「关闭」退出，不连续刷。"""
        action, point = self._decide("06_repeat_confirm.png")
        self.assertEqual(action, "repeat_close")
        self.assertIsNotNone(point)
        # 「连续出击」在 x~800，点关闭应在它左边约 400px
        self.assertTrue(300 <= point[0] <= 550, f"x={point[0]}")
        self.assertTrue(520 <= point[1] <= 600, f"y={point[1]}")

    def test_daily_list_clicks_close(self):
        """每日任务列表：左上角「关闭」（不是戻る/返回）。"""
        action, point = self._decide("08_daily_list.png")
        self.assertEqual(action, "daily_close")
        self.assertIsNotNone(point)
        self.assertTrue(point[0] < 150 and point[1] < 100, f"应在左上角，实际 {point}")

    def test_repeat_confirm_not_confused_with_others(self):
        """「连续出击」按钮不在其它页面上出现（判别力 1.000 vs ≤0.706）。"""
        from agent.flow.return_home import TPL_REPEAT_BTN, ROI_REPEAT_BTN

        for name in ("01_result_title.png", "03_loot.png", "04_quest_list.png", "05_home.png"):
            hit = self.lib.match(self._frame(name), TPL_REPEAT_BTN, roi=ROI_REPEAT_BTN)
            self.assertFalse(hit.matched, f"{name} 不该命中「连续出击」")

    def test_friend_request_rejected_by_default(self):
        """战后好友申请：默认点左边「结束」，不向陌生人发申请。"""
        action, point = self._decide("07_friend_request.png")
        self.assertEqual(action, "friend_reject")
        self.assertEqual(point, (320, 615))

    def test_friend_request_can_apply(self):
        """设置成 apply 时点右边「申请好友」。"""
        from agent.flow.return_home import ReturnHome
        from agent.infra.runtime_settings import FRIEND_REQUEST_APPLY

        rh = ReturnHome(
            lambda: None,
            lambda x, y: True,
            self.lib,
            friend_request=FRIEND_REQUEST_APPLY,
        )
        action, point = rh._decide(self._frame("07_friend_request.png"))
        self.assertEqual(action, "friend_apply")
        self.assertEqual(point, (960, 615))

    def test_friend_request_template_not_confused_with_others(self):
        """好友申请提示不在普通结算页/主界面出现。"""
        from agent.flow.return_home import ROI_FRIEND_REQUEST, TPL_FRIEND_REQUEST

        for name in ("01_result_title.png", "03_loot.png", "04_quest_list.png", "05_home.png"):
            hit = self.lib.match(self._frame(name), TPL_FRIEND_REQUEST, roi=ROI_FRIEND_REQUEST)
            self.assertFalse(hit.matched, f"{name} 不该命中好友申请提示")

    def test_daily_close_template_not_confused_with_others(self):
        """「关闭」模板只在每日任务列表命中，普通结算/主界面不应命中。"""
        from agent.flow.return_home import ROI_DAILY_CLOSE, TPL_DAILY_CLOSE

        for name in ("01_result_title.png", "03_loot.png", "06_repeat_confirm.png", "05_home.png"):
            hit = self.lib.match(self._frame(name), TPL_DAILY_CLOSE, roi=ROI_DAILY_CLOSE)
            self.assertFalse(hit.matched, f"{name} 不该命中每日任务「关闭」")

    def test_home_is_terminal(self):
        """主界面：判定为已完成，不再点击。"""
        action, point = self._decide("05_home.png")
        self.assertEqual(action, "done")
        self.assertIsNone(point)

    def test_full_loop_reaches_home(self):
        """整条链路跑一遍：结算页 → 主界面，点击序列符合预期。"""
        from agent.flow.return_home import ReturnHome

        frames = [
            self._frame("01_result_title.png"),
            self._frame("02_exp.png"),
            self._frame("03_loot.png"),
            self._frame("06_repeat_confirm.png"),
            self._frame("04_quest_list.png"),
            self._frame("05_home.png"),
        ]
        state = {"i": 0}
        clicks: list[tuple[int, int]] = []

        def grab():
            i = min(state["i"], len(frames) - 1)
            state["i"] += 1
            return frames[i]

        rh = ReturnHome(grab, lambda x, y: clicks.append((x, y)) or True, self.lib,
                        sleep=lambda _s: None)
        result = rh.run()
        self.assertTrue(result.ok, f"收尾失败: {result.reason} / {result.trace}")
        self.assertEqual(len(clicks), 5, f"应点 5 次（中央、中央、下一步、关闭、返回），实际 {clicks}")

    def test_unknown_screen_does_not_click(self):
        """认不出的画面不点（fail-closed）——乱点可能点到撤退。"""
        import numpy as np

        from agent.flow.return_home import ReturnHome

        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        clicks: list[tuple[int, int]] = []
        rh = ReturnHome(lambda: blank, lambda x, y: clicks.append((x, y)) or True,
                        self.lib, sleep=lambda _s: None, max_steps=3)
        result = rh.run()
        self.assertFalse(result.ok)
        self.assertEqual(clicks, [], "认不出就不该点")


@needs_cv2
class TestSupportMarkerTemplate(unittest.TestCase):
    """「助战选择界面标记」模板阈值必须已标定（select_support / 20_battle 还在用）。"""

    def test_support_marker_threshold_is_usable(self):
        from agent.infra.imaging import load_image
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        base = ROOT / "tests/fixtures/captures/enter-quest"
        hit = lib.match(load_image(str(base / "03_support.png")), "助战选择界面标记.png",
                        roi=(980, 0, 320, 75))
        self.assertTrue(hit.matched, "助战页模板必须能命中")
        for name in ("04_home.png", "01_gate_page.png"):
            other = lib.match(load_image(str(base / name)), "助战选择界面标记.png",
                              roi=(980, 0, 320, 75))
            self.assertFalse(other.matched, f"{name} 不该命中助战页标记")


@needs_cv2
class TestSupportSelect(unittest.TestCase):
    """助战选择：按「从者 + 礼装」挑一条（ADR-016）。

    用户给了两个方案，实测后选了「只识别从者和礼装」——
    好友名是开放词表还会刷新不稳定，封闭词表（从者/CE）才能做高精度。
    """

    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        cls.dir = ROOT / "tests/fixtures/captures/support"

    def _frame(self, name):
        from agent.infra.imaging import load_image

        return load_image(str(self.dir / name))

    # ---- 行定位 ----

    def test_label_rows_found(self):
        """「从者」标签模板定位出每个条目的行 y。"""
        from agent.flow.support_select import find_label_rows

        rows = find_label_rows(self._frame("01_list.png"), self.lib)
        self.assertEqual(rows, [285, 483], "客将从者行 + 好友行")

    def test_no_rows_on_other_page(self):
        """非助战页不产生行（模板判别力 1.000 vs ≤0.438）。"""
        from agent.flow.support_select import find_label_rows

        from agent.infra.imaging import load_image

        other = load_image(str(ROOT / "tests/fixtures/captures/enter-quest/04_home.png"))
        self.assertEqual(find_label_rows(other, self.lib), [])

    # ---- 词表 ----

    def test_normalize_strips_level_and_noise(self):
        """OCR 尾部的「等级N」和噪声字符要剥掉，但顺序要对。"""
        from agent.flow.support_select import normalize_name

        self.assertEqual(normalize_name("山脉震撼明星之薪 等级5"), "山脉震撼明星之薪")
        self.assertEqual(normalize_name("山脉震撼明星之薪等级5人"), "山脉震撼明星之薪")
        self.assertEqual(normalize_name("阿尔托莉雅·卡斯特"), "阿尔托莉雅卡斯特")

    def test_vocabulary_resolves_names(self):
        """词表能把 OCR 文本纠成规范名并给出 ID 集合。"""
        from agent.flow.support_select import load_servant_vocabulary

        vocab = load_servant_vocabulary()
        # 同名多 ID：伊什塔尔有英灵版和泳装版
        self.assertEqual(set(vocab.resolve("伊什塔尔")), {"202000", "402600"})
        self.assertEqual(vocab.resolve("梅林"), ("500800",))
        # 纠错：OCR 把 ▲ 读成「人」
        self.assertEqual(vocab.resolve("梅林等级5人"), ("500800",))

    def test_treasure_vocabulary_covers_real_names(self):
        """助战「宝具」行显示的名字要在宝具词表里（不是普通礼装表）。"""
        from agent.flow.support_select import load_treasure_vocabulary

        vocab = load_treasure_vocabulary()
        self.assertTrue(vocab.resolve("山脉震撼明星之薪 等级5"))
        self.assertTrue(vocab.resolve("永世隔绝的理想乡 等级5"))

    def test_prefix_match_strips_trailing_noise(self):
        """实机 OCR 的尾部噪声（等级5福 / 等级5101）要被词表前缀匹配截掉。

        实测：只靠「剥固定噪声字符集」不够——「福」这种字符没法预枚举，
        改成「OCR 文本 = 真名 + 尾巴噪声」时取最长的词表名前缀。
        """
        from agent.flow.support_select import load_treasure_vocabulary

        vocab = load_treasure_vocabulary()
        self.assertEqual(
            vocab.resolve_name("永世隔绝的理想乡等级5福"), "永世隔绝的理想乡"
        )
        self.assertEqual(
            vocab.resolve_name("承继宿愿希望之剑等级5101"), "承继宿愿希望之剑"
        )

    def test_short_name_does_not_swallow_longer(self):
        """两字名不做前缀匹配，否则「梅林塔尔」会被当成「梅林」。"""
        from agent.flow.support_select import load_servant_vocabulary

        vocab = load_servant_vocabulary()
        self.assertNotEqual(vocab.resolve_name("梅林塔尔"), "梅林")

    def test_ocr_reads_full_name_with_japanese_dot(self):
        """实机 OCR 把「·」读成日文中点「・」，规范化后仍要能命中。"""
        from agent.flow.support_select import load_servant_vocabulary

        vocab = load_servant_vocabulary()
        self.assertEqual(set(vocab.resolve("阿尔托莉雅・卡斯特")), {"504500", "704700"})

        """词表里没有的名字解析不出来（宁可漏选不能选错）。"""
        from agent.flow.support_select import load_servant_vocabulary

        vocab = load_servant_vocabulary()
        self.assertEqual(vocab.resolve("压根不存在的人xyz"), ())

    # ---- 匹配 ----

    def _entries(self, servant_text, treasure_text, guest_servant="梅林",
                 guest_treasure="永世隔绝的理想乡 等级5"):
        """两条条目：y=285 是客将从者，y=483 是好友。"""
        from agent.flow.support_select import (
            SupportEntry,
            load_treasure_vocabulary,
            load_servant_vocabulary,
        )

        sv = load_servant_vocabulary()
        tv = load_treasure_vocabulary()

        def make(y, st, tt, guest):
            return SupportEntry(
                row_y=y,
                servant_text=st,
                treasure_text=tt,
                servant_ids=sv.resolve(st),
                treasure_ids=tv.resolve(tt),
                servant_name=sv.resolve_name(st) or "",
                treasure_name=tv.resolve_name(tt) or "",
                is_guest=guest,
            )

        return [
            make(285, guest_servant, guest_treasure, True),
            make(483, servant_text, treasure_text, False),
        ]

    def test_candidate_chain_prefers_strict_match(self):
        """候选链按顺序：先满足严格条件的。"""
        from agent.flow.support_select import SupportCandidate, pick_support

        entries = self._entries("阿尔托莉雅·卡斯特", "承继宿愿希望之剑 等级5")
        cands = [
            SupportCandidate(servant="伊什塔尔"),
            SupportCandidate(servant="阿尔托莉雅·卡斯特", treasure="承继宿愿希望之剑"),
        ]
        picked = pick_support(entries, cands)
        self.assertIsNotNone(picked)
        entry, cand = picked
        self.assertEqual(cand.servant, "阿尔托莉雅·卡斯特")
        self.assertEqual(entry.row_y, 483)

    def test_source_restriction(self):
        """source=guest 只认客将从者，source=friend 只认好友。"""
        from agent.flow.support_select import SupportCandidate, entry_matches

        entries = self._entries("伊什塔尔", "山脉震撼明星之薪 等级5")
        guest, friend = entries[0], entries[1]
        self.assertTrue(entry_matches(guest, SupportCandidate(servant="梅林", source="guest")))
        self.assertFalse(entry_matches(guest, SupportCandidate(servant="梅林", source="friend")))

    def test_unreadable_entry_never_matches(self):
        """OCR 读不出名字的条目不参与匹配（fail-closed）。"""
        from agent.flow.support_select import SupportCandidate, SupportEntry, entry_matches

        blank = SupportEntry(row_y=483)
        self.assertFalse(entry_matches(blank, SupportCandidate(servant="阿尔托莉雅·卡斯特")))

    def test_fuzzy_match_tolerates_one_char(self):
        """一个字的 OCR 误差应当能匹配上。"""
        from agent.flow.support_select import SupportCandidate, SupportEntry, entry_matches

        entry = SupportEntry(row_y=483, servant_name="阿尔托莉雅卡斯特")
        self.assertTrue(entry_matches(entry, SupportCandidate(servant="阿尔托莉雅·卡斯特")))

    def test_servant_name_point_found(self):
        """从者名的点击点：名字起点不固定，必须靠图像分析找，不能写死 x。"""
        from agent.flow.support_select import SupportEntry, servant_name_point

        frame = self._frame("03_list.png")
        # 实测：客将「梅林」名字在 x≈368、好友「阿尔托莉雅·卡斯特」在 x≈335
        for row_y, expect_x in ((285, 375), (503, 345)):
            point = servant_name_point(frame, SupportEntry(row_y=row_y))
            self.assertIsNotNone(point, f"行 {row_y} 应能定位到名字")
            self.assertAlmostEqual(point[0], expect_x, delta=12, msg=f"行 {row_y} 名字起点")
            self.assertTrue(300 < point[0] < 420, f"点应落在名字首字上，实际 {point}")

    def test_servant_name_point_none_without_text(self):
        """没有名字文字时返回 None（fail-closed，不乱点）。"""
        import numpy as np

        from agent.flow.support_select import SupportEntry, servant_name_point

        blank = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.assertIsNone(servant_name_point(blank, SupportEntry(row_y=285)))

    def test_add_support_button_identified(self):
        """编队页助战位的「+助战」按钮模板必须能识别。"""
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        hit = lib.match(self._frame("04_formation.png"), "support/btn_add_support.png",
                        roi=(470, 160, 180, 70))
        self.assertTrue(hit.matched, "编队页应命中「+助战」按钮")

    def test_add_support_button_absent_on_support_page(self):
        """助战选择页不该命中「+助战」按钮（那是编队页的东西）。"""
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        hit = lib.match(self._frame("03_list.png"), "support/btn_add_support.png",
                        roi=(470, 160, 180, 70))
        self.assertFalse(hit.matched, "助战页不该命中「+助战」按钮")

    # ---- 指定礼装 ----

    def test_ce_ids_match_and_fail_closed(self):
        """带礼装 ID 的候选：ID 相交才命中；条目录不出礼装时不命中。"""
        from agent.flow.support_select import SupportCandidate, SupportEntry, entry_matches

        entry = SupportEntry(row_y=285, servant_name="摩根", ce_ids=("9400340",))
        self.assertTrue(entry_matches(entry, SupportCandidate(ce_ids=("9400340",))))
        self.assertFalse(entry_matches(entry, SupportCandidate(ce_ids=("9807840",))))
        # 认不出礼装的条目（ce_ids 为空）→ fail-closed
        blind = SupportEntry(row_y=285, servant_name="摩根")
        self.assertFalse(entry_matches(blind, SupportCandidate(ce_ids=("9400340",))))
        # 没设礼装条件的候选不受影响
        self.assertTrue(entry_matches(blind, SupportCandidate(servant="摩根")))

    def test_ce_name_fallback_match(self):
        from agent.flow.support_select import SupportCandidate, SupportEntry, entry_matches

        entry = SupportEntry(row_y=285, servant_name="摩根", ce_name="万华镜")
        self.assertTrue(entry_matches(entry, SupportCandidate(servant="摩根", ce="万华镜")))
        self.assertFalse(entry_matches(entry, SupportCandidate(servant="摩根", ce="黑杯")))

    def test_identify_support_ce_requires_high_score(self):
        """助战页礼装门槛 0.80：低分误判一律返回 None。"""
        from types import SimpleNamespace

        import numpy as np

        from agent.flow.support_select import identify_support_ce

        frame = np.zeros((720, 1280, 3), dtype=np.uint8)

        class _Lib:
            def __init__(self, hit):
                self.hit = hit
                self.calls = []

            def identify_card(self, frame_, box):
                self.calls.append(box)
                return self.hit

        good = SimpleNamespace(ce_id=9400340, score=0.88, margin=0.12, accepted=True)
        lib = _Lib(good)
        hit = identify_support_ce(frame, 297, lib)
        self.assertIs(hit, good)
        # 几何：x=52, y=label_y+25, w=155, h=49
        self.assertEqual(lib.calls[0], (52, 322, 155, 49))

        low = SimpleNamespace(ce_id=9400340, score=0.65, margin=0.12, accepted=True)
        self.assertIsNone(identify_support_ce(frame, 297, _Lib(low)))
        narrow = SimpleNamespace(ce_id=9400340, score=0.90, margin=0.03, accepted=True)
        self.assertIsNone(identify_support_ce(frame, 297, _Lib(narrow)))
        rejected = SimpleNamespace(ce_id=9400340, score=0.99, margin=0.5, accepted=False)
        self.assertIsNone(identify_support_ce(frame, 297, _Lib(rejected)))
        self.assertIsNone(identify_support_ce(frame, 297, None))
        self.assertIsNone(identify_support_ce(np.zeros((100, 100, 3), dtype=np.uint8), 297, lib))


class TestBattleTracker(unittest.TestCase):
    def test_advance_only_forward(self):
        from agent.battle.runtime import BattleTracker

        t = BattleTracker()
        t.advance_to(2)
        self.assertEqual(t.wave, 2)
        t.advance_to(1)  # 回退应被忽略
        self.assertEqual(t.wave, 2)

    def test_mark_np_fired_and_context(self):
        from agent.battle.runtime import BattleTracker

        t = BattleTracker()
        ctx = t.context()
        self.assertEqual(ctx.wave, 1)
        self.assertEqual(ctx.wave_np_fired, frozenset())
        t.mark_np_fired()
        self.assertEqual(t.context().wave_np_fired, frozenset({1}))


class TestExecutorTargetSelection(unittest.TestCase):
    """目标选择：skill/np 带敌方目标时补一次点敌方站位（修复缺口 4）。"""

    def test_execute_does_not_click_target_itself(self):
        """执行层**不再**点目标——交给 runtime 确认遮罩后再点。

        2026-11-14 实机：`cast_servant_skill` 之后固定等 0.4s 就去点目标，
        但「请选择对象」遮罩有 0.5~1s 弹出延迟，那一下落在**战斗画面**上，
        点开了武藏立绘的从者详情面板，引擎卡在 other 直到超时（10 回合保护）。
        """
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import Executor, execute

        clicks: list[tuple[int, int]] = []
        ex = Executor(lambda x, y: clicks.append((x, y)) or True)
        plan = ActionPlan(actions=(Action(kind="skill", slot=1, index=1, target=2),))
        executed = execute(ex, plan)
        self.assertIn("skill@1#1", executed)
        self.assertFalse(any(e.startswith("target@") for e in executed),
                         f"执行层不该点目标: {executed}")
        self.assertEqual(len(clicks), 1, "只应有技能那一下")

    def test_self_target_never_clicks_enemy(self):
        """target="self" 绝不能被当成敌方槽位（那会点到敌人身上）。"""
        from agent.battle import coords
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import Executor, execute

        clicks: list[tuple[int, int]] = []
        ex = Executor(lambda x, y: clicks.append((x, y)) or True)
        plan = ActionPlan(actions=(Action(kind="skill", slot=1, index=1, target="self"),))
        execute(ex, plan)
        for point in clicks:
            self.assertNotIn(point, coords.ENEMY_POINT.values())


@needs_cv2
class TestReadSkills(unittest.TestCase):
    """技能 CD 识别：「剩余N」白字模板（ADR-007）。

    两个夹具都来自同一场实机战斗，技能使用历史已知：
    - v3-now/current.png：伊吹1/2、摩根1/2 已用 → 5/9 可用；
    - v3-open/frame-0002.png：刚进战斗，一个技能都没放 → 9/9 可用。
    这两个用例同时守住了旧判据的两个坑：饱和度判据两帧都报 9/9（对前者错），
    亮度判据在 v3-open 上会把画风偏暗的伊吹1 误判成 CD（对后者错）。
    """

    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)

    def _cd_slots(self, rel: str) -> set[tuple[int, int]]:
        from agent.battle.skills import read_skills
        from agent.infra.imaging import load_image

        states = read_skills(load_image(str(ROOT / rel)), self.lib)
        return {(s.servant_slot, s.index) for s in states if not s.available}

    def test_detects_cooldown_slots(self):
        self.assertEqual(self._cd_slots("tests/fixtures/captures/v3-now/current.png"), {(1, 1), (1, 2), (3, 1), (3, 2)})

    def test_fresh_battle_all_available(self):
        self.assertEqual(self._cd_slots("tests/fixtures/captures/v3-open/frame-0002.png"), set())

    def test_all_on_cooldown(self):
        """9 个技能全在 CD 的帧（3T 第 3 回合实测），不能漏判任何一个。

        这一帧就是压线漏判的现场：摩根3 的「剩余7」在 CCOEFF 下只有 0.699，
        被报成可用。换 SQDIFF 后 9 个全中。
        """
        self.assertEqual(len(self._cd_slots("tests/fixtures/captures/v3-t3-all-cd.png")), 9)

    def test_cd_score_separates_two_classes(self):
        """冷却侧与可用侧分数不可重叠（相似度语义：越大越像）。"""
        from agent.battle.skills import read_skills
        from agent.infra.imaging import load_image

        states = read_skills(load_image(str(ROOT / "tests/fixtures/captures/v3-now/current.png")), self.lib)
        cd = [s.cd_score for s in states if not s.available]
        ok = [s.cd_score for s in states if s.available]
        self.assertGreaterEqual(min(cd), 0.99)
        self.assertLessEqual(max(ok), 0.97)

    def test_label_roi_stays_inside_frame(self):
        from agent.battle.skills import label_roi

        for cx in (69, 4, 1276):
            x, y, w, h = label_roi(cx, (720, 1280, 3))
            self.assertGreater(w, 34, "窗宽必须容得下 34px 模板")
            self.assertGreater(h, 20, "窗高必须容得下 20px 模板")
            self.assertLessEqual(x + w, 1280)
            self.assertLessEqual(y + h, 720)

    def test_no_skills_left_opens_cards(self):
        """9 个技能全 CD 时必须主动进攻击，不能返回空计划死等。

        实机复现：第 3 回合 9/9 全 CD，旧 decider 给空计划 → runtime 不动作、
        turn 不涨 → 画面永远停在技能阶段。这是自动打卡住的根因。
        """
        from agent.battle.decider import decide
        from agent.battle.perception import BattlePhase
        from agent.battle.skills import SkillState

        state = type("S", (), {})()
        state.phase = BattlePhase.SKILL
        state.hand = None
        state.skills = tuple(
            SkillState(servant_slot=s, index=i, available=False) for s in (1, 2, 3) for i in (1, 2, 3)
        )
        plan = decide(state)
        self.assertEqual([a.kind for a in plan.actions], ["open_cards"])
        self.assertEqual(plan.expect_phase, "card")

    def test_open_cards_taps_attack_button(self):
        from agent.battle import coords
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import Executor, execute

        clicks: list[tuple[int, int]] = []
        ex = Executor(lambda x, y: clicks.append((x, y)) or True)
        executed = execute(ex, ActionPlan(actions=(Action(kind="open_cards"),)))
        self.assertEqual(executed, ["open_cards"])
        self.assertEqual(clicks, [coords.ATTACK_BTN])

    def test_select_np_clicks_by_servant_slot(self):
        """宝具卡位置由**从者槽位**决定（slot1/2/3 → 385/628/871）。

        ⚠ 曾经按「张数」建表（1 张=871 / 2 张=628,871 / 3 张=385,628,871）。
        前两组数据用「按槽位」也能解释，于是误判成「右对齐」。
        2026-11-14 实机用第三组数据把它否掉了：**只有 2 号位满**时，
        按「1 张=871」去点直接落空，NP 一路 100% 放不出去，5 回合才打完。
        """
        from agent.battle import coords
        from agent.battle.executor import Executor

        clicks: list[tuple[int, int]] = []
        ex = Executor(lambda x, y: clicks.append((x, y)) or True, lambda _s: None)

        self.assertTrue(coords.NP_CARD_CLICK_VERIFIED, "坐标已实机标定，开关应为 True")
        for slot in (1, 2, 3):
            ex.select_np(slot)
        self.assertEqual(clicks, [(385, 245), (628, 245), (871, 245)])

    def test_np_card_slot_is_independent_of_count(self):
        """同一槽位，不管本回合有几张宝具卡，点击点都一样。"""
        from agent.battle import coords

        # 三张等距（卡片等宽）
        self.assertEqual(
            coords.NP_CARD_CLICK_BY_SLOT[2][0] - coords.NP_CARD_CLICK_BY_SLOT[1][0],
            coords.NP_CARD_CLICK_BY_SLOT[3][0] - coords.NP_CARD_CLICK_BY_SLOT[2][0],
        )
        # 2 号位恒为 628 —— 这就是「只有 2 号位满」那次实机点空的位置反证
        self.assertEqual(coords.np_card_point(2), (628, 245))

    def test_uncalibrated_slot_falls_back_to_normal_cards(self):
        """槽位没标定时**不出宝具动作**（退回普通卡），而不是盲点。"""
        from agent.battle import coords
        from agent.battle.executor import Executor

        self.assertIsNone(coords.np_card_point(0))
        self.assertIsNone(coords.np_card_point(4))

        ex = Executor(lambda x, y: True)
        with self.assertRaises(NotImplementedError):
            ex.select_np(4)

    def test_np_action_is_not_emitted_for_uncalibrated_slot(self):
        """决策层也守一道：槽位没坐标就不出 np 动作。"""
        from unittest import mock

        from agent.battle import coords, decider
        from agent.battle.decider import decide
        from agent.battle.perception import BattlePhase, BattleState

        state = BattleState(phase=BattlePhase.CARD, hand=_make_hand("RRBBG"), np_charged=(3,))
        with mock.patch.dict(coords.NP_CARD_CLICK_BY_SLOT, {}, clear=True):
            plan = decide(state)
        self.assertNotIn("np", [a.kind for a in plan.actions], plan.note)

    def test_settle_replaces_fixed_sleep(self):
        """装了 settle 就等画面静止，不再睡固定毫秒。"""
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import Executor, execute

        calls: list[str] = []
        sleeps: list[float] = []
        ex = Executor(
            lambda x, y: True,
            sleeps.append,
            settle=lambda: (calls.append("settle"), True)[1],
        )
        execute(ex, ActionPlan(actions=(Action(kind="card", slot=0),)))
        self.assertEqual(calls, ["settle"])
        self.assertEqual(sleeps, [], "静止判定成功时不应再睡固定值")

    def test_settle_failure_falls_back_to_sleep(self):
        """静止判不出来（超时）时用固定值兜底。"""
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import CARD_SETTLE_S, Executor, execute

        sleeps: list[float] = []
        ex = Executor(lambda x, y: True, sleeps.append, settle=lambda: False)
        execute(ex, ActionPlan(actions=(Action(kind="card", slot=0),)))
        self.assertEqual(sleeps, [CARD_SETTLE_S])

    def test_card_click_settles_before_next(self):
        """连点三张卡必须在每张之后等落位动画，否则下一击被吞（实机漏选）。"""
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import CARD_SETTLE_S, Executor, execute

        sleeps: list[float] = []
        ex = Executor(lambda x, y: True, sleeps.append)
        execute(ex, ActionPlan(actions=(Action(kind="card", slot=0), Action(kind="card", slot=2))))
        self.assertEqual(sleeps, [CARD_SETTLE_S, CARD_SETTLE_S])

    def test_self_target_leaves_target_click_to_runtime(self):
        """自选目标也只放技能；立绘点击由 runtime 在确认遮罩后执行。"""
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import Executor, execute

        clicks: list[tuple[int, int]] = []
        ex = Executor(lambda x, y: clicks.append((x, y)) or True)
        plan = ActionPlan(actions=(Action(kind="skill", slot=2, index=2, target="self"),))
        executed = execute(ex, plan)
        self.assertNotIn("target@servant2", executed)
        self.assertEqual(len(clicks), 1)

    def test_skill_without_target_does_not_click_portrait(self):
        """没声明目标就不要乱点立绘——遮罩没弹出来时那一下会点到战场。"""
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import Executor, execute

        clicks: list[tuple[int, int]] = []
        ex = Executor(lambda x, y: clicks.append((x, y)) or True)
        execute(ex, ActionPlan(actions=(Action(kind="skill", slot=1, index=3),)))
        self.assertEqual(len(clicks), 1, "只有技能那一下，没有额外的目标点击")

    def test_available_skills_lists_indices(self):
        from agent.battle.skills import SkillState, available_skills

        states = tuple(
            SkillState(servant_slot=s, index=i, available=(s, i) != (1, 2))
            for s in (1, 2, 3)
            for i in (1, 2, 3)
        )
        self.assertEqual(available_skills(states, 1), [1, 3])
        self.assertEqual(available_skills(states, 2), [1, 2, 3])


    def test_master_skill_targets_servant_portrait(self):
        """御主技能带 slotN 目标时，要在「请选择对象」弹层点该从者立绘。

        这个缺口是实机踩出来的：技能点完弹出全屏立绘三连，程序不点的话
        技能就停在「等你选对象」的遮罩里，下一帧识别成 OTHER。
        """
        from agent.battle import coords
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import Executor, execute

        clicks: list[tuple[int, int]] = []
        sleeps: list[float] = []
        ex = Executor(lambda x, y: clicks.append((x, y)) or True, sleeps.append)
        plan = ActionPlan(actions=(Action(kind="master_skill", index=2, target="slot2"),))
        executed = execute(ex, plan)
        self.assertIn("master_skill#2", executed)
        # 立绘点击交给 runtime（遮罩弹出有延迟，定时定点会点空）
        self.assertNotIn("target@servant2", executed)
        self.assertEqual(clicks, [coords.MASTER_SKILL_MENU_BTN, coords.MASTER_SKILL_CLICK[2]])

    def test_master_skill_without_target_stops_after_skill(self):
        from agent.battle import coords
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.executor import Executor, execute

        clicks: list[tuple[int, int]] = []
        ex = Executor(lambda x, y: clicks.append((x, y)) or True)
        plan = ActionPlan(actions=(Action(kind="master_skill", index=1),))
        execute(ex, plan)
        self.assertEqual(clicks, [coords.MASTER_SKILL_MENU_BTN, coords.MASTER_SKILL_CLICK[1]])


if __name__ == "__main__":
    unittest.main()


class _FakeNpConfig:
    """最小可用的宝具类型配置替身。"""

    def __init__(self, assists: set[str]) -> None:
        self._assists = set(assists)

    def is_assist_np(self, servant_id) -> bool:
        return str(servant_id) in self._assists

    def np_type_of(self, servant_id) -> str:
        return "assist" if self.is_assist_np(servant_id) else "attack"


class TestAssistNpNotUsedAlone(unittest.TestCase):
    """辅助宝具（梅林等）不能单独放（用户 2026-11-14 指出）。

    用户原话：「梅林的宝具是辅助型的没有伤害所以第三回合没有把怪清完」、
    「3T 速刷是需要三个从者都是群体伤害宝具的」。

    辅助宝具放了不加伤害，还占掉一次出卡机会 → 单独放等于白费一回合。
    """

    SERVANT_MAP = {1: "伊吹", 2: "武藏", 3: "500800"}  # 3 号位是梅林

    def setUp(self):
        from agent.battle import coords

        self._saved = coords.NP_CARD_CLICK_VERIFIED
        coords.NP_CARD_CLICK_VERIFIED = True

    def tearDown(self):
        from agent.battle import coords

        coords.NP_CARD_CLICK_VERIFIED = self._saved

    def _state(self, charged, colors="RRBBG"):
        from agent.battle.perception import BattlePhase, BattleState

        return BattleState(phase=BattlePhase.CARD, hand=_make_hand(colors), np_charged=charged)

    def _decide(self, charged, cfg, servant_map=None):
        from agent.battle.decider import decide

        return decide(
            self._state(charged),
            servant_map=servant_map if servant_map is not None else self.SERVANT_MAP,
            skill_config=cfg,
        )

    def test_skip_assist_when_it_is_the_only_charge(self):
        """只有梅林满 NP → 这回合不放宝具，改用 3 张普通卡。"""
        cfg = _FakeNpConfig({"500800"})
        plan = self._decide((3,), cfg)
        self.assertEqual([a.kind for a in plan.actions], ["card", "card", "card"],
                         f"辅助宝具不该被单独放：{plan.note}")

    def test_prefer_attack_when_assist_comes_first(self):
        """靠前的槽位是辅助宝具 → 往后找攻击型的，而不是硬放辅助。"""
        cfg = _FakeNpConfig({"伊吹"})
        plan = self._decide((1, 2), cfg)
        np_actions = [a for a in plan.actions if a.kind == "np"]
        self.assertEqual(len(np_actions), 1)
        self.assertEqual(np_actions[0].slot, 2, "应跳过辅助的 1 号位，放 2 号位的伤害宝具")
        # np_charged 仍按**完整 charged** 记（画面上两张卡都在）——虽然点击现已改为
        # 按槽位取坐标，这个字段留着用于日志/统计。
        self.assertEqual(np_actions[0].np_charged, 2)

    def test_assist_ok_alongside_attack(self):
        """同批里有伤害宝具时，辅助宝具可以一起放（np_per_turn=2）。"""
        from agent.battle.plan import BattlePlan, Policy

        cfg = _FakeNpConfig({"500800"})
        plan_obj = BattlePlan(name="测试用方案", policy=Policy(np_per_turn=2))
        from agent.battle.decider import decide

        plan = decide(
            self._state((2, 3)),
            servant_map=self.SERVANT_MAP,
            skill_config=cfg,
            plan=plan_obj,
        )
        np_slots = [a.slot for a in plan.actions if a.kind == "np"]
        self.assertEqual(np_slots, [2, 3], "同批有伤害宝具时，辅助宝具跟着放没问题")

    def test_no_config_keeps_old_behaviour(self):
        """没配宝具类型 → 一律按攻击型（不让本该放的宝具一直不放）。"""
        from agent.battle.decider import decide

        plan = decide(self._state((3,)), servant_map=self.SERVANT_MAP, skill_config=None)
        np_actions = [a for a in plan.actions if a.kind == "np"]
        self.assertEqual(len(np_actions), 1, plan.note)


class TestTurnCounter(unittest.TestCase):
    """回合计数必须能跨过「攻击演出」那段 other 帧。

    2026-11-14 实机踩到：推进条件写的是
    `prev_phase == BattlePhase.CARD and state.phase == BattlePhase.SKILL`。
    出卡结束后紧跟着几十帧攻击演出（全判成 other），`prev_phase` 早被刷成 other，
    条件永不成立 → **回合数一直停在 1**。
    后果不只是日志难看：`max_turns` 保护和 `turns` 编排全部失效。
    """

    def _run_with_phases(self, phases):
        from unittest import mock

        import numpy as np

        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.runtime import BattleRuntime
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        turns_seen: list[int] = []
        cursor = [0]

        class Sink:
            def __call__(self, ev):
                if getattr(ev, "type", "") == "turn":
                    turns_seen.append(ev.value)

        def screencap():
            return np.zeros((8, 8, 3), dtype=np.uint8)

        def fake_perceive(frame, library, ocr=None):
            i = min(cursor[0], len(phases) - 1)
            cursor[0] += 1
            return BattleState(phase=phases[i])

        rt = BattleRuntime(
            screencap, lambda x, y: True, lib,
            max_turns=5, event_sink=Sink(),
            stop_probe=lambda: cursor[0] > len(phases),
        )
        with mock.patch("agent.battle.runtime.perceive", fake_perceive):
            outcome = rt.run()
        return outcome, turns_seen

    def test_turn_advances_across_animation_gap(self):
        from agent.battle.perception import BattlePhase

        # 技能 → 出卡 → 攻击演出（other×3） → 下一波技能
        _, turns = self._run_with_phases([
            BattlePhase.SKILL,
            BattlePhase.CARD,
            BattlePhase.OTHER,
            BattlePhase.OTHER,
            BattlePhase.OTHER,
            BattlePhase.SKILL,
        ])
        self.assertEqual(turns, [2], f"跨过攻击演出后回合应推进到 2，实际 {turns}")

    def test_turn_not_double_counted(self):
        """同一回合里连续多帧技能阶段，不能重复加。"""
        from agent.battle.perception import BattlePhase

        _, turns = self._run_with_phases([
            BattlePhase.SKILL,
            BattlePhase.SKILL,
            BattlePhase.CARD,
            BattlePhase.OTHER,
            BattlePhase.SKILL,
            BattlePhase.SKILL,
        ])
        self.assertEqual(turns, [2], f"一回合只应 +1，实际 {turns}")


class TestNpPercentReading(unittest.TestCase):
    """宝具槽百分比：OCR 优先、模板兜底。

    为什么必须用 OCR：宝具槽可以**超过 100%**（实测摩根自充后 105%、
    三人满充能到 130%）。模板只认「正好 100%」，
    过充的会被判成「没满」→ 3T 里白白少放一张宝具、多打一回合。
    """

    def test_parse_plain(self):
        from agent.battle.np import parse_np_percent

        self.assertEqual(parse_np_percent("100%"), 100)
        self.assertEqual(parse_np_percent("105%"), 105)
        self.assertEqual(parse_np_percent("80%"), 80)
        self.assertEqual(parse_np_percent("0%"), 0)
        self.assertIsNone(parse_np_percent(""))
        self.assertIsNone(parse_np_percent("abc"))

    def test_parse_inserted_decimal_point(self):
        """PP-OCR 会把 `100%` 读成 `10.0%`、`105%` 读成 `10.5%`。

        实测原文（2026-11-14 实机帧）：
            slot1='10.0%'  slot2='10.0%'  slot3='10.5%老'
        小数点是被插进去的，不拼回去就会把 100 解析成 10（判成没满）。
        """
        from agent.battle.np import parse_np_percent

        self.assertEqual(parse_np_percent("10.0%"), 100)
        self.assertEqual(parse_np_percent("10.5%老"), 105)
        self.assertEqual(parse_np_percent("10.0%x"), 100)
        self.assertEqual(parse_np_percent("1.00%"), 100)

    def test_ocr_path_counts_overcharge_as_full(self):
        """过充（>100%）也算满——这是模板方案漏掉的场景。"""
        from agent.battle.np import NP_BAR_ROI, read_np_charged

        class FakeOcr:
            def __init__(self, texts):
                self.texts = texts

            def with_frame(self, frame):
                return self

            def __call__(self, roi):
                for slot, box in NP_BAR_ROI.items():
                    if tuple(roi) == tuple(box):
                        return self.texts.get(slot, "")
                return ""

        charged = read_np_charged(
            object(), None, FakeOcr({1: "10.0%", 2: "10.0%", 3: "10.5%老"})
        )
        self.assertEqual(charged, (1, 2, 3))

    def test_ocr_path_ignores_not_full(self):
        from agent.battle.np import NP_BAR_ROI, read_np_charged

        class FakeOcr:
            def __init__(self, texts):
                self.texts = texts

            def with_frame(self, frame):
                return self

            def __call__(self, roi):
                for slot, box in NP_BAR_ROI.items():
                    if tuple(roi) == tuple(box):
                        return self.texts.get(slot, "")
                return ""

        charged = read_np_charged(object(), None, FakeOcr({1: "80%", 2: "80%", 3: "10.0%x"}))
        self.assertEqual(charged, (3,))

    def test_ocr_noise_digits_are_rejected(self):
        """OCR 会多吐数字：`51%` 被读成 `519%`。

        不加范围约束就会被当成「已满」→ 去点一张根本不存在的宝具卡 →
        每帧重试同一计划、来回把卡片选中又取消（2026-11-14 实机死循环）。
        游戏内宝具槽最高 300%，超出范围一律不认。
        """
        from agent.battle.np import NP_BAR_ROI, read_np_charged

        class FakeOcr:
            def __init__(self, texts):
                self.texts = texts

            def with_frame(self, frame):
                return self

            def __call__(self, roi):
                for slot, box in NP_BAR_ROI.items():
                    if tuple(roi) == tuple(box):
                        return self.texts.get(slot, "")
                return ""

        # 真实帧：选卡界面 51/51/64，一张宝具卡都没有
        charged = read_np_charged(
            object(), None, FakeOcr({1: "519%", 2: "519%-", 3: "6.1%-x"})
        )
        self.assertEqual(charged, (), f"519% 不该被判成满，实际 {charged}")

    def test_ocr_failure_falls_back_to_not_full(self):
        """OCR 抛异常按「没满」处理（fail-closed，不猜）。"""
        from agent.battle.np import read_np_charged

        class Boom:
            def with_frame(self, frame):
                return self

            def __call__(self, roi):
                raise RuntimeError("OCR 挂了")

        self.assertEqual(read_np_charged(object(), None, Boom()), ())


class TestRuntimeTargetSelection(unittest.TestCase):
    """目标选择必须由 runtime 在**确认 TARGET_SELECT 阶段**后执行。

    执行层「放完技能等 0.4s 就去点目标」的做法已被实机否决：
    遮罩有 0.5~1s 弹出延迟，那一下会落在战斗画面上
    （2026-11-14 点开武藏立绘的从者详情面板，引擎卡到超时）。
    """

    def _run(self, phases, target="slot2"):
        from unittest import mock

        import numpy as np

        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.runtime import BattleRuntime
        from agent.battle.skills import SkillState
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        clicks: list[tuple[int, int]] = []
        cursor = [0]

        class Cfg:
            def order_for(self, sid):
                return (2,)

            def target_for(self, sid, index):
                return target

            def is_assist_np(self, sid):
                return False

        skills = tuple(
            SkillState(servant_slot=s, index=i, available=True)
            for s in (1, 2, 3) for i in (1, 2, 3)
        )

        def screencap():
            return np.zeros((8, 8, 3), dtype=np.uint8)

        def fake_perceive(frame, library, ocr=None):
            i = min(cursor[0], len(phases) - 1)
            cursor[0] += 1
            return BattleState(phase=phases[i], skills=skills if phases[i] == BattlePhase.SKILL else None)

        # ⚠ servant_map 是必需的：技能目标要按「槽位→从者 ID」查配置，
        # 没有 map 就查不到 target（生产里由 identify_formation 写入）。
        rt = BattleRuntime(
            screencap, lambda x, y: clicks.append((x, y)) or True, lib,
            max_turns=5, skill_config=Cfg(), servant_map={1: "704300", 2: "703600", 3: "704000"},
            stop_probe=lambda: cursor[0] > len(phases),
        )
        with mock.patch("agent.battle.runtime.perceive", fake_perceive):
            rt.run()
        return clicks

    def test_ally_target_clicks_that_servant(self):
        from agent.battle import coords
        from agent.battle.perception import BattlePhase

        clicks = self._run([BattlePhase.SKILL, BattlePhase.TARGET_SELECT], target="slot2")
        self.assertIn(coords.TARGET_SELECT_PORTRAIT[2], clicks,
                      f"应点 2 号位立绘，实际点击 {clicks}")

    def test_no_target_falls_back_to_caster(self):
        """没指定目标时回落到施法者自己（否则遮罩会一直挂着）。"""
        from agent.battle import coords
        from agent.battle.perception import BattlePhase

        clicks = self._run([BattlePhase.SKILL, BattlePhase.TARGET_SELECT], target=None)
        self.assertIn(coords.TARGET_SELECT_PORTRAIT[1], clicks,
                      f"施法者是 slot1，应点 1 号位立绘，实际 {clicks}")


class TestOpenCardsRetry(unittest.TestCase):
    """「点攻击」不能无上限地抑制——那会变成静默空转。

    2026-11-14 实机：技能演出的最后一下把 `open_cards` 吞掉了，
    而「上一帧也点过 open_cards 就不再点」的逻辑让它**永远不重试**，
    卡在技能阶段空转 2 分钟（期间一行日志都没有，最难查的那种）。
    """

    def test_open_cards_is_retried_after_being_swallowed(self):
        from unittest import mock

        import numpy as np

        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.runtime import BattleRuntime
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        clicks: list[tuple[int, int]] = []
        cursor = [0]
        frames = 6

        def screencap():
            return np.zeros((8, 8, 3), dtype=np.uint8)

        def fake_perceive(frame, library, ocr=None):
            cursor[0] += 1
            return BattleState(phase=BattlePhase.SKILL)  # 一直是技能阶段

        rt = BattleRuntime(
            screencap, lambda x, y: clicks.append((x, y)) or True, lib,
            max_turns=5, stop_probe=lambda: cursor[0] > frames,
        )
        with mock.patch("agent.battle.runtime.perceive", fake_perceive):
            rt.run()
        self.assertGreaterEqual(
            len(clicks), 2,
            f"「点攻击」被吞掉后必须重试，实际只点了 {len(clicks)} 次",
        )


class TestBattleRuntimeCardSafety(unittest.TestCase):
    """2026-12-26 11:32 实机卡死回归：点攻击后的过渡帧不能再放技能；选卡点击被吞后要能重选。"""

    def _lib(self):
        from agent.vision.matcher import TemplateLibrary

        return TemplateLibrary(MANIFEST, IMAGE_ROOT)

    def test_open_cards_guard_blocks_skill_during_transition(self):
        from unittest import mock

        from agent.battle import coords
        from agent.battle.decider import Action, ActionPlan
        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.runtime import BattleRuntime

        class RacePlan:
            def __init__(self):
                self.calls = 0

            def decide(self, state, turn=0, servant_map=None, skill_config=None, context=None):
                self.calls += 1
                if self.calls == 1:
                    return ActionPlan(actions=(Action(kind="open_cards"),), note="open")
                return ActionPlan(
                    actions=(Action(kind="skill", slot=3, index=3),), note="skill"
                )

        cursor = [0]
        clicks: list[tuple[int, int]] = []
        phases = [BattlePhase.SKILL, BattlePhase.SKILL, BattlePhase.RESULT]

        def screencap():
            frame = cursor[0]
            cursor[0] += 1
            return frame

        def fake_perceive(frame, library, ocr=None):
            return BattleState(phase=phases[min(frame, len(phases) - 1)])

        plan = RacePlan()
        rt = BattleRuntime(
            screencap,
            lambda x, y: clicks.append((x, y)) or True,
            self._lib(),
            max_turns=3,
            plan=plan,
        )
        with mock.patch("agent.battle.runtime.perceive", fake_perceive):
            outcome = rt.run()
        self.assertEqual(outcome.result.value, "result")
        # 过渡帧（第 2 帧仍是 SKILL）必须被等待守卫挡住，不能下发 skill
        self.assertEqual(clicks, [coords.ATTACK_BTN])
        self.assertEqual(plan.calls, 1)

    def _run_card_recovery(self, ocr, *, card_frames):
        from unittest import mock

        from agent.battle.decider import Action, ActionPlan
        from agent.battle.perception import BattlePhase, BattleState
        from agent.battle.runtime import BattleRuntime

        class CardPlan:
            def __init__(self):
                self.card_plans = 0

            def decide(self, state, turn=0, servant_map=None, skill_config=None, context=None):
                done = int(getattr(context, "done_cards", 0) or 0)
                if done < 3:
                    self.card_plans += 1
                    return ActionPlan(
                        actions=tuple(Action(kind="card", slot=s) for s in (0, 1, 2)),
                        note="选3张卡",
                    )
                return ActionPlan(note="魔神柱战：已选满 3 张指令卡，等待攻击")

        cursor = [0]
        clicks: list[tuple[int, int]] = []

        def screencap():
            frame = cursor[0]
            cursor[0] += 1
            return frame

        def fake_perceive(frame, library, ocr_inner=None):
            phase = BattlePhase.CARD if frame < card_frames else BattlePhase.RESULT
            return BattleState(phase=phase)

        plan = CardPlan()
        rt = BattleRuntime(
            screencap,
            lambda x, y: clicks.append((x, y)) or True,
            self._lib(),
            max_turns=3,
            plan=plan,
            np_ocr=ocr,
        )
        with mock.patch("agent.battle.runtime.perceive", fake_perceive):
            outcome = rt.run()
        return outcome, clicks, plan

    def test_card_selection_retries_when_ocr_shows_none_selected(self):
        from agent.battle import coords

        class NoneSelectedOcr:
            def with_frame(self, frame):
                return self

            def items(self, roi):
                return []

        # frame0 首次选3张（全被吞）；frame1~5 等待；frame6 宽限到期 OCR 0张
        # 选中 → 重置 done_cards 并同帧重选3张；frame7 直接切结算退出验证。
        outcome, clicks, plan = self._run_card_recovery(
            NoneSelectedOcr(), card_frames=7
        )
        self.assertEqual(outcome.result.value, "result")
        self.assertEqual(plan.card_plans, 2, "0 张选中后必须再次选卡")
        self.assertEqual(len(clicks), 6, f"首次3击 + 重试3击: {clicks}")
        expected = [coords.CARD_CLICK[1], coords.CARD_CLICK[2], coords.CARD_CLICK[3]]
        self.assertEqual(clicks[:3], expected)
        self.assertEqual(clicks[3:], expected)

    def test_card_selection_cancels_partial_and_reselects(self):
        from agent.battle import coords

        class PartialOcr:
            def with_frame(self, frame):
                return self

            def items(self, roi):
                # 只有 slot0 显示「行动一」：点击部分生效，需先取消再重选
                return [("行动一", (70, 490, 100, 44))]

        # frame6 宽限到期检测到仅 1 张选中 → 点 slot0 取消并 continue；
        # frame7 重新选3张；frame8 切结算。
        outcome, clicks, plan = self._run_card_recovery(
            PartialOcr(), card_frames=8
        )
        self.assertEqual(outcome.result.value, "result")
        self.assertEqual(plan.card_plans, 2)
        self.assertEqual(len(clicks), 7, f"首次3击 + 取消1击 + 重选3击: {clicks}")
        self.assertEqual(clicks[3], coords.CARD_CLICK[1], "应先点已选中的 slot0 取消")

    def test_selected_card_slots_parses_action_labels_and_ignores_other_text(self):
        from agent.battle.hand import selected_card_slots

        class FakeOcr:
            def with_frame(self, frame):
                return self

            def items(self, roi):
                return [
                    ("行动一", (70, 490, 100, 44)),
                    ("行动", (584, 488, 80, 42)),
                    ("攻击力提升", (61, 580, 141, 33)),
                ]

        self.assertEqual(selected_card_slots(object(), FakeOcr()), (0, 2))
        self.assertIsNone(selected_card_slots(object(), None))
