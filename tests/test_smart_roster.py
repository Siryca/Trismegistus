"""智能通关自动编队搜索（从者池粗筛 + 精算）测试。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.smart.models import Strategy  # noqa: E402
from agent.smart.roster import (  # noqa: E402
    SmartRoster,
    format_roster_option,
    format_roster_report,
    looks_like_roster,
    plan_roster,
)

SAMPLE_ROSTER = ROOT / "assets" / "smart" / "sample_roster.json"


def _load_roster() -> SmartRoster:
    return SmartRoster.from_dict(json.loads(SAMPLE_ROSTER.read_text(encoding="utf-8")))


class TestSmartRoster(unittest.TestCase):
    def test_sample_roster_roundtrip_and_validation(self) -> None:
        raw = json.loads(SAMPLE_ROSTER.read_text(encoding="utf-8"))
        self.assertTrue(looks_like_roster(raw))
        self.assertFalse(looks_like_roster({"party": [], "quest": {}}))
        roster = SmartRoster.from_dict(raw)
        self.assertGreaterEqual(len(roster.members), 3)
        restored = SmartRoster.from_dict(roster.to_dict())
        self.assertEqual(len(restored.members), len(roster.members))
        self.assertEqual(restored.quest.name, roster.quest.name)

    def test_party_for_indices_assigns_slots_one_to_three(self) -> None:
        roster = _load_roster()
        party = roster.party_for_indices((2, 0, 1))
        self.assertEqual([member.slot for member in party], [1, 2, 3])
        self.assertEqual(party[0].servant.id, roster.members[2].servant.id)
        scenario = roster.scenario_for((2, 0, 1), rank=1)
        self.assertIn("编队 1", scenario.name)
        scenario.validate()

    def test_invalid_roster_rejected(self) -> None:
        roster = _load_roster()
        raw = roster.to_dict()
        raw["members"] = raw["members"][:2]
        with self.assertRaises(ValueError):
            SmartRoster.from_dict(raw)
        raw = roster.to_dict()
        raw["quest"]["waves"] = []
        with self.assertRaises(ValueError):
            SmartRoster.from_dict(raw)

    def test_plan_roster_returns_multiple_parties_and_formats(self) -> None:
        roster = _load_roster()
        report = plan_roster(
            roster,
            strategies=(Strategy.BALANCED,),
            max_parties=2,
        )
        self.assertTrue(report.options)
        self.assertLessEqual(len(report.options), 2)
        self.assertEqual(report.options[0].candidate.strategy, Strategy.BALANCED)
        parties = {
            tuple(member.servant.id for member in option.scenario.party)
            for option in report.options
        }
        self.assertEqual(len(parties), len(report.options))
        detail = format_roster_option(report.options[0])
        self.assertIn("编队：", detail)
        self.assertIn("粗筛理由：", detail)
        self.assertIn("均衡方案", detail)
        summary = format_roster_report(report)
        self.assertIn(roster.name, summary)
        self.assertIn("次操作", summary)
        payload = report.to_dict()
        self.assertEqual(payload["roster"], roster.name)
        self.assertEqual(len(payload["options"]), len(report.options))

    def test_roster_cli_and_app_main_output(self) -> None:
        from app.main import _run_smart_plan
        from tools.smart_plan import main as cli_main

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli_main(
                [
                    "--roster",
                    str(SAMPLE_ROSTER),
                    "--strategy",
                    "balanced",
                    "--json",
                ]
            )
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["roster"], "示例：从者池自动编队")
        self.assertGreaterEqual(len(data["options"]), 1)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "roster_report.json"
            code = _run_smart_plan(str(SAMPLE_ROSTER), "balanced", True, str(out))
            self.assertEqual(code, 0)
            text = out.read_text(encoding="utf-8")
            self.assertIn("示例：从者池自动编队", text)
            self.assertIn("options", text)


if __name__ == "__main__":
    unittest.main()