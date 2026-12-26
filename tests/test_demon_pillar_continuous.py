"""2026-12-25 魔神柱战增强：AP 自动吃苹果 / 管理室回首页 / 连续作战。

覆盖：
- ReturnHome / EnsureHome 在 Ordeal Call 地球地图点击左上角「管理室」回终端主界面；
- ReturnHome 连续出击模式（非最终轮选「连续出击」→ 等助战选择页；AP 不足选「关闭」）；
- DemonRunEntryAction 连续作战入口（直接改道助战选择，重新登记任务级助战/固定打法）；
- select_support 连续作战模式（点完助战名直接进入战斗加载时也能正确返回）；
- pipeline 接线：调度 → 续战入口、收尾-连续待续、助战-选择 → 战斗-进入战斗。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
IMAGE_ROOT = ROOT / "assets" / "resource"
FIXTURES = ROOT / "tests" / "fixtures" / "captures"


def _frame(relative: str):
    from agent.infra.imaging import load_image

    return load_image(str(FIXTURES / relative))


def _lib():
    from agent.vision.matcher import TemplateLibrary

    return TemplateLibrary(IMAGE_ROOT / "base" / "templates.json", IMAGE_ROOT)


class _RepeatOcr:
    """连续出击弹窗的假 OCR：只对行动力 ROI 返回整段 AP 文本。"""

    def __init__(self, text: str = "行动力现在：126/139") -> None:
        self.text = text

    def with_frame(self, _frame):
        return self

    def items(self, roi):
        from agent.flow.return_home import REPEAT_AP_ROI

        if tuple(roi) == tuple(REPEAT_AP_ROI) and self.text:
            return [(self.text, (483, 328, 313, 34))]
        return []

    def __call__(self, _roi):
        return ""


class TestMyroomReturn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = _lib()
        cls.earth_map = _frame("return-home/09_earth_map.png")
        cls.home = _frame("return-home/05_home.png")

    def test_return_home_clicks_myroom_on_ordeal_call_map(self):
        from agent.flow.return_home import ReturnHome

        frames = [self.earth_map, self.home]
        state = {"i": 0}
        clicks: list[tuple[int, int]] = []

        def grab():
            return frames[min(state["i"], len(frames) - 1)]

        def click(x, y):
            clicks.append((x, y))
            state["i"] += 1
            return True

        rh = ReturnHome(grab, click, self.lib, sleep=lambda _s: None)
        result = rh.run()
        self.assertTrue(result.ok, f"{result.reason} / {result.trace}")
        self.assertEqual(len(clicks), 1)
        self.assertLess(clicks[0][0], 220, "应点左上角「管理室」")
        self.assertLess(clicks[0][1], 100)

    def test_ensure_home_clicks_myroom_on_ordeal_call_map(self):
        from agent.flow.ensure_home import EnsureHome

        frames = [self.earth_map, self.home]
        state = {"i": 0}
        clicks: list[tuple[int, int]] = []

        def grab():
            return frames[min(state["i"], len(frames) - 1)]

        def click(x, y):
            clicks.append((x, y))
            state["i"] += 1
            return True

        nav = EnsureHome(
            grab,
            click,
            self.lib,
            sleep=lambda _s: None,
            confirm_main_frames=1,
            confirm_main_wait_s=0,
        )
        result = nav.run()
        self.assertTrue(result.ok, f"{result.reason} / {result.trace}")
        self.assertEqual(len(clicks), 1)
        self.assertLess(clicks[0][0], 220)


class TestReturnHomeContinuous(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = _lib()
        cls.repeat = _frame("return-home/06_repeat_confirm.png")
        cls.support = _frame("support/01_list.png")
        cls.home = _frame("return-home/05_home.png")

    def test_non_final_run_clicks_continue_and_waits_support_page(self):
        from agent.flow.return_home import ReturnHome

        frames = [self.repeat, self.support, self.home]
        state = {"i": 0}
        clicks: list[tuple[int, int]] = []
        continued = []

        def grab():
            return frames[min(state["i"], len(frames) - 1)]

        def click(x, y):
            clicks.append((x, y))
            # 点「连续出击」（右侧按钮）后进入助战选择页
            if y > 500 and x > 650:
                state["i"] = 1
            return True

        rh = ReturnHome(
            grab,
            click,
            self.lib,
            sleep=lambda _s: None,
            ocr=_RepeatOcr("行动力现在：126/139"),
            continue_battles=True,
            continue_ap_cost=40,
            on_continue=lambda: continued.append(True),
            support_wait_attempts=2,
            support_wait_s=0,
        )
        result = rh.run()
        self.assertTrue(result.ok)
        self.assertTrue(result.continued)
        self.assertEqual(len(clicks), 1)
        self.assertGreater(clicks[0][0], 650, "应点右侧「连续出击」而不是左侧「关闭」")
        self.assertEqual(continued, [True])

    def test_insufficient_ap_clicks_continue_refills_fruit_and_waits_support(self):
        """连续作战 AP 不足：点连续出击 → 行动力回复页吃指定果实 → 直接等助战选择页。

        2026-12-26 新流程：不再关闭弹窗回首页；确认果实后不点回复页关闭，
        游戏自动进入助战选择页（连续战斗没有队伍确认页）。
        """
        from agent.flow.refill_ap import (
            CONFIRM_OK,
            CONFIRM_ROI,
            ROI_FRUIT_LIST,
            ROI_RECOVER_TITLE_OCR,
        )
        from agent.flow.return_home import (
            REPEAT_AP_ROI,
            TPL_REPEAT_BTN,
            TPL_SUPPORT_MARKER,
            ReturnHome,
        )

        class _Hit:
            def __init__(self, center=(0, 0)):
                self.matched = True
                self.center = center
                self.score = 1.0

        class _Miss:
            matched = False
            center = (0, 0)
            score = 0.0

        class _Lib:
            def match(self, frame, tpl, roi=None):
                if tpl == TPL_REPEAT_BTN and frame == "repeat":
                    return _Hit((800, 560))
                if tpl == TPL_SUPPORT_MARKER and frame == "support":
                    return _Hit()
                # 模拟实机：旧行动力回复页标题模板在新版页面上不命中，
                # 必须靠 OCR 读标题「行动力回复」/副标题兜底识别。
                return _Miss()

        class _Ocr:
            """按当前帧返回连续出击 AP / 回复页标题 / 果实行 / 确认弹窗文案。"""

            def __init__(self):
                self.frame = None

            def with_frame(self, frame):
                self.frame = frame
                return self

            def __call__(self, frame, roi):
                return self.with_frame(frame).items(roi)

            def items(self, roi):
                frame = self.frame
                if frame == "repeat" and tuple(roi) == tuple(REPEAT_AP_ROI):
                    return [("行动力现在：30/139", (483, 328, 313, 34))]
                if frame == "recover" and tuple(roi) == tuple(ROI_RECOVER_TITLE_OCR):
                    return [("行动力回复", (541, 68, 139, 32))]
                if frame == "recover" and tuple(roi) == tuple(ROI_FRUIT_LIST):
                    return [("黄金果实", (454, 273, 118, 38))]
                if frame == "confirm" and tuple(roi) == tuple(CONFIRM_ROI):
                    return [("是否执行？", (500, 300, 200, 40))]
                return []

        state = {"frame": "repeat"}
        clicks: list[tuple[int, int]] = []
        continued: list[bool] = []

        def grab():
            return state["frame"]

        def click(x, y):
            clicks.append((x, y))
            if state["frame"] == "repeat" and x > 650:
                # 点右侧「连续出击」：体力不足时游戏进入行动力回复页
                state["frame"] = "recover"
            elif state["frame"] == "recover" and y != 560:
                # 点黄金果实行 → 弹出「是否执行？」确认
                state["frame"] = "confirm"
            elif state["frame"] == "confirm" and (x, y) == CONFIRM_OK:
                # 点「决定」后确认弹窗消失，游戏直接进入下一轮助战选择页
                state["frame"] = "support"
            return True

        rh = ReturnHome(
            grab,
            click,
            _Lib(),
            sleep=lambda _s: None,
            ocr=_Ocr(),
            continue_battles=True,
            continue_ap_cost=40,
            on_continue=lambda: continued.append(True),
            support_wait_attempts=8,
            support_wait_s=0,
            continue_fruit="黄金果实",
        )
        result = rh.run()
        self.assertTrue(result.ok, f"{result.reason} / {result.trace}")
        self.assertTrue(result.continued)
        self.assertEqual(continued, [True])
        # 第 1 击点右侧「连续出击」，第 2 击点果实行，第 3 击点确认「决定」；
        # 绝不能点「关闭」回首页，也不能点回复页底部关闭 (640,616)。
        self.assertEqual(clicks[0], (800, 560), "应点右侧「连续出击」按钮")
        self.assertEqual(clicks[1], (640, 292))
        self.assertEqual(clicks[2], CONFIRM_OK)
        self.assertEqual(len(clicks), 3)
        self.assertNotIn((640, 616), clicks)
        self.assertTrue(any("黄金果实" in line for line in result.trace))

    def test_recover_page_ocr_fallback_and_skip_when_absent(self):
        """回复页旧模板不命中时用 OCR 标题/副标题兜底；无回复页时返回 False。"""
        from agent.flow.refill_ap import (
            ROI_FRUIT_LIST,
            ROI_RECOVER_TITLE_OCR,
            detect_recover_page,
        )
        from agent.flow.return_home import TPL_RECOVER_TITLE

        class _MissLib:
            def match(self, frame, tpl, roi=None):
                return SimpleNamespace(matched=False)

        class _Ocr:
            def __init__(self, mapping):
                self.mapping = mapping

            def with_frame(self, frame):
                return self

            def items(self, roi):
                return self.mapping.get(tuple(roi), [])

        title_roi = tuple(ROI_RECOVER_TITLE_OCR)
        fruit_roi = tuple(ROI_FRUIT_LIST)
        self.assertTrue(
            detect_recover_page(
                "recover",
                _MissLib(),
                _Ocr({title_roi: [("行动力回复", (541, 68, 139, 32))]}),
            )
        )
        # 实机 OCR 可能把副标题读成「消耗通具回量行动力」：仍应识别为回复页
        self.assertTrue(
            detect_recover_page(
                "recover",
                _MissLib(),
                _Ocr({title_roi: [("消耗通具回量行动力", (510, 101, 200, 23))]}),
            )
        )
        # 标题读不出时，回复页独有的多行果实列表作为兜底
        self.assertTrue(
            detect_recover_page(
                "recover",
                _MissLib(),
                _Ocr(
                    {
                        fruit_roi: [
                            ("黄金果实", (454, 273, 118, 38)),
                            ("白银果实", (458, 424, 113, 33)),
                        ]
                    }
                ),
            )
        )
        # 普通画面（无标题、无果实列表）不能被误判为回复页
        self.assertFalse(
            detect_recover_page("support", _MissLib(), _Ocr({}))
        )

    def test_last_run_still_closes_dialog(self):
        from agent.flow.return_home import ReturnHome

        # 最后一轮（continue_battles=False）保持旧行为：点「关闭」→ 退出回主界面
        action, point = ReturnHome(
            lambda: self.repeat,
            lambda x, y: True,
            self.lib,
            sleep=lambda _s: None,
        )._decide(self.repeat)
        self.assertEqual(action, "repeat_close")
        assert point is not None
        self.assertLess(point[0], 600)


class TestDemonRunEntryAndWiring(unittest.TestCase):
    def tearDown(self):
        from agent.custom import context as actx

        actx.clear_continuous_state()
        actx.clear_task_support_candidates()
        actx.clear_battle_script()

    def test_pipeline_wires_continuous_nodes(self):
        demon = json.loads(
            (IMAGE_ROOT / "base" / "pipeline" / "80_demon_pillar.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(demon["魔神柱-调度"]["next"], ["魔神柱-续战入口"])
        entry = demon["魔神柱-续战入口"]
        self.assertEqual(entry["action"]["param"]["custom_action"], "demon_run_entry")
        self.assertEqual(entry["next"], ["魔神柱-归位"])

        ret = json.loads(
            (IMAGE_ROOT / "base" / "pipeline" / "40_return_home.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn("收尾-连续待续", ret["收尾-调度"]["next"])
        self.assertEqual(
            ret["收尾-连续待续"]["recognition"]["param"]["template"],
            "助战选择界面标记.png",
        )
        self.assertEqual(ret["收尾-连续待续"]["next"], [])

        battle = json.loads(
            (IMAGE_ROOT / "base" / "pipeline" / "20_battle.json").read_text(
                encoding="utf-8"
            )
        )
        nxt = battle["助战-选择"]["next"]
        self.assertIn("战斗-进入战斗", nxt)
        self.assertIn("战斗-识别出战从者", nxt)

    def test_entry_without_ready_flag_uses_normal_flow(self):
        from agent.custom import context as actx
        from agent.custom.demon_run_entry import DemonRunEntryAction

        overrides = []
        ctx = SimpleNamespace(
            override_next=lambda node, nxt: overrides.append((node, nxt)) or True
        )
        ok = DemonRunEntryAction().run(
            ctx, SimpleNamespace(node_name="魔神柱-续战入口")
        )
        self.assertTrue(ok)
        self.assertEqual(overrides, [])
        self.assertFalse(actx.take_continuous_support())

    def test_entry_with_ready_flag_routes_to_support_and_restores_context(self):
        from agent.custom import context as actx
        from agent.custom.demon_run_entry import DemonRunEntryAction
        from agent.flow.task_support import TaskSupportConfig

        actx.set_continuous_ready(True)
        overrides = []
        ctx = SimpleNamespace(
            override_next=lambda node, nxt: overrides.append((node, nxt)) or True
        )
        fake_lib = SimpleNamespace(
            match=lambda frame, tpl, roi=None: SimpleNamespace(matched=True)
        )
        support_cfg = TaskSupportConfig(
            servant="U-奥尔加玛丽",
            servant_ids=("4000100",),
            friend="心随清",
        )
        with (
            mock.patch.object(
                actx, "controller_adapters", lambda c: (lambda: object(), lambda x, y: True)
            ),
            mock.patch.object(actx, "get_templates", lambda: fake_lib),
            mock.patch(
                "agent.flow.task_support.TaskSupportStore.load",
                return_value=support_cfg,
            ),
        ):
            ok = DemonRunEntryAction().run(
                ctx, SimpleNamespace(node_name="魔神柱-续战入口")
            )
        self.assertTrue(ok)
        self.assertEqual(overrides, [("魔神柱-续战入口", ["助战-选择"])])
        self.assertEqual(actx.get_battle_script(), "demon_pillar")
        self.assertEqual(actx.take_task_support_candidates(), support_cfg.candidates())
        self.assertTrue(actx.take_continuous_support())
        self.assertFalse(actx.has_continuous_ready())

    def test_entry_ready_but_wrong_screen_falls_back(self):
        from agent.custom import context as actx
        from agent.custom.demon_run_entry import DemonRunEntryAction

        actx.set_continuous_ready(True)
        overrides = []
        ctx = SimpleNamespace(
            override_next=lambda node, nxt: overrides.append((node, nxt)) or True
        )
        fake_lib = SimpleNamespace(
            match=lambda frame, tpl, roi=None: SimpleNamespace(matched=False)
        )
        with (
            mock.patch.object(
                actx, "controller_adapters", lambda c: (lambda: object(), lambda x, y: True)
            ),
            mock.patch.object(actx, "get_templates", lambda: fake_lib),
        ):
            ok = DemonRunEntryAction().run(
                ctx, SimpleNamespace(node_name="魔神柱-续战入口")
            )
        self.assertTrue(ok)
        self.assertEqual(overrides, [])
        self.assertFalse(actx.has_continuous_ready())
        self.assertFalse(actx.take_continuous_support())


class TestSupportContinuousLanding(unittest.TestCase):
    def tearDown(self):
        from agent.custom import context as actx

        actx.clear_continuous_state()
        actx.clear_task_support_candidates()
        actx.clear_battle_script()

    def test_select_support_accepts_direct_battle_landing_in_continuous_mode(self):
        from agent.custom import context as actx
        from agent.custom.select_support import SelectSupportAction
        from agent.flow.support_select import SupportEntry

        actx.set_continuous_support(True)
        clicks: list[tuple[int, int]] = []
        state = {"phase": "support"}

        def screencap():
            if state["phase"] == "support":
                return "support"
            if state["phase"] == "loading":
                state["phase"] = "battle"
                return "loading"
            return "battle"

        def click(x, y):
            clicks.append((x, y))
            state["phase"] = "loading"
            return True

        class FakeHit:
            def __init__(self, matched):
                self.matched = matched

        class FakeLibrary:
            # 与真实 TemplateLibrary.match 签名一致：不接受 threshold 关键字
            # （之前多传 threshold 被 except 吞掉，导致战斗画面永远判不中）
            def match(self, frame, tpl, *, roi=None, seq=0, ts=0.0):
                if frame == "support" and tpl == "助战选择界面标记.png":
                    return FakeHit(True)
                if frame == "battle" and tpl == "battle/scene_main_battle.png":
                    return FakeHit(True)
                return FakeHit(False)

        class FakeOcr:
            def with_frame(self, _frame):
                return self

            def __call__(self, _roi):
                return ""

        entry = SupportEntry(
            row_y=300,
            servant_name="摩根",
            servant_ids=("704000",),
            class_name="Berserker",
        )
        with (
            mock.patch("agent.custom.page_gate.enter_page", return_value=None),
            mock.patch.object(actx, "clear_support_hint", lambda: None),
            mock.patch.object(actx, "controller_adapters", lambda c: (screencap, click)),
            mock.patch.object(actx, "get_templates", lambda: FakeLibrary()),
            mock.patch.object(actx, "get_index", lambda: SimpleNamespace()),
            mock.patch.object(actx, "get_ce_library", lambda: None),
            mock.patch.object(actx, "swipe_adapter", lambda c: lambda *a, **k: True),
            mock.patch.object(actx, "take_task_support_candidates", lambda: []),
            mock.patch(
                "agent.battle.support_config.SupportConfigStore.load",
                return_value=SimpleNamespace(),
            ),
            mock.patch("agent.battle.support_config.candidate_dicts", return_value=[]),
            mock.patch("agent.vision.ocr.MaaFWOcr", lambda c: FakeOcr()),
            mock.patch(
                "agent.flow.support_select.load_servant_vocabulary", return_value=object()
            ),
            mock.patch(
                "agent.flow.support_select.load_treasure_vocabulary", return_value=object()
            ),
            mock.patch(
                "agent.flow.support_select.read_entries", return_value=[entry]
            ),
            mock.patch(
                "agent.flow.support_select.servant_name_point", return_value=(375, 300)
            ),
            mock.patch(
                "agent.vision.support_slot.is_formation_page", return_value=False
            ),
            mock.patch("time.sleep", lambda _s: None),
        ):
            ok = SelectSupportAction().run(
                SimpleNamespace(),
                SimpleNamespace(
                    custom_action_param=json.dumps({"candidates": [{"source": "any"}]})
                ),
            )
        self.assertTrue(ok)
        self.assertEqual(clicks, [(375, 300)])
        self.assertFalse(actx.take_continuous_support(), "连续作战助战标记应已被消费")

    def test_is_battle_screen_matches_real_fixture(self):
        """真实模板库必须能识别战斗画面（回归 2026-12-25 连续作战卡死）。"""
        from agent.custom.select_support import _is_battle_screen
        from agent.infra.imaging import load_image, resize_to_short_side
        from agent.vision.matcher import TemplateLibrary

        root = Path(__file__).resolve().parents[1]
        lib = TemplateLibrary(
            root / "assets/resource/base/templates.json",
            root / "assets/resource",
        )
        frame = resize_to_short_side(
            load_image(root / "tests/fixtures/captures/20261108-161000/battle_skill.png"),
            720,
        )
        self.assertTrue(_is_battle_screen(lib, frame))


if __name__ == "__main__":
    unittest.main()