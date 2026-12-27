"""终章 2.0「旋涡·剃刀 追忆战 γ」固定三回合打法脚本（2026-12-26 用户口述固化）。

队伍（初始位；助战固定在 3 号位）::

    1 号位 U-奥尔加玛丽（玩家）
    2 号位 诸葛孔明
    3 号位 U-奥尔加玛丽（助战）
    4 号位 所罗门
    5 号位 阿尔托莉雅·卡斯特
    6 号位 希耶尔

打法规则
--------
**第一回合（攒 NP）**
1. 诸葛孔明（2 号位）2 技能 → 进入出卡。
2. 出卡：优先助战奥尔加玛丽指令卡，卡色 蓝(Arts) > 绿(Quick) > 红(Buster)，
   不足 3 张按槽位补任意卡，给 3 号位助战奥尔加玛丽攒 NP。

**第二回合（固定爆发链）**
无论 NP 读数如何都按固定顺序执行 12 步技能链（每步一个动作，等下一帧确认）::

    2 号位 诸葛孔明 3 技能
    → 2 号位 诸葛孔明 1 技能（目标 3 号位助战奥尔加玛丽；点完目标等动画 3 秒）
    → 御主技能 3（换人）2 号位 ⇄ 4 号位（所罗门上场）
    → 3 号位 助战奥尔加玛丽 3 技能 → 2 技能
    → 2 号位 所罗门（换人后）1 技能 → 2 技能
    → 1 号位 奥尔加玛丽 2 技能 → 3 技能 → 1 技能
    → 3 号位 助战奥尔加玛丽 1 技能
    → 御主技能 1
    → 进入出卡

出卡：优先助战奥尔加玛丽宝具卡 + 两张助战奥尔加玛丽指令卡（红 > 蓝 > 绿）；
宝具未充满 / OCR 读不到满槽时不盲点 NP 卡，改用助战卡优先补齐 3 张。

**第三回合**
1. 2 号位所罗门（换人后）3 技能 → 进入出卡。
2. 出卡：**固定使用所罗门宝具卡**（2 号位满槽时）+ 两张指令卡；
   指令卡优先级为：
   支援位奥尔加玛丽三色卡（红 > 蓝 > 绿）
   > 一号位奥尔加玛丽三色卡（红 > 蓝 > 绿）
   > 其他指令卡（红 > 蓝 > 绿）。
   不再选支援位奥尔加玛丽宝具卡；若所罗门宝具未满/OCR 读不到满槽，
   不盲点宝具卡，直接按上述优先级选 3 张指令卡。

**第四回合起（收尾）**
不在放技能，直接开卡；出卡规则为「三红卡 > 其他」：能凑出 3 张红卡时优先
三红，否则沿用旧魔神柱脚本的 ``select_burst_slots``（助战优先、红红绿/三红
等分层评分）。

实现要点
--------
- 助战奥尔加玛丽与玩家奥尔加玛丽同名，用指令卡右上角「+ 助战」标签
  （``Card.is_support``）区分；宝具卡同样只点 3 号位（``Action(kind="np")``）。
- 第三回合「一号位奥尔加玛丽指令卡」与「所罗门指令卡」都不带助战标签，
  需要 ``Card.owner_sid``：由 ``CommandCardLibrary`` 用 ``CommandCards``
  透明立绘做 SIFT 头像匹配写入；归属不确定的卡按「其他」处理。
- ``auto_battle`` 按进程级脚本 id ``demon_pillar_gamma`` 构造本脚本作为 plan。
"""

from __future__ import annotations

from typing import Any

from agent.battle.decider import Action, ActionPlan
from agent.battle.hand import CardColor
from agent.battle.perception import BattlePhase

#: 进程级战斗脚本 id：选关动作写入、auto_battle 消费。
BATTLE_SCRIPT_DEMON_PILLAR_GAMMA = "demon_pillar_gamma"
#: 魔神柱战·阔边帽β 的脚本 id：战斗逻辑沿用旋涡 γ 的三回合流程（同一个
#: :class:`DemonPillarGammaBattle`），但 id 独立，便于 auto_battle 按任务
#: 找到 β 自己的果实/运行次数配置（spec_for_battle_script 要求脚本 id 唯一）。
BATTLE_SCRIPT_DEMON_PILLAR_BETA = "demon_pillar_beta"

