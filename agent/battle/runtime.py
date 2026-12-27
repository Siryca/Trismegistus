"""战斗运行时：回合循环（docs/05 §5.3）。

把感知、决策、执行串起来，跑完整场战斗。核心是一个 while 循环：

    每帧截图 → 判阶段 → 可决策阶段则 decide + execute → 等待 → 下一帧

纪律：runtime 负责**节奏**（等待间隔、停止检查、超时保护），不做「选哪张卡」
的判断——那是 decider 的事。executor 也不判断成败，runtime 用 `expect_phase`
在下一帧校验「点了没反应」的静默失败。

设备/依赖全部通过可注入的函数传入，便于单测（mock 截图 + mock 点击）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from agent.battle.decider import ActionPlan, decide
from agent.battle.executor import Executor, execute
from agent.battle.perception import BattlePhase, perceive
from agent.vision.matcher import TemplateLibrary

# 等待下一帧的默认间隔（秒）。动画/过场阶段用长间隔，避免高频截图。
#: 放完「需要选目标」的技能后，等「请选择对象」遮罩弹出。
#: 遮罩有 0.5~1s 弹出延迟；不等的话下一帧还判成技能阶段，
#: 会再点一个技能图标，把这次选目标的机会冲掉。
_TARGET_POPUP_WAIT = 0.7
#: 施放指向队友的技能后，若画面仍被误判成技能阶段，最多再等几轮
#: 「请选择对象」遮罩，期间**禁止**下发下一步技能（2026-12-25 实机：
#: 光之高扬斯卡娅 2 技能目标遮罩没弹完就点了 3 技能，3 技能被吞）。
_TARGET_POPUP_MAX_WAITS = 4

_WAIT_ANIMATION = 0.5
_WAIT_IDLE = 0.2

#: 技能阶段点「攻击」进出卡后，等待画面切到 CARD 的最多帧数（约 2.5~3 秒）。
#: 2026-12-26 11:24 实机：点攻击后下一帧仍判 SKILL（出卡入场过渡中），此时
#: 脚本因 NP 读数变化切去放技能，点击落在过渡画面上，随后出卡界面 3 次选卡
#: 全被吞 → 卡死超时。过渡期间禁止再下发技能，先等 CARD / 超时再决定。
_OPEN_CARDS_MAX_WAITS = 3
#: 每次等待出卡界面出现的间隔（秒）：3 次 × 0.6s 加截图/识别耗时约 2s 余量。
_OPEN_CARDS_WAIT_S = 0.6
#: 选满 3 张卡后等待游戏自动开打的宽限帧数；超过仍停在 CARD 则用 OCR 校验
#: 实际选中状态（行动一/二/三标签），0 张或不足 3 张时重选。
_CARD_CONFIRM_GRACE_STEPS = 6
#: 技能点击后确认「真的生效」的宽限帧数：点击后执行器已有 0.55s 停顿，
#: 再给一帧缓冲（0.5s）观察技能是否进入动画/冷却，避免刚按下就误判被吞。
_SKILL_CONFIRM_GRACE_WAITS = 1
_SKILL_CONFIRM_WAIT_S = 0.5
#: 同一技能连续判定「点击被吞」的最大重试次数。正常战斗入场/回合转场后
#: 重试 1~3 次即可成功；上限用于防止 CD 感知异常时无限重点技能图标。
_SKILL_RETRY_MAX = 6
_SKILL_RETRY_SETTLE_S = 0.4


class BattleResult(str, Enum):
    """一场战斗的结束原因。"""

    WIN = "win"
    LOSE = "lose"
    ABORTED = "aborted"  # 收到停止信号
    TIMEOUT = "timeout"  # 超过 max_turns
    RESULT = "result"  # 进入结算页（胜负未判，由 pipeline 继续处理）


@dataclass
class BattleOutcome:
    result: BattleResult
    turns: int
    note: str = ""

    def describe(self) -> str:
        return f"{self.result.value}（{self.turns} 回合）{self.note or ''}"


# 依赖注入类型：截图 () -> frame，点击 (x,y) -> bool，停止探测 () -> bool，
# 等待 (秒) -> None（测试注入 no-op）。
Screencap = Callable[[], Any]
Click = Callable[[int, int], bool]
StopProbe = Callable[[], bool]
Sleeper = Callable[[float], None]
# 波次探测：读一帧画面 -> BattleHud（战斗场次/剩余敌人/回合数），读不到返回 None。
#
# ⚠ 2026-11-14 起改成「传 frame」而不是「传 state」：HUD 要用 OCR 读右上角，
# 而 BattleState 里没有原始画面。实现见 agent/battle/hud.py。
WaveProbe = Callable[[Any], "object | None"]


def _noop_sleep(_s: float) -> None:
    return None


def _skill_available_in(state: Any, slot: int, index: int) -> bool | None:
    """读某一帧感知结果里指定从者技能的可用状态。

    返回 ``True``（仍显示可用 = 刚才那下点击很可能被吞）/ ``False``（已进 CD =
    技能已生效）/ ``None``（当前帧没有技能状态数据，无法校验，按旧行为放行）。
    """
    skills = getattr(state, "skills", None)
    if not skills:
        return None
    for item in skills:
        try:
            same = (
                int(getattr(item, "servant_slot", -1)) == int(slot)
                and int(getattr(item, "index", -1)) == int(index)
            )
        except (TypeError, ValueError):
            continue
        if same:
            return bool(getattr(item, "available", True))
    return None


@dataclass
class BattleTracker:
    """波次状态机：跨帧维护「当前波次」与「本波是否已放宝具」。

    由 runtime 持有并驱动；decider 通过 BattleContext 读取（保持无状态）。

    波次来源是右上角 HUD 的「战斗场次 X/3」与「敌方单位 还剩 N 名」，
    由 `agent/battle/hud.py` 解析、`WaveTracker` 判「这一帧算不算换波」。
    读不到就停在当前波次（fail-closed，不倒退、不猜）。
    """

    wave: int = 1
    np_fired: set[int] = field(default_factory=set)
    #: 上一帧的剩余敌人数（「变大 = 换波」的兜底判据）
    prev_enemies: int | None = None
    max_wave: int = 3

    def advance_to(self, wave: int) -> None:
        """推进到更大波次（只增不减；跃迁不合法时忽略）。"""
        if wave > self.wave:
            self.wave = min(self.max_wave, wave)

    def observe_hud(self, hud: object | None) -> None:
        """喂一帧 HUD，推进波次（HUD 优先，剩余敌人数兜底）。"""
        from agent.battle.hud import WaveTracker  # noqa: PLC0415

        tracker = WaveTracker(wave=self.wave, max_wave=self.max_wave,
                              prev_enemies=self.prev_enemies)
        self.wave = tracker.observe(hud)  # type: ignore[arg-type]
        self.max_wave = tracker.max_wave
        self.prev_enemies = tracker.prev_enemies

    def mark_np_fired(self) -> None:
        """标记当前波次的宝具已放。"""
        self.np_fired.add(self.wave)

    def context(self, done_skills: int = 0, done_cards: int = 0) -> "BattleContext":
        from agent.battle.decider import BattleContext  # noqa: PLC0415

        return BattleContext(
            wave=self.wave,
            wave_np_fired=frozenset(self.np_fired),
            done_skills=done_skills,
            done_cards=done_cards,
        )


class BattleRuntime:
    """回合循环。构造时注入设备能力，`run()` 驱动完整一场。"""

    def __init__(
        self,
        screencap: Screencap,
        click: Click,
        library: TemplateLibrary,
        *,
        max_turns: int = 40,
        stop_probe: StopProbe | None = None,
        sleep: Sleeper = _noop_sleep,
        plan: object | None = None,
        servant_map: dict[int, str] | None = None,
        skill_config: object | None = None,
        event_sink: Callable[[object], None] | None = None,
        wave_probe: WaveProbe | None = None,
        #: 连续「未识别画面」的步数上限。默认 120 步（实机约 0.5s/步 ≈ 60s）。
        #:
        #: 战败后游戏会停在「战斗不能」弹窗，而 perceive 目前**不产生 DEFEAT**
        #: （战败模板未标定），没有这道保护会一直空转到 1200 步（约 10 分钟）。
        #: 正常的宝具/攻击演出通常 10~15s，远低于 60s，不会误杀。
        max_stall_steps: int = 120,
        #: 战败兜底探测（可选）：接一个 `frame -> bool`，在连续未识别达到
        #: `defeat_after` 步后每帧调用。命中即返回 LOSE，不再空等到
        #: max_stall_steps。模板标定前由 `agent.battle.defeat` 的 OCR 实现，
        #: 不传则保持旧行为。
        defeat_probe: Callable[[object], bool] | None = None,
        #: 连续多少步未识别后才开始做战败探测。默认 4 步（约 2 秒），
        #: 避开宝具/攻击演出刚结束、标题还没淡入的几帧；不要设 1，
        #: 否则演出中的普通黑屏也可能被 OCR 误读。
        defeat_after: int = 4,
        #: 读宝具槽百分比用的 OCR（可选）。给了就用 OCR 读数字，
        #: 能识别 100% 以上的过充（模板只能认「正好 100%」）。
        np_ocr: object | None = None,
        settle: Callable[[], bool] | None = None,
        return_home: object | None = None,
        #: 手牌从者归属识别库（可选，CommandCardLibrary）。仅固定打法需要
        #: 区分同色指令卡归属时注入；当前只在第 3 回合出卡阶段启用，避免
        #: 前两回合每帧多跑一次 SIFT 匹配。不传则 Card.owner_sid 恒为空。
        card_owner_library: object | None = None,
    ) -> None:
        self._screencap = screencap
        self._executor = Executor(click, sleep, settle)
        # 收尾器：战斗结束后把界面送回主界面（见 agent/flow/return_home.py）。
        # 传 None 表示不收尾（保持旧行为）。
        self._return_home = return_home
        self._library = library
        self._card_owner_library = card_owner_library
        self._max_turns = max_turns
        self._stop_probe = stop_probe or (lambda: False)
        self._sleep = sleep
        self._plan = plan
        self._servant_map = servant_map
        self._skill_config = skill_config
        self._event_sink = event_sink
        self._wave_probe = wave_probe
        self._np_ocr = np_ocr
        self._max_stall_steps = max_stall_steps
        self._defeat_probe = defeat_probe
        self._defeat_after = max(1, int(defeat_after))
        # 最近一次施放技能的从者槽位：技能弹「请选择对象」时用来点对应立绘。
        self._last_caster: int = 1
        #: 上一步技能**指定的目标槽位**（None = 没指定，回落到施法者自己）。
        #: 「请选择对象」遮罩如果没被执行层那一下点掉，兜底必须点这个目标——
        #: 点施法者自己等于把「给队友」的充能/buff 全砸回自己身上。
        self._last_target: int | None = None
        #: 上一个带目标选择的技能要求的额外等待秒数（Action.delay_s）。
        #: 必须在 TARGET_SELECT 点完目标后再等，等的是技能发动动画，
        #: 否则下一步技能点击会被动画吞掉（2026-12-25 魔神柱战二技能→三技能实机）。
        self._pending_target_delay_s: float = 0.0
        #: 等待「请选择对象」遮罩期间多等了几轮；点完目标或下发新技能时清零。
        self._target_popup_waits: int = 0
        #: 上一次实际执行的动作种类。用来抑制「技能阶段反复点攻击」：
        #: 第一下已经打开出卡界面，下一帧若还没刷新完，再点一次会点在
        #: 出卡界面的「攻击」按钮上（未选卡时是禁用态）——纯浪费，还有点错风险。
        self._last_kind: str | None = None
        #: 连续抑制「点攻击」的次数。只看 `_last_kind` 会死锁：
        #: 第一下如果正好点在技能演出里被吞掉，就再也不点了（实机空转 2 分钟）。
        self._open_cards_skips = 0
        #: 刚点过「攻击」进入出卡：等 CARD 出现前禁止再执行技能（防过渡期误点）。
        self._opening_cards = False
        self._opening_cards_waits = 0
        #: 选满 3 张卡后连续停在 CARD 的帧数（用于触发 OCR 选中校验与重选）。
        self._card_wait_steps = 0
        #: 最近一次计划要选的卡槽（仅用于日志/定位，不参与是否重选的判断）。
        self._pending_card_slots: tuple[int, ...] = ()

    def _emit(self, type_: str, value: object = None, turn: int = 0) -> None:
        """发一个 §3.2 事件。无 sink 时零开销。"""
        if self._event_sink is None:
            return
        from agent.qa.metrics import BattleEvent  # noqa: PLC0415

        self._event_sink(BattleEvent(type=type_, value=value, turn=turn))

    def _do_return_home(self, turn: int) -> bool:
        """战斗结束后把界面送回主界面（闭环）。

        没有传收尾器就什么都不做——保持旧行为（pipeline 侧接管收尾）。
        收尾失败也不影响战斗结果：战斗已经打完，收尾只是把界面还原。
        返回 True 表示收尾器选择了「连续出击」并停在下一轮助战选择页。
        """
        if self._return_home is None:
            return False
        try:
            result = self._return_home.run()  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 - 收尾失败不该影响战斗结果
            self._emit("return_home_error", str(exc), turn)
            return False
        ok = bool(getattr(result, "ok", False))
        continued = bool(getattr(result, "continued", False))
        self._emit("return_home", ok, turn)
        if continued:
            self._emit("return_home_continue", True, turn)
        for line in getattr(result, "trace", []) or []:
            self._emit("return_home_step", line, turn)
        return continued

    def _finish(self, outcome: BattleOutcome, started: float) -> BattleOutcome:
        import time  # noqa: PLC0415

        self._emit("end", outcome.result.value, outcome.turns)
        self._emit("battle_duration", time.perf_counter() - started, outcome.turns)
        return outcome

    def run(self) -> BattleOutcome:
        import time  # noqa: PLC0415

        started = time.perf_counter()
        turn = 1
        # 本回合内已执行的技能/出卡动作数（方案逐条下发用）。
        done_skills = 0
        done_cards = 0
        #: 刚点下、尚未确认生效的从者技能 (slot, index)。下一帧若仍是技能阶段
        #: 且该技能图标还亮着（可用），说明点击被入场/回合转场/残留动画吞了：
        #: 此时不能推进 done_skills，必须回退并重点同一个技能。
        pending_skill: tuple[int, int] | None = None
        pending_skill_grace = 0
        #: 同一技能步骤的重试计数键 (turn, 点击前 done_skills, slot, index)。
        skill_retry_key: tuple[int, int, int, int] | None = None
        skill_retry_count = 0
        #: 连续「未识别画面」计数。战败弹窗/卡死时靠它提前退出，
        #: 不再等满 max_steps（1200 步 ≈ 10 分钟）。
        stall_steps = 0
        #: 本回合是否已经出现过「出卡阶段」。
        #:
        #: ⚠ 不能写成 `prev_phase == CARD and phase == SKILL`（2026-11-14 实机踩到）：
        #: 出卡结束到下一波技能阶段之间夹着整段**攻击演出**，那几十帧都是 `other`，
        #: 于是 `prev_phase` 早被刷成 other，条件永不成立 → 回合数一直停在 1。
        #: 后果不只是日志难看：`max_turns` 保护和 `turns` 编排全部失效。
        seen_card_this_turn = False
        tracker = BattleTracker()
        # 步数保护：回合号现在按「出卡→技能」的阶段转移推进，若画面一直停在
        # 同一阶段（例如识别恒为出卡），回合号不会涨、循环会变成死循环。
        steps = 0
        max_steps = max(self._max_turns * 30, 60)
        while turn <= self._max_turns:
            steps += 1
            if steps > max_steps:
                return self._finish(
                    BattleOutcome(
                        BattleResult.TIMEOUT, turn,
                        f"超过 {self._max_turns} 回合（步数保护 {max_steps}）",
                    ),
                    started,
                )
            if self._stop_probe():
                return self._finish(BattleOutcome(BattleResult.ABORTED, turn, "收到停止信号"), started)

            frame = self._screencap()
            if frame is None:
                self._sleep(_WAIT_IDLE)
                continue

            t0 = time.perf_counter()
            # 第三回合出卡规则需要区分一号位奥尔加玛丽/所罗门卡片归属，
            # 仅在 turn==3 且注入 CommandCardLibrary 时启用；其余场景保持
            # 原三参调用，兼容单测/旧调用方 monkeypatch 的 perceive(frame, lib, ocr)。
            owner_library = (
                self._card_owner_library
                if (turn == 3 and done_cards < 3)
                else None
            )
            if owner_library is not None:
                state = perceive(
                    frame,
                    self._library,
                    self._np_ocr,
                    card_owner_library=owner_library,
                )
            else:
                state = perceive(frame, self._library, self._np_ocr)
            self._emit("perception_ms", (time.perf_counter() - t0) * 1000, turn + 1)
            self._emit("phase", (None, state.phase.value), turn + 1)

            # 离开技能阶段（进入技能动画 / 目标遮罩 / 出卡 / 结算）说明刚点下的
            # 技能已经被游戏接受，结束本次点击校验。
            if pending_skill is not None and state.phase != BattlePhase.SKILL:
                pending_skill = None
                pending_skill_grace = 0

            if state.phase == BattlePhase.OTHER:
                stall_steps += 1
                # 战败兜底：模板未标定时，战败弹窗只会落到 other。
                # 连续几步仍未识别后读一次中央标题，命中就按 LOSE 结束，
                # 让上层能区分「打输了」与「卡死超时」。
                if self._defeat_probe is not None and stall_steps >= self._defeat_after:
                    try:
                        defeated = bool(self._defeat_probe(frame))
                    except Exception as exc:  # noqa: BLE001 - OCR 失败不该中断战斗循环
                        defeated = False
                        self._emit("defeat_probe_error", str(exc), turn)
                    if defeated:
                        return self._finish(
                            BattleOutcome(
                                BattleResult.LOSE, turn,
                                f"连续 {stall_steps} 步未识别，检测到战败画面",
                            ),
                            started,
                        )
                if stall_steps >= self._max_stall_steps:
                    return self._finish(
                        BattleOutcome(
                            BattleResult.TIMEOUT, turn,
                            f"连续 {stall_steps} 步画面未识别（疑似战败/卡死），已提前停止",
                        ),
                        started,
                    )
            else:
                stall_steps = 0

            if state.phase == BattlePhase.RESULT:
                continued = self._do_return_home(turn)
                note = "进入结算页" + (
                    ""
                    if self._return_home is None
                    else (
                        "，已选择连续出击（等待下一轮助战选择）"
                        if continued
                        else "，已收尾回主界面"
                    )
                )
                return self._finish(
                    BattleOutcome(BattleResult.RESULT, turn, note),
                    started,
                )
            if state.phase == BattlePhase.DEFEAT:
                return self._finish(BattleOutcome(BattleResult.LOSE, turn, "战败"), started)

            # 波次推进：读右上角 HUD（战斗场次 / 剩余敌人），攒成「当前第几波」。
            # 未注入 wave_probe 或读不到 → 停在当前波次（fail-closed）。
            if self._wave_probe is not None:
                tracker.observe_hud(self._wave_probe(frame))

            if state.phase == BattlePhase.TARGET_SELECT:
                # 技能弹出了「请选择对象」：点目标立绘（没指定目标才点回施法者）。
                # 没有这一步，遮罩会被当成 other，循环一直空等到超时。
                target = self._last_target or self._last_caster
                self._executor.select_servant_target(target)
                self._emit("target_select", target, turn + 1)
                # 取走本次目标选择附带的动画等待（Action.delay_s）。点完目标后
                # 技能才真正进入长动画，此时等几秒再让下一步技能点击落地。
                delay_s = max(0.0, self._pending_target_delay_s)
                self._pending_target_delay_s = 0.0
                self._target_popup_waits = 0
                # 点完就清掉，避免下一帧误用上一轮的目标
                self._last_target = None
                self._sleep(_WAIT_IDLE)
                if delay_s > 0:
                    self._emit("wait_delay", delay_s, turn + 1)
                    self._sleep(delay_s)
                continue

            # 回合推进：本回合出过卡、又回到技能阶段 = 一个回合打完（攻击已演出）。
            # 不能按「执行了多少个动作」计回合——方案现在一次只下发一个动作。
            if state.phase == BattlePhase.CARD:
                seen_card_this_turn = True
                self._opening_cards = False
                self._opening_cards_waits = 0
            elif state.phase == BattlePhase.SKILL and seen_card_this_turn:
                turn += 1
                seen_card_this_turn = False
                done_skills = 0
                done_cards = 0
                self._card_wait_steps = 0
                self._pending_card_slots = ()
                self._emit("turn", turn, turn)

            # 刚点过「攻击」进入出卡：画面可能还有约 1 秒入场过渡（仍被判成
            # SKILL）。这段时间绝不下发技能/再次出卡，避免点击落在过渡画面上
            # 被吞并污染出卡状态（2026-12-26 11:24 实机卡死根因）。
            if self._opening_cards and state.phase == BattlePhase.SKILL:
                if self._opening_cards_waits < _OPEN_CARDS_MAX_WAITS:
                    self._opening_cards_waits += 1
                    self._emit(
                        "wait_cards_open", self._opening_cards_waits, turn + 1
                    )
                    self._sleep(_OPEN_CARDS_WAIT_S)
                    continue
                self._opening_cards = False
            elif self._opening_cards and state.phase != BattlePhase.CARD:
                self._opening_cards = False

            # 刚放完指向队友的技能：还没等到「请选择对象」遮罩时，即使画面仍被
            # 判成 SKILL 也绝不能下发下一步技能——否则下一步点击会打在遮罩
            # 弹出前/动画中，被吞掉后 done_skills 却已加一，技能永久跳过。
            if (
                self._last_target is not None
                and state.phase == BattlePhase.SKILL
                and self._target_popup_waits < _TARGET_POPUP_MAX_WAITS
            ):
                self._target_popup_waits += 1
                self._emit("wait_target_popup", self._target_popup_waits, turn + 1)
                self._sleep(_TARGET_POPUP_WAIT)
                continue

            # 技能点击生效校验（2026-12-26 实机：旋涡γ第一回合开局/第二回合
            # 转场时点击技能被过场吞掉，日志却已记 done_skills+=1，导致孔明技能
            # 被跳过、直接出卡或换人）。下一帧若仍是技能阶段且该技能图标仍可用，
            # 说明这次点击没生效：回退 done_skills 并重新下发同一个技能，直到
            # 看到它进入冷却/动画（或达到重试上限，避免感知异常死循环）。
            if pending_skill is not None and state.phase == BattlePhase.SKILL:
                pending_slot, pending_index = pending_skill
                still_available = _skill_available_in(
                    state, pending_slot, pending_index
                )
                if still_available is not True:
                    # 已进入冷却或当前帧没有技能状态可校验：按已生效放行。
                    pending_skill = None
                    pending_skill_grace = 0
                    if self._last_target is not None:
                        self._last_target = None
                        self._target_popup_waits = 0
                        self._pending_target_delay_s = 0.0
                else:
                    # 无目标技能给一帧缓冲观察动画/冷却；目标技能已经过上面
                    # 的遮罩等待守卫（阈值耗尽仍停在 SKILL）可直接判定被吞。
                    if (
                        self._last_target is None
                        and pending_skill_grace < _SKILL_CONFIRM_GRACE_WAITS
                    ):
                        pending_skill_grace += 1
                        self._emit(
                            "wait_skill_confirm",
                            f"{pending_slot}#{pending_index}",
                            turn + 1,
                        )
                        self._sleep(_SKILL_CONFIRM_WAIT_S)
                        continue
                    if skill_retry_count >= _SKILL_RETRY_MAX:
                        self._emit(
                            "skill_confirm_giveup",
                            f"{pending_slot}#{pending_index}",
                            turn + 1,
                        )
                        pending_skill = None
                        pending_skill_grace = 0
                        self._last_target = None
                        self._target_popup_waits = 0
                        self._pending_target_delay_s = 0.0
                    else:
                        skill_retry_count += 1
                        done_skills = max(0, done_skills - 1)
                        pending_skill = None
                        pending_skill_grace = 0
                        self._last_target = None
                        self._target_popup_waits = 0
                        self._pending_target_delay_s = 0.0
                        self._emit(
                            "skill_retry",
                            f"{pending_slot}#{pending_index}",
                            turn + 1,
                        )
                        self._sleep(_SKILL_RETRY_SETTLE_S)
                        continue

            if state.phase in (BattlePhase.SKILL, BattlePhase.CARD):
                # 选满 3 张卡后若画面迟迟没切走（游戏应自动开打），用 OCR 校验
                # 卡上是否真的出现「行动一/二/三」标签：0 张选中/不足 3 张说明
                # 点击被过渡动画吞掉，重置计数后重选；避免内部计数=3 而画面 0 张
                # 选中时一直打印「等待攻击」直到 1200 步超时。
                if state.phase == BattlePhase.CARD and done_cards >= 3:
                    self._card_wait_steps += 1
                    if self._card_wait_steps >= _CARD_CONFIRM_GRACE_STEPS:
                        from agent.battle.hand import (  # noqa: PLC0415
                            NP_SLOT_TOKEN_BASE,
                            selected_card_slots,
                        )

                        selected = selected_card_slots(frame, self._np_ocr)
                        self._emit("card_check", selected, turn + 1)
                        if selected is not None and len(selected) == 0:
                            self._emit("card_reset", "OCR 校验 0 张选中，重选 3 张", turn + 1)
                            done_cards = 0
                            self._pending_card_slots = ()
                            self._card_wait_steps = 0
                        elif selected is not None and len(selected) < 3:
                            for slot in selected:
                                try:
                                    token = int(slot)
                                    if token >= NP_SLOT_TOKEN_BASE:
                                        # 宝具卡选中标签（10+servant_slot）：再点一次取消
                                        self._executor.select_np(
                                            token - NP_SLOT_TOKEN_BASE
                                        )
                                    else:
                                        self._executor.select_card(token)
                                except Exception:  # noqa: BLE001 - 取消选中失败不阻塞后续
                                    pass
                            self._emit(
                                "card_reset",
                                f"OCR 校验仅 {len(selected)} 张选中，取消后重选 3 张",
                                turn + 1,
                            )
                            done_cards = 0
                            self._pending_card_slots = ()
                            self._card_wait_steps = 0
                            self._sleep(_WAIT_ANIMATION)
                            continue
                        else:
                            # 已 3 张选中（只是游戏演出/卡顿）或 OCR 不可用：
                            # 重置等待计数，隔宽限期再校验，不连帧打 OCR。
                            self._card_wait_steps = 0
                plan = decide(
                    state, self._plan, turn, self._servant_map,
                    self._skill_config, tracker.context(done_skills, done_cards),
                )
                # 重复「点攻击」抑制：上一帧已经点过、这一帧画面还没切过去，
                # 就多等一会儿，不要对着同一颗按钮连点。
                if (
                    len(plan.actions) == 1
                    and getattr(plan.actions[0], "kind", "") == "open_cards"
                    and self._last_kind == "open_cards"
                    and self._open_cards_skips < 2
                ):
                    # 最多跳两帧：第一下可能正好点在技能演出里被吞掉，
                    # 无上限地跳过会变成静默空转（2026-11-14 实机空转 2 分钟）。
                    self._open_cards_skips += 1
                    self._last_kind = "open_cards"
                    self._sleep(_WAIT_ANIMATION)
                    continue
                self._sleep(_WAIT_IDLE)  # 点击间隔，避免叠点
                skill_action: tuple[int, int] | None = None
                if (
                    len(plan.actions) == 1
                    and getattr(plan.actions[0], "kind", "") == "skill"
                    and getattr(plan.actions[0], "slot", None) is not None
                    and getattr(plan.actions[0], "index", None) is not None
                ):
                    skill_action = (
                        int(plan.actions[0].slot),
                        int(plan.actions[0].index),
                    )
                for _a in plan.actions:
                    if getattr(_a, "kind", "") == "skill" and getattr(_a, "slot", None):
                        self._last_caster = int(_a.slot)
                        self._pending_target_delay_s = max(
                            0.0, float(getattr(_a, "delay_s", 0.0) or 0.0)
                        )
                        _tgt = getattr(_a, "target", None)
                        # 只认 "slotN"（点某位队友）；"self"/None 都回落到施法者
                        if isinstance(_tgt, str) and _tgt.startswith("slot"):
                            try:
                                self._last_target = int(_tgt[4:])
                            except ValueError:
                                self._last_target = None
                            self._target_popup_waits = 0
                        else:
                            self._last_target = None
                            self._target_popup_waits = 0
                self._apply(plan, state.phase)
                if self._last_target is not None:
                    # 等遮罩弹出来，下一帧才能确认 TARGET_SELECT 再点
                    self._sleep(_TARGET_POPUP_WAIT)
                elif (
                    state.phase == BattlePhase.SKILL
                    and plan.actions
                    and getattr(plan.actions[0], "kind", "") == "skill"
                    and self._pending_target_delay_s > 0
                ):
                    # 无友方目标选择的技能：不需要等 TARGET_SELECT，直接等动画。
                    # 带目标选择的技能保留延迟到 TARGET_SELECT 点完目标后再等，
                    # 否则等待发生在点目标之前，挡不住目标点完后的长动画。
                    delay_s = self._pending_target_delay_s
                    self._pending_target_delay_s = 0.0
                    self._emit("wait_delay", delay_s, turn + 1)
                    self._sleep(delay_s)
                if plan.actions:
                    if state.phase == BattlePhase.SKILL:
                        done_before_click = done_skills
                        done_skills += len(plan.actions)
                        if skill_action is not None:
                            # 从者技能点击需要下一帧校验是否真的生效。
                            pending_skill = skill_action
                            pending_skill_grace = 0
                            retry_key = (
                                turn,
                                done_before_click,
                                skill_action[0],
                                skill_action[1],
                            )
                            if retry_key != skill_retry_key:
                                skill_retry_key = retry_key
                                skill_retry_count = 0
                        if any(
                            getattr(a, "kind", "") == "open_cards"
                            for a in plan.actions
                        ):
                            # 刚点攻击进入出卡：后续过渡帧走上方 _opening_cards 守卫。
                            self._opening_cards = True
                            self._opening_cards_waits = 0
                    elif state.phase == BattlePhase.CARD:
                        done_cards += len(plan.actions)
                        self._card_wait_steps = 0
                        self._pending_card_slots = tuple(
                            int(a.slot)
                            for a in plan.actions
                            if getattr(a, "kind", "") in ("card", "np")
                            and getattr(a, "slot", None) is not None
                        )
                        if any(a.kind == "np" for a in plan.actions):
                            tracker.mark_np_fired()
            else:
                self._sleep(_WAIT_ANIMATION)  # 动画/过场，等待

        return self._finish(
            BattleOutcome(BattleResult.TIMEOUT, turn, f"超过 {self._max_turns} 回合"), started
        )

    def _apply(self, plan: ActionPlan, phase: BattlePhase) -> None:
        """执行决策。runtime 不判断成败，只记录并等待下一帧校验。"""
        executed = execute(self._executor, plan)
        if plan.actions:
            self._last_kind = getattr(plan.actions[0], "kind", None)
            self._open_cards_skips = 0
        # 把「这一步到底点了什么」发出去。没有这条，排查时只能看到
        # phase 在 skill/card/other 之间跳，完全不知道点了哪些按钮。
        if executed:
            self._emit("action", ",".join(executed))
        note = getattr(plan, "note", "")
        if note:
            self._emit("note", note)
