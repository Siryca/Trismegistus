"""智能通关离线规划 CLI（阶段一）。

读取一个 SmartScenario JSON，生成最速 / 最稳定 / 最少回合 / 低操作 / 均衡
多策略候选方案，输出中文报告或 JSON。

用法：
    python tools/smart_plan.py --scenario path/to/scenario.json
    python tools/smart_plan.py --scenario path/to/scenario.json --strategy stable
    python tools/smart_plan.py --scenario path/to/scenario.json --json

示例场景见 assets/smart/sample_scenario.json。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.smart import SmartScenario, Strategy, format_report, plan_candidates  # noqa: E402
from agent.smart.models import STRATEGY_LABELS  # noqa: E402


def _parse_strategy(value: str) -> Strategy:
    text = str(value or "").strip().lower()
    for strategy in Strategy:
        if text in {strategy.value, STRATEGY_LABELS.get(strategy, "").lower()}:
            return strategy
    raise argparse.ArgumentTypeError(f"未知策略: {value!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Trismegistus 智能通关离线规划器")
    parser.add_argument("--scenario", required=True, help="SmartScenario JSON 文件路径")
    parser.add_argument(
        "--strategy",
        action="append",
        type=_parse_strategy,
        help="只生成指定策略，可重复；默认生成全部策略",
    )
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("--beam-width", type=int, default=2, help="跨回合保留路径宽度")
    args = parser.parse_args(argv)

    path = Path(args.scenario)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        scenario = SmartScenario.from_dict(raw)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"读取场景失败: {exc}", file=sys.stderr)
        return 2

    report = plan_candidates(
        scenario,
        strategies=tuple(args.strategy) if args.strategy else None,
        beam_width=max(1, int(args.beam_width)),
    )
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0 if report.candidates else 1


if __name__ == "__main__":
    raise SystemExit(main())