#: 队伍槽位（换人前后）：助战奥尔加玛丽始终在 3 号位；2 号位先诸葛孔明、
#: 换人后变所罗门；4 号位是所罗门初始位置。
SUPPORT_OLGA_SLOT = 3
WAVER_SLOT = 2
SOLOMON_SLOT = 2
SOLOMON_BACK_SLOT = 4
ORDER_CHANGE_FROM = WAVER_SLOT
ORDER_CHANGE_TO = SOLOMON_BACK_SLOT
#: 诸葛孔明 1 技能目标选择后动画较长，点完目标等 3 秒再继续下一步换人。
WAVER_SKILL1_TARGET_DELAY_S = 3.0
#: 宝具槽满 NP 阈值（OCR 读 100~300 都算满）。
NP_FULL_THRESHOLD = 100

#: 第一回合唯一技能：诸葛孔明 2 技能（无指定友方目标）。
TURN1_STEPS: tuple[Action, ...] = (
    Action(kind="skill", slot=WAVER_SLOT, index=2, target="self"),
)

#: 第二回合固定 12 步技能链（严格对应用户口述顺序）。
TURN2_STEPS: tuple[Action, ...] = (
    Action(kind="skill", slot=WAVER_SLOT, index=3, target="self"),  # 孔明 3 技能
    Action(
        kind="skill",
        slot=WAVER_SLOT,
        index=1,
        target="slot3",  # 对支援位奥尔加玛丽释放孔明 1 技能
        delay_s=WAVER_SKILL1_TARGET_DELAY_S,
    ),
    Action(
        kind="order_change",
        from_=ORDER_CHANGE_FROM,
        to_=ORDER_CHANGE_TO,
    ),  # 御主技能 3 换人：2 号位 ⇄ 4 号位
    Action(kind="skill", slot=SUPPORT_OLGA_SLOT, index=3, target="self"),
    Action(kind="skill", slot=SUPPORT_OLGA_SLOT, index=2, target="self"),
    Action(kind="skill", slot=SOLOMON_SLOT, index=1, target="self"),  # 换人后所罗门
    Action(kind="skill", slot=SOLOMON_SLOT, index=2, target="self"),
    Action(kind="skill", slot=1, index=2, target="self"),  # 1 号位奥尔加玛丽
    Action(kind="skill", slot=1, index=3, target="self"),
    Action(kind="skill", slot=1, index=1, target="self"),
    Action(kind="skill", slot=SUPPORT_OLGA_SLOT, index=1, target="self"),
    Action(kind="master_skill", index=1),  # 御主技能 1
)
TURN2_STEP_COUNT = len(TURN2_STEPS)

#: 第三回合技能：所罗门 3 技能（换人后在 2 号位）。
TURN3_STEPS: tuple[Action, ...] = (
    Action(kind="skill", slot=SOLOMON_SLOT, index=3, target="self"),
)

#: 1 号位 U-奥尔加玛丽的从者 ID（与助战位奥尔加玛丽同 ID；助战用
#: ``Card.is_support`` 区分，非助战且 owner_sid 等于此值的卡才算一号位）。
PLAYER_OLGA_SID = "4000100"

#: 出卡卡色优先级：红(Buster) > 蓝(Arts) > 绿(Quick)。
_BUSTER_FIRST_RANK = {
    CardColor.BUSTER: 0,
    CardColor.ARTS: 1,
    CardColor.QUICK: 2,
    CardColor.UNKNOWN: 3,
}


def _card_color_value(hand: Any, slot: int) -> str | None:
    """查指定手牌槽位的卡色值（用于 Action.card_type 日志）。"""
    for card in getattr(hand, "cards", ()) or ():
        if int(getattr(card, "slot", -1)) == int(slot):
            color = getattr(card, "color", None)
            return getattr(color, "value", None)
    return None


