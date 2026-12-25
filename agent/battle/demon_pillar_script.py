"""终章 2.0「魔神柱战」固定打法脚本（2026-12-24 用户口述固化）。

队伍（初始位）::

    1 号位 U-奥尔加玛丽（Lv106）
    2 号位 光之高扬斯卡娅（暗匿者）
    3 号位 U-奥尔加玛丽（助战）
    4 号位 所罗门（候补，爆发前用御主换人 3 技能与 2 号位互换）

打法规则
--------
**第一回合（攒 NP）**
1. 光之高扬斯卡娅（2 号位）1 技能 → 3 号位助战奥尔加玛丽（补 40% NP）。
2. 出卡：优先助战奥尔加玛丽的指令卡，卡色 蓝(Arts) > 绿(Quick) > 红(Buster)；
   不足 3 张用其它卡任意补齐（主要目标是让 3 号位攒到 100% NP）。

**第二回合起**
- 若 3 号位助战奥尔加玛丽 NP < 100%：继续攒 NP（同样优先助战蓝 > 绿 > 红；
  若 2 号位光之高扬斯卡娅 1 技能冷却完毕则继续给 3 号位补 40%）。
- 若 3 号位 NP ≥ 100%（实机截图出现过 108% / 300%，即「NP>100」）：
  按固定顺序执行技能链（每步一个动作，等下一帧确认）::

      3 号位 奥尔加玛丽 3 技能
      → 2 号位 光之高扬斯卡娅 2 技能（目标 3 号位）
      → 2 号位 光之高扬斯卡娅 3 技能（目标 3 号位）
      → 御主技能 3（换人）2 号位 ⇄ 4 号位（所罗门上场）
      → 1 号位 奥尔加玛丽 2 技能（自己）→ 3 技能（自己）→ 1 技能（自己）
      → 2 号位 所罗门 1 技能（自己）→ 2 技能（自己）
      → 3 号位 奥尔加玛丽 2 技能（自己）→ 1 技能（自己）
      → 御主技能 1
      → 进入出卡

  出卡规则：优先助战奥尔加玛丽的卡，卡色 红(Buster) > 绿(Quick) > 蓝(Arts)；
  三张组合优先「红红绿」（2 红 + 1 绿），其次「三红」；不优先宝具卡
  （本脚本不会主动选 NP 卡，只选三张指令卡）。
- 爆发回合之后若敌人仍未倒下：技能已全部进入冷却，直接开卡并继续按
  「红红绿 → 三红」的规则出卡。

实现要点
--------
- 指令卡归属：场上同时存在两名同名 U-奥尔加玛丽，头像无法区分；FGO 会在
  助战从者的指令卡右上角显示「+ 助战」白色标签，``agent.battle.hand.read_hand``
  用 ``battle/support_card_tag_zh.png`` 识别每张卡的 ``is_support``。
- 本脚本作为 ``plan`` 传给 ``BattleRuntime``（对象自带 ``decide`` 方法，
  ``agent.battle.decider.decide`` 会直接委托），自动战斗不采用通用启发式。
"""

from __future__ import annotations

import itertools
from typing import Any

from agent.battle.decider import Action, ActionPlan
from agent.battle.hand import CardColor
from agent.battle.perception import BattlePhase
from agent.battle.skills import available_skills

#: 进程级战斗脚本提示名（select_demon_quest 写入，auto_battle 消费）。
BATTLE_SCRIPT_DEMON_PILLAR = "demon_pillar"

#: 助战奥尔加玛丽所在的槽位。
SUPPORT_OLGA_SLOT = 3
#: 光之高扬斯卡娅所在槽位（换人前）。
KOYANSKAYA_SLOT = 2
#: 所罗门所在候补位（换人后进入 2 号位）。
SOLOMON_BACK_SLOT = 4
#: 爆发条件：3 号位 NP ≥ 100%（OCR 读到 100~300 都算已满）。
NP_FULL_THRESHOLD = 100
#: 光之高扬斯卡娅 2 技能（给 3 号位）动画较长，目标点完后再等 3 秒，
#: 避免紧接着的 3 技能点击被动画吞掉。
KOYANSKAYA_SKILL2_ANIMATION_WAIT_S = 3.0
#: 光之高扬斯卡娅 3 技能（给 3 号位）同样有目标选择动画：点完 3 号位后
#: 等 3 秒再进入下一步御主换人；否则换人菜单/技能 3 的点击会被动画吞掉，
#: 导致 2 号位与 4 号位没有互换（2026-12-25 实机日志确认）。
KOYANSKAYA_SKILL3_ANIMATION_WAIT_S = 3.0


