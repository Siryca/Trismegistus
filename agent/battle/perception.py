"""战斗感知：阶段判定 + 战场状态。

这是战斗引擎（docs/05）三层结构的第一层。纪律：**感知不点击**，
只读画面，返回 dataclass，供 decider 决策、executor 执行。

先只做「阶段判定」——它是回合循环的地基，其余（手牌卡色/归属、在场从者、
技能可用性、敌方）在后续逐步补，接口先留好。

阶段判定为什么简单（docs/05 §1）：
    一回合三段（技能 → 宝具 → 出卡）的界面特征完全不同，每轮看一眼即可，
    不用状态机推演。两个「阶段指示灯」互补：
    - `battle/scene_main_battle.png`（攻击按钮上部）：技能/指令阶段命中 0.9999，
      出卡阶段只有 0.8845（按钮被手牌取代）；
    - `battle/scene_command_selection.png`（右下返回按钮）：出卡阶段命中 0.9998，
      技能阶段 0.8788。
    实测 8 张战斗截图：CARD 卡 card=1.0/skill≤0.87，SKILL 卡 skill=1.0/card≤0.83，
    阈值 0.98 无歧义。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from agent.vision.matcher import TemplateLibrary

# 阶段指示灯（互补，阈值 0.98 已标定）
PHASE_SKILL_TPL = "battle/scene_main_battle.png"
PHASE_CARD_TPL = "battle/scene_command_selection.png"
# 战斗结果页标题（ADR-008）。没有它 runtime 永远判不到「打完了」。
PHASE_RESULT_TPL = "battle/scene_result.png"
# 「请选择对象」遮罩（ADR-011）。没有它，技能弹出目标选择后会被当成 other 一直等。
PHASE_TARGET_TPL = "battle/target_select.png"


class BattlePhase(Enum):
    """一回合的界面阶段。"""

    SKILL = "skill"  # 技能/指令阶段：可放技能、右下「攻击」按钮在
    CARD = "card"  # 出卡阶段：手牌可点、右下「返回」按钮（点返回=撤退，红线）
    DEFEAT = "defeat"  # 战败弹窗
    TARGET_SELECT = "target_select"  # 「请选择对象」遮罩：技能要指定目标，等人点立绘
    RESULT = "result"  # 结算页
    OTHER = "other"  # 过场/加载/宝具演出


# 阶段指示灯 → 阶段。顺序即优先级：结果页出现时战斗已结束，即便技能/出卡
# 指示灯同时命中（残留 UI 淡出中）也应当判 RESULT。
_PHASE_TPL: tuple[tuple[BattlePhase, str], ...] = (
    (BattlePhase.RESULT, PHASE_RESULT_TPL),
    (BattlePhase.TARGET_SELECT, PHASE_TARGET_TPL),
    (BattlePhase.SKILL, PHASE_SKILL_TPL),
    (BattlePhase.CARD, PHASE_CARD_TPL),
)


@dataclass
class BattleState:
    """一帧战斗画面读出的状态。字段逐步补全。"""

    phase: BattlePhase
    scores: dict[str, float] = field(default_factory=dict)
    hand: Any = None  # HandState | None，出卡阶段才非空
    skills: Any = None  # tuple[SkillState, ...] | None，技能阶段才非空
    np_charged: tuple[int, ...] = ()  # NP 已满的从者槽位（1~3），用于选宝具卡

    # 后续补：在场从者（身份/位置）、敌方（位置/职阶/血量）。
    # 在场从者不在此识别——由进战斗前的编队识别（agent/vision/formation.py）
    # 提供 slot→servant_id 映射，见 agent/battle/decider.py 的 decide()。

    def describe(self) -> str:
        if self.hand is not None:
            return f"阶段={self.phase.value} 手牌[{self.hand.describe()}]"
        if self.skills is not None:
            avail = sum(1 for s in self.skills if s.available)
            return f"阶段={self.phase.value} 技能可用 {avail}/9"
        return f"阶段={self.phase.value}"


def perceive_phase(
    frame: Any,
    library: TemplateLibrary,
    ocr: Any = None,
) -> BattleState:
    """读一帧，判定当前战斗阶段。

    模板判定使用互补指示灯，命中优先级：RESULT 最先（残留 UI 淡出时也算结束）。
    终章 2.0 新版「战斗结束 / 与从者的牵绊 / 获得经验值 / 牵绊等级提升」画面没有可复用的固定
    模板（标题背后是从者立绘），当模板都没命中时用 OCR 兜底判定为 RESULT，
    避免结算页被当成 ``other`` 等到卡死超时。``ocr`` 可为 None（离线单测）。
    """
    scores: dict[str, float] = {}
    hits: list[BattlePhase] = []
    for p, tpl in _PHASE_TPL:
        if tpl not in library:
            # 清单里还没标定的指示灯（如尚未采集的 result）跳过，不报错。
            continue
        hit = library.match(frame, tpl)
        scores[tpl] = hit.score
        if hit.matched:
            hits.append(p)
    phase = hits[0] if hits else BattlePhase.OTHER
    if phase == BattlePhase.OTHER and ocr is not None:
        from agent.battle.end_screens import is_new_result_stage  # noqa: PLC0415

        if is_new_result_stage(ocr, frame):
            phase = BattlePhase.RESULT
    # 战败待标定（还没有 DEFEAT 截图），先不猜。
    return BattleState(phase=phase, scores=scores)


def perceive(
    frame: Any,
    library: TemplateLibrary,
    ocr: Any = None,
    card_owner_library: Any = None,
) -> BattleState:
    """读一帧，产出完整战场快照：阶段 + 手牌/技能。

    出卡阶段读手牌（hand.read_hand），技能阶段读技能 CD（skills.read_skills）。
    ``card_owner_library`` 为可选 CommandCardLibrary：只在需要区分同色
    指令卡从者归属的固定打法任务里传入（如魔神柱 γ/β 第三回合）。
    这是 decider 的输入。
    """
    state = perceive_phase(frame, library, ocr)
    if state.phase in (BattlePhase.SKILL, BattlePhase.CARD):
        from agent.battle.np import read_np_charged  # noqa: PLC0415

        state.np_charged = read_np_charged(frame, library, ocr)
    if state.phase == BattlePhase.CARD:
        from agent.battle.hand import read_hand  # noqa: PLC0415

        state.hand = read_hand(
            frame,
            library=library,
            owner_library=card_owner_library,
        )
    elif state.phase == BattlePhase.SKILL:
        from agent.battle.skills import read_skills  # noqa: PLC0415

        state.skills = read_skills(frame, library)
    return state
