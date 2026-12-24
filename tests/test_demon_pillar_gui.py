"""任务页右侧栏：魔神柱战运行次数设置（1~99，自动保存 config/demon_pillar.json）。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _has_pyside() -> bool:
    try:
        from PySide6 import QtWidgets  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


needs_pyside = unittest.skipUnless(_has_pyside(), "需要 PySide6")


@needs_pyside
class TestDemonPillarPanel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def _page(self, tmp):
        from agent.flow.daily_config import DailyQuestConfigStore
        from agent.flow.demon_pillar_config import DemonPillarConfigStore, TASK_ENTRY
        from agent.flow.task_support import TASK_QP_ENTRY
        from app.client import TaskSpec
        from app.window import TaskPage

        page = TaskPage()
        page._daily_store = DailyQuestConfigStore(Path(tmp) / "daily.json")
        page._demon_store = DemonPillarConfigStore(Path(tmp) / "demon_pillar.json")
        page.load(
            [
                TaskSpec(name="回主界面", label="回主界面", entry="回主界面"),
                TaskSpec(name="魔神柱战", label="魔神柱战", entry=TASK_ENTRY),
                TaskSpec(name="每日任务", label="每日任务", entry="主线调度"),
                TaskSpec(name="刷量子本", label="刷量子本", entry=TASK_QP_ENTRY),
            ]
        )
        return page

    @staticmethod
    def _select(page, row):
        page.list.clearSelection()
        page.list.item(row).setSelected(True)

    def test_panel_visibility_and_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = self._page(tmp)
            self.assertTrue(page._demon_box.isHidden())
            self._select(page, 1)
            self.assertFalse(page._demon_box.isHidden())
            self.assertTrue(page._support_box.isHidden())
            self.assertTrue(page._daily_box.isHidden())
            self.assertTrue(page._daily_support_box.isHidden())
            self.assertEqual(page._demon_runs.minimum(), 1)
            self.assertEqual(page._demon_runs.maximum(), 99)
            self.assertEqual(page._demon_runs.value(), 1)
            self.assertEqual(page.demon_runs(), 1)

            # 切到其它任务 → 隐藏
            self._select(page, 2)
            self.assertTrue(page._demon_box.isHidden())
            # 多选包含魔神柱 → 也隐藏
            page.list.item(1).setSelected(True)
            self.assertTrue(page._demon_box.isHidden())

    def test_runs_auto_saved_and_reloaded(self):
        from agent.flow.demon_pillar_config import DemonPillarConfigStore, TASK_ENTRY

        with tempfile.TemporaryDirectory() as tmp:
            page = self._page(tmp)
            self._select(page, 1)
            page._demon_runs.setValue(7)
            self.assertEqual(page.demon_runs(), 7)
            saved = DemonPillarConfigStore(Path(tmp) / "demon_pillar.json").load()
            self.assertEqual(saved.runs, 7)
            self.assertIn("7 次", page._demon_status.text())

            # 重新打开任务页：回填 7
            page2 = self._page(tmp)
            self._select(page2, 1)
            self.assertEqual(page2._demon_runs.value(), 7)
            self.assertEqual(page2.demon_runs(), 7)

            # 超出范围由 QSpinBox 夹到 1~99
            page2._demon_runs.setValue(100)
            self.assertEqual(page2._demon_runs.value(), 99)
            self.assertEqual(page2.demon_runs(), 99)
            page2._demon_runs.setValue(0)
            self.assertEqual(page2._demon_runs.value(), 1)
            self.assertEqual(page2.demon_runs(), 1)


if __name__ == "__main__":
    unittest.main()