"""智能通关实机执行适配器（阶段 3A：固定技能计划 + 实机手牌自适应出卡）。

设计目标
--------
离线规划 :class:`SmartPlanner` 的手牌来自固定种子/固定手牌；实机发牌每回合都不同，
所以不能把候选方案里的指令卡槽位原样照抄。本模块提供可挂到现有
``BattleRuntime`` 的 ``plan`` 对象 :class:`SmartAdaptiveBattle`：

1. **技能阶段**：沿用所选策略离线候选方案的每回合技能序列（按回合号取用），
   并用实机识别到的 ``BattleState.skills`` 过滤掉当前不可用的技能；
2. **出卡阶段**：把实机 ``BattleState.hand`` 映射成智能仿真器的
   :class:`SmartCard`（需要 ``Card.owner_sid``；同名玩家/助战用
   ``PartyMember.is_support`` 与 ``Card.is_support`` 区分），然后对**当前手牌**
   用 :func:`choose_attacks_for_hand` 枚举 3 张最优排列；
3. **安全回退**：任何一步缺少离线计划、归属识别失败、手牌不合法、技能不可用
   导致内部状态无法推进时，整个回合/后续决策退回现有通用启发式
   :func:`agent.battle.decider.decide`，绝不静默卡死或盲点。

边界
----
- 目前还没有接入任务选关入口（没有动作会写入 ``context.battle_script =
  "smart_plan"``），本模块先提供可单测的执行层与 auto_battle 挂载点；
- 不读取实机敌方 HP/Buff，内部仿真状态仅由本方案动作推进，仍会有偏差；
  当实机超出手牌/状态模型能覆盖的范围时依赖通用兜底。
"""

from __future__ import annotations

from typing import Any, Sequence

from agent.battle.hand import CardColor
from agent.battle.perception import BattlePhase
from agent.smart.models import (
    PartyMember,
    PlanTurn,
    SmartAction,
    SmartCard,
    SmartScenario,
    Strategy,
)
from agent.smart.search import SmartPlanner, choose_attacks_for_hand
from agent.smart.simulator import (
    NP_FULL,
    BattleSimulator,
    SimulationError,
    SimulationState,
    SkillUse,
)

#: 进程级战斗脚本 id：未来由智能通关任务入口写入 context，auto_battle 消费。
BATTLE_SCRIPT_SMART_PLAN = "smart_plan"


def map_live_hand(
    hand: Any,
    scenario: SmartScenario,
) -> tuple[SmartCard, ...] | None:
    """把实机手牌映射为智能仿真器手牌；任何一张无法确定归属就整体返回 ``None``。

    - ``Card.color`` 必须已识别为红/蓝/绿，``unknown`` 不接受；
    - ``Card.owner_sid`` 必填，匹配 ``scenario.party`` 中 ``servant.id``；
    - 同 ID 出现多次（例如玩家 U-奥尔加玛丽 + 助战 U-奥尔加玛丽）时，
      必须靠 ``PartyMember.is_support`` 与 ``Card.is_support`` 唯一区分，
      区分不了就 fail-closed 返回 ``None``（由调用方走通用启发式兜底）。
    """
    cards = getattr(hand, "cards", None)
    if cards is None or len(cards) < 3:
        return None
    out: list[SmartCard] = []
    seen_slots: set[int] = set()
    for index, card in enumerate(cards):
        color = getattr(card, "color", CardColor.UNKNOWN)
        if color not in (CardColor.BUSTER, CardColor.ARTS, CardColor.QUICK):
            return None
        sid = str(getattr(card, "owner_sid", "") or "").strip()
        if not sid:
            return None
        candidates: list[PartyMember] = [
            member for member in scenario.party if str(member.servant.id) == sid
        ]
        if not candidates:
            return None
        if len(candidates) == 1:
            member = candidates[0]
        elif bool(getattr(card, "is_support", False)):
            supports = [m for m in candidates if m.is_support]
            if len(supports) != 1:
                return None
            member = supports[0]
        else:
            non_supports = [m for m in candidates if not m.is_support]
            if len(non_supports) != 1:
                return None
            member = non_supports[0]
        slot = int(getattr(card, "slot", index))
        if slot in seen_slots:
            return None
        seen_slots.add(slot)
        out.append(
            SmartCard(
                slot=slot,
                owner_slot=int(member.slot),
                color=color,  # type: ignore[arg-type]
            )
        )
    return tuple(sorted(out, key=lambda card: card.slot))


