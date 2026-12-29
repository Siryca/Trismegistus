"""智能通关方案与现有战斗执行层/文本报告之间的桥接。"""

from __future__ import annotations

from typing import Any

from agent.smart.models import PlanCandidate, PlanningReport, PlanTurn


def candidate_to_battle_actions(candidate: PlanCandidate) -> tuple[tuple[Any, ...], ...]:
    """把候选方案按回合转换为 ``agent.battle.decider.Action`` 二维元组。

    仅做数据转换，不点击游戏；后续接入 ``BattleRuntime`` 时可按回合逐条下发，
    并保留原有停止判据、点击校验与安全降级。
    """
    out: list[tuple[Any, ...]] = []
    for turn in candidate.turns:
        out.append(tuple(action.to_battle_action() for action in turn.actions))
    return tuple(out)


def candidate_to_turn_actions(turn: PlanTurn) -> tuple[Any, ...]:
    """单回合动作转换（便于逐帧/逐动作调试）。"""
    return tuple(action.to_battle_action() for action in turn.actions)


def format_candidate(candidate: PlanCandidate) -> str:
    """把单个候选方案格式化为多行中文报告。"""
    lines = [
        f"【{candidate.title}】策略={candidate.strategy_label}",
        f"  回合数：{candidate.metrics.turns}",
        f"  预计耗时：{candidate.metrics.estimated_seconds:.1f} 秒",
        (
            f"  操作：{candidate.metrics.operations} 次"
            f"（技能 {candidate.metrics.skill_uses} / 宝具 {candidate.metrics.np_uses}"
            f" / 指令卡 {candidate.metrics.card_uses}）"
        ),
        (
            "  最低伤害下限：可稳定击杀"
            if candidate.metrics.guaranteed_win
            else "  最低伤害下限：可能需要补刀/额外回合"
        ),
    ]
    for turn in candidate.turns:
        parts: list[str] = []
        for action in turn.actions:
            if action.kind == "skill":
                parts.append(f"{action.slot}#{action.index}技能")
            elif action.kind == "np":
                parts.append(f"{action.slot}号位宝具")
            else:
                label = {
                    "buster": "红卡",
                    "arts": "蓝卡",
                    "quick": "绿卡",
                }.get(action.card_type or "", "指令卡")
                parts.append(f"{action.owner_slot}号{label}")
        lines.append(f"  T{turn.turn}（第{turn.wave}波）：" + " → ".join(parts))
    if candidate.notes:
        for note in candidate.notes:
            lines.append(f"  说明：{note}")
    return "\n".join(lines)


def format_report(report: PlanningReport) -> str:
    """把整份规划报告格式化为 CLI / 日志友好的多行文本。"""
    lines = [f"智能通关规划：{report.scenario_name}"]
    if not report.candidates:
        lines.append("未找到可行方案。")
    for index, candidate in enumerate(report.candidates, start=1):
        lines.append("")
        lines.append(f"方案 {index}：")
        lines.append(format_candidate(candidate))
    if report.warnings:
        lines.append("")
        lines.append("告警：")
        for warning in report.warnings:
            lines.append(f"- {warning}")
    return "\n".join(lines)


__all__ = [
    "candidate_to_battle_actions",
    "candidate_to_turn_actions",
    "format_candidate",
    "format_report",
]