#: 攒 NP 阶段的卡色优先级：蓝(Arts) > 绿(Quick) > 红(Buster)。
_CHARGE_COLOR_RANK = {
    CardColor.ARTS: 0,
    CardColor.QUICK: 1,
    CardColor.BUSTER: 2,
    CardColor.UNKNOWN: 3,
}
#: 爆发阶段的卡色分值：红 > 绿 > 蓝。
_BURST_COLOR_SCORE = {
    CardColor.BUSTER: 3,
    CardColor.QUICK: 2,
    CardColor.ARTS: 1,
    CardColor.UNKNOWN: 0,
}
_BURST_COLOR_ORDER = {
    CardColor.BUSTER: 0,
    CardColor.QUICK: 1,
    CardColor.ARTS: 2,
    CardColor.UNKNOWN: 3,
}


def _burst_steps() -> tuple[Action, ...]:
    """爆发回合的固定技能链（按用户口述顺序逐条下发）。"""
    return (
        # 三号位奥尔加玛丽 3 技能（无指定目标；若弹选对象回落到施法者自己）
        Action(kind="skill", slot=SUPPORT_OLGA_SLOT, index=3, target="self"),
        # 光之高扬斯卡娅 2/3 技能都给三号位。
        # 2 技能实机动画较慢：点完目标后固定等 3 秒再点 3 技能，
        # 否则紧接着的 3 技能点击会被动画吞掉（用户 2026-12-25 反馈每次都跳过）。
        Action(
            kind="skill", slot=KOYANSKAYA_SLOT, index=2, target="slot3",
            delay_s=KOYANSKAYA_SKILL2_ANIMATION_WAIT_S,
        ),
        Action(
            kind="skill", slot=KOYANSKAYA_SLOT, index=3, target="slot3",
            delay_s=KOYANSKAYA_SKILL3_ANIMATION_WAIT_S,
        ),
        # 御主技能 3（换人）：二号位 ⇄ 四号位（所罗门上场）
        Action(kind="order_change", from_=KOYANSKAYA_SLOT, to_=SOLOMON_BACK_SLOT),
        # 一号位奥尔加玛丽：2 → 3 → 1，全部对自己
        Action(kind="skill", slot=1, index=2, target="self"),
        Action(kind="skill", slot=1, index=3, target="self"),
        Action(kind="skill", slot=1, index=1, target="self"),
        # 二号位所罗门（换人后）：1 → 2，对自己
        Action(kind="skill", slot=KOYANSKAYA_SLOT, index=1, target="self"),
        Action(kind="skill", slot=KOYANSKAYA_SLOT, index=2, target="self"),
        # 三号位奥尔加玛丽：2 → 1，对自己
        Action(kind="skill", slot=SUPPORT_OLGA_SLOT, index=2, target="self"),
        Action(kind="skill", slot=SUPPORT_OLGA_SLOT, index=1, target="self"),
        # 御主技能 1（攻击力提升）
        Action(kind="master_skill", index=1),
    )


BURST_STEPS: tuple[Action, ...] = _burst_steps()
BURST_STEP_COUNT = len(BURST_STEPS)


def _open_cards_plan(note: str) -> ActionPlan:
    """技能阶段没有下一步技能时，点「攻击」进入出卡。"""
    return ActionPlan(
        actions=(Action(kind="open_cards"),),
        expect_phase="card",
        note=note,
    )


def _card_color_value(hand: Any, slot: int) -> str | None:
    for card in getattr(hand, "cards", ()) or ():
        if int(getattr(card, "slot", -1)) == int(slot):
            color = getattr(card, "color", None)
            return getattr(color, "value", None)
    return None