class SmartAdaptiveBattle:
    """可挂到 ``BattleRuntime`` 的智能通关实机执行脚本（固定技能 + 自适应出卡）。"""

    def __init__(
        self,
        scenario: SmartScenario,
        strategy: Strategy = Strategy.BALANCED,
        *,
        planner: SmartPlanner | None = None,
    ) -> None:
        self.scenario = scenario
        self.strategy = strategy
        self._planner = planner or SmartPlanner(scenario)
        self._sim = BattleSimulator(scenario, damage_scale=1.0)
        self._state: SimulationState = self._sim.initial_state()
        self._offline = self._planner.plan(strategy)
        self._turns: dict[int, PlanTurn] = {}
        if self._offline is not None:
            self._turns = {int(turn.turn): turn for turn in self._offline.turns}
        # 当前回合的中间状态（全部按 done_skills/done_cards 幂等重建，重试不重复推进）
        self._prepared_turn: int | None = None
        self._turn_start_state: SimulationState | None = None
        self._turn_skill_actions: tuple[SmartAction, ...] = ()
        self._card_turn: int | None = None
        self._turn_hand: tuple[SmartCard, ...] | None = None
        self._turn_attacks: tuple[SmartAction, ...] = ()
        self._state_after_turn: SimulationState | None = None
        self._fallback_reason: str = ""
        if self._offline is None:
            self._fallback_reason = f"离线规划无解（{strategy.value}），全程使用通用启发式"
        if not self._turns and self._offline is not None:
            self._fallback_reason = "离线方案没有可用回合，全程使用通用启发式"

    # ---- 对外只读状态（日志/测试） ------------------------------------
    @property
    def fallback_reason(self) -> str:
        return self._fallback_reason

    @property
    def prepared_turn(self) -> int | None:
        return self._prepared_turn

    @property
    def turn_attacks(self) -> tuple[SmartAction, ...]:
        return self._turn_attacks

    # ---- BattleRuntime plan 协议 --------------------------------------
    def decide(
        self,
        state: Any,
        turn: int = 0,
        servant_map: dict[int, str] | None = None,
        skill_config: object | None = None,
        context: Any = None,
    ) -> Any:
        """每帧决策：技能按离线方案顺序，出卡按实机手牌实时选最优 3 张。"""
        if self._fallback_reason:
            return self._fallback(state, turn, servant_map, skill_config, context)

        phase = getattr(state, "phase", None)
        if phase not in (BattlePhase.SKILL, BattlePhase.CARD):
            return self._wait_plan("智能通关：等待当前阶段结束")

        turn_no = int(turn or 0)
        if not self._prepare_turn(turn_no):
            self._fallback_reason = f"第 {turn_no} 回合无法衔接内部状态，使用通用启发式"
            return self._fallback(state, turn_no, servant_map, skill_config, context)
        if self._fallback_reason:
            return self._fallback(state, turn_no, servant_map, skill_config, context)

        done_skills = int(getattr(context, "done_skills", 0) or 0) if context else 0
        done_cards = int(getattr(context, "done_cards", 0) or 0) if context else 0
        if phase is BattlePhase.SKILL:
            return self._skill_plan(state, turn_no, done_skills)
        return self._card_plan(
            state, turn_no, done_cards, servant_map, skill_config, context
        )

    # ---- 技能阶段 ------------------------------------------------------
    def _prepare_turn(self, turn: int) -> bool:
        if self._prepared_turn == turn:
            return True
        if self._prepared_turn is not None:
            if self._state_after_turn is None:
                return False
            self._state = self._state_after_turn.clone()
        self._prepared_turn = turn
        self._turn_start_state = self._state.clone()
        self._turn_skill_actions = ()
        self._skills_initialized = False
        self._turn_attacks = ()
        self._turn_hand = None
        self._card_turn = None
        self._state_after_turn = None
        plan_turn = self._turns.get(turn)
        if plan_turn is None:
            self._fallback_reason = f"离线方案未覆盖第 {turn} 回合，使用通用启发式"
            return True
        skills = tuple(
            action
            for action in plan_turn.actions
            if action.kind == "skill" and action.slot is not None and action.index is not None
        )
        self._turn_skill_actions = skills
        return True

    def _skill_plan(self, state: Any, turn: int, done_skills: int) -> Any:
        self._ensure_skill_filter(state)
        valid = self._turn_skill_actions
        if done_skills < len(valid):
            action = valid[done_skills]
            return self._action_plan(
                action.to_battle_action(),
                expect_phase="next",
                note=(
                    f"智能通关 T{turn} 技能 {done_skills + 1}/{len(valid)}："
                    f"从者{action.slot} 技能{action.index}"
                ),
            )
        from agent.battle.decider import Action  # noqa: PLC0415

        # 注意：这里过滤后的 valid 可能少于原始计划；内部状态在出卡时只应用
        # 实际发出的技能。但 _skill_plan 每次都用 valid[done_skills]，若某个
        # 计划技能因实机 CD 被过滤，done_skills 计数与 valid 对齐即可。
        return self._action_plan(
            Action(kind="open_cards"),
            expect_phase="card",
            note=f"智能通关 T{turn} 技能完成，进入出卡",
        )

    # - 技能可用列表只在回合首次进入技能阶段时冻结，避免技能点下去后实机图标
    #   变暗导致 done_skills 索引漂移或漏放后续技能。
    def _ensure_skill_filter(self, state: Any) -> None:
        if self._skills_initialized:
            return
        self._skills_initialized = True
        available = self._live_available_skills(state)
        if available is None:
            return
        self._turn_skill_actions = tuple(
            action
            for action in self._turn_skill_actions
            if (int(action.slot or 0), int(action.index or 0)) in available
        )

    @staticmethod
    def _live_available_skills(state: Any) -> set[tuple[int, int]] | None:
        skills = getattr(state, "skills", None)
        if not skills:
            return None
        return {
            (int(skill.servant_slot), int(skill.index))
            for skill in skills
            if bool(getattr(skill, "available", False))
        }

    # ---- 出卡阶段 ------------------------------------------------------
    def _card_plan(
        self,
        state: Any,
        turn: int,
        done_cards: int,
        servant_map: dict[int, str] | None,
        skill_config: object | None,
        context: Any,
    ) -> Any:
        if self._fallback_reason:
            return self._fallback(state, turn, servant_map, skill_config, context)
        if done_cards >= 3:
            return self._wait_plan("智能通关：已选满 3 张，等待攻击结算")
        if self._card_turn != turn or not self._turn_attacks:
            attacks = self._plan_attacks(state)
            if attacks is None:
                self._fallback_reason = "实机手牌/状态无法映射到智能方案，使用通用启发式"
                return self._fallback(state, turn, servant_map, skill_config, context)
            self._turn_attacks = attacks
            self._card_turn = turn
        action = self._turn_attacks[min(done_cards, len(self._turn_attacks) - 1)]
        return self._action_plan(
            action.to_battle_action(),
            expect_phase="next",
            note=(
                f"智能通关 T{turn} 出卡 {done_cards + 1}/{len(self._turn_attacks)}："
                f"{action.kind} {action.card_type or ''}".rstrip()
            ),
        )

    def _plan_attacks(self, state: Any) -> tuple[SmartAction, ...] | None:
        if self._turn_start_state is None:
            return None
        self._ensure_skill_filter(state)
        branch = self._turn_start_state.clone()
        # 技能按本回合冻结后的实际序列重新应用（已过滤开局不可用的技能），
        # 这样 done_skills 重试/回退时不会重复叠加 buff。
        for action in self._turn_skill_actions:
            try:
                self._sim.apply_skill(
                    branch, SkillUse(int(action.slot or 0), int(action.index or 0))
                )
            except SimulationError:
                return None
        self._sync_live_np(branch, state)
        hand = map_live_hand(getattr(state, "hand", None), self.scenario)
        if hand is None:
            return None
        attacks = choose_attacks_for_hand(self._sim, branch, hand, self.strategy)
        if attacks is None:
            return None
        after = branch.clone()
        try:
            self._sim.apply_attack_turn(after, attacks, hand)
        except SimulationError:
            return None
        self._turn_hand = hand
        self._state_after_turn = after
        return tuple(attacks)

    @staticmethod
    def _sync_live_np(branch: SimulationState, state: Any) -> None:
        """用实机 NP 满槽读数修正内部 NP，避免盲点未满宝具或错过已满宝具。"""
        charged = {int(slot) for slot in (getattr(state, "np_charged", ()) or ())}
        for servant in branch.servants:
            if servant.slot in charged:
                servant.np = max(servant.np, NP_FULL)
            elif servant.np >= NP_FULL:
                # 内部以为满 NP、实机没读到满槽：降回 99 避免非法宝具动作。
                servant.np = min(servant.np, NP_FULL - 1.0)

    # ---- 通用工具 ------------------------------------------------------
    @staticmethod
    def _action_plan(action: Any, *, expect_phase: str = "", note: str = "") -> Any:
        from agent.battle.decider import ActionPlan  # noqa: PLC0415

        return ActionPlan(actions=(action,), expect_phase=expect_phase, note=note)

    @classmethod
    def _wait_plan(cls, note: str) -> Any:
        from agent.battle.decider import ActionPlan  # noqa: PLC0415

        return ActionPlan(note=note)

    def _fallback(
        self,
        state: Any,
        turn: int,
        servant_map: dict[int, str] | None,
        skill_config: object | None,
        context: Any,
    ) -> Any:
        from agent.battle.decider import decide as generic_decide  # noqa: PLC0415

        plan = generic_decide(
            state,
            None,
            turn,
            servant_map,
            skill_config,
            context,
        )
        if not plan.note:
            reason = self._fallback_reason or "智能方案不可用"
            return self._action_plan_tuple(plan.actions, plan.expect_phase, reason)
        return plan

    @classmethod
    def _action_plan_tuple(
        cls, actions: Sequence[Any], expect_phase: str, note: str
    ) -> Any:
        from agent.battle.decider import ActionPlan  # noqa: PLC0415

        return ActionPlan(actions=tuple(actions), expect_phase=expect_phase, note=note)


__all__ = [
    "BATTLE_SCRIPT_SMART_PLAN",
    "SmartAdaptiveBattle",
    "map_live_hand",
]