def _open_cards_plan(note: str) -> ActionPlan:
    """技能阶段没有下一步技能时，点「攻击」进入出卡。"""
    return ActionPlan(
        actions=(Action(kind="open_cards"),),
        expect_phase="card",
        note=note,
    )


def select_support_cards(hand: Any, count: int) -> list[int]:
    """从手牌里挑 ``count`` 张指令卡：优先助战奥尔加玛丽，卡色 红>蓝>绿。

    助战卡不足时按「红>蓝>绿 → 槽位号」从剩余卡补齐，保证凑满指定张数。
    """
    cards = list(getattr(hand, "cards", ()) or ())
    if not cards or count <= 0:
        return []
    support_cards = sorted(
        (card for card in cards if getattr(card, "is_support", False)),
        key=lambda c: (_BUSTER_FIRST_RANK.get(c.color, 3), int(c.slot)),
    )
    chosen: list[int] = []
    for card in support_cards:
        if len(chosen) >= count:
            break
        chosen.append(int(card.slot))
    if len(chosen) < count:
        rest = sorted(
            (card for card in cards if int(card.slot) not in chosen),
            key=lambda c: (_BUSTER_FIRST_RANK.get(c.color, 3), int(c.slot)),
        )
        for card in rest:
            if len(chosen) >= count:
                break
            chosen.append(int(card.slot))
    return chosen[:count]


def _card_action(card: Any) -> Action:
    """把一张手牌转成点击 Action。"""
    color = getattr(card, "color", None)
    return Action(
        kind="card",
        slot=int(card.slot),
        card_type=getattr(color, "value", None),
    )


def _turn3_card_rank(card: Any) -> tuple[int, int, int]:
    """第三回合指令卡排序键：归属层级 → 卡色（红>蓝>绿）→ 槽位。"""
    if getattr(card, "is_support", False):
        tier = 0  # 支援位奥尔加玛丽
    elif getattr(card, "owner_sid", "") == PLAYER_OLGA_SID:
        tier = 1  # 一号位奥尔加玛丽（需 CommandCardLibrary 识别归属）
    else:
        tier = 2  # 其他（所罗门 / 归属未知）
    return (
        tier,
        _BUSTER_FIRST_RANK.get(getattr(card, "color", CardColor.UNKNOWN), 3),
        int(getattr(card, "slot", 99)),
    )


def build_turn3_actions(hand: Any, np_charged: Any = ()) -> tuple[Action, ...]:
    """第三回合出卡：固定所罗门宝具 + 按归属/卡色优先级补两张指令卡。

    优先级（从高到低）::

        所罗门宝具卡（固定，仅 2 号位满槽时点；不选支援位宝具卡）
        > 支援位奥尔加玛丽三色卡（红 > 蓝 > 绿）
        > 一号位奥尔加玛丽三色卡（红 > 蓝 > 绿）
        > 其他指令卡（红 > 蓝 > 绿）

    同一优先级内卡色 红(Buster) > 蓝(Arts) > 绿(Quick)，同色按手牌槽位升序。
    只有 ``np_charged`` 里读到 2 号位满槽才会生成所罗门宝具 Action（未读满
    不盲点），此时剩余位置按上述优先级选 2 张指令卡；否则选 3 张指令卡。
    """
    cards = list(getattr(hand, "cards", ()) or ())
    if not cards:
        return ()
    charged = set()
    try:
        for slot in np_charged or ():
            charged.add(int(slot))
    except (TypeError, ValueError):
        charged = set()

    actions: list[Action] = []

    def _append_card(card: Any) -> None:
        if len(actions) >= 3:
            return
        if any(
            a.kind == "card" and int(a.slot or -1) == int(card.slot)
            for a in actions
        ):
            return
        actions.append(_card_action(card))

    # 1) 固定所罗门宝具卡（2 号位）。支援位奥尔加玛丽宝具卡不再进入第三回合。
    if SOLOMON_SLOT in charged:
        actions.append(
            Action(
                kind="np",
                slot=SOLOMON_SLOT,
                np_charged=NP_FULL_THRESHOLD,
            )
        )

    # 2) 按归属层级 + 卡色优先级选指令卡补足 3 张。
    for card in sorted(cards, key=_turn3_card_rank):
        if len(actions) >= 3:
            break
        _append_card(card)
    return tuple(actions)


