"""智能通关 GUI 配置与规划预览页测试（offscreen，不弹窗）。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _has_pyside() -> bool:
    try:
        import PySide6  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


needs_pyside = unittest.skipUnless(_has_pyside(), "需要 PySide6")
SAMPLE = ROOT / "assets" / "smart" / "sample_scenario.json"
SAMPLE_ROSTER = ROOT / "assets" / "smart" / "sample_roster.json"


class TestSmartPlanConfigStore(unittest.TestCase):
    def test_store_roundtrip_and_normalization(self):
        from agent.smart.config import (
            STRATEGY_ALL,
            SmartPlanConfigStore,
            normalize_strategy_choice,
        )

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smart_plan.json"
            store = SmartPlanConfigStore(path)
            self.assertEqual(store.strategy, STRATEGY_ALL)
            self.assertEqual(store.scenario_path, "")
            store.update(scenario_path=str(SAMPLE), strategy="最速")
            reloaded = SmartPlanConfigStore(path)
            self.assertEqual(reloaded.scenario_path, str(SAMPLE))
            self.assertEqual(reloaded.strategy, "fastest")
            self.assertEqual(normalize_strategy_choice("stable"), "stable")
            self.assertEqual(normalize_strategy_choice("不存在"), STRATEGY_ALL)
            self.assertEqual(normalize_strategy_choice(None), STRATEGY_ALL)

    def test_corrupt_config_falls_back_to_defaults(self):
        from agent.smart.config import SmartPlanConfigStore

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smart_plan.json"
            path.write_text("{bad json", encoding="utf-8")
            store = SmartPlanConfigStore(path)
            self.assertEqual(store.strategy, "all")
            self.assertEqual(store.scenario_path, "")
            path.write_text(json.dumps({"strategy": "low_ops"}), encoding="utf-8")
            reloaded = SmartPlanConfigStore(path)
            self.assertEqual(reloaded.strategy, "low_ops")


@needs_pyside
class TestSmartPlanPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from agent.smart.config import SmartBattleSelectionStore, SmartPlanConfigStore
        from app.smart_page import SmartPlanPage

        self._tmp = tempfile.TemporaryDirectory()
        self.store = SmartPlanConfigStore(Path(self._tmp.name) / "smart_plan.json")
        self.store.update(scenario_path=str(SAMPLE), strategy="all")
        self.selection_store = SmartBattleSelectionStore(
            Path(self._tmp.name) / "smart_plan_selected.json"
        )
        self.page = SmartPlanPage(
            store=self.store, selection_store=self.selection_store
        )

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        self._tmp.cleanup()

    def test_generate_shows_all_candidates_and_details(self):
        from agent.smart import Strategy

        self.assertIn(str(SAMPLE), self.page._scenario_edit.text())
        self.page._generate()
        self.assertIsNotNone(self.page._report)
        self.assertEqual(self.page._candidate_list.count(), 5)
        self.assertIsNotNone(self.page._report.for_strategy(Strategy.FASTEST))
        self.assertIn("最速方案", self.page._detail.toPlainText())
        self.assertIn("已生成 5 个候选方案", self.page._status.text())
        # 切换候选 → 详情跟随
        self.page._candidate_list.setCurrentRow(1)
        self.assertIn("最稳定方案", self.page._detail.toPlainText())

    def test_strategy_filter_single_and_config_saved(self):
        idx = self.page._strategy_combo.findData("low_ops")
        self.assertGreaterEqual(idx, 0)
        self.page._strategy_combo.setCurrentIndex(idx)
        self.assertEqual(self.store.strategy, "low_ops")
        self.page._generate()
        self.assertEqual(self.page._candidate_list.count(), 1)
        self.assertIn("低操作方案", self.page._candidate_list.item(0).text())
        self.assertEqual(self.store.strategy, "low_ops")
        self.assertEqual(self.store.scenario_path, str(SAMPLE))

    def test_apply_selected_saves_current_candidate_for_battle(self):
        # 未生成方案时点击只在状态栏提示
        self.page._apply_selected()
        self.assertIn("请先生成方案", self.page._status.text())
        self.assertIsNone(self.selection_store.load())

        self.page._generate()
        self.page._candidate_list.setCurrentRow(1)  # 最稳定方案
        self.page._apply_selected()
        self.assertIn("设为当前战斗方案", self.page._status.text())
        loaded = self.selection_store.load()
        self.assertIsNotNone(loaded)
        assert loaded is not None
        scenario, strategy, title = loaded
        self.assertEqual(strategy.value, "stable")
        self.assertIn("最稳定", title)
        self.assertEqual(scenario.name, "示例：2波次周回本")

    def test_roster_json_auto_party_generation_and_apply(self):
        idx = self.page._strategy_combo.findData("balanced")
        self.page._strategy_combo.setCurrentIndex(idx)
        self.page._scenario_edit.setText(str(SAMPLE_ROSTER))
        self.page._generate()
        self.assertTrue(self.page._roster_mode)
        self.assertIsNotNone(self.page._report)
        self.assertGreater(self.page._candidate_list.count(), 0)
        detail = self.page._detail.toPlainText()
        self.assertIn("编队：", detail)
        self.assertIn("粗筛理由：", detail)
        self.assertIn("均衡方案", detail)
        self.assertIn("从者池", self.page._status.text())
        self.page._apply_selected()
        loaded = self.selection_store.load()
        self.assertIsNotNone(loaded)
        assert loaded is not None
        scenario, strategy, title = loaded
        self.assertEqual(strategy.value, "balanced")
        self.assertIn("编队", scenario.name)
        self.assertEqual(len(scenario.party), 3)

    def test_missing_or_invalid_scenario_reports_error_without_raising(self):
        self.page._scenario_edit.setText(str(Path(self._tmp.name) / "missing.json"))
        self.page._generate()
        self.assertIsNone(self.page._report)
        self.assertEqual(self.page._candidate_list.count(), 0)
        self.assertIn("读取场景失败", self.page._status.text())

        bad = Path(self._tmp.name) / "bad.json"
        bad.write_text("{}", encoding="utf-8")
        self.page._scenario_edit.setText(str(bad))
        self.page._generate()
        self.assertIn("读取场景失败", self.page._status.text())

    def test_main_window_exposes_smart_plan_page_without_device(self):
        from app.window import MainWindow

        window = MainWindow()
        try:
            self.assertTrue(hasattr(window, "_smart_page"))
            labels = [btn.text() for btn in window._nav_buttons]
            self.assertIn("智能通关", labels)
            self.assertEqual(labels.index("智能通关"), 4)
            self.assertIs(window._stack.widget(4).widget(), window._smart_page)
        finally:
            window.close()
            window.deleteLater()


if __name__ == "__main__":
    unittest.main()