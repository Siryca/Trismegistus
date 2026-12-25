"""任务页右侧栏：魔神柱战运行次数与任务级指定助战。"""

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
        from agent.flow.task_support import TASK_QP_ENTRY, TaskSupportStore
        from app.client import TaskSpec
        from app.window import TaskPage

        page = TaskPage()
        page._daily_store = DailyQuestConfigStore(Path(tmp) / "daily.json")
        page._demon_store = DemonPillarConfigStore(Path(tmp) / "demon_pillar.json")
        page._support_store = TaskSupportStore(Path(tmp) / "task_support.json")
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
            self.assertTrue(page._demon_support_box.isHidden())
            self._select(page, 1)
            self.assertFalse(page._demon_box.isHidden())
            self.assertFalse(page._demon_support_box.isHidden())
            self.assertTrue(page._support_box.isHidden())
            self.assertTrue(page._daily_box.isHidden())
            self.assertTrue(page._daily_support_box.isHidden())
            self.assertEqual(page._demon_runs.minimum(), 1)
            self.assertEqual(page._demon_runs.maximum(), 99)
            self.assertEqual(page._demon_runs.value(), 1)
            self.assertEqual(page.demon_runs(), 1)
            self.assertEqual(page._demon_fruit.currentData(), "黄金果实")
            self.assertIsNone(page._demon_support_fields.servant.currentData())
            self.assertIsNone(page._demon_support_fields.ce.currentData())
            self.assertEqual(page._demon_support_fields.friend.text(), "")

            # 切到其它任务 → 隐藏
            self._select(page, 2)
            self.assertTrue(page._demon_box.isHidden())
            self.assertTrue(page._demon_support_box.isHidden())
            # 多选包含魔神柱 → 也隐藏
            page.list.item(1).setSelected(True)
            self.assertTrue(page._demon_box.isHidden())
            self.assertTrue(page._demon_support_box.isHidden())

    def test_runs_auto_saved_and_reloaded(self):
        from agent.flow.demon_pillar_config import DemonPillarConfigStore

        with tempfile.TemporaryDirectory() as tmp:
            page = self._page(tmp)
            self._select(page, 1)
            page._demon_runs.setValue(7)
            idx = page._demon_fruit.findData("白银果实")
            self.assertGreaterEqual(idx, 0)
            page._demon_fruit.setCurrentIndex(idx)
            self.assertEqual(page.demon_runs(), 7)
            saved = DemonPillarConfigStore(Path(tmp) / "demon_pillar.json").load()
            self.assertEqual(saved.runs, 7)
            self.assertEqual(saved.fruit, "白银果实")
            self.assertIn("7 次", page._demon_status.text())
            self.assertIn("白银果实", page._demon_status.text())

            # 重新打开任务页：回填 7 与白银果实
            page2 = self._page(tmp)
            self._select(page2, 1)
            self.assertEqual(page2._demon_runs.value(), 7)
            self.assertEqual(page2.demon_runs(), 7)
            self.assertEqual(page2._demon_fruit.currentData(), "白银果实")

            # 超出范围由 QSpinBox 夹到 1~99
            page2._demon_runs.setValue(100)
            self.assertEqual(page2._demon_runs.value(), 99)
            self.assertEqual(page2.demon_runs(), 99)
            page2._demon_runs.setValue(0)
            self.assertEqual(page2._demon_runs.value(), 1)
            self.assertEqual(page2.demon_runs(), 1)

    def test_infinite_toggle_auto_saved_and_reloaded(self):
        from agent.flow.demon_pillar_config import DemonPillarConfigStore

        with tempfile.TemporaryDirectory() as tmp:
            page = self._page(tmp)
            self._select(page, 1)
            self.assertFalse(page._demon_infinite.isChecked())
            self.assertFalse(page.demon_infinite())
            self.assertTrue(page._demon_runs.isEnabled())

            # 保留有限次数值，再勾选无限次数
            page._demon_runs.setValue(4)
            page._demon_infinite.setChecked(True)
            self.assertFalse(page._demon_runs.isEnabled())
            self.assertTrue(page.demon_infinite())
            self.assertEqual(page.demon_runs(), 4)
            saved = DemonPillarConfigStore(Path(tmp) / "demon_pillar.json").load()
            self.assertTrue(saved.infinite)
            self.assertEqual(saved.runs, 4)
            self.assertIn("无限次", page._demon_status.text())

            # 重新打开任务页：回填无限开关并禁用次数输入
            page2 = self._page(tmp)
            self._select(page2, 1)
            self.assertTrue(page2._demon_infinite.isChecked())
            self.assertFalse(page2._demon_runs.isEnabled())
            self.assertTrue(page2.demon_infinite())
            self.assertEqual(page2._demon_runs.value(), 4)
            self.assertIn("无限次", page2._demon_status.text())

            # 取消勾选 → 恢复有限次数编辑并保存
            page2._demon_infinite.setChecked(False)
            self.assertTrue(page2._demon_runs.isEnabled())
            self.assertFalse(page2.demon_infinite())
            saved2 = DemonPillarConfigStore(Path(tmp) / "demon_pillar.json").load()
            self.assertFalse(saved2.infinite)
            self.assertEqual(saved2.runs, 4)
            self.assertIn("4 次", page2._demon_status.text())

    def test_task_support_auto_saved_per_demon_entry(self):
        from agent.flow.task_support import TASK_DEMON_ENTRY, TaskSupportStore

        with tempfile.TemporaryDirectory() as tmp:
            page = self._page(tmp)
            self._select(page, 1)
            fields = page._demon_support_fields
            target = -1
            for i in range(fields.servant.count()):
                if "阿尔托莉雅·卡斯特" in fields.servant.itemText(i):
                    target = i
                    break
            self.assertGreater(target, 0)
            fields.servant.setCurrentIndex(target)
            ce_target = -1
            for i in range(fields.ce.count()):
                if "万华镜" in fields.ce.itemText(i):
                    ce_target = i
                    break
            self.assertGreater(ce_target, 0)
            fields.ce.setCurrentIndex(ce_target)
            fields.friend.setText("伊兰迪斯")
            page._on_demon_support_changed()

            store = TaskSupportStore(Path(tmp) / "task_support.json")
            cfg = store.load(TASK_DEMON_ENTRY)
            self.assertEqual(cfg.servant, "阿尔托莉雅·卡斯特")
            self.assertEqual(cfg.servant_ids, ("504500",))
            self.assertEqual(cfg.ce, "万华镜")
            self.assertEqual(cfg.ce_ids, ("9400340",))
            self.assertEqual(cfg.friend, "伊兰迪斯")
            self.assertIn("仅魔神柱战", page._demon_support_status.text())

            # 切到别的任务 → 隐藏；切回 → 回填
            self._select(page, 0)
            self.assertTrue(page._demon_support_box.isHidden())
            self._select(page, 1)
            self.assertFalse(page._demon_support_box.isHidden())
            self.assertEqual(fields.servant.currentData(), 504500)
            self.assertEqual(fields.ce.currentData(), 9400340)
            self.assertEqual(fields.friend.text(), "伊兰迪斯")

            # 清空三项 → 删除该任务条目（回退全局助战）
            fields.servant.setCurrentIndex(0)
            fields.ce.setCurrentIndex(0)
            fields.friend.setText("")
            page._on_demon_support_changed()
            self.assertFalse(store.load(TASK_DEMON_ENTRY).has_support())


if __name__ == "__main__":
    unittest.main()