def select_charge_slots(hand: Any) -> list[int]:
    """攒 NP 出卡：优先助战奥尔加玛丽，蓝 > 绿 > 红；不足 3 张按槽位补任意卡。"""
    cards = list(getattr(hand, "cards", ()) or ())
    if not cards:
        return []
    support = sorted(
        (c for c in cards if getattr(c, "is_support", False)),
        key=lambda c: (_CHARGE_COLOR_RANK.get(c.color, 3), int(c.slot)),
    )
    chosen: list[int] = []
    for card in support:
        if len(chosen) >= 3:
            break
        chosen.append(int(card.slot))
    # 其它卡随意：按槽位顺序补齐，保证凑满 3 张（选满 3 张才会进入攻击演出）
    for card in sorted(cards, key=lambda c: int(c.slot)):
        if len(chosen) >= 3:
            break
        if int(card.slot) not in chosen:
            chosen.append(int(card.slot))
    return chosen[:3]


def select_burst_slots(hand: Any) -> list[int]:
    """爆发回合出卡：优先助战卡；组合优先 红红绿，其次 三红，然后红>绿>蓝。

    枚举 5 选 3 共 10 种组合，用分层评分选最优：
    1. 助战卡数量（助战奥尔加玛丽优先）；
    2. 牌型：红红绿(2红+1绿) > 三红(3红) > 其它；
    3. 卡色分：红=3 / 绿=2 / 蓝=1；
    4. 槽位和越小越稳定。
    点击顺序按 红 > 绿 > 蓝，同色优先助战卡。
    """
    from collections import Counter

    cards = list(getattr(hand, "cards", ()) or ())
    if not cards:
        return []
    if len(cards) <= 3:
        ordered = sorted(
            cards,
            key=lambda c: (
                _BURST_COLOR_ORDER.get(c.color, 3),
                0 if getattr(c, "is_support", False) else 1,
                int(c.slot),
            ),
        )
        return [int(c.slot) for c in ordered]

    best: tuple[Any, ...] | None = None
    best_key: tuple[int, int, int, int] | None = None
    for combo in itertools.combinations(cards, 3):
        counts = Counter(getattr(c, "color", CardColor.UNKNOWN) for c in combo)
        red = counts.get(CardColor.BUSTER, 0)
        green = counts.get(CardColor.QUICK, 0)
        if red >= 2 and green >= 1:
            pattern = 2  # 红红绿（三张里恰好 2 红 1 绿）
        elif red >= 3:
            pattern = 1  # 三红
        else:
            pattern = 0
        support_count = sum(1 for c in combo if getattr(c, "is_support", False))
        color_score = sum(_BURST_COLOR_SCORE.get(c.color, 0) for c in combo)
        key = (support_count, pattern, color_score, -sum(int(c.slot) for c in combo))
        if best_key is None or key > best_key:
            best_key = key
            best = combo
    assert best is not None
    ordered = sorted(
        best,
        key=lambda c: (
            _BURST_COLOR_ORDER.get(c.color, 3),
            0 if getattr(c, "is_support", False) else 1,
            int(c.slot),
        ),
    )
    return [int(c.slot) for c in ordered]


