"""智能通关核心数据模型（阶段一：可离线仿真与多策略规划）。

这一层刻意保持**纯数据 + 纯 Python**：不依赖 Qt、ADB、MaaFW 或 OpenCV，
所有输入既可以由 GUI 构造，也可以从 JSON 场景文件加载，便于单测与回放。

设计边界：
- 账号练度、关卡与敌人数据都是**显式输入**；
- 没有提供的值不能默认成「满级 / 宝具 5」，调用方必须明确给出或保持未知；
- 模型只覆盖阶段一需要的战斗要素：从者 ATK/HP、配卡、技能效果、技能等级、
  宝具等级/类型、礼装加成、关卡波次与敌方 HP/攻击力。
- 所有数值公式和估算耗时都集中在本包内，方便后续用实测数据校准。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from agent.battle.hand import CardColor

# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def _as_color(value: Any) -> CardColor:
    """把 ``"buster"`` / ``"红"`` / CardColor 归一为 CardColor。"""
    if isinstance(value, CardColor):
        return value
    text = str(value or "").strip().lower()
    mapping = {
        "buster": CardColor.BUSTER,
        "red": CardColor.BUSTER,
        "红": CardColor.BUSTER,
        "力击": CardColor.BUSTER,
        "arts": CardColor.ARTS,
        "blue": CardColor.ARTS,
        "蓝": CardColor.ARTS,
        "技击": CardColor.ARTS,
        "quick": CardColor.QUICK,
        "green": CardColor.QUICK,
        "绿": CardColor.QUICK,
        "迅击": CardColor.QUICK,
    }
    if text not in mapping:
        raise ValueError(f"未知指令卡颜色: {value!r}")
    return mapping[text]


# ---------------------------------------------------------------------------
# 策略
# ---------------------------------------------------------------------------


class Strategy(str, Enum):
    """候选方案的优化目标。"""

    FASTEST = "fastest"
    STABLE = "stable"
    FEWEST_TURNS = "fewest_turns"
    LOW_OPS = "low_ops"
    BALANCED = "balanced"


STRATEGY_LABELS: dict[Strategy, str] = {
    Strategy.FASTEST: "最速",
    Strategy.STABLE: "最稳定",
    Strategy.FEWEST_TURNS: "最少回合",
    Strategy.LOW_OPS: "低操作",
    Strategy.BALANCED: "均衡",
}

STRATEGY_DESCRIPTIONS: dict[Strategy, str] = {
    Strategy.FASTEST: "通关前提下优先减少预计现实耗时，其次回合数与操作数",
    Strategy.STABLE: "按最低伤害保守评估，优先保证最差发牌/浮动也能通关",
    Strategy.FEWEST_TURNS: "通关前提下优先减少回合数，其次现实耗时",
    Strategy.LOW_OPS: "通关前提下优先减少技能/宝具/出卡等操作数",
    Strategy.BALANCED: "综合回合、现实耗时、操作量与稳定性",
}

DEFAULT_STRATEGIES: tuple[Strategy, ...] = (
    Strategy.FASTEST,
    Strategy.STABLE,
    Strategy.FEWEST_TURNS,
    Strategy.LOW_OPS,
    Strategy.BALANCED,
)


# ---------------------------------------------------------------------------
# 效果与技能
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Effect:
    """一个数值型战斗效果（百分比统一用 0~100 的数值表示，如 20 表示 +20%）。

    ``per_level``：技能等级每提高 1 级额外增加的数值；
    用于体现「技能等级」而不是把所有技能按满级算。
    """

    kind: str
    value: float
    per_level: float = 0.0
    duration: int = 1
    card: CardColor | None = None

    def value_at(self, skill_level: int = 1) -> float:
        level = max(1, int(skill_level))
        return float(self.value) + float(self.per_level) * (level - 1)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "value": self.value,
        }
        if self.per_level:
            out["per_level"] = self.per_level
        out["duration"] = self.duration
        if self.card is not None:
            out["card"] = self.card.value
        return out

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Effect":
        return cls(
            kind=str(raw.get("kind") or "").strip(),
            value=float(raw.get("value", 0.0)),
            per_level=float(raw.get("per_level", 0.0)),
            duration=max(1, int(raw.get("duration", 1))),
            card=_as_color(raw["card"]) if raw.get("card") else None,
        )


#: 支持的技能/礼装效果类型：
#: - ``atk_up`` / ``card_up`` / ``np_damage_up``：给从者的增伤 Buff
#: - ``np_charge``：立即给目标从者充能（NP 点数）
#: - ``def_down``：给敌人挂防御下降（受伤增加）
SUPPORTED_EFFECT_KINDS: frozenset[str] = frozenset(
    {"atk_up", "card_up", "np_damage_up", "np_charge", "def_down"}
)


@dataclass(frozen=True)
class SkillSpec:
    """一个主动技能。"""

    index: int
    name: str = ""
    cooldown: int = 5
    target: str = "self"  # self / all_allies / all_enemies
    effects: tuple[Effect, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "cooldown": self.cooldown,
            "target": self.target,
            "effects": [effect.to_dict() for effect in self.effects],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "SkillSpec":
        return cls(
            index=int(raw.get("index", 1)),
            name=str(raw.get("name") or ""),
            cooldown=max(0, int(raw.get("cooldown", 5))),
            target=str(raw.get("target") or "self"),
            effects=tuple(Effect.from_dict(item) for item in raw.get("effects", ())),
        )


# ---------------------------------------------------------------------------
# 从者 / 礼装 / 编队 / 关卡
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ServantProfile:
    """从者静态档案（只描述当前账号这一只的练度，不存「未持有」猜测）。"""

    id: int
    name: str
    atk: float
    hp: float
    class_name: str = ""
    cards: tuple[CardColor, ...] = (
        CardColor.QUICK,
        CardColor.ARTS,
        CardColor.ARTS,
        CardColor.BUSTER,
        CardColor.BUSTER,
    )
    np_type: str = "single"  # single / aoe / assist
    np_multiplier_base: float = 300.0
    np_multiplier_growth: float = 50.0
    np_gain_per_card: float = 20.0
    skills: tuple[SkillSpec, ...] = ()

    def np_multiplier_at(self, np_level: int) -> float:
        """宝具等级对应的倍率（返回系数，如 3.0）。"""
        level = max(1, int(np_level))
        percent = self.np_multiplier_base + self.np_multiplier_growth * (level - 1)
        return max(0.0, percent) / 100.0

    def skill_by_index(self, index: int) -> SkillSpec | None:
        for skill in self.skills:
            if int(skill.index) == int(index):
                return skill
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "atk": self.atk,
            "hp": self.hp,
            "class": self.class_name,
            "cards": [card.value for card in self.cards],
            "np_type": self.np_type,
            "np_multiplier_base": self.np_multiplier_base,
            "np_multiplier_growth": self.np_multiplier_growth,
            "np_gain_per_card": self.np_gain_per_card,
            "skills": [skill.to_dict() for skill in self.skills],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ServantProfile":
        return cls(
            id=int(raw.get("id", 0)),
            name=str(raw.get("name") or ""),
            atk=float(raw.get("atk", 0.0)),
            hp=float(raw.get("hp", 1.0)),
            class_name=str(raw.get("class") or raw.get("class_name") or ""),
            cards=tuple(_as_color(c) for c in raw.get("cards", ())),
            np_type=str(raw.get("np_type") or "single"),
            np_multiplier_base=float(raw.get("np_multiplier_base", 300.0)),
            np_multiplier_growth=float(raw.get("np_multiplier_growth", 50.0)),
            np_gain_per_card=float(raw.get("np_gain_per_card", 20.0)),
            skills=tuple(SkillSpec.from_dict(s) for s in raw.get("skills", ())),
        )


@dataclass(frozen=True)
class CraftEssenceSpec:
    """概念礼装档案。"""

    id: int = 0
    name: str = ""
    atk: float = 0.0
    hp: float = 0.0
    effects: tuple[Effect, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "atk": self.atk,
            "hp": self.hp,
            "effects": [effect.to_dict() for effect in self.effects],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "CraftEssenceSpec":
        return cls(
            id=int(raw.get("id", 0)),
            name=str(raw.get("name") or ""),
            atk=float(raw.get("atk", 0.0)),
            hp=float(raw.get("hp", 0.0)),
            effects=tuple(Effect.from_dict(e) for e in raw.get("effects", ())),
        )


@dataclass(frozen=True)
class PartyMember:
    """编队中的一个从者实例（含练度与礼装）。"""

    slot: int
    servant: ServantProfile
    skill_levels: tuple[int, int, int] = (1, 1, 1)
    np_level: int = 1
    ce: CraftEssenceSpec | None = None
    #: 是否为助战位（用于实机手牌映射时区分同名玩家/助战从者，如双奥尔加玛丽）。
    is_support: bool = False

    @property
    def max_hp(self) -> float:
        return max(1.0, float(self.servant.hp) + float(self.ce.hp if self.ce else 0.0))

    @property
    def effective_atk(self) -> float:
        return float(self.servant.atk) + float(self.ce.atk if self.ce else 0.0)

    def skill_level(self, index: int) -> int:
        idx = int(index) - 1
        if 0 <= idx < len(self.skill_levels):
            return max(1, int(self.skill_levels[idx]))
        return 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "servant": self.servant.to_dict(),
            "skill_levels": list(self.skill_levels),
            "np_level": self.np_level,
            "ce": self.ce.to_dict() if self.ce else None,
            "is_support": self.is_support,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PartyMember":
        ce_raw = raw.get("ce")
        levels = tuple(int(v) for v in raw.get("skill_levels", (1, 1, 1)))
        if len(levels) != 3:
            levels = tuple(list(levels) + [1] * (3 - len(levels)))[:3]
        return cls(
            slot=int(raw.get("slot", 1)),
            servant=ServantProfile.from_dict(raw.get("servant", {})),
            skill_levels=levels,  # type: ignore[arg-type]
            np_level=max(1, int(raw.get("np_level", 1))),
            ce=CraftEssenceSpec.from_dict(ce_raw) if isinstance(ce_raw, dict) else None,
            is_support=bool(raw.get("is_support", False)),
        )


@dataclass(frozen=True)
class EnemySpec:
    """敌人档案。``atk`` 为每回合反击伤害（0 表示阶段一不模拟反击）。"""

    id: int
    name: str
    hp: float
    atk: float = 0.0
    class_name: str = ""
    damage_taken_multiplier: float = 1.0
    traits: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "hp": self.hp,
            "atk": self.atk,
            "class": self.class_name,
            "damage_taken_multiplier": self.damage_taken_multiplier,
            "traits": list(self.traits),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "EnemySpec":
        return cls(
            id=int(raw.get("id", 0)),
            name=str(raw.get("name") or ""),
            hp=float(raw.get("hp", 1.0)),
            atk=float(raw.get("atk", 0.0)),
            class_name=str(raw.get("class") or raw.get("class_name") or ""),
            damage_taken_multiplier=float(raw.get("damage_taken_multiplier", 1.0)),
            traits=tuple(str(t) for t in raw.get("traits", ())),
        )


@dataclass(frozen=True)
class WaveSpec:
    enemies: tuple[EnemySpec, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"enemies": [enemy.to_dict() for enemy in self.enemies]}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "WaveSpec":
        return cls(enemies=tuple(EnemySpec.from_dict(e) for e in raw.get("enemies", ())))


@dataclass(frozen=True)
class QuestSpec:
    """一个关卡（阶段一收窄为「多波次、每波若干敌人」）。"""

    name: str
    waves: tuple[WaveSpec, ...]
    ap_cost: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "waves": [wave.to_dict() for wave in self.waves],
            "ap_cost": self.ap_cost,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "QuestSpec":
        return cls(
            name=str(raw.get("name") or ""),
            waves=tuple(WaveSpec.from_dict(w) for w in raw.get("waves", ())),
            ap_cost=int(raw.get("ap_cost", 0)),
        )


@dataclass(frozen=True)
class SmartCard:
    """手牌中的一张卡（带手牌槽位与归属从者槽位）。"""

    slot: int
    owner_slot: int
    color: CardColor

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "owner_slot": self.owner_slot,
            "color": self.color.value,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], slot: int = 0) -> "SmartCard":
        return cls(
            slot=int(raw.get("slot", slot)),
            owner_slot=int(raw.get("owner_slot", 1)),
            color=_as_color(raw.get("color", "buster")),
        )


@dataclass(frozen=True)
class SmartScenario:
    """一次规划请求：当前编队 + 关卡 + 手牌/随机种子。"""

    name: str
    party: tuple[PartyMember, ...]
    quest: QuestSpec
    max_turns: int = 3
    seed: int = 0
    #: 可选手牌覆盖：第 1 回合、第 2 回合……每回合的 5 张卡；空则按 seed 确定性发牌。
    hands: tuple[tuple[SmartCard, ...], ...] = ()
    assumptions: tuple[str, ...] = ()

    def validate(self) -> None:
        if not self.party:
            raise ValueError("智能通关场景至少需要 1 名出战从者")
        slots = [int(member.slot) for member in self.party]
        if len(set(slots)) != len(slots):
            raise ValueError("出战从者槽位不能重复")
        if any(slot < 1 or slot > 6 for slot in slots):
            raise ValueError("从者槽位必须在 1~6")
        if not self.quest.waves:
            raise ValueError("关卡至少需要 1 波敌人")
        for wave in self.quest.waves:
            if not wave.enemies:
                raise ValueError("每一波至少需要 1 个敌人")
            for enemy in wave.enemies:
                if enemy.hp <= 0:
                    raise ValueError(f"敌人生命值必须大于 0: {enemy.name}")
        for member in self.party:
            if member.servant.atk <= 0:
                raise ValueError(f"从者攻击力必须大于 0: {member.servant.name}")
            if len(member.servant.cards) != 5:
                raise ValueError(
                    f"从者配卡必须是 5 张（当前 {len(member.servant.cards)}）: {member.servant.name}"
                )
        if self.max_turns < 1:
            raise ValueError("max_turns 必须 >= 1")
        for hand in self.hands:
            if len(hand) != 5:
                raise ValueError("每回合手牌必须是 5 张")

    def party_by_slot(self) -> dict[int, PartyMember]:
        return {int(member.slot): member for member in self.party}

    def hand_for_turn(self, turn: int) -> tuple[SmartCard, ...]:
        """取第 ``turn`` 回合（从 1 起）手牌；无覆盖时按 seed 确定性发牌。"""
        if self.hands and 1 <= turn <= len(self.hands):
            return self.hands[turn - 1]
        import random  # noqa: PLC0415

        rng = random.Random(int(self.seed) * 1009 + int(turn) * 97)
        deck: list[tuple[int, CardColor]] = []
        for member in self.party:
            for color in member.servant.cards:
                deck.append((int(member.slot), color))
        rng.shuffle(deck)
        return tuple(
            SmartCard(slot=index, owner_slot=owner, color=color)
            for index, (owner, color) in enumerate(deck[:5])
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "party": [member.to_dict() for member in self.party],
            "quest": self.quest.to_dict(),
            "max_turns": self.max_turns,
            "seed": self.seed,
        }
        if self.hands:
            out["hands"] = [
                [card.to_dict() for card in hand] for hand in self.hands
            ]
        if self.assumptions:
            out["assumptions"] = list(self.assumptions)
        return out

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "SmartScenario":
        hands_raw = raw.get("hands") or ()
        hands: list[tuple[SmartCard, ...]] = []
        for hand_index, hand in enumerate(hands_raw):
            hands.append(
                tuple(
                    SmartCard.from_dict(card, slot=card_index)
                    for card_index, card in enumerate(hand)
                )
            )
        scenario = cls(
            name=str(raw.get("name") or "未命名关卡"),
            party=tuple(PartyMember.from_dict(m) for m in raw.get("party", ())),
            quest=QuestSpec.from_dict(raw.get("quest", {})),
            max_turns=max(1, int(raw.get("max_turns", 3))),
            seed=int(raw.get("seed", 0)),
            hands=tuple(hands),
            assumptions=tuple(str(a) for a in raw.get("assumptions", ())),
        )
        scenario.validate()
        return scenario


# ---------------------------------------------------------------------------
# 方案 / 指标 / 动作
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SmartAction:
    """智能方案中的一个动作，可无损桥接为 decider.Action。

    - skill: ``slot`` = 从者槽位，``index`` = 技能序号；
    - np: ``slot`` = 从者槽位；
    - card: ``hand_slot`` = 手牌槽位 0~4，``owner_slot`` / ``card_type`` 用于校验。
    """

    kind: str  # skill / np / card
    slot: int | None = None
    index: int | None = None
    hand_slot: int | None = None
    owner_slot: int | None = None
    card_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        for key in ("slot", "index", "hand_slot", "owner_slot", "card_type"):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        return out

    def to_battle_action(self):
        """转换为现有战斗执行层的 :class:`agent.battle.decider.Action`。"""
        from agent.battle.decider import Action  # noqa: PLC0415

        if self.kind == "skill":
            return Action(kind="skill", slot=self.slot, index=self.index)
        if self.kind == "np":
            return Action(kind="np", slot=self.slot)
        if self.kind == "card":
            return Action(
                kind="card",
                slot=self.hand_slot,
                card_type=self.card_type,
            )
        raise ValueError(f"未知智能动作类型: {self.kind!r}")


@dataclass(frozen=True)
class PlanTurn:
    """方案中的一回合：当时手牌 + 按顺序执行的动作。"""

    turn: int
    wave: int
    hand: tuple[SmartCard, ...]
    actions: tuple[SmartAction, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn": self.turn,
            "wave": self.wave,
            "hand": [card.to_dict() for card in self.hand],
            "actions": [action.to_dict() for action in self.actions],
        }


@dataclass(frozen=True)
class PlanMetrics:
    """方案评估指标（全部可由仿真和动作序列重算）。"""

    turns: int
    estimated_seconds: float
    operations: int
    skill_uses: int = 0
    np_uses: int = 0
    card_uses: int = 0
    guaranteed_win: bool = False
    final_enemy_hp_ratio: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "turns": self.turns,
            "estimated_seconds": round(self.estimated_seconds, 2),
            "operations": self.operations,
            "skill_uses": self.skill_uses,
            "np_uses": self.np_uses,
            "card_uses": self.card_uses,
            "guaranteed_win": self.guaranteed_win,
            "final_enemy_hp_ratio": round(self.final_enemy_hp_ratio, 4),
        }


@dataclass(frozen=True)
class PlanCandidate:
    """一个可选的智能通关方案。"""

    strategy: Strategy
    title: str
    turns: tuple[PlanTurn, ...]
    metrics: PlanMetrics
    notes: tuple[str, ...] = ()
    score: float = 0.0

    @property
    def strategy_label(self) -> str:
        return STRATEGY_LABELS.get(self.strategy, self.strategy.value)

    def action_signature(self) -> tuple[tuple[Any, ...], ...]:
        return tuple(
            tuple(
                (action.kind, action.slot, action.index, action.hand_slot, action.card_type)
                for action in turn.actions
            )
            for turn in self.turns
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy.value,
            "title": self.title,
            "turns": [turn.to_dict() for turn in self.turns],
            "metrics": self.metrics.to_dict(),
            "notes": list(self.notes),
            "score": round(self.score, 2),
        }

    def summary_lines(self) -> list[str]:
        """给 GUI / 日志用的中文要点列表（不含长段落）。"""
        lines = [
            f"预计 {self.metrics.turns} 回合 · 约 {self.metrics.estimated_seconds:.1f} 秒",
            f"操作 {self.metrics.operations} 次（技能 {self.metrics.skill_uses} / 宝具 {self.metrics.np_uses} / 指令卡 {self.metrics.card_uses}）",
            "最低伤害下限：可稳定击杀" if self.metrics.guaranteed_win else "最低伤害下限：可能需要补刀",
        ]
        for turn in self.turns:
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
            lines.append(f"T{turn.turn}（第{turn.wave}波）: " + " → ".join(parts))
        lines.extend(self.notes)
        return lines


@dataclass(frozen=True)
class PlanningReport:
    """一次规划请求的全部候选方案与告警。"""

    scenario_name: str
    candidates: tuple[PlanCandidate, ...]
    warnings: tuple[str, ...] = ()

    def for_strategy(self, strategy: Strategy) -> PlanCandidate | None:
        for candidate in self.candidates:
            if candidate.strategy == strategy:
                return candidate
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario_name,
            "candidates": [c.to_dict() for c in self.candidates],
            "warnings": list(self.warnings),
        }


# ---------------------------------------------------------------------------
# 运行时状态类型（simulator 使用，也放在 models 方便序列化/测试）
# ---------------------------------------------------------------------------


@dataclass
class ActiveBuff:
    kind: str
    value: float
    remaining_turns: int
    card: CardColor | None = None

    def clone(self) -> "ActiveBuff":
        return ActiveBuff(
            kind=self.kind,
            value=self.value,
            remaining_turns=self.remaining_turns,
            card=self.card,
        )


@dataclass
class BattleServant:
    member: PartyMember
    hp: float
    np: float = 0.0
    cooldowns: list[int] = field(default_factory=lambda: [0, 0, 0])
    buffs: list[ActiveBuff] = field(default_factory=list)
    alive: bool = True

    @property
    def slot(self) -> int:
        return int(self.member.slot)

    @property
    def effective_atk(self) -> float:
        return self.member.effective_atk

    def clone(self) -> "BattleServant":
        return BattleServant(
            member=self.member,
            hp=self.hp,
            np=self.np,
            cooldowns=list(self.cooldowns),
            buffs=[buff.clone() for buff in self.buffs],
            alive=self.alive,
        )


@dataclass
class BattleEnemy:
    spec: EnemySpec
    hp: float
    buffs: list[ActiveBuff] = field(default_factory=list)

    @property
    def alive(self) -> bool:
        return self.hp > 0

    def clone(self) -> "BattleEnemy":
        return BattleEnemy(
            spec=self.spec,
            hp=self.hp,
            buffs=[buff.clone() for buff in self.buffs],
        )


@dataclass
class SimulationState:
    servants: list[BattleServant]
    enemies: list[BattleEnemy]
    wave_index: int = 0
    turn: int = 1

    def clone(self) -> "SimulationState":
        return SimulationState(
            servants=[servant.clone() for servant in self.servants],
            enemies=[enemy.clone() for enemy in self.enemies],
            wave_index=self.wave_index,
            turn=self.turn,
        )

    def servant(self, slot: int) -> BattleServant | None:
        for servant in self.servants:
            if servant.slot == int(slot):
                return servant
        return None


__all__ = [
    "ActiveBuff",
    "BattleEnemy",
    "BattleServant",
    "CardColor",
    "CraftEssenceSpec",
    "DEFAULT_STRATEGIES",
    "Effect",
    "EnemySpec",
    "PartyMember",
    "PlanCandidate",
    "PlanMetrics",
    "PlanTurn",
    "PlanningReport",
    "QuestSpec",
    "STRATEGY_DESCRIPTIONS",
    "STRATEGY_LABELS",
    "SUPPORTED_EFFECT_KINDS",
    "ServantProfile",
    "SimulationState",
    "SkillSpec",
    "SmartAction",
    "SmartCard",
    "SmartScenario",
    "Strategy",
    "WaveSpec",
]