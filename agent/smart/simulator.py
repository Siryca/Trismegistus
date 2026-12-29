"""离线战斗仿真器（阶段一：可测试的确定性近似模型）。

它**不点击游戏、不截图**，只接收显式场景（编队/练度/礼装/关卡/手牌）和
智能方案动作，按回合推进并返回逐事件 Trace。

重要边界
--------
- 这是面向「方案排序与可行性验证」的第一版近似模型，不是官方伤害表；
  卡牌倍率、卡位加成、首卡加成、宝具倍率、技能/礼装效果、敌方反击都集中
  在常量/方法里，后续可用实测数据逐项校准。
- 所有随机（发牌）都由 ``SmartScenario.seed`` 确定性生成；同一场景同一种子
  可完全复现。
- 最低伤害评估用 ``damage_scale=0.9`` 再仿真一遍，而不是只乘最终结果，
  确保击杀/波次推进/反击/减员路径一起被验证。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from agent.smart.models import (
    ActiveBuff,
    BattleEnemy,
    BattleServant,
    CardColor,
    Effect,
    PlanTurn,
    SmartAction,
    SmartCard,
    SmartScenario,
    SimulationState,
    SkillSpec,
)

#: 指令卡基础伤害倍率（近似值，按 FGO 常见倍率量级设置）
CARD_MULTIPLIER: dict[CardColor, float] = {
    CardColor.BUSTER: 1.5,
    CardColor.ARTS: 1.0,
    CardColor.QUICK: 0.8,
}
#: 第 1/2/3 张卡的卡位补正（简化近似）
POSITION_MULTIPLIER: tuple[float, float, float] = (1.0, 1.1, 1.2)
#: 首卡为 Buster 时，三张指令卡的伤害加成（加到单卡倍率上）
FIRST_BUSTER_BONUS = 0.5
#: NP 计量上限 / 释放一次宝具消耗的 NP 点数
MAX_NP = 300.0
NP_FULL = 100.0
NP_COST = 100.0
#: 宝具等级对应的默认倍率已在 ``ServantProfile.np_multiplier_at`` 中计算。
#: 用于「最低伤害」稳定评估的伤害浮动下限（FGO 伤害有随机浮动，先取 0.9）
MIN_DAMAGE_SCALE = 0.9

#: 单动作耗时估算（秒）：用于「最速」比较相对用时，不是实测动画时长
ACTION_SECONDS: dict[str, float] = {
    "skill": 1.2,
    "np": 5.0,
    "card": 1.5,
    "order_change": 2.0,
    "master_skill": 1.2,
}
TURN_OVERHEAD_SECONDS = 1.5


class SimulationError(ValueError):
    """非法仿真输入/动作（如冷却中放技能、手牌不匹配、NP 不满）。"""


@dataclass(frozen=True)
class SkillUse:
    slot: int
    index: int

    def to_action(self) -> SmartAction:
        return SmartAction(kind="skill", slot=int(self.slot), index=int(self.index))


@dataclass(frozen=True)
class CombatEvent:
    """仿真过程中的一条事件（日志/测试用）。"""

    turn: int
    wave: int
    event: str  # skill / damage / np / enemy_attack / death / wave
    source: str = ""
    target: str = ""
    damage: float = 0.0
    hp_after: float = 0.0
    note: str = ""


@dataclass(frozen=True)
class TurnOutcome:
    """一回合仿真结果；``state`` 原地推进（调用方需自行 clone）。"""

    win: bool
    lost: bool
    wave_cleared: bool
    events: tuple[CombatEvent, ...] = ()


@dataclass(frozen=True)
class SimulationResult:
    """整份方案的仿真结果（用于最低伤害复算与候选指标）。"""

    win: bool
    lost: bool
    turns_completed: int
    events: tuple[CombatEvent, ...] = ()
    final_state: SimulationState | None = None
    damage_total: float = 0.0


def action_seconds(actions: Sequence[SmartAction]) -> float:
    """估算一组动作的现实耗时（秒）。"""
    return sum(
        ACTION_SECONDS.get(action.kind, 1.0) for action in actions if action.kind != "open_cards"
    )


class BattleSimulator:
    """确定性战斗仿真器。"""

    def __init__(self, scenario: SmartScenario, *, damage_scale: float = 1.0) -> None:
        scenario.validate()
        self.scenario = scenario
        self.damage_scale = float(damage_scale)

    # ---- 初始化 ---------------------------------------------------------
    def initial_state(self) -> SimulationState:
        servants: list[BattleServant] = []
        for member in self.scenario.party:
            servant = BattleServant(member=member, hp=member.max_hp, np=0.0, alive=True)
            ce = member.ce
            if ce is not None:
                for effect in ce.effects:
                    if effect.kind == "np_charge":
                        servant.np = min(MAX_NP, servant.np + max(0.0, effect.value_at(1)))
                    elif effect.kind in {"atk_up", "card_up", "np_damage_up"}:
                        # 礼装被动视为持续整场（用大 duration 表示）
                        servant.buffs.append(
                            ActiveBuff(
                                kind=effect.kind,
                                value=effect.value_at(1),
                                remaining_turns=999,
                                card=effect.card,
                            )
                        )
                    # def_down / 其他礼装效果不在阶段一模拟，忽略
            servants.append(servant)
        state = SimulationState(servants=servants, enemies=[], wave_index=0, turn=1)
        self._spawn_wave(state)
        return state

    def _spawn_wave(self, state: SimulationState) -> None:
        wave = self.scenario.quest.waves[state.wave_index]
        state.enemies = [
            BattleEnemy(spec=enemy, hp=float(enemy.hp)) for enemy in wave.enemies
        ]

    # ---- 查询 -----------------------------------------------------------
    def _alive_servants(self, state: SimulationState) -> list[BattleServant]:
        return [s for s in state.servants if s.alive]

    def _alive_enemies(self, state: SimulationState) -> list[BattleEnemy]:
        return [e for e in state.enemies if e.alive]

    def available_skills(self, state: SimulationState) -> list[SkillUse]:
        out: list[SkillUse] = []
        for servant in self._alive_servants(state):
            for skill in servant.member.servant.skills:
                idx = int(skill.index)
                if idx < 1 or idx > 3:
                    continue
                if idx > len(servant.cooldowns):
                    continue
                if servant.cooldowns[idx - 1] > 0:
                    continue
                if not skill.effects:
                    continue
                out.append(SkillUse(slot=servant.slot, index=idx))
        return out

    def can_use_np(self, state: SimulationState, slot: int) -> bool:
        servant = state.servant(slot)
        if servant is None or not servant.alive:
            return False
        if servant.np + 1e-6 < NP_FULL:
            return False
        profile = servant.member.servant
        if profile.np_type not in ("single", "aoe"):
            return False
        return profile.np_multiplier_at(servant.member.np_level) > 0

    def available_nps(self, state: SimulationState) -> list[int]:
        return [
            servant.slot
            for servant in self._alive_servants(state)
            if self.can_use_np(state, servant.slot)
        ]

    # ---- Buff 工具 ------------------------------------------------------
    @staticmethod
    def _buff_total(
        buffs: Iterable[ActiveBuff],
        kind: str,
        card: CardColor | None = None,
    ) -> float:
        total = 0.0
        for buff in buffs:
            if buff.kind != kind:
                continue
            if buff.card is not None and card is not None and buff.card is not card:
                continue
            total += buff.value
        return total

    def _def_down_pct(self, enemy: BattleEnemy) -> float:
        return self._buff_total(enemy.buffs, "def_down")

    # ---- 执行技能 -------------------------------------------------------
    def apply_skill(self, state: SimulationState, use: SkillUse) -> None:
        servant = state.servant(use.slot)
        if servant is None or not servant.alive:
            raise SimulationError(f"从者槽位 {use.slot} 不存在或已退场")
        skill: SkillSpec | None = servant.member.servant.skill_by_index(use.index)
        if skill is None:
            raise SimulationError(f"从者槽位 {use.slot} 没有技能 {use.index}")
        idx = int(use.index)
        if idx < 1 or idx > len(servant.cooldowns):
            raise SimulationError(f"技能序号超出范围: {use.index}")
        if servant.cooldowns[idx - 1] > 0:
            raise SimulationError(
                f"从者槽位 {use.slot} 技能 {use.index} 冷却中（剩余 {servant.cooldowns[idx - 1]} 回合）"
            )
        level = servant.member.skill_level(int(use.index))

        for effect in skill.effects:
            self._apply_effect(state, servant, skill, effect, level)

        servant.cooldowns[idx - 1] = max(0, int(skill.cooldown))

    def _apply_effect(
        self,
        state: SimulationState,
        caster: BattleServant,
        skill: SkillSpec,
        effect: Effect,
        skill_level: int,
    ) -> None:
        kind = str(effect.kind)
        if kind not in {"atk_up", "card_up", "np_damage_up", "np_charge", "def_down"}:
            raise SimulationError(f"不支持的技能效果: {kind!r}")
        value = float(effect.value_at(skill_level))
        duration = max(1, int(effect.duration))
        target = str(skill.target or "self")
        if kind == "np_charge":
            targets = self._servant_targets(state, caster, target)
            if not targets:
                raise SimulationError("np_charge 没有合法目标")
            for item in targets:
                item.np = min(MAX_NP, max(0.0, item.np + value))
            return
        if kind == "def_down":
            enemies = self._alive_enemies(state)
            if not enemies:
                return
            for enemy in enemies:
                enemy.buffs.append(
                    ActiveBuff(kind="def_down", value=value, remaining_turns=duration)
                )
            return
        targets = self._servant_targets(state, caster, target)
        if not targets:
            raise SimulationError(f"{kind} 没有合法目标")
        for item in targets:
            item.buffs.append(
                ActiveBuff(
                    kind=kind,
                    value=value,
                    remaining_turns=duration,
                    card=effect.card,
                )
            )

    @staticmethod
    def _servant_targets(
        state: SimulationState, caster: BattleServant, target: str
    ) -> list[BattleServant]:
        if target == "self":
            return [caster] if caster.alive else []
        if target in ("all_allies", "all"):
            return [s for s in state.servants if s.alive]
        if target.startswith("slot"):
            try:
                slot = int(target[4:])
            except ValueError:
                return []
            servant = state.servant(slot)
            return [servant] if servant is not None and servant.alive else []
        return []

    # ---- 伤害计算 -------------------------------------------------------
    def card_damage(
        self,
        attacker: BattleServant,
        color: CardColor,
        position: int,
        first_color: CardColor | None,
        enemy: BattleEnemy,
    ) -> float:
        base_mult = CARD_MULTIPLIER.get(color, 1.0)
        if first_color is CardColor.BUSTER:
            base_mult += FIRST_BUSTER_BONUS
        pos_mult = POSITION_MULTIPLIER[min(2, max(0, int(position)))]
        atk_up = self._buff_total(attacker.buffs, "atk_up")
        card_up = self._buff_total(attacker.buffs, "card_up", color)
        def_down = self._def_down_pct(enemy)
        damage = (
            attacker.effective_atk
            * base_mult
            * pos_mult
            * (1.0 + (atk_up + card_up) / 100.0)
            * (1.0 + def_down / 100.0)
            * float(enemy.spec.damage_taken_multiplier)
            * self.damage_scale
        )
        return max(1.0, damage)

    def np_damage(self, attacker: BattleServant, enemy: BattleEnemy) -> float:
        profile = attacker.member.servant
        multiplier = profile.np_multiplier_at(attacker.member.np_level)
        atk_up = self._buff_total(attacker.buffs, "atk_up")
        np_up = self._buff_total(attacker.buffs, "np_damage_up")
        def_down = self._def_down_pct(enemy)
        damage = (
            attacker.effective_atk
            * multiplier
            * (1.0 + (atk_up + np_up) / 100.0)
            * (1.0 + def_down / 100.0)
            * float(enemy.spec.damage_taken_multiplier)
            * self.damage_scale
        )
        return max(1.0, damage)

    # ---- 执行攻击回合 ---------------------------------------------------
    def apply_attack_turn(
        self,
        state: SimulationState,
        attacks: Sequence[SmartAction],
        hand: Sequence[SmartCard],
    ) -> TurnOutcome:
        """执行技能之后的 3 张出卡（普通指令卡/宝具），推进状态。"""
        if len(attacks) != 3:
            raise SimulationError(f"出卡阶段必须正好 3 张动作，实际 {len(attacks)}")
        if any(action.kind not in ("card", "np") for action in attacks):
            raise SimulationError("attack 只能包含 card / np 动作")

        hand_by_slot = {int(card.slot): card for card in hand}
        used_hand_slots: set[int] = set()
        used_np_slots: set[int] = set()
        events: list[CombatEvent] = []
        turn_no = state.turn
        wave_no = state.wave_index + 1

        # 先校验所有动作合法性，避免执行一半才报错污染状态。
        for action in attacks:
            if action.kind == "card":
                if action.hand_slot is None or action.hand_slot not in hand_by_slot:
                    raise SimulationError(f"手牌槽位不存在: {action.hand_slot}")
                if action.hand_slot in used_hand_slots:
                    raise SimulationError(f"手牌槽位重复使用: {action.hand_slot}")
                used_hand_slots.add(action.hand_slot)
                card = hand_by_slot[action.hand_slot]
                if action.owner_slot is not None and int(action.owner_slot) != int(card.owner_slot):
                    raise SimulationError(
                        f"手牌槽位 {action.hand_slot} 归属不匹配：期望 slot{card.owner_slot}，实际 slot{action.owner_slot}"
                    )
                if action.card_type and action.card_type != card.color.value:
                    raise SimulationError(
                        f"手牌槽位 {action.hand_slot} 卡色不匹配：期望 {card.color.value}，实际 {action.card_type}"
                    )
                owner = state.servant(int(card.owner_slot))
                if owner is None or not owner.alive:
                    raise SimulationError(f"手牌所属从者 slot{card.owner_slot} 已退场")
            elif action.kind == "np":
                slot = int(action.slot or 0)
                if slot in used_np_slots:
                    raise SimulationError(f"同一从者宝具重复选择: slot{slot}")
                used_np_slots.add(slot)
                if not self.can_use_np(state, slot):
                    raise SimulationError(f"从者 slot{slot} 当前无法使用宝具（NP 未满/辅助宝具/已退场）")

        # FGO 中首卡 Buster 的加成只作用于普通指令卡；若第一张是宝具则没有首卡加成。
        first_color: CardColor | None = None
        if attacks[0].kind == "card" and attacks[0].hand_slot is not None:
            first_color = hand_by_slot[attacks[0].hand_slot].color

        total_damage = 0.0
        for position, action in enumerate(attacks):
            if not self._alive_enemies(state):
                break
            if action.kind == "card":
                assert action.hand_slot is not None
                card = hand_by_slot[action.hand_slot]
                owner = state.servant(int(card.owner_slot))
                assert owner is not None
                enemies = self._alive_enemies(state)
                target = min(enemies, key=lambda e: (e.hp, e.spec.id))
                damage = self.card_damage(owner, card.color, position, first_color, target)
                target.hp = max(0.0, target.hp - damage)
                total_damage += damage
                events.append(
                    CombatEvent(
                        turn=turn_no,
                        wave=wave_no,
                        event="damage",
                        source=f"slot{owner.slot}:{card.color.value}",
                        target=str(target.spec.id),
                        damage=damage,
                        hp_after=target.hp,
                        note="killed" if not target.alive else "",
                    )
                )
                if owner.alive:
                    owner.np = min(MAX_NP, owner.np + float(owner.member.servant.np_gain_per_card))
                if not target.alive:
                    events.append(
                        CombatEvent(
                            turn=turn_no,
                            wave=wave_no,
                            event="death",
                            target=str(target.spec.id),
                            hp_after=0.0,
                        )
                    )
            else:  # np
                slot = int(action.slot or 0)
                owner = state.servant(slot)
                assert owner is not None
                owner.np = max(0.0, owner.np - NP_COST)
                enemies = self._alive_enemies(state)
                profile = owner.member.servant
                if profile.np_type == "aoe":
                    targets = list(enemies)
                else:
                    targets = [min(enemies, key=lambda e: (e.hp, e.spec.id))]
                for target in targets:
                    if not target.alive:
                        continue
                    damage = self.np_damage(owner, target)
                    target.hp = max(0.0, target.hp - damage)
                    total_damage += damage
                    events.append(
                        CombatEvent(
                            turn=turn_no,
                            wave=wave_no,
                            event="np",
                            source=f"slot{slot}",
                            target=str(target.spec.id),
                            damage=damage,
                            hp_after=target.hp,
                            note="killed" if not target.alive else "",
                        )
                    )
                    if not target.alive:
                        events.append(
                            CombatEvent(
                                turn=turn_no,
                                wave=wave_no,
                                event="death",
                                target=str(target.spec.id),
                                hp_after=0.0,
                            )
                        )

        wave_cleared = not self._alive_enemies(state)
        if wave_cleared:
            if state.wave_index + 1 >= len(self.scenario.quest.waves):
                events.append(
                    CombatEvent(
                        turn=turn_no,
                        wave=wave_no,
                        event="wave",
                        note="all_waves_cleared",
                    )
                )
                return TurnOutcome(win=True, lost=False, wave_cleared=True, events=tuple(events))
            # 进入下一波；下一回合重新发牌
            state.wave_index += 1
            self._spawn_wave(state)
            events.append(
                CombatEvent(
                    turn=turn_no,
                    wave=wave_no,
                    event="wave",
                    note="next_wave",
                )
            )
            self._end_of_turn(state)
            return TurnOutcome(win=False, lost=False, wave_cleared=True, events=tuple(events))

        # 敌方反击（阶段一为确定性简化：每个存活敌人攻击一个存活从者）
        self._enemy_counterattack(state, events)
        lost = not self._alive_servants(state)
        if not lost:
            self._end_of_turn(state)
        return TurnOutcome(win=False, lost=lost, wave_cleared=False, events=tuple(events))

    def _enemy_counterattack(
        self, state: SimulationState, events: list[CombatEvent]
    ) -> None:
        alive_servants = self._alive_servants(state)
        if not alive_servants:
            return
        turn_no = state.turn
        wave_no = state.wave_index + 1
        for enemy_index, enemy in enumerate(self._alive_enemies(state)):
            if enemy.spec.atk <= 0:
                continue
            if not self._alive_servants(state):
                break
            alive = self._alive_servants(state)
            target = alive[(enemy_index + turn_no) % len(alive)]
            damage = float(enemy.spec.atk)
            target.hp = max(0.0, target.hp - damage)
            events.append(
                CombatEvent(
                    turn=turn_no,
                    wave=wave_no,
                    event="enemy_attack",
                    source=str(enemy.spec.id),
                    target=f"slot{target.slot}",
                    damage=damage,
                    hp_after=target.hp,
                )
            )
            if target.hp <= 0 and target.alive:
                target.alive = False
                events.append(
                    CombatEvent(
                        turn=turn_no,
                        wave=wave_no,
                        event="death",
                        target=f"slot{target.slot}",
                        note="servant_down",
                    )
                )

    @staticmethod
    def _end_of_turn(state: SimulationState) -> None:
        for servant in state.servants:
            if servant.alive:
                servant.cooldowns = [max(0, cd - 1) for cd in servant.cooldowns]
                for buff in servant.buffs:
                    buff.remaining_turns -= 1
                servant.buffs = [b for b in servant.buffs if b.remaining_turns > 0]
            else:
                servant.buffs = []
        for enemy in state.enemies:
            for buff in enemy.buffs:
                buff.remaining_turns -= 1
            enemy.buffs = [b for b in enemy.buffs if b.remaining_turns > 0]
        state.turn += 1

    # ---- 整回合/整方案执行 ----------------------------------------------
    def execute_turn(
        self,
        state: SimulationState,
        actions: Sequence[SmartAction],
        hand: Sequence[SmartCard] | None = None,
    ) -> TurnOutcome:
        """执行一回合（技能可多条，随后 3 张出卡动作）。"""
        if hand is None:
            hand = self.scenario.hand_for_turn(state.turn)
        attacks: list[SmartAction] = []
        seen_attack = False
        for action in actions:
            if action.kind == "skill":
                if seen_attack:
                    raise SimulationError("技能动作不能出现在出卡动作之后")
                if action.slot is None or action.index is None:
                    raise SimulationError("技能动作缺少 slot/index")
                self.apply_skill(state, SkillUse(slot=int(action.slot), index=int(action.index)))
            elif action.kind in ("card", "np"):
                seen_attack = True
                attacks.append(action)
            else:
                raise SimulationError(f"仿真回合不支持的动作: {action.kind!r}")
        return self.apply_attack_turn(state, attacks, hand)

    def simulate(self, turns: Sequence[PlanTurn]) -> SimulationResult:
        """从初始状态完整重放一份方案（低伤害复算也复用此入口）。"""
        state = self.initial_state()
        events: list[CombatEvent] = []
        total_damage = 0.0
        completed = 0
        for plan_turn in turns:
            if plan_turn.turn != state.turn:
                raise SimulationError(
                    f"方案回合不连续：期望 T{state.turn}，实际 T{plan_turn.turn}"
                )
            outcome = self.execute_turn(state, plan_turn.actions, plan_turn.hand)
            events.extend(outcome.events)
            total_damage += sum(e.damage for e in outcome.events if e.event in ("damage", "np"))
            completed += 1
            if outcome.win:
                return SimulationResult(
                    win=True,
                    lost=False,
                    turns_completed=completed,
                    events=tuple(events),
                    final_state=state,
                    damage_total=total_damage,
                )
            if outcome.lost:
                return SimulationResult(
                    win=False,
                    lost=True,
                    turns_completed=completed,
                    events=tuple(events),
                    final_state=state,
                    damage_total=total_damage,
                )
        return SimulationResult(
            win=False,
            lost=False,
            turns_completed=completed,
            events=tuple(events),
            final_state=state,
            damage_total=total_damage,
        )

    # ---- 搜索辅助启发式 -------------------------------------------------
    def remaining_enemy_hp(self, state: SimulationState) -> float:
        """当前波次剩余敌人 HP + 后续波次静态 HP 总和。"""
        current = sum(float(enemy.hp) for enemy in state.enemies if enemy.alive)
        future = sum(
            float(enemy.hp)
            for wave in self.scenario.quest.waves[state.wave_index + 1 :]
            for enemy in wave.enemies
        )
        return current + future

    def potential_damage_score(self, state: SimulationState) -> float:
        """给技能搜索排序用的粗略「当前回合输出潜力」启发式。"""
        enemies = self._alive_enemies(state)
        if not enemies:
            return 0.0
        enemy_count = len(enemies)
        def_down_avg = sum(self._def_down_pct(e) for e in enemies) / max(1, enemy_count)
        total = 0.0
        for servant in self._alive_servants(state):
            atk_up = self._buff_total(servant.buffs, "atk_up")
            avg_mult = sum(CARD_MULTIPLIER.get(c, 1.0) for c in servant.member.servant.cards) / 5.0
            card_factor = 1.0 + (
                atk_up + self._buff_total(servant.buffs, "card_up") / 3.0
            ) / 100.0
            total += servant.effective_atk * avg_mult * 3.0 * card_factor
            profile = servant.member.servant
            if self.can_use_np(state, servant.slot):
                np_factor = 1.0 + (
                    atk_up + self._buff_total(servant.buffs, "np_damage_up")
                ) / 100.0
                mult = profile.np_multiplier_at(servant.member.np_level)
                hits = enemy_count if profile.np_type == "aoe" else 1
                total += servant.effective_atk * mult * np_factor * hits
        return total * (1.0 + def_down_avg / 100.0)


__all__ = [
    "ACTION_SECONDS",
    "BattleSimulator",
    "CARD_MULTIPLIER",
    "CombatEvent",
    "FIRST_BUSTER_BONUS",
    "MAX_NP",
    "MIN_DAMAGE_SCALE",
    "NP_COST",
    "NP_FULL",
    "POSITION_MULTIPLIER",
    "SimulationError",
    "SimulationResult",
    "SkillUse",
    "TURN_OVERHEAD_SECONDS",
    "TurnOutcome",
    "action_seconds",
]