def select_support_np_plan(hand: Any, np_charged: bool) -> tuple[list[int], bool]:
    """第二回合出卡：支援宝具优先，再用支援指令卡（红>蓝>绿）补齐 3 张。

    返回 ``(指令卡槽位列表, 是否选宝具卡)``：
    - ``np_charged=True``：宝具占 1 个位置，再选 2 张指令卡；
    - 否则不盲点宝具，直接选 3 张指令卡（仍优先支援卡红>蓝>绿）。
    第三回合改用 :func:`build_turn3_actions`（固定所罗门宝具，不再选支援宝具）。
    """
    card_count = 2 if np_charged else 3
    return select_support_cards(hand, card_count), bool(np_charged)


def select_cleanup_slots(hand: Any) -> list[int]:
    """第四回合起收尾出卡：三红卡 > 其他（回退旧魔神柱的 ``select_burst_slots``）。"""
    from agent.battle.demon_pillar_script import select_burst_slots  # noqa: PLC0415

    cards = list(getattr(hand, "cards", ()) or ())
    buster = sorted(
        (card for card in cards if card.color is CardColor.BUSTER),
        key=lambda c: int(c.slot),
    )
    if len(buster) >= 3:
        return [int(card.slot) for card in buster[:3]]
    return select_burst_slots(hand)


def _card_actions(hand: Any, slots: list[int]) -> tuple[Action, ...]:
    """把槽位列表转成逐张点击的 Action 序列。"""
    return tuple(
        Action(kind="card", slot=slot, card_type=_card_color_value(hand, slot))
        for slot in slots
    )


