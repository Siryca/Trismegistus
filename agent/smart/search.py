"""智能通关多策略搜索（阶段一：固定编队 → 多候选方案）。

搜索分两层：
1. **技能层**：每回合对可用技能做小宽度 Beam，生成若干「技能序列 + 状态」；
2. **出卡层**：对每个技能序列枚举手牌/宝具的 3 张合法排列，仿真本回合结果。

不同策略复用同一套仿真器，只改变目标函数与伤害口径：
- ``fastest``：现实耗时优先；
- ``stable``：用最低伤害口径（0.9）搜索并优先保证通关；
- ``fewest_turns`` / ``low_ops`` / ``balanced``：分别侧重回合、操作数与综合分数。

输出统一为 :class:`PlanningReport`，每个策略最多一个候选方案；失败时给出
可读告警而不是静默编造一个方案。
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import permutations
from typing import Any, Sequence

from agent.smart.models import (
    DEFAULT_STRATEGIES,
    STRATEGY_DESCRIPTIONS,
    STRATEGY_LABELS,
    PlanCandidate,
    PlanMetrics,
    PlanningReport,
    PlanTurn,
    SmartAction,
    SmartCard,
    SmartScenario,
    Strategy,
)
from agent.smart.simulator import (
    MIN_DAMAGE_SCALE,
    TURN_OVERHEAD_SECONDS,
    BattleSimulator,
    SimulationError,
    SimulationState,
    SkillUse,
    action_seconds,
)

#: 默认搜索预算（小步快跑：足够覆盖 3T 周回的常见分支，又不至于卡住 UI/CLI）
DEFAULT_BEAM_WIDTH = 2
DEFAULT_SKILL_BREADTH = 3
DEFAULT_SKILL_LIMIT = 6
DEFAULT_SKILL_DEPTH = 6
DEFAULT_EXPANSIONS_PER_PATH = 2


@dataclass(frozen=True)
class _Objective:
    strategy: Strategy
    damage_scale: float
    stop_on_first_win: bool
    #: 非终结路径的进度权重/惩罚
    progress_weight: float = 10000.0
    op_penalty: float = 4.0
    time_penalty: float = 4.0
    turn_penalty: float = 50.0
    hp_bonus: float = 0.0


_OBJECTIVES: dict[Strategy, _Objective] = {
    Strategy.FASTEST: _Objective(
        strategy=Strategy.FASTEST,
        damage_scale=1.0,
        stop_on_first_win=True,
        op_penalty=2.0,
        time_penalty=10.0,
        turn_penalty=100.0,
    ),
    Strategy.STABLE: _Objective(
        strategy=Strategy.STABLE,
        damage_scale=MIN_DAMAGE_SCALE,
        stop_on_first_win=True,
        op_penalty=4.0,
        time_penalty=4.0,
        turn_penalty=120.0,
        hp_bonus=400.0,
    ),
    Strategy.FEWEST_TURNS: _Objective(
        strategy=Strategy.FEWEST_TURNS,
        damage_scale=1.0,
        stop_on_first_win=True,
        op_penalty=2.0,
        time_penalty=4.0,
        turn_penalty=200.0,
    ),
    Strategy.LOW_OPS: _Objective(
        strategy=Strategy.LOW_OPS,
        damage_scale=1.0,
        stop_on_first_win=False,
        # 低操作把「省操作」放在进度之前：用较低进度权重，避免一堆小技能
        # 带来的微小进度提升把「不放技能直接平砍」的路径挤出 Beam。
        progress_weight=100.0,
        op_penalty=20.0,
        time_penalty=2.0,
        turn_penalty=15.0,
        hp_bonus=30.0,
    ),
    Strategy.BALANCED: _Objective(
        strategy=Strategy.BALANCED,
        damage_scale=1.0,
        stop_on_first_win=False,
        op_penalty=10.0,
        time_penalty=5.0,
        turn_penalty=80.0,
        hp_bonus=120.0,
    ),
}


@dataclass(frozen=True)
class _Path:
    state: SimulationState
    turns: tuple[PlanTurn, ...]
    operations: int = 0
    seconds: float = 0.0


@dataclass(frozen=True)
class _WinPath:
    turns: tuple[PlanTurn, ...]
    operations: int
    seconds: float
    score: float


@dataclass(frozen=True)
class _EvaluatedPath:
    """跨策略共享候选池里的一份已评估方案（避免重复跑低伤害复算）。"""

    raw: _WinPath
    signature: tuple[Any, ...]
    turns: int
    operations: int
    seconds: float
    skill_uses: int
    np_uses: int
    card_uses: int
    guaranteed_win: bool
    base_win: bool


@dataclass(frozen=True)
class _Expansion:
    state: SimulationState
    turns: tuple[PlanTurn, ...]
    operations: int
    seconds: float
    score: float


@dataclass(frozen=True)
class _AttackOption:
    action: SmartAction


class SmartPlanner:
    """固定编队、给定关卡和手牌下的多策略规划器。"""

    def __init__(
        self,
        scenario: SmartScenario,
        *,
        beam_width: int = DEFAULT_BEAM_WIDTH,
        skill_breadth: int = DEFAULT_SKILL_BREADTH,
        skill_limit: int = DEFAULT_SKILL_LIMIT,
        skill_depth: int = DEFAULT_SKILL_DEPTH,
        expansions_per_path: int = DEFAULT_EXPANSIONS_PER_PATH,
    ) -> None:
        scenario.validate()
        self.scenario = scenario
        self.beam_width = max(1, int(beam_width))
        self.skill_breadth = max(1, int(skill_breadth))
        self.skill_limit = max(1, int(skill_limit))
        self.skill_depth = max(1, int(skill_depth))
        self.expansions_per_path = max(1, int(expansions_per_path))
        self._initial_total_hp = sum(
            float(enemy.hp)
            for wave in scenario.quest.waves
            for enemy in wave.enemies
        )

    # ---- 公开入口 -------------------------------------------------------
    def plan(self, strategy: Strategy) -> PlanCandidate | None:
        raw = self._search_raw(strategy)
        pool = self._evaluate_pool(raw)
        best = self._select_best(pool, strategy)
        if best is None:
            return None
        return self._build_candidate(strategy, best)

    def plan_all(
        self, strategies: Sequence[Strategy] | None = None
    ) -> PlanningReport:
        """一次搜索池产出多策略候选：不同策略共用所有可行路径再按目标择优。

        这样「低操作」不会因为自身搜索束较早剪掉了更省操作的路径而错过
        「最速」搜索找到的更优解；同时每个候选只按对应策略的目标排序。
        """
        requested = tuple(strategies or DEFAULT_STRATEGIES)
        pool: list[_EvaluatedPath] = []
        seen_signatures: set[tuple[Any, ...]] = set()
        for strategy in requested:
            for evaluated in self._evaluate_pool(self._search_raw(strategy)):
                if evaluated.signature in seen_signatures:
                    continue
                seen_signatures.add(evaluated.signature)
                pool.append(evaluated)

        candidates: list[PlanCandidate] = []
        warnings: list[str] = []
        for strategy in requested:
            best = self._select_best(pool, strategy)
            if best is None:
                label = STRATEGY_LABELS.get(strategy, strategy.value)
                warnings.append(
                    f"{label}：在当前假设与 {self.scenario.max_turns} 回合限制内未找到可行方案"
                )
            else:
                candidates.append(self._build_candidate(strategy, best))
        return PlanningReport(
            scenario_name=self.scenario.name,
            candidates=tuple(candidates),
            warnings=tuple(warnings),
        )

    def _search_raw(self, strategy: Strategy) -> list[_WinPath]:
        """按指定策略跑一次搜索，返回该策略视角下得分最高的若干条通关路径。"""
        objective = _OBJECTIVES[strategy]
        sim = BattleSimulator(self.scenario, damage_scale=objective.damage_scale)
        paths: list[_Path] = [_Path(state=sim.initial_state(), turns=())]
        wins: list[_WinPath] = []

        for turn_no in range(1, self.scenario.max_turns + 1):
            next_paths: list[_Path] = []
            for path in paths:
                if path.state.turn != turn_no:
                    continue
                hand = self.scenario.hand_for_turn(turn_no)
                path_wins, expansions = self._expand_path(
                    sim, path, hand, objective
                )
                wins.extend(path_wins)
                next_paths.extend(expansions)

            # 对最早可通关回合：最速/最少回合/最稳定拿到该回合候选即可，
            # 不必再往更晚回合搜索。
            if wins and objective.stop_on_first_win:
                break

            if next_paths:
                next_paths.sort(key=lambda item: item.score, reverse=True)
                deduped: list[_Path] = []
                seen: set[tuple[Any, ...]] = set()
                for item in next_paths:
                    sig = self._state_signature(item.state)
                    if sig in seen:
                        continue
                    seen.add(sig)
                    deduped.append(
                        _Path(
                            state=item.state,
                            turns=item.turns,
                            operations=item.operations,
                            seconds=item.seconds,
                        )
                    )
                    if len(deduped) >= self.beam_width:
                        break
                paths = deduped
            else:
                paths = []
            if not paths:
                break

        if not wins:
            return []
        # 去重后按该策略的候选分数保留前若干条进入共享候选池。
        best_by_sig: dict[tuple[Any, ...], _WinPath] = {}
        for raw in wins:
            sig = self._turns_signature(raw.turns)
            old = best_by_sig.get(sig)
            if old is None or raw.score > old.score:
                best_by_sig[sig] = raw
        ranked = sorted(best_by_sig.values(), key=lambda item: item.score, reverse=True)
        return ranked[:8]

    # ---- 路径扩展 -------------------------------------------------------
    def _expand_path(
        self,
        sim: BattleSimulator,
        path: _Path,
        hand: tuple[SmartCard, ...],
        objective: _Objective,
    ) -> tuple[list[_WinPath], list[_Expansion]]:
        wins: list[_WinPath] = []
        expansions: list[_Expansion] = []
        seen_win_signatures: set[tuple[Any, ...]] = set()

        for skill_state, skill_uses in self._skill_sequences(sim, path.state, objective):
            skill_actions = [use.to_action() for use in skill_uses]
            options = self._attack_options(sim, skill_state, hand)
            if len(options) < 3:
                continue
            for perm in permutations(options, 3):
                attacks = [item.action for item in perm]
                branch = skill_state.clone()
                try:
                    outcome = sim.apply_attack_turn(branch, attacks, hand)
                except SimulationError:
                    continue

                actions = tuple(skill_actions) + tuple(attacks)
                turn_plan = PlanTurn(
                    turn=path.state.turn,
                    wave=path.state.wave_index + 1,
                    hand=hand,
                    actions=actions,
                )
                turns = path.turns + (turn_plan,)
                operations = path.operations + len(actions)
                seconds = (
                    path.seconds
                    + TURN_OVERHEAD_SECONDS
                    + action_seconds(actions)
                )
                if outcome.win:
                    sig = tuple(
                        (
                            a.kind,
                            a.slot,
                            a.index,
                            a.hand_slot,
                            a.card_type,
                            a.owner_slot,
                        )
                        for a in actions
                    )
                    if sig in seen_win_signatures:
                        continue
                    seen_win_signatures.add(sig)
                    wins.append(
                        _WinPath(
                            turns=turns,
                            operations=operations,
                            seconds=seconds,
                            score=self._candidate_score(
                                objective.strategy, len(turns), seconds, operations
                            ),
                        )
                    )
                    continue
                if outcome.lost:
                    continue
                score = self._path_score(sim, branch, turns, operations, seconds, objective)
                expansions.append(
                    _Expansion(
                        state=branch,
                        turns=turns,
                        operations=operations,
                        seconds=seconds,
                        score=score,
                    )
                )

        # 只保留每个父路径下得分最高的若干展开，防止技能×卡序组合爆炸。
        if len(expansions) > self.expansions_per_path:
            expansions.sort(key=lambda item: item.score, reverse=True)
            expansions = expansions[: self.expansions_per_path]
        wins.sort(key=lambda item: item.score, reverse=True)
        return wins[: self.expansions_per_path * 2], expansions

    def _skill_sequences(
        self,
        sim: BattleSimulator,
        state: SimulationState,
        objective: _Objective,
    ) -> list[tuple[SimulationState, tuple[SkillUse, ...]]]:
        """小宽度 Beam: 生成当前回合要释放的技能序列（含空序列）。"""
        empty_state = state.clone()
        frontier: list[tuple[SimulationState, tuple[SkillUse, ...]]] = [
            (empty_state, ())
        ]
        finished: list[tuple[SimulationState, tuple[SkillUse, ...]]] = [
            (empty_state, ())
        ]
        baseline = max(1.0, sim.potential_damage_score(state))
        # 低操作策略给每个技能一个相对代价，避免为了微小增伤乱放技能；
        # 其他策略只按输出潜力排序，最终仍由整方案评分决定。
        skill_penalty = baseline * (0.12 if objective.strategy is Strategy.LOW_OPS else 0.0)

        for _depth in range(self.skill_depth):
            next_frontier: list[tuple[SimulationState, tuple[SkillUse, ...]]] = []
            for st, seq in frontier:
                used = {(u.slot, u.index) for u in seq}
                for use in sim.available_skills(st):
                    if (use.slot, use.index) in used:
                        continue
                    branch = st.clone()
                    try:
                        sim.apply_skill(branch, use)
                    except SimulationError:
                        continue
                    next_frontier.append((branch, seq + (use,)))
            if not next_frontier:
                break
            next_frontier.sort(
                key=lambda item: sim.potential_damage_score(item[0])
                - skill_penalty * len(item[1]),
                reverse=True,
            )
            frontier = next_frontier[: self.skill_breadth]
            finished.extend(frontier)

        # 去重（同一技能集合不同顺序可能得到相同状态，但先保留顺序以区分首卡/冷却）
        def _seq_score(item: tuple[SimulationState, tuple[SkillUse, ...]]) -> float:
            return sim.potential_damage_score(item[0]) - skill_penalty * len(item[1])

        # 保证空技能序列总在候选里：低操作/收尾时可能不需要任何技能。
        nonzero = [item for item in finished[1:] if item[1]]
        nonzero.sort(key=_seq_score, reverse=True)
        selected = [finished[0]] + nonzero[: max(0, self.skill_limit - 1)]
        # 去重：相同动作序列只保留一份
        out: list[tuple[SimulationState, tuple[SkillUse, ...]]] = []
        seen: set[tuple[tuple[int, int], ...]] = set()
        for st, seq in selected:
            key = tuple((u.slot, u.index) for u in seq)
            if key in seen:
                continue
            seen.add(key)
            out.append((st, seq))
        return out

    @staticmethod
    def _attack_options(
        sim: BattleSimulator,
        state: SimulationState,
        hand: tuple[SmartCard, ...],
    ) -> list[_AttackOption]:
        options: list[_AttackOption] = []
        for card in hand:
            owner = state.servant(int(card.owner_slot))
            if owner is None or not owner.alive:
                continue
            options.append(
                _AttackOption(
                    action=SmartAction(
                        kind="card",
                        hand_slot=int(card.slot),
                        owner_slot=int(card.owner_slot),
                        card_type=card.color.value,
                    )
                )
            )
        for slot in sim.available_nps(state):
            options.append(_AttackOption(action=SmartAction(kind="np", slot=int(slot))))
        return options

    # ---- 评分 -----------------------------------------------------------
    def _candidate_score(
        self, strategy: Strategy, turns: int, seconds: float, operations: int
    ) -> float:
        if strategy is Strategy.FASTEST:
            return 1e9 - seconds * 100.0 - turns * 1000.0 - operations
        if strategy is Strategy.FEWEST_TURNS:
            return 1e9 - turns * 1_000_000.0 - seconds * 100.0 - operations
        if strategy is Strategy.STABLE:
            return 1e9 - turns * 10_000.0 - seconds * 100.0 - operations * 2.0
        if strategy is Strategy.LOW_OPS:
            return 1e9 - operations * 1000.0 - seconds * 20.0 - turns * 200.0
        return 1e9 - turns * 10_000.0 - seconds * 100.0 - operations * 100.0

    def _path_score(
        self,
        sim: BattleSimulator,
        state: SimulationState,
        turns: tuple[PlanTurn, ...],
        operations: int,
        seconds: float,
        objective: _Objective,
    ) -> float:
        remaining = sim.remaining_enemy_hp(state)
        progress_ratio = 1.0 - (remaining / max(1.0, self._initial_total_hp))
        alive_ratio = 0.0
        total_max = sum(max(1.0, s.member.max_hp) for s in state.servants)
        if total_max > 0:
            alive_ratio = sum(max(0.0, s.hp) for s in state.servants if s.alive) / total_max
        return (
            progress_ratio * objective.progress_weight
            + alive_ratio * objective.hp_bonus
            - len(turns) * objective.turn_penalty
            - seconds * objective.time_penalty
            - operations * objective.op_penalty
        )

    @staticmethod
    def _state_signature(state: SimulationState) -> tuple[Any, ...]:
        return (
            state.wave_index,
            tuple((round(e.hp, 2), round(sum(b.value for b in e.buffs if b.kind == "def_down"), 2)) for e in state.enemies),
            tuple(
                (
                    s.slot,
                    s.alive,
                    round(s.hp, 2),
                    round(s.np, 2),
                    tuple(s.cooldowns),
                    tuple((b.kind, round(b.value, 2), b.remaining_turns, b.card) for b in s.buffs),
                )
                for s in state.servants
            ),
        )

    @staticmethod
    def _turns_signature(turns: Sequence[PlanTurn]) -> tuple[Any, ...]:
        return tuple(
            (
                turn.turn,
                turn.wave,
                tuple(
                    (
                        a.kind,
                        a.slot,
                        a.index,
                        a.hand_slot,
                        a.owner_slot,
                        a.card_type,
                    )
                    for a in turn.actions
                ),
            )
            for turn in turns
        )

    def _evaluate_pool(self, raw_wins: Sequence[_WinPath]) -> list[_EvaluatedPath]:
        """对搜索得到的通关路径做一次正常/最低伤害复核，供所有策略共享。"""
        out: list[_EvaluatedPath] = []
        for raw in raw_wins:
            base_result = BattleSimulator(self.scenario, damage_scale=1.0).simulate(raw.turns)
            low_result = BattleSimulator(
                self.scenario, damage_scale=MIN_DAMAGE_SCALE
            ).simulate(raw.turns)
            if not base_result.win:
                continue
            actions = [action for turn in raw.turns for action in turn.actions]
            out.append(
                _EvaluatedPath(
                    raw=raw,
                    signature=self._turns_signature(raw.turns),
                    turns=len(raw.turns),
                    operations=raw.operations,
                    seconds=raw.seconds,
                    skill_uses=sum(1 for a in actions if a.kind == "skill"),
                    np_uses=sum(1 for a in actions if a.kind == "np"),
                    card_uses=sum(1 for a in actions if a.kind == "card"),
                    guaranteed_win=bool(base_result.win and low_result.win),
                    base_win=True,
                )
            )
        return out

    def _select_best(
        self, pool: Sequence[_EvaluatedPath], strategy: Strategy
    ) -> _EvaluatedPath | None:
        if not pool:
            return None
        if strategy is Strategy.STABLE:
            guaranteed = [item for item in pool if item.guaranteed_win]
            candidates = guaranteed or list(pool)
        else:
            candidates = list(pool)

        def _key(item: _EvaluatedPath) -> tuple[float, ...]:
            risk = 0.0 if item.guaranteed_win else 1.0
            if strategy is Strategy.FASTEST:
                return (item.seconds, float(item.turns), float(item.operations), risk)
            if strategy is Strategy.STABLE:
                return (risk, float(item.turns), item.seconds, float(item.operations))
            if strategy is Strategy.FEWEST_TURNS:
                return (float(item.turns), item.seconds, float(item.operations), risk)
            if strategy is Strategy.LOW_OPS:
                return (float(item.operations), float(item.turns), item.seconds, risk)
            # balanced：把回合/耗时/操作/风险压成一个综合分，越低越优
            composite = (
                item.turns * 100.0
                + item.seconds
                + item.operations * 2.0
                + (0.0 if item.guaranteed_win else 30.0)
            )
            return (composite, float(item.turns), float(item.operations))

        return min(candidates, key=_key)

    def _build_candidate(self, strategy: Strategy, evaluated: _EvaluatedPath) -> PlanCandidate:
        raw = evaluated.raw
        turns = raw.turns
        notes: list[str] = []
        if self.scenario.assumptions:
            notes.append("假设：" + "；".join(self.scenario.assumptions))
        notes.append("阶段一离线仿真：伤害/耗时使用近似模型，需实机校准")
        if not evaluated.guaranteed_win:
            notes.append("最低伤害（0.9x）下可能需要补刀或额外回合")
        if STRATEGY_DESCRIPTIONS.get(strategy):
            notes.append("策略目标：" + STRATEGY_DESCRIPTIONS[strategy])

        metrics = PlanMetrics(
            turns=evaluated.turns,
            estimated_seconds=evaluated.seconds,
            operations=evaluated.operations,
            skill_uses=evaluated.skill_uses,
            np_uses=evaluated.np_uses,
            card_uses=evaluated.card_uses,
            guaranteed_win=evaluated.guaranteed_win,
            final_enemy_hp_ratio=0.0 if evaluated.base_win else 1.0,
        )
        return PlanCandidate(
            strategy=strategy,
            title=f"{STRATEGY_LABELS[strategy]}方案（{evaluated.turns}回合）",
            turns=turns,
            metrics=metrics,
            notes=tuple(notes),
            score=self._candidate_score(
                strategy, evaluated.turns, evaluated.seconds, evaluated.operations
            ),
        )


def choose_attacks_for_hand(
    sim: BattleSimulator,
    state: SimulationState,
    hand: Sequence[SmartCard],
    strategy: Strategy = Strategy.BALANCED,
) -> tuple[SmartAction, ...] | None:
    """给**实机当前手牌**挑一回合最优的 3 张攻击动作（在线自适应出卡）。

    与离线全流程规划不同，这里只做本回合的 3 张排列枚举：技能与状态已经由
    调用方推进到出卡前，手牌来自活体识别 ``LiveHandMapper``。目标按策略取：
    先看是否击杀/剩余敌方 HP 推进，再看我方存活，最后偏好少放宝具（省时）。
    ``stable`` 策略用 0.9x 最低伤害口径评估，避免“高roll才打死”的贪心出卡。
    ``sim`` 的 scenario 必须与 ``state`` 同源；无合法 3 张组合时返回 ``None``。
    """
    cards = tuple(hand)
    if len(cards) < 3:
        return None
    score_sim = sim
    if strategy is Strategy.STABLE and sim.damage_scale == 1.0:
        score_sim = BattleSimulator(sim.scenario, damage_scale=MIN_DAMAGE_SCALE)

    options: list[SmartAction] = []
    for card in cards:
        owner = state.servant(int(card.owner_slot))
        if owner is None or not owner.alive:
            continue
        options.append(
            SmartAction(
                kind="card",
                hand_slot=int(card.slot),
                owner_slot=int(card.owner_slot),
                card_type=card.color.value,
            )
        )
    for slot in sim.available_nps(state):
        options.append(SmartAction(kind="np", slot=int(slot)))
    if len(options) < 3:
        return None

    initial_hp = max(1.0, sim.remaining_enemy_hp(state))
    total_max = sum(max(1.0, s.member.max_hp) for s in state.servants)
    best: tuple[SmartAction, SmartAction, SmartAction] | None = None
    best_key: tuple[float, ...] | None = None
    for perm in permutations(options, 3):
        # 同一张宝具/指令卡不能重复使用（宝具对应槽位只能用一次）。
        kinds = [(a.kind, a.slot, a.hand_slot) for a in perm]
        if len(set(kinds)) != 3:
            continue
        branch = state.clone()
        try:
            outcome = score_sim.apply_attack_turn(branch, perm, cards)
        except SimulationError:
            continue
        remaining = 0.0 if outcome.win else max(0.0, sim.remaining_enemy_hp(branch))
        progress = 1.0 - remaining / initial_hp
        alive = sum(max(0.0, s.hp) for s in branch.servants if s.alive) / total_max if total_max else 0.0
        np_uses = sum(1 for a in perm if a.kind == "np")
        key = (
            1.0 if outcome.win else 0.0,
            0.0 if outcome.lost else 1.0,
            round(progress, 6),
            round(alive, 6),
            -float(np_uses),
        )
        if best_key is None or key > best_key:
            best_key = key
            best = (perm[0], perm[1], perm[2])
    return best


def plan_candidates(
    scenario: SmartScenario,
    *,
    strategies: Sequence[Strategy] | None = None,
    beam_width: int = DEFAULT_BEAM_WIDTH,
    skill_breadth: int = DEFAULT_SKILL_BREADTH,
    skill_limit: int = DEFAULT_SKILL_LIMIT,
    skill_depth: int = DEFAULT_SKILL_DEPTH,
    expansions_per_path: int = DEFAULT_EXPANSIONS_PER_PATH,
) -> PlanningReport:
    """一键生成多策略候选方案（最速 / 最稳定 / 最少回合 / 低操作 / 均衡）。"""
    planner = SmartPlanner(
        scenario,
        beam_width=beam_width,
        skill_breadth=skill_breadth,
        skill_limit=skill_limit,
        skill_depth=skill_depth,
        expansions_per_path=expansions_per_path,
    )
    return planner.plan_all(strategies)


__all__ = [
    "DEFAULT_BEAM_WIDTH",
    "DEFAULT_EXPANSIONS_PER_PATH",
    "DEFAULT_SKILL_BREADTH",
    "DEFAULT_SKILL_DEPTH",
    "DEFAULT_SKILL_LIMIT",
    "SmartPlanner",
    "choose_attacks_for_hand",
    "plan_candidates",
]