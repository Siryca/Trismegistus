"""每日任务列表的公共 ROI / 行动力解析（agent/flow/daily_roi.py）与选关 pipeline 接线。

（原 tests/test_select_daily.py：旧的「按 AP 自动挑可打难度」选择器 SelectDailyQuest
已在 0.13.0 删除，只留下仍被 select_fixed_quest / refill_ap 共用的 parse_ap / read_ap
与 pipeline 接线断言。）
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TestParseAp(unittest.TestCase):
    def test_parse_ap_variants(self):
        from agent.flow.daily_roi import parse_ap

        self.assertEqual(parse_ap([("35/140", (0, 0, 10, 10))]), 35)
        self.assertEqual(parse_ap([("行动力35/140", (0, 0, 10, 10))]), 35)
        # 2026-12-26 05:50 实机：宽 ROI OCR 丢斜杠「行动力27140」应还原为 27，
        # 且不能被同一 ROI 里混入的噪声块「0/9」干扰。
        self.assertEqual(
            parse_ap(
                [
                    ("行动力27140", (180, 663, 131, 20)),
                    ("0/9", (345, 661, 39, 23)),
                ]
            ),
            27,
        )
        # 无斜杠但无法合法切分（714 超过上限 300 / 14|0200 首位 0 非法）→ fail-closed
        self.assertIsNone(parse_ap([("行动力714200", (0, 0, 10, 10))]))
        self.assertEqual(parse_ap([("行动力100140", (0, 0, 10, 10))]), 100)
        # 黄金果实溢出态（176/140）是合法的
        self.assertEqual(parse_ap([("176/140", (0, 0, 10, 10))]), 176)
        self.assertEqual(parse_ap([("行动力176140", (0, 0, 10, 10))]), 176)
        self.assertIsNone(parse_ap([("AP10", (0, 0, 10, 10))]))
        self.assertIsNone(parse_ap([("140/35", (0, 0, 10, 10))]))
        self.assertIsNone(parse_ap([]))

    def test_read_ap_falls_back_to_narrow_then_tight_roi(self):
        from agent.flow.daily_roi import (
            ROI_AP,
            ROI_AP_NARROW,
            ROI_AP_TIGHT,
            read_ap,
        )

        calls = []

        def ocr(_frame, roi):
            calls.append(roi)
            if roi in (ROI_AP, ROI_AP_NARROW):
                return [("行云流水", (0, 0, 10, 10))]  # 宽/左侧窄 ROI 把标签读花
            return [("38/140", (0, 0, 10, 10))]

        self.assertEqual(read_ap(ocr, object()), 38)
        self.assertEqual(calls, [ROI_AP, ROI_AP_NARROW, ROI_AP_TIGHT])

    def test_read_ap_swallows_ocr_errors(self):
        from agent.flow.daily_roi import read_ap

        def ocr(_frame, _roi):
            raise RuntimeError("ocr boom")

        self.assertIsNone(read_ap(ocr, object()))


class TestPipelineWiring(unittest.TestCase):
    def _nodes(self):
        nodes = {}
        for path in (ROOT / "assets/resource/base/pipeline").glob("*.json"):
            nodes.update(json.loads(path.read_text(encoding="utf-8")))
        return nodes

    def test_daily_list_goes_to_selector(self):
        nodes = self._nodes()
        self.assertIn("日常-选择可用难度", nodes)
        # 2026-12-19 Phase 2：进每日任务列表改为 Custom goto_daily 节点（主线-进入每日任务）
        self.assertEqual(
            nodes["主线-进入每日任务"]["next"], ["日常-选择可用难度"]
        )
        param = nodes["日常-选择可用难度"]["action"]["param"]
        self.assertEqual(param["custom_action"], "select_daily_quest")

    def test_old_fixed_mid_node_removed(self):
        nodes = self._nodes()
        self.assertNotIn("日常-选中级关卡-点中级", nodes)
        self.assertNotIn("日常-选中级关卡", nodes)


if __name__ == "__main__":
    unittest.main()