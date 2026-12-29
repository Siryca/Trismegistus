"""智能通关规划核心（阶段一：离线仿真 + 多策略候选方案）。

对外主要入口：
- :class:`SmartScenario` / :func:`SmartScenario.from_dict`：输入场景；
- :func:`plan_candidates`：一次生成最速 / 最稳定 / 最少回合 / 低操作 / 均衡方案；
- :class:`PlanCandidate`：候选方案与指标、中文摘要；
- :mod:`agent.smart.bridge`：候选方案 → 现有 ``decider.Action`` / 文本报告。
"""

from agent.smart.bridge import (
    candidate_to_battle_actions,
    format_candidate,
    format_report,
)
from agent.smart.models import (
    DEFAULT_STRATEGIES,
    STRATEGY_DESCRIPTIONS,
    STRATEGY_LABELS,
    CraftEssenceSpec,
    Effect,
    EnemySpec,
    PartyMember,
    PlanCandidate,
    PlanMetrics,
    PlanningReport,
    PlanTurn,
    QuestSpec,
    ServantProfile,
    SkillSpec,
    SmartAction,
    SmartCard,
    SmartScenario,
    Strategy,
    WaveSpec,
)
from agent.smart.roster import (
    RosterOption,
    RosterReport,
    SmartRoster,
    format_roster_option,
    format_roster_report,
    plan_roster,
)
from agent.smart.search import SmartPlanner, plan_candidates
from agent.smart.simulator import BattleSimulator, SimulationError

__all__ = [
    "BattleSimulator",
    "CraftEssenceSpec",
    "DEFAULT_STRATEGIES",
    "Effect",
    "EnemySpec",
    "PartyMember",
    "PlanCandidate",
    "PlanMetrics",
    "PlanTurn",
    "PlanningReport",
    "RosterOption",
    "RosterReport",
    "SmartRoster",
    "QuestSpec",
    "STRATEGY_DESCRIPTIONS",
    "STRATEGY_LABELS",
    "ServantProfile",
    "SimulationError",
    "SkillSpec",
    "SmartAction",
    "SmartCard",
    "SmartPlanner",
    "SmartScenario",
    "Strategy",
    "WaveSpec",
    "candidate_to_battle_actions",
    "format_candidate",
    "format_report",
    "format_roster_option",
    "format_roster_report",
    "plan_candidates",
    "plan_roster",
]