class DemonPillarGammaBattle:
    """旋涡·剃刀 追忆战 γ 的固定三回合打法（BattleRuntime plan 对象）。"""

    def _skill_plan(self, turn: int, done_skills: int) -> ActionPlan:
        """技能阶段决策：按回合取固定步骤，步骤走完后点「攻击」出卡。"""
        if turn == 1:
            if done_skills < len(TURN1_STEPS):
                return ActionPlan(
                    actions=(TURN1_STEPS[done_skills],),
                    expect_phase="next",
                    note="旋涡γ 第1回合：诸葛孔明 2 技能",
                )
            return _open_cards_plan("旋涡γ 第1回合：进入出卡（攒支援位 NP）")

        if turn == 2:
            if done_skills < TURN2_STEP_COUNT:
                action = TURN2_STEPS[done_skills]
                return ActionPlan(
                    actions=(action,),
                    expect_phase="next",
                    note=(
                        f"旋涡γ 第2回合 技能链 第 {done_skills + 1}/{TURN2_STEP_COUNT} 步: "
                        f"{action.kind} slot{action.slot} #{action.index}"
                    ),
                )
            return _open_cards_plan("旋涡γ 第2回合：技能链完成，进入出卡（支援宝具+红卡）")

        if turn == 3:
            if done_skills < len(TURN3_STEPS):
                action = TURN3_STEPS[done_skills]
                return ActionPlan(
                    actions=(action,),
                    expect_phase="next",
                    note="旋涡γ 第3回合：所罗门 3 技能",
                )
            return _open_cards_plan("旋涡γ 第3回合：进入出卡（所罗门宝具+按归属/卡色选指令卡）")

        # 第 4 回合起：技能阶段直接开卡，收尾按「三红 > 其他」。
        return _open_cards_plan("旋涡γ 收尾：直接进入出卡（三红卡 > 其他）")

    def _card_plan(self, state: Any, turn: int, done_cards: int) -> ActionPlan:
        """出卡阶段决策：按回合套用攒 NP / 支援宝具 / 收尾三套规则。"""
        if done_cards >= 3:
            return ActionPlan(note="旋涡γ：已选满 3 张指令卡，等待攻击")
        hand = getattr(state, "hand", None)
        if hand is None or not getattr(hand, "cards", None):
            return ActionPlan(note="旋涡γ：出卡阶段未读到可用手牌，等待")

        if turn == 1:
            from agent.battle.demon_pillar_script import select_charge_slots  # noqa: PLC0415

            slots = select_charge_slots(hand)
            note = "旋涡γ 第1回合出卡：攒支援位 NP（助战蓝>绿>红，其它补齐）"
            actions = _card_actions(hand, slots)
            return ActionPlan(actions=actions, expect_phase="next", note=note)

        if turn in (2, 3):
            charged = tuple(getattr(state, "np_charged", ()) or ())
            if turn == 3:
                actions = build_turn3_actions(hand, charged)
                if not actions:
                    return ActionPlan(note="旋涡γ：没有可点击的指令卡")
                return ActionPlan(
                    actions=actions,
                    expect_phase="next",
                    note=(
                        "旋涡γ 第3回合出卡：所罗门宝具 > 支援位奥尔加玛丽三色卡"
                        "（红>蓝>绿） > 一号位奥尔加玛丽三色卡（红>蓝>绿） > 其他指令卡"
                    ),
                )
            has_np = SUPPORT_OLGA_SLOT in charged
            slots, use_np = select_support_np_plan(hand, has_np)
            actions_list: list[Action] = []
            if use_np:
                actions_list.append(
                    Action(kind="np", slot=SUPPORT_OLGA_SLOT, np_charged=NP_FULL_THRESHOLD)
                )
            actions_list.extend(_card_actions(hand, slots))
            actions = tuple(actions_list)
            if not actions:
                return ActionPlan(note="旋涡γ：没有可点击的指令卡")
            note = "旋涡γ 第2回合出卡：支援宝具+支援红卡"
            return ActionPlan(actions=actions, expect_phase="next", note=note)

        slots = select_cleanup_slots(hand)
        if not slots:
            return ActionPlan(note="旋涡γ：没有可点击的指令卡")
        return ActionPlan(
            actions=_card_actions(hand, slots),
            expect_phase="next",
            note="旋涡γ 收尾出卡：三红卡 > 其他",
        )

    def decide(
        self,
        state: Any,
        turn: int = 0,
        servant_map: dict[int, str] | None = None,
        skill_config: object | None = None,
        context: Any = None,
    ) -> ActionPlan:
        """每帧决策：技能阶段按回合固定链，出卡阶段按回合规则配卡。"""
        del servant_map, skill_config  # 固定打法不依赖编队识别/通用技能配置
        done_skills = int(getattr(context, "done_skills", 0) or 0) if context else 0
        done_cards = int(getattr(context, "done_cards", 0) or 0) if context else 0
        phase = state.phase
        if phase == BattlePhase.SKILL:
            return self._skill_plan(int(turn or 0), done_skills)
        if phase == BattlePhase.CARD:
            return self._card_plan(state, int(turn or 0), done_cards)
        return ActionPlan(note="旋涡γ：等待当前阶段结束")


__all__ = [
    "BATTLE_SCRIPT_DEMON_PILLAR_BETA",
    "BATTLE_SCRIPT_DEMON_PILLAR_GAMMA",
    "NP_FULL_THRESHOLD",
    "ORDER_CHANGE_FROM",
    "ORDER_CHANGE_TO",
    "PLAYER_OLGA_SID",
    "SOLOMON_BACK_SLOT",
    "SOLOMON_SLOT",
    "SUPPORT_OLGA_SLOT",
    "TURN1_STEPS",
    "TURN2_STEPS",
    "TURN2_STEP_COUNT",
    "TURN3_STEPS",
    "WAVER_SLOT",
    "DemonPillarGammaBattle",
    "build_turn3_actions",
    "select_cleanup_slots",
    "select_support_cards",
    "select_support_np_plan",
]