class DemonPillarBattle:
    """有状态的魔神柱战固定打法（作为 BattleRuntime 的 plan 对象使用）。"""

    def __init__(self) -> None:
        #: 爆发开始时的回合号（None 表示还没进入爆发）
        self._burst_turn: int | None = None
        #: 进入爆发时本回合已经执行过的技能动作数。正常第 2 回合开局为 0；
        #: 若本回合先放了攒 NP 技能（如光之高扬斯卡娅 1 技能）才凑满 100%，
        #: 爆发链要从 BURST_STEPS[0] 开始，而不是被 done_skills 跳过开头。
        self._burst_base_done: int = 0

    @property
    def burst_turn(self) -> int | None:
        return self._burst_turn

    def _can_cast_koyanskaya_s1(self, state: Any) -> bool:
        """光之高扬斯卡娅（2 号位）1 技能此刻是否可用；无 CD 数据时 fail-closed。"""
        skills = getattr(state, "skills", None)
        if skills is None:
            return False
        try:
            return 1 in available_skills(skills, KOYANSKAYA_SLOT)
        except Exception:  # noqa: BLE001 - 识别数据异常时不盲点
            return False

    def _burst_skill_plan(self, done_skills: int) -> ActionPlan:
        if done_skills < BURST_STEP_COUNT:
            action = BURST_STEPS[done_skills]
            detail = action.kind
            if action.slot is not None:
                detail += f" slot{action.slot}"
            if action.index is not None:
                detail += f" #{action.index}"
            if action.target is not None:
                detail += f"→{action.target}"
            if action.from_ is not None and action.to_ is not None:
                detail += f" {action.from_}→{action.to_}"
            return ActionPlan(
                actions=(action,),
                expect_phase="next",
                note=f"魔神柱战 爆发技能链 第 {done_skills + 1}/{BURST_STEP_COUNT} 步: {detail}",
            )
        return _open_cards_plan("魔神柱战：爆发技能链完成，进入出卡（红红绿 / 三红）")

    def decide(
        self,
        state: Any,
        turn: int = 0,
        servant_map: dict[int, str] | None = None,
        skill_config: object | None = None,
        context: Any = None,
    ) -> ActionPlan:
        """每帧决策：技能阶段按脚本走，出卡阶段按攒 NP / 爆发两套配卡规则。"""
        phase = state.phase
        done_skills = int(getattr(context, "done_skills", 0) or 0) if context else 0
        done_cards = int(getattr(context, "done_cards", 0) or 0) if context else 0

        if phase == BattlePhase.SKILL:
            # 1) 当前回合已进入爆发：按固定链逐步下发（相对进入爆发时的基准计数）
            if self._burst_turn is not None and turn == self._burst_turn:
                step = max(0, done_skills - self._burst_base_done)
                return self._burst_skill_plan(step)

            # 2) 首次满足条件（第 2 回合起，3 号位 NP ≥ 100%）→ 进入爆发。
            #    若本回合先放了攒 NP 技能（done_skills>0），基准记下已执行数，
            #    保证爆发链仍从第 1 步「三号位 3 技能」开始。
            charged = tuple(getattr(state, "np_charged", ()) or ())
            if self._burst_turn is None and turn >= 2 and SUPPORT_OLGA_SLOT in charged:
                self._burst_turn = turn
                self._burst_base_done = done_skills
                return self._burst_skill_plan(0)

            # 3) 爆发回合之后：技能已用完，直接攻击出卡
            if self._burst_turn is not None and turn > self._burst_turn:
                return _open_cards_plan("魔神柱战：爆发回合已结束，进入出卡")

            # 4) 攒 NP 阶段（第 1 回合 / 第 2 回合 NP 不足）：光之高扬斯卡娅 1 技能给 3 号位
            if done_skills == 0 and self._can_cast_koyanskaya_s1(state):
                return ActionPlan(
                    actions=(
                        Action(
                            kind="skill",
                            slot=KOYANSKAYA_SLOT,
                            index=1,
                            target="slot3",
                        ),
                    ),
                    expect_phase="next",
                    note="魔神柱战 攒NP：光之高扬斯卡娅 1 技能 → 3 号位（+40NP）",
                )
            return _open_cards_plan("魔神柱战：攒NP阶段，进入出卡（优先助战蓝>绿>红）")

        if phase == BattlePhase.CARD:
            if done_cards >= 3:
                return ActionPlan(note="魔神柱战：已选满 3 张指令卡，等待攻击")
            hand = getattr(state, "hand", None)
            if hand is None or not getattr(hand, "cards", None):
                return ActionPlan(note="魔神柱战：出卡阶段未读到可用手牌，等待")

            if self._burst_turn is not None:
                slots = select_burst_slots(hand)
                note = "魔神柱战 爆发出卡：优先助战红>绿>蓝，红红绿 > 三红"
            else:
                slots = select_charge_slots(hand)
                note = "魔神柱战 攒NP出卡：优先助战蓝>绿>红，其它随意"
            if not slots:
                return ActionPlan(note="魔神柱战：没有可点击的指令卡")
            actions = tuple(
                Action(kind="card", slot=slot, card_type=_card_color_value(hand, slot))
                for slot in slots
            )
            return ActionPlan(actions=actions, expect_phase="next", note=note)

        return ActionPlan(note="魔神柱战：等待当前阶段结束")


__all__ = [
    "BATTLE_SCRIPT_DEMON_PILLAR",
    "BURST_STEPS",
    "BURST_STEP_COUNT",
    "KOYANSKAYA_SLOT",
    "NP_FULL_THRESHOLD",
    "SOLOMON_BACK_SLOT",
    "SUPPORT_OLGA_SLOT",
    "DemonPillarBattle",
    "select_burst_slots",
    "select_charge_slots",
]