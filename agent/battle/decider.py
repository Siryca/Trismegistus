"""战斗决策：把「当前阶段 + 战场状态」变成可执行的动作序列。

三层结构的第二层（docs/05 §4）。纪律：**decider 不点击**，只输出
ActionPlan；点击交给 executor。这样给定一张截图 + 一套状态，就能断言
决策结果，方便单测。

决策输出统一成 ActionPlan（§4.3）：
    - actions: 本批要执行的动作，按顺序；
    - expect_phase: 执行完这批动作后应该进入的阶段，executor 用它校验
      「点了没反应」的静默失败。

两种模式（§4.1 / §4.2）：
    - 方案驱动（默认）：读 battle_plan。方案分两类——
      - turn 方案（`turns`）：按整场累计回合照做（主线高难、脚本化 buff 序列）；
      - wave 方案（`waves`）：按波次编排（3T 速刷），新波次放宝具、
        残留波次退回普通卡补伤害（见 ADR-005）。
    - 启发式：方案未覆盖的回合/波次时兜底，按「宝具 > 技能(增伤>充能>保命)
      > 出卡(同色三连)」打分。目标是「能打过种火/修炼场/QP 本」。

方案驱动与启发式不是二选一：方案里没定义的回合/波次会**退回启发式**，
而不是什么都不做。这保证「固定从者固定回合速刷」与「自动战斗时按从者
配置放技能」能同时成立。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from agent.battle.perception import BattlePhase, BattleState

ActionKind = Literal["open_cards", "skill", "np", "card", "order_change", "master_skill"]


@dataclass(frozen=True)
class Action:
    """一个动作。kind 决定其余字段的含义：

    - open_cards: 技能阶段点「攻击」，打开出卡界面
    - skill: slot + index（1-3），target 可选（self/slotN/敌方）
    - np: slot（从者槽位，1-3）。ADR-022 起宝具卡按**槽位固定坐标**点，
      index / np_charged 只是兼容字段，执行层不再用它们推算位置
    - card: card_type（busters/arts/quick）+ slot（归属，可选）
    - order_change: from_/to_ 换人
    - master_skill: index（御主礼装技能 1-3）

    delay_s 是该技能（或动作）完成后额外等待的秒数。带友方目标的技能由 runtime
    在 TARGET_SELECT 阶段点完目标后等待，给技能动画留足时间，避免下一步点击被动画吞掉。
    """

    kind: ActionKind
    slot: int | None = None
    index: int | None = None
    target: str | int | None = None
    card_type: str | None = None
    np_charged: int | None = None
    from_: int | None = None
    to_: int | None = None
    delay_s: float = 0.0


@dataclass(frozen=True)
class ActionPlan:
    """一批动作 + 计划元数据。

    `expect_phase` 目前**只作计划说明**，runtime 还没有拿它做校验；
    点击是否生效由下一帧重新感知阶段来判断。别把它当成保证。
    """

    actions: tuple[Action, ...] = ()
    expect_phase: str = ""
    note: str = ""

    def describe(self) -> str:
        if not self.actions:
            return f"空计划（{self.note or '无可执行动作'}）"
        parts = []
        for a in self.actions:
            tail = f"slot{a.slot}" if a.slot else ""
            if a.index:
                tail += f"#{a.index}"
            if a.card_type:
                tail += f" {a.card_type}"
            parts.append(f"{a.kind}({tail})" if tail else a.kind)
        return f"[{', '.join(parts)}] → 期望阶段 {self.expect_phase or '?'}"


@dataclass(frozen=True)
class BattleContext:
    """战斗上下文：回合循环里跨帧维护的动态状态（波次等）。

    由 runtime 的 BattleTracker 维护并传入 decide()，decider 本身无状态
    （保持可单测）。字段：

    - wave：当前波次（从 1 起）。None = 波次尚未感知到（敌方感知未接，
      见 ADR-005），此时波次条件一律 fail-closed。
    - wave_np_fired：已在本波放过宝具的波次集合。用来区分「新波次（放宝具）」
      与「残留波次（普通卡补伤害）」。
    """

    wave: int | None = None
    wave_np_fired: frozenset[int] = frozenset()
    # 本回合、当前阶段已执行的动作数（方案路径逐条执行用）。
    # 方案里一回合可能写多个技能/多张卡，一次全下发会让后面的点击打空
    # （实测：第一个技能弹「请选择对象」，后面 3 次点击全打在遮罩上）。
    done_skills: int = 0
    done_cards: int = 0

    def done_for(self, phase: object) -> int:
        """当前阶段已执行的动作数。"""
        from agent.battle.perception import BattlePhase  # noqa: PLC0415

        return self.done_cards if phase == BattlePhase.CARD else self.done_skills


# 阶段 → 该阶段允许的动作类型。FGO 一回合三段：技能 → 宝具 → 出卡，宝具卡
# 在出卡阶段与普通卡一起选（上排 3 个宝具位），所以 np/card 同属 CARD 阶段。
_SKILL_PHASE_KINDS = frozenset({"skill", "master_skill", "order_change"})
_CARD_PHASE_KINDS = frozenset({"np", "card"})


# 卡色字符串（与 agent.battle.hand.CardColor 的值对齐：buster/arts/quick 单数）。
# 注意：battle_plan schema 用复数 "busters"，那是对外数据格式，在 plan.py 层换算，
# 内部决策统一用 CardColor 的单数值，避免两套命名各自漂移。
CARD_BUSTER = "buster"
CARD_ARTS = "arts"
CARD_QUICK = "quick"


def decide(
    state: BattleState,
    plan: object | None = None,
    turn: int = 0,
    servant_map: dict[int, str] | None = None,
    skill_config: object | None = None,
    context: BattleContext | None = None,
) -> ActionPlan:
    """决策入口：方案驱动优先，方案未覆盖的回合/波次退回启发式（而非二选一）。

    - turn：整场累计回合（从 1 起），turn 方案用它查该回合的显式动作。
    - servant_map：slot(1~3) → servant_id 的映射（来自进战斗前的编队识别）。
      技能释放据此查 skill_config 得到该从者的技能顺序。
    - skill_config：从者技能顺序配置（SkillConfigStore）。
    - context：波次等动态上下文（BattleTracker 产出）。wave 方案用它做
      「新波次放宝具 / 残留波次补伤害」的分支。

    出卡阶段基于手牌（state.hand）选卡；技能阶段按「从者配置顺序 + CD 状态」
    释放技能。
    """
    if plan is not None:
        # 专用战斗脚本（如魔神柱战固定打法）自带 decide 方法，直接委托；
        # 普通 BattlePlan 仍走通用方案驱动 / 启发式。
        custom_decide = getattr(plan, "decide", None)
        if callable(custom_decide):
            return custom_decide(state, turn, servant_map, skill_config, context)
        return _decide_by_plan(state, plan, turn, servant_map, skill_config, context)
    return _decide_heuristic(state, servant_map, skill_config, plan)


def _decide_by_plan(
    state: BattleState,
    plan: object,
    turn: int,
    servant_map: dict[int, str] | None,
    skill_config: object | None,
    context: BattleContext | None,
) -> ActionPlan:
    """方案驱动：wave 方案走波次分支，turn 方案查第 turn 回合的显式动作。

    关键修复（ADR-005）：
    - 动作按当前阶段过滤——SKILL 阶段只出技能/御主/换人，CARD 阶段只出
      宝具/卡，避免「技能阶段去点宝具卡」。
    - 方案未定义该回合时退回启发式，并**透传** servant_map/skill_config
      （此前漏传，导致启用方案后其他回合的技能配置静默丢失）。
    """
    if getattr(plan, "uses_waves", lambda: False)():
        return _decide_by_wave(state, plan, servant_map, skill_config, context)
    actions = _filter_for_phase(plan.to_decider_actions(turn), state.phase)  # type: ignore[attr-defined]
    if actions:
        # 逐条下发：一次只做一个动作，下一帧确认后再做下一个（ADR-013）。
        done = context.done_for(state.phase) if context is not None else 0
        if done < len(actions):
            return ActionPlan(
                actions=(actions[done],),
                expect_phase="next",
                note=f"方案第 {turn} 回合 第 {done + 1}/{len(actions)} 个动作",
            )
    return _decide_heuristic(state, servant_map, skill_config, plan)


def _decide_by_wave(
    state: BattleState,
    plan: object,
    servant_map: dict[int, str] | None,
    skill_config: object | None,
    context: BattleContext | None,
) -> ActionPlan:
    """wave 方案（3T 速刷类）：按「当前波次」而非累计回合编排。

    分支（用户确认的语义，见 ADR-005）：
    - 波次未知（context 为 None / wave 为 None）→ fail-closed：不放方案宝具，
      退回启发式（放不放技能由启发式按 CD 决定）。
    - 新波次（wave 未在 wave_np_fired 中）→ 放该波次的方案动作（含宝具）。
    - 残留波次（该波宝具已放但敌人没死，还停在本波）→ 只出普通卡补伤害，
      不再放宝具、不再重复开技能。
    """
    wave = context.wave if context else None
    if wave is None:
        return _decide_heuristic(state, servant_map, skill_config, plan)

    fired = context.wave_np_fired if context else frozenset()
    if wave not in fired:
        actions = _filter_for_phase(
            plan.to_decider_actions_for_wave(wave), state.phase  # type: ignore[attr-defined]
        )
        if actions:
            done = context.done_for(state.phase) if context is not None else 0
            if done < len(actions):
                return ActionPlan(
                    actions=(actions[done],),
                    expect_phase="next",
                    note=f"方案第 {wave} 波 第 {done + 1}/{len(actions)} 个动作",
                )
    return _decide_leftover(state)


def _open_cards_plan(note: str) -> ActionPlan:
    """技能阶段不再有动作可做时，点「攻击」进攻出卡阶段。

    空计划会让 runtime 原地死等（turn 不涨、画面不变），务必用这个代替
    「什么都不做」。
    """
    return ActionPlan(
        actions=(Action(kind="open_cards"),),
        expect_phase="card",
        note=note,
    )


def _decide_leftover(state: BattleState) -> ActionPlan:
    """残留波次：本波宝具已放但敌人没死，用普通指令卡补伤害。

    只出卡（不放技能/宝具——它们已在本波新波次时用过）。技能阶段不再堆技能，
    直接进攻出卡阶段。
    """
    if state.phase == BattlePhase.CARD and state.hand is not None:
        plan = _decide_cards(state.hand)
        return ActionPlan(
            actions=plan.actions,
            expect_phase=plan.expect_phase,
            note="残留波次：普通卡补伤害",
        )
    if state.phase == BattlePhase.SKILL:
        return _open_cards_plan("残留波次：技能已放过，进攻击出卡补伤害")
    return ActionPlan(note="残留波次：等待出卡阶段补伤害")


def _filter_for_phase(actions: list[Any], phase: BattlePhase) -> tuple[Action, ...]:
    """按当前阶段过滤动作：SKILL 只出技能/御主/换人，CARD 只出宝具/卡。"""
    if phase == BattlePhase.SKILL:
        keep = _SKILL_PHASE_KINDS
    elif phase == BattlePhase.CARD:
        keep = _CARD_PHASE_KINDS
    else:
        return ()
    return tuple(a for a in actions if a.kind in keep)


def _decide_heuristic(
    state: BattleState,
    servant_map: dict[int, str] | None = None,
    skill_config: object | None = None,
    plan: object | None = None,
) -> ActionPlan:
    """启发式（docs/05 §4.2）。

    技能阶段：按每个从者的配置顺序释放 CD 好的技能。第 1 回合 CD 未冷却的技能
    天然被 available 过滤，后续回合 CD 好了就放——「第 1 回合全开、之后看 CD」
    统一为「每回合按顺序释放 CD 好的技能」。
    出卡阶段：优先同色三连（Chain），否则按 Buster > Arts > Quick 选满 3 张。
    """
    if state.phase == BattlePhase.SKILL:
        return _decide_skills(state, servant_map, skill_config)
    if state.phase == BattlePhase.CARD and state.hand is not None:
        np_per_turn = int(getattr(getattr(plan, "policy", None), "np_per_turn", 1) or 1)
        return _decide_card_phase(
            state,
            np_per_turn=np_per_turn,
            servant_map=servant_map,
            skill_config=skill_config,
        )
    return ActionPlan(note="非可决策阶段，等待")


def _decide_skills(
    state: BattleState,
    servant_map: dict[int, str] | None,
    skill_config: object | None,
) -> ActionPlan:
    """技能阶段：按从者配置顺序释放 CD 好的技能。无 CD 数据时输出空计划。"""
    from agent.battle.skill_config import DEFAULT_SKILL_ORDER  # noqa: PLC0415
    from agent.battle.skills import available_skills  # noqa: PLC0415

    if state.skills is None:
        return _open_cards_plan("技能阶段无 CD 数据：不敢放技能，进攻击出卡")

    actions: list[Action] = []
    for slot in (1, 2, 3):
        servant_id = servant_map.get(slot) if servant_map else None
        if skill_config is not None:
            order = skill_config.order_for(servant_id) if servant_id else DEFAULT_SKILL_ORDER
        else:
            order = DEFAULT_SKILL_ORDER
        available = available_skills(state.skills, slot)
        for index in order:
            if index in available:
                # 目标（队友/自己）：不传就会把「给队友」的技能砸在自己身上，
                # 3T 里这直接决定三人能不能都满 NP。
                target = None
                if skill_config is not None and servant_id:
                    getter = getattr(skill_config, "target_for", None)
                    if callable(getter):
                        target = getter(servant_id, index)
                actions.append(Action(kind="skill", slot=slot, index=index, target=target))
                break
        if actions:
            break

    if not actions:
        # 技能全在 CD 时必须主动点「攻击」进攻出卡阶段。以前这里返回空计划，
        # runtime 对着空计划什么都不做、turn 也不涨，于是原地死等——自动打
        # 卡住的根因（2026-11-09 实机第 3 回合 9/9 全 CD 时复现）。
        return _open_cards_plan("无技能可放，点攻击进入出卡")
    return ActionPlan(
        actions=tuple(actions),
        expect_phase="card",
        note="按配置顺序释放技能（每步只放一个，等下一帧确认再放）",
    )


def _is_assist_np(slot: int, servant_map: dict[int, str] | None, skill_config: object | None) -> bool:
    """这个槽位的宝具是不是**辅助型**（没有伤害）。

    用户 2026-11-14 指出：「梅林的宝具是辅助型的没有伤害所以第三回合没有把怪清完」。
    辅助宝具单独放 = 白费一回合（不放伤害，还占掉一次出卡机会）。

    查不到就按「攻击型」处理 —— 宁可多放一次，也不要让该放的宝具一直不放。
    """
    if not servant_map or skill_config is None:
        return False
    sid = servant_map.get(slot)
    if not sid:
        return False
    checker = getattr(skill_config, "is_assist_np", None)
    if checker is None:
        return False
    try:
        return bool(checker(sid))
    except Exception:  # noqa: BLE001
        return False


def _decide_card_phase(
    state: BattleState,
    np_per_turn: int = 1,
    servant_map: dict[int, str] | None = None,
    skill_config: object | None = None,
) -> ActionPlan:
    """出卡阶段总入口：能放宝具就先放宝具，再补两张指令卡。

    为什么宝具必须和两张卡一起发：FGO 选满 3 张（宝具算一张）就自动开打。
    如果只发宝具一张，回合不结算，下一帧宝具槽仍是 100%、程序会再选一次同一张
    （点第二下等于取消），于是死循环。

    宝具卡位置由**从者槽位**决定（见 coords.NP_CARD_CLICK_BY_SLOT）。
    ADR-009/019 里「随张数重排 / 右对齐」的结论已被 2026-11-14 实机推翻：
    只有 2 号位满时卡在 628，按「1 张=871」去点会落空。
    """
    from agent.battle.hand import CardColor  # noqa: PLC0415

    from agent.battle import coords as _coords  # noqa: PLC0415

    charged = tuple(sorted(getattr(state, "np_charged", ()) or ()))
    # 宝具卡坐标不可用时不出 np 动作：点错位置会放到别人的宝具上
    # （实测把伊吹的宝具误放了，武藏的一路 100% 没放出去）。宁可先用普通卡。
    # 判断：总开关 + **每一个要点的槽位**都必须有坐标。
    if not _coords.NP_CARD_CLICK_VERIFIED:
        charged = ()
    elif any(_coords.np_card_point(s) is None for s in charged):
        charged = ()
    if state.hand is not None and charged:
        picked = tuple(charged[: max(1, np_per_turn)])
        # 辅助宝具不能单独放（用户指出）：本批里连一个伤害宝具都没有时，
        # 往后找攻击型的；实在没有就这一回合不放宝具，改用普通卡。
        has_attack = any(not _is_assist_np(s, servant_map, skill_config) for s in picked)
        if has_attack:
            use = picked
        else:
            spare = tuple(
                s for s in charged
                if s not in picked and not _is_assist_np(s, servant_map, skill_config)
            )
            use = spare[:1]
        if not use:
            return _decide_cards(state.hand)
        color_of = {c.slot: c.color for c in state.hand.cards if c.color is not CardColor.UNKNOWN}
        need = max(0, 3 - len(use))
        picks = _pick_by_priority(color_of, count=need) if need and len(color_of) >= need else []
        if not picks and need:
            picks = sorted(color_of)[:need]
        actions = [
            Action(kind="np", slot=slot, index=1, np_charged=len(charged))
            for slot in use
        ]
        actions += [Action(kind="card", slot=s, card_type=color_of[s].value) for s in picks]
        return ActionPlan(
            actions=tuple(actions),
            expect_phase="next",
            note=(
                f"宝具 {len(use)} 张（满 {len(charged)} 张）+ {len(picks)} 张卡"
                + (f"；跳过辅助宝具 {sorted(set(picked) - set(use))}"
                   if set(picked) - set(use) else "")
            ),
        )
    return _decide_cards(state.hand)


# 同色优先级：Buster 加伤最直接，其次 Arts（充能），最后 Quick（暴击星）。
_CHAIN_PRIORITY = (CARD_BUSTER, CARD_ARTS, CARD_QUICK)


def _decide_cards(hand: Any) -> ActionPlan:
    """从 5 张手牌里选 3 张。返回选卡动作序列。

    规则：
    1. 某色 ≥3 张 → 选该色前 3 张（Buster/Arts/Quick Chain）；
    2. 否则按 Buster > Arts > Quick 的优先级逐个补足 3 张（不重复选位）。
    """
    from agent.battle.hand import CardColor  # noqa: PLC0415

    color_of = {c.slot: c.color for c in hand.cards if c.color is not CardColor.UNKNOWN}
    if len(color_of) < 3:
        # 手牌不足 3 张（罕见：选卡过半），有多少选多少
        slots = sorted(color_of)
        note = "手牌不足 3 张"
    else:
        slots = _pick_chain(color_of)
        note = "同色三连" if slots else ""
        if not slots:
            slots = _pick_by_priority(color_of)
            note = "按 Buster>Arts>Quick 补足"

    actions = tuple(
        Action(kind="card", slot=s, card_type=color_of[s].value)
        for s in slots
    )
    return ActionPlan(actions=actions, expect_phase="next", note=note)


def _pick_chain(color_of: dict[int, CardColor]) -> list[int]:
    """某色 ≥3 张时返回该色前 3 张的 slot，否则空列表。"""
    from collections import Counter

    counts = Counter(c.value for c in color_of.values())
    for color in _CHAIN_PRIORITY:
        if counts[color] >= 3:
            return sorted(s for s, c in color_of.items() if c.value == color)[:3]
    return []


def _pick_by_priority(color_of: dict[int, CardColor], count: int = 3) -> list[int]:
    """按 Buster > Arts > Quick 优先级选 count 个不同 slot。

    count=2 用在「宝具 + 补两张卡」的场景（宝具已经占了一张）。
    """
    picked: list[int] = []
    for color in _CHAIN_PRIORITY:
        for s, c in sorted(color_of.items()):
            if c.value == color and s not in picked:
                picked.append(s)
                if len(picked) == count:
                    return picked
    # 兜底：按 slot 顺序补足
    for s in sorted(color_of):
        if s not in picked:
            picked.append(s)
            if len(picked) == count:
                return picked
    return picked
