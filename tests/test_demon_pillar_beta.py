"""阔边帽·默示录 追忆战 β（第五个难度）独立任务回归测试。

覆盖：
- 新关卡规格（Lostbelt-No.2、标题关键词、β 难度、独立配置/脚本 id）；
- 实机截图 OCR 把 β 行拆成「阔边帽」+「·默示录追忆战β」两框时先合并再匹配；
- β 难度后缀 OCR / 下方新增 α 行的相邻换算 / 选 β 行点击；
- Lostbelt-No.2 标签贴左边缘时追加向右平移；
- 独立 pipeline、interface 任务、配置/队列/任务级助战/GUI 设置与旋涡 γ 隔离；
- 战斗沿用旋涡 γ 的三回合脚本（auto_battle 映射到 DemonPillarGammaBattle）。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IMAGE_ROOT = ROOT / "assets" / "resource"


class TestDemonBetaNavigationAndSelection(unittest.TestCase):
    def test_spec_beta_and_battle_script_mapping(self):
        from agent.battle.demon_pillar_gamma_script import (
            BATTLE_SCRIPT_DEMON_PILLAR_BETA,
            BATTLE_SCRIPT_DEMON_PILLAR_GAMMA,
        )
        from agent.flow.demon_tasks import (
            SPEC_BETA,
            SPEC_GAMMA,
            resolve_demon_spec,
            spec_for_battle_script,
            spec_for_entry,
        )

        self.assertEqual(SPEC_BETA.key, "beta")
        self.assertEqual(SPEC_BETA.entry, "魔神柱β-调度")
        self.assertEqual(SPEC_BETA.task_name, "魔神柱战·阔边帽β")
        self.assertEqual(SPEC_BETA.lostbelt_no, 2)
        self.assertEqual(SPEC_BETA.difficulty, "beta")
        self.assertEqual(SPEC_BETA.difficulty_symbol, "β")
        self.assertEqual(SPEC_BETA.config_filename, "demon_pillar_beta.json")
        self.assertEqual(SPEC_BETA.battle_script, BATTLE_SCRIPT_DEMON_PILLAR_BETA)
        self.assertNotEqual(SPEC_BETA.battle_script, BATTLE_SCRIPT_DEMON_PILLAR_GAMMA)
        self.assertEqual(resolve_demon_spec({"quest": "beta"}), SPEC_BETA)
        self.assertEqual(spec_for_entry(SPEC_BETA.entry), SPEC_BETA)
        self.assertEqual(
            spec_for_battle_script(BATTLE_SCRIPT_DEMON_PILLAR_BETA), SPEC_BETA
        )
        self.assertEqual(
            spec_for_battle_script(BATTLE_SCRIPT_DEMON_PILLAR_GAMMA), SPEC_GAMMA
        )
        # 面板 OCR 拆成两段时，合并后的整行标题应命中；其它魔神柱不误命中
        self.assertTrue(SPEC_BETA.title_matches("阔边帽·默示录追忆战β"))
        self.assertTrue(SPEC_BETA.title_matches("国边相·默示录追忆战β"))
        self.assertFalse(SPEC_BETA.title_matches("旋涡·剃刀追忆战γ"))
        self.assertFalse(SPEC_BETA.title_matches("马亚尔·永恒追忆战δ"))

    def test_classify_beta_and_alpha(self):
        import agent.flow.demon_pillar as dp

        self.assertEqual(dp.classify_difficulty_text("阔边帽·默示录追忆战β"), "beta")
        self.assertEqual(dp.classify_difficulty_text("追忆战B"), "beta")
        self.assertEqual(dp.classify_difficulty_text("追忆战8"), "unknown")
        self.assertEqual(dp.classify_difficulty_text("阔边帽·默示录追忆战α"), "alpha")
        self.assertEqual(dp.classify_difficulty_text("追忆战A"), "alpha")

    def test_find_target_rows_merges_split_beta_title_from_real_ocr(self):
        """2026-12-26 实机截图 OCR：β 行标题被拆成「阔边帽」+「·默示录追忆战β」两框。"""
        import agent.flow.demon_pillar as dp
        from agent.flow.demon_tasks import SPEC_BETA

        items = [
            ("上次执行", (617, 242, 71, 33)),
            ("推荐", (1128, 239, 62, 25)),
            ("职阶", (1180, 242, 44, 23)),
            ("阔边帽", (777, 260, 63, 20)),
            ("·默示录追忆战β", (830, 259, 158, 22)),
            ("等级110*★★倾向", (1106, 259, 119, 28)),
            ("AP 40", (784, 332, 60, 24)),
            ("击破次数", (937, 308, 84, 28)),
            ("2", (1000, 334, 21, 28)),
            ("阔边帽·默示录追忆战α", (776, 447, 213, 22)),
            ("AP40", (784, 520, 60, 23)),
            ("击破次数", (938, 498, 82, 24)),
        ]
        rows = dp.find_target_rows(items, SPEC_BETA)
        self.assertEqual(rows, [(777, 259, 211, 22), (776, 447, 213, 22)])

    def test_select_beta_uses_alpha_neighbor_when_beta_suffix_unreadable(self):
        import agent.flow.demon_pillar as dp
        from agent.flow.demon_tasks import SPEC_BETA

        items = [
            ("阔边帽", (777, 260, 63, 20)),
            ("·默示录追忆战β", (830, 259, 158, 22)),
            ("阔边帽·默示录追忆战α", (776, 447, 213, 22)),
            ("AP 40", (784, 332, 60, 24)),
        ]
        beta_box = (777, 259, 211, 22)
        alpha_box = (776, 447, 213, 22)

        def make_ocr(beta_suffix: str):
            def ocr(frame, roi):
                if roi == dp.ROI_QUEST_PANEL:
                    return items
                if roi == dp.ROI_AP_READOUT:
                    return [("行动力 100/140", (179, 660, 130, 26))]
                center_y = roi[1] + roi[3] // 2
                if abs(center_y - (beta_box[1] + beta_box[3] / 2)) < 45:
                    return [(beta_suffix, (roi[0], beta_box[1], roi[2], 20))]
                if abs(center_y - (alpha_box[1] + alpha_box[3] / 2)) < 45:
                    return [("追忆战α", (roi[0], alpha_box[1], roi[2], 20))]
                return []
            return ocr

        # β 后缀直接读出来：直接命中 β 行
        clicks: list[tuple[int, int]] = []
        sel = dp.SelectDemonQuest(
            lambda: "beta_panel",
            lambda x, y: clicks.append((x, y)) or True,
            make_ocr("追忆战β"),
            sleep=lambda _s: None,
            spec=SPEC_BETA,
        )
        result = sel.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.row_box, beta_box)
        self.assertEqual(clicks, [dp.row_click_point(beta_box)])
        self.assertTrue(any("识别到 β" in line for line in result.trace))

        # β 被读成歧义 8：利用下方新出现的 α 行（α 的上一行 = β）推断
        clicks2: list[tuple[int, int]] = []
        sel2 = dp.SelectDemonQuest(
            lambda: "beta_panel",
            lambda x, y: clicks2.append((x, y)) or True,
            make_ocr("追忆战8"),
            sleep=lambda _s: None,
            spec=SPEC_BETA,
        )
        result2 = sel2.run()
        self.assertTrue(result2.ok, result2.reason)
        self.assertEqual(result2.row_box, beta_box)
        self.assertTrue(any("α 的上一行" in line for line in result2.trace))

    def test_goto_lostbelt_no2_pans_until_clipped_label_visible(self):
        import agent.flow.demon_pillar as dp
        from agent.flow.demon_tasks import SPEC_BETA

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
            ("阔边帽", (777, 260, 63, 20)),
            ("·默示录追忆战β", (830, 259, 158, 22)),
            ("阔边帽·默示录追忆战α", (776, 447, 213, 22)),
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
                    return [("Lostbelt-No.2", (450, 390, 200, 30))]
                if state["swipes"] >= len(dp.PAN_SWIPES):
                    return [("ostbelt-No.2", (0, 390, 129, 21))]
                return []
            return []

        nav = dp.GotoDemonPillar(
            lambda: state["frame"],
            click,
            _Lib(),
            ocr,
            swipe=swipe,
            sleep=lambda _s: None,
            spec=SPEC_BETA,
        )
        result = nav.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(len(swipes), len(dp.PAN_SWIPES) + 1)
        self.assertEqual(swipes[len(dp.PAN_SWIPES)], dp.PAN_SWIPES_NO4_EXTRA[0])
        self.assertEqual(clicks, [(550, 320)])
        self.assertTrue(any("裁切" in line for line in result.trace))

    def test_beta_pipeline_interface_and_page_gate_registered(self):
        from agent.flow.demon_tasks import TASK_ENTRY_BETA
        from agent.flow.page_gate import TASK_RESTART_NODE

        beta = json.loads(
            (IMAGE_ROOT / "base" / "pipeline" / "86_demon_pillar_beta.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(beta[TASK_ENTRY_BETA]["next"], ["魔神柱β-续战入口"])
        entry = beta["魔神柱β-续战入口"]
        self.assertEqual(entry["action"]["param"]["custom_action"], "demon_run_entry")
        self.assertEqual(
            entry["action"]["param"]["custom_action_param"], {"quest": "beta"}
        )
        self.assertEqual(
            beta["魔神柱β-进入副本"]["action"]["param"]["custom_action_param"],
            {"quest": "beta"},
        )
        self.assertEqual(
            beta["魔神柱β-选关卡"]["action"]["param"]["custom_action_param"],
            {"quest": "beta"},
        )
        self.assertEqual(beta["魔神柱β-选关卡"]["next"], ["助战-选择", "战斗-识别出战从者"])
        self.assertEqual(TASK_RESTART_NODE[TASK_ENTRY_BETA], "魔神柱β-归位")

        data = json.loads((ROOT / "interface.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data["task"]), 8)
        task = next(t for t in data["task"] if t.get("entry") == TASK_ENTRY_BETA)
        self.assertEqual(task["name"], "魔神柱战·阔边帽β")
        self.assertEqual(task["label"], "魔神柱战（终章 2.0 · 阔边帽·默示录 追忆战 β）")
        self.assertTrue(task.get("features"))
        self.assertTrue(any("沿用旋涡γ" in f for f in task["features"]))
        self.assertEqual(data["version"], "0.19.10")

    def test_auto_battle_has_beta_gamma_script_alias(self):
        """阔边帽β 沿用旋涡 γ 的 DemonPillarGammaBattle 战斗计划。"""
        import inspect

        import agent.custom.auto_battle as ab
        from agent.battle.demon_pillar_gamma_script import (
            BATTLE_SCRIPT_DEMON_PILLAR_BETA,
            DemonPillarGammaBattle,
        )
        from agent.flow.demon_tasks import SPEC_BETA

        src = inspect.getsource(ab.AutoBattleAction.run)
        self.assertIn("BATTLE_SCRIPT_DEMON_PILLAR_BETA", src)
        self.assertIn("DemonPillarGammaBattle", src)
        self.assertEqual(SPEC_BETA.battle_script, BATTLE_SCRIPT_DEMON_PILLAR_BETA)
        # 脚本类本身不区分关卡，β 直接复用同一套三回合决策
        self.assertTrue(callable(DemonPillarGammaBattle().decide))


class TestDemonBetaConfigQueueAndGui(unittest.TestCase):
    def test_config_queue_and_support_are_independent_from_gamma(self):
        from agent.flow.demon_pillar_config import (
            DemonPillarConfig,
            DemonPillarConfigStore,
            INFINITE_QUEUE_SUFFIX,
            TASK_ENTRY_BETA,
            TASK_ENTRY_GAMMA,
            is_demon_entry,
            is_infinite_for_entry,
            is_infinite_queue_label,
            runs_for_entry,
        )
        from agent.flow.task_support import TASK_SUPPORT_LABELS
        from app.client import expand_task_queue

        self.assertTrue(is_demon_entry(TASK_ENTRY_BETA))
        self.assertIn(TASK_ENTRY_BETA, TASK_SUPPORT_LABELS)
        self.assertIn("阔边帽·默示录 追忆战 β", TASK_SUPPORT_LABELS[TASK_ENTRY_BETA])
        with tempfile.TemporaryDirectory() as tmp:
            beta_store = DemonPillarConfigStore(
                Path(tmp) / "beta.json", entry=TASK_ENTRY_BETA
            )
            gamma_store = DemonPillarConfigStore(
                Path(tmp) / "gamma.json", entry=TASK_ENTRY_GAMMA
            )
            self.assertEqual(beta_store.entry, TASK_ENTRY_BETA)
            self.assertEqual(beta_store.quest_label, "阔边帽·默示录 追忆战 β")
            beta_store.set(DemonPillarConfig(runs=5, fruit="青铜果实", infinite=True))
            gamma_store.set(DemonPillarConfig(runs=3, fruit="白银果实"))
            self.assertEqual(runs_for_entry(TASK_ENTRY_BETA, beta_store), 5)
            self.assertTrue(is_infinite_for_entry(TASK_ENTRY_BETA, beta_store))
            self.assertEqual(runs_for_entry(TASK_ENTRY_GAMMA, gamma_store), 3)
            self.assertFalse(is_infinite_for_entry(TASK_ENTRY_GAMMA, gamma_store))
            self.assertIn("阔边帽·默示录 追忆战 β", beta_store.describe())
            self.assertIn("青铜果实", beta_store.describe())

            out = expand_task_queue(
                [("魔神柱战·阔边帽β", TASK_ENTRY_BETA)],
                demon_configs={TASK_ENTRY_BETA: (3, False)},
            )
            self.assertEqual(
                out,
                [
                    ("魔神柱战·阔边帽β（第 1/3 次）", TASK_ENTRY_BETA),
                    ("魔神柱战·阔边帽β（第 2/3 次）", TASK_ENTRY_BETA),
                    ("魔神柱战·阔边帽β（第 3/3 次）", TASK_ENTRY_BETA),
                ],
            )
            out_inf = expand_task_queue(
                [("魔神柱战·阔边帽β", TASK_ENTRY_BETA)],
                demon_configs={TASK_ENTRY_BETA: (1, True)},
            )
            self.assertEqual(
                out_inf,
                [(f"魔神柱战·阔边帽β{INFINITE_QUEUE_SUFFIX}", TASK_ENTRY_BETA)],
            )
            self.assertTrue(
                is_infinite_queue_label(
                    f"魔神柱战·阔边帽β{INFINITE_QUEUE_SUFFIX}", TASK_ENTRY_BETA
                )
            )

    def test_task_page_shows_and_saves_beta_settings_independently(self):
        try:
            from PySide6.QtWidgets import QApplication
        except Exception:  # noqa: BLE001
            self.skipTest("需要 PySide6")
        from agent.flow.daily_config import DailyQuestConfigStore
        from agent.flow.demon_pillar_config import (
            DemonPillarConfigStore,
            TASK_ENTRY_BETA,
            TASK_ENTRY_GAMMA,
        )
        from agent.flow.task_support import TaskSupportStore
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
            page._demon_beta_store = DemonPillarConfigStore(
                Path(tmp) / "beta.json", entry=TASK_ENTRY_BETA
            )
            page._support_store = TaskSupportStore(Path(tmp) / "support.json")
            page.load(
                [
                    TaskSpec(
                        name="魔神柱战·旋涡γ",
                        label="魔神柱战·旋涡γ",
                        entry=TASK_ENTRY_GAMMA,
                    ),
                    TaskSpec(
                        name="魔神柱战·阔边帽β",
                        label="魔神柱战·阔边帽β",
                        entry=TASK_ENTRY_BETA,
                    ),
                ]
            )
            page.list.clearSelection()
            page.list.item(1).setSelected(True)
            self.assertFalse(page._demon_box.isHidden())
            self.assertFalse(page._demon_support_box.isHidden())
            page._demon_runs.setValue(7)
            idx = page._demon_fruit.findData("赤铜果实")
            page._demon_fruit.setCurrentIndex(idx)
            saved_beta = DemonPillarConfigStore(
                Path(tmp) / "beta.json", entry=TASK_ENTRY_BETA
            ).load()
            saved_gamma = DemonPillarConfigStore(
                Path(tmp) / "gamma.json", entry=TASK_ENTRY_GAMMA
            ).load()
            self.assertEqual(saved_beta.runs, 7)
            self.assertEqual(saved_beta.fruit, "赤铜果实")
            self.assertEqual(saved_gamma.runs, 1, "γ 配置不应被 β 修改")
            self.assertEqual(page.demon_config(TASK_ENTRY_BETA), (7, False))
            self.assertIn("阔边帽·默示录 追忆战 β", page._demon_status.text())


if __name__ == "__main__":
    unittest.main()