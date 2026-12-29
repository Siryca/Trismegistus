"""智能通关编队搜索（阶段 4A：从备选从者池粗筛多套编队再精算方案）。

目标：用户只提供「可用从者/礼装池 + 关卡」，不手写固定 3 人编队，也能给出
多套候选编队及每套编队对应的最速/最稳定/…方案。计算分两步：

1. **启发式粗筛**（纯静态、毫秒级）：按从者有效 ATK、宝具倍率/类型、技能与
   礼装增伤/充能效果、关卡波次与敌方数量给「从者—关卡」打分，对备选池做
   3 人组合评分（不依赖仿真，不做伤害承诺）；
2. **精确规划**：只对粗筛前 ``max_parties`` 套编队调用 :func:`plan_candidates`
   跑仿真/Beam 搜索，产出对应的多策略候选方案；每套编队复用同一套引擎。

边界：仍是固定关卡/固定从者池下的离线规划，不代替实机编队/助战设置，也不
读取账号仓库（输入是 ``SmartRoster`` JSON）；评分用于排序，不是通关保证。
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Any, Sequence

from agent.smart.bridge import format_candidate
from agent.smart.models import (
    DEFAULT_STRATEGIES,
    PartyMember,
    PlanCandidate,
    QuestSpec,
    SmartScenario,
    Strategy,
)
from agent.smart.search import plan_candidates
from agent.smart.simulator import CARD_MULTIPLIER


@dataclass(frozen=True)
class SmartRoster:
    """备选从者池 + 关卡：自动编队搜索的输入。"""

    name: str
    quest: QuestSpec
    members: tuple[PartyMember, ...]
    max_turns: int = 3
    seed: int = 0
    max_parties: int = 4
    assumptions: tuple[str, ...] = ()

    def validate(self) -> None:
        if len(self.members) < 3:
            raise ValueError("备选从者池至少需要 3 名从者")
        if len(self.members) > 30:
            raise ValueError("备选从者池最多 30 名（避免组合爆炸）")
        if not self.quest.waves:
            raise ValueError("关卡至少需要 1 波敌人")
        for wave in self.quest.waves:
            if not wave.enemies:
                raise ValueError("每一波至少需要 1 个敌人")
            for enemy in wave.enemies:
                if enemy.hp <= 0:
                    raise ValueError(f"敌人生命值必须大于 0: {enemy.name}")
        for member in self.members:
            if member.servant.atk <= 0:
                raise ValueError(f"从者攻击力必须大于 0: {member.servant.name}")
            if len(member.servant.cards) != 5:
                raise ValueError(
                    f"从者配卡必须是 5 张（当前 {len(member.servant.cards)}）: {member.servant.name}"
                )
        if int(self.max_turns) < 1:
            raise ValueError("max_turns 必须 >= 1")
        if int(self.max_parties) < 1:
            raise ValueError("max_parties 必须 >= 1")

    def party_for_indices(self, indices: Sequence[int]) -> tuple[PartyMember, ...]:
        """按选中下标生成 1~3 号位编队（忽略候选模板里的原 slot）。"""
        out: list[PartyMember] = []
        for slot, index in enumerate(indices, start=1):
            member = self.members[int(index)]
            out.append(
                PartyMember(
                    slot=slot,
                    servant=member.servant,
                    skill_levels=member.skill_levels,
                    np_level=member.np_level,
                    ce=member.ce,
                    is_support=member.is_support,
                )
            )
        return tuple(out)

    def scenario_for(
        self, indices: Sequence[int], *, rank: int = 1
    ) -> SmartScenario:
        party = self.party_for_indices(indices)
        scenario = SmartScenario(
            name=f"{self.name} · 编队 {rank}",
            party=party,
            quest=self.quest,
            max_turns=int(self.max_turns),
            seed=int(self.seed),
            assumptions=tuple(self.assumptions),
        )
        scenario.validate()
        return scenario

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "quest": self.quest.to_dict(),
            "members": [member.to_dict() for member in self.members],
            "max_turns": self.max_turns,
            "seed": self.seed,
            "max_parties": self.max_parties,
            "assumptions": list(self.assumptions),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "SmartRoster":
        if not isinstance(raw, dict):
            raise ValueError("智能通关编队池必须是 JSON 对象")
        members_raw = raw.get("members")
        if members_raw is None:
            members_raw = raw.get("roster", ())
        roster = cls(
            name=str(raw.get("name") or "未命名从者池"),
            quest=QuestSpec.from_dict(raw.get("quest", {})),
            members=tuple(PartyMember.from_dict(m) for m in members_raw or ()),
            max_turns=max(1, int(raw.get("max_turns", 3))),
            seed=int(raw.get("seed", 0)),
            max_parties=max(1, min(12, int(raw.get("max_parties", 4)))),
            assumptions=tuple(str(a) for a in raw.get("assumptions", ())),
        )
        roster.validate()
        return roster


@dataclass(frozen=True)
class RosterOption:
    """一套候选编队 + 该编队在某个策略下的完整方案。"""

    scenario: SmartScenario
    candidate: PlanCandidate
    heuristic_score: float
    reasons: tuple[str, ...] = ()

    @property
    def strategy_label(self) -> str:
        return self.candidate.strategy_label

    @property
    def title(self) -> str:
        return f"{self.candidate.title} · {self.party_label()}"

    def party_label(self) -> str:
        return " / ".join(
            f"{member.slot}号位 {member.servant.name}" for member in self.scenario.party
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "heuristic_score": round(float(self.heuristic_score), 3),
            "reasons": list(self.reasons),
            "scenario": self.scenario.to_dict(),
            "candidate": self.candidate.to_dict(),
        }


@dataclass(frozen=True)
class RosterReport:
    """自动编队搜索结果。"""

    roster_name: str
    options: tuple[RosterOption, ...]
    warnings: tuple[str, ...] = ()

    def best(self) -> RosterOption | None:
        return self.options[0] if self.options else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "roster": self.roster_name,
            "options": [option.to_dict() for option in self.options],
            "warnings": list(self.warnings),
        }


def _member_static_score(member: PartyMember) -> tuple[float, str]:
    """从者静态粗评分（ATK / 配卡 / 宝具倍率 / 技能与礼装效果）。"""
    servant = member.servant
    atk = max(1.0, float(member.effective_atk))
    card_avg = sum(CARD_MULTIPLIER[color] for color in servant.cards) / max(1, len(servant.cards))
    np_kind_weight = 1.9 if servant.np_type == "aoe" else 1.6 if servant.np_type == "single" else 0.5
    np_power = atk * servant.np_multiplier_at(member.np_level) * np_kind_weight
    card_power = atk * card_avg * len(servant.cards) / 5.3
    effect_bonus = 0.0
    charge_bonus = 0.0
    for skill in servant.skills:
        level = member.skill_level(int(skill.index))
        for effect in skill.effects:
            value = max(0.0, float(effect.value_at(level)))
            if effect.kind in {"atk_up", "card_up", "np_damage_up", "def_down"}:
                effect_bonus += value
            elif effect.kind == "np_charge":
                charge_bonus += value
    if member.ce is not None:
        for effect in member.ce.effects:
            value = max(0.0, float(effect.value_at(1)))
            if effect.kind in {"atk_up", "card_up", "np_damage_up"}:
                effect_bonus += value
            elif effect.kind == "np_charge":
                charge_bonus += value
    score = (np_power / 1000.0) * 2.0 + (card_power / 1000.0) + effect_bonus * 0.08 + charge_bonus * 0.12
    label = f"{servant.name}（ATK {atk:.0f}，{servant.np_type} 宝具 {servant.np_multiplier_at(member.np_level):.2f}x）"
    return score, label


def _party_heuristic(
    roster: SmartRoster, indices: Sequence[int]
) -> tuple[float, tuple[str, ...]]:
    """编队粗评分：成员分 + 波次/宝具适配 + 全队充能/色卡协同。"""
    members = [roster.members[int(index)] for index in indices]
    score = 0.0
    reasons: list[str] = []
    for slot, member in enumerate(members, start=1):
        member_score, label = _member_static_score(member)
        score += member_score
        reasons.append(f"{slot}号位 {label}")

    waves = roster.quest.waves
    aoe_waves = sum(1 for wave in waves if len(wave.enemies) >= 2)
    single_waves = sum(1 for wave in waves if len(wave.enemies) == 1)
    aoe_count = sum(1 for member in members if member.servant.np_type == "aoe")
    single_count = sum(1 for member in members if member.servant.np_type == "single")
    if aoe_waves:
        score += min(aoe_count, aoe_waves) * 14.0
        reasons.append(f"多敌人波次 {aoe_waves} 个，AOE 宝具 {aoe_count} 名")
    if single_waves:
        score += min(single_count, single_waves) * 8.0
        reasons.append(f"单敌人波次 {single_waves} 个，单体宝具 {single_count} 名")

    total_charge = 0.0
    for member in members:
        for skill in member.servant.skills:
            level = member.skill_level(int(skill.index))
            for effect in skill.effects:
                if effect.kind == "np_charge":
                    total_charge += max(0.0, float(effect.value_at(level)))
        if member.ce is not None:
            for effect in member.ce.effects:
                if effect.kind == "np_charge":
                    total_charge += max(0.0, float(effect.value_at(1)))
    if total_charge:
        score += min(total_charge, 300.0) * 0.15
        reasons.append(f"全队充能合计约 {total_charge:.0f}%")

    # 同色卡集中度的小幅协同（三红/三蓝更容易配出同色链）。
    color_counts: dict[str, int] = {}
    for member in members:
        for color in member.servant.cards:
            color_counts[color.value] = color_counts.get(color.value, 0) + 1
    if color_counts:
        top_color, top_count = max(color_counts.items(), key=lambda item: item[1])
        score += top_count * 1.2
        reasons.append(f"主色卡 {top_color} × {top_count}")

    return score, tuple(reasons)


def plan_roster(
    roster: SmartRoster,
    *,
    strategies: Sequence[Strategy] | None = None,
    max_parties: int | None = None,
    beam_width: int = 2,
) -> RosterReport:
    """自动编队搜索：粗筛 top-K 编队 → 逐队调用 ``plan_candidates`` 精算。"""
    roster.validate()
    limit = max(1, min(12, int(max_parties if max_parties is not None else roster.max_parties)))
    combo_scores: list[tuple[float, tuple[int, int, int], tuple[str, ...]]] = []
    for indices in combinations(range(len(roster.members)), 3):
        score, reasons = _party_heuristic(roster, indices)
        combo_scores.append((score, (indices[0], indices[1], indices[2]), reasons))
    combo_scores.sort(key=lambda item: (-item[0], item[1]))
    top = combo_scores[:limit]

    options: list[RosterOption] = []
    warnings: list[str] = []
    for rank, (heuristic_score, indices, reasons) in enumerate(top, start=1):
        try:
            scenario = roster.scenario_for(indices, rank=rank)
        except ValueError as exc:
            warnings.append(f"编队 {rank} 无效：{exc}")
            continue
        report = plan_candidates(scenario, strategies=strategies, beam_width=beam_width)
        if not report.candidates:
            warnings.extend(f"编队 {rank}：{text}" for text in report.warnings)
            continue
        for candidate in report.candidates:
            options.append(
                RosterOption(
                    scenario=scenario,
                    candidate=candidate,
                    heuristic_score=heuristic_score,
                    reasons=reasons,
                )
            )
    if not options:
        warnings.append("没有任何候选编队产出可行方案；可补充从者/练度/手牌或放宽关卡假设。")
    # 先按策略固定顺序，再按粗筛评分/精算分数排序，避免不同策略交错在一起。
    strategy_order = {strategy: index for index, strategy in enumerate(DEFAULT_STRATEGIES)}
    options.sort(
        key=lambda item: (
            strategy_order.get(item.candidate.strategy, 99),
            -float(item.heuristic_score),
            -float(item.candidate.score),
        )
    )
    return RosterReport(
        roster_name=roster.name,
        options=tuple(options),
        warnings=tuple(dict.fromkeys(warnings)),
    )


def looks_like_roster(raw: Any) -> bool:
    """JSON 是否是自动编队输入（含 members 且不含固定 party）。"""
    return isinstance(raw, dict) and "members" in raw and "party" not in raw


def format_roster_option(option: RosterOption) -> str:
    """一条编队方案的详情文本（前缀编队/粗评分，再接现有候选详情）。"""
    reasons = "；".join(option.reasons[:5])
    header = (
        f"编队：{option.party_label()}\n"
        f"策略：{option.strategy_label} · 粗筛评分 {option.heuristic_score:.1f}\n"
        f"粗筛理由：{reasons or '无'}\n\n"
    )
    return header + format_candidate(option.candidate)


def format_roster_report(report: RosterReport) -> str:
    """自动编队搜索的纯文本报告。"""
    lines = [f"从者池：{report.roster_name}"]
    if not report.options:
        lines.append("未找到可行编队方案。")
    for index, option in enumerate(report.options, start=1):
        lines.append(
            f"{index}. {option.title} · {option.candidate.metrics.estimated_seconds:.1f}s · "
            f"{option.candidate.metrics.operations} 次操作 · 粗筛 {option.heuristic_score:.1f}"
        )
    if report.warnings:
        lines.append("告警：")
        lines.extend(f"- {warning}" for warning in report.warnings)
    return "\n".join(lines)


__all__ = [
    "RosterOption",
    "RosterReport",
    "SmartRoster",
    "format_roster_option",
    "format_roster_report",
    "looks_like_roster",
    "plan_roster",
]