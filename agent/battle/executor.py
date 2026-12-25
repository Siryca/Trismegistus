"""战斗执行：把 ActionPlan 的动作转成坐标点击（docs/05 §5）。

三层结构的第三层。纪律：**executor 不做判断**——它只负责「把给定动作
点到对应坐标」，选什么卡、放什么技能由 decider 决定。这样给定一个 mock
点击器就能单测「动作是否点到了正确坐标」。

安全边界（硬禁区，与 MaaFgo 一致）：本模块**故意不提供**令咒 / 圣晶石复活 /
氪金 / 抽卡 / 补 AP 的入口。任何涉及资源消耗的操作必须在 decider 层被显式
授权（allow_consent）后才可能生成对应动作，executor 本身不携带这类语义。

点击器抽象成 Protocol，实际接 `MaaDevice`（有 `click(x, y)`），测试接 mock。
"""

from __future__ import annotations

from typing import Any, Callable

from agent.battle import coords

# 点击函数类型：实际接 MaaDevice.click（绑定方法），测试接 mock 函数。
Click = Callable[[int, int], bool]
# 等待函数类型：实际接 time.sleep，测试接空函数。executor 原则上不管节奏，
# 但下面这两处是「同一个动作内部的两下点击」，中间必须有面板/弹窗的出现时间，
# 否则第二下必然点空——那不是节流，是动作本身的一步。
Sleeper = Callable[[float], None]

# 御主技能面板展开动画（点菜单→面板可点）。
# 实测面板图标约 0.6~1.0s 才可点（见 coords.MASTER_PANEL_SETTLE_S=0.9）；
# 之前 0.45s 在卡顿时容易把技能点击吞掉，放宽到 0.8s。
MENU_SETTLE_S = 0.8
# 技能发动→「请选择对象」弹层可点。
TARGET_SETTLE_S = 0.40
# 点完一张指令卡后，游戏会播「行动N」落位动画，这段时间内的下一击会被吞掉。
# 实测：一次计划里连点 3 张卡（无间隔），第 2 下被吞，最后只选上 2 张，
# 画面停在「等你选第 3 张」。0.35s 是实测能稳定连点的下限。
CARD_SETTLE_S = 0.35
# 从者技能发动动画。实测：9 个技能一口气连点，只有第 1 个生效，
# 下一次识别仍报「8 个可用」——和连点卡是同一类问题，必须逐个等动画。
SKILL_SETTLE_S = 0.55
# 换人服 3 号技能点下去→换人界面完全出现。界面切换比技能面板慢，
# 参考 MaaFgo 的 1.0s 打开超时；这里留到 1.5s，避免首击被进场动画吞掉。
ORDER_CHANGE_OPEN_S = 1.5
# 换人界面点「首发成员」「候补成员」后的高亮/切换动画。
ORDER_CHANGE_STEP_S = 0.45
# 点「决定」→ 换人完成、界面退回战斗主界面。
ORDER_CHANGE_CONFIRM_S = 0.8


def _validate_order_change(from_slot: int, to_slot: int) -> None:
    """校验换人槽位：必须「首发 1~3」换「候补 4~6」，且不能自己换自己。"""
    if from_slot not in (1, 2, 3):
        raise ValueError(f"换人 from 必须是首发位 1~3，得到 {from_slot}")
    if to_slot not in (4, 5, 6):
        raise ValueError(f"换人 to 必须是候补位 4~6，得到 {to_slot}")
    if from_slot == to_slot:
        raise ValueError("换人 from 与 to 不能相同")


class Executor:
    """原子动作层。无状态、不管理节奏（间隔/重试归 runtime）。"""

    def __init__(
        self,
        click: Click,
        sleep: Sleeper | None = None,
        settle: Callable[[], bool] | None = None,
    ) -> None:
        self._click = click
        self._sleep = sleep or (lambda _s: None)
        # 画面静止等待（见 agent/battle/settle.py）。装了就用它替代固定毫秒数；
        # 没装（旧调用方/部分单测）就退回下面的常量，行为与改造前一致。
        self._settle = settle

    def _pause(self, fallback_s: float) -> None:
        """动作内部两下点击之间的等待。

        优先等画面静止；静止判不出来（超时）或没装 settle 时，用固定值兜底。
        """
        if self._settle is not None:
            if self._settle():
                return
        self._sleep(fallback_s)

    def _tap(self, xy: tuple[int, int]) -> bool:
        x, y = xy
        return self._click(int(x), int(y))

    # ---- 出卡阶段 ----

    def open_command_cards(self) -> bool:
        """主界面点「攻击」按钮，进入选卡。"""
        return self._tap(coords.ATTACK_BTN)

    def select_card(self, hand_slot: int) -> bool:
        """点选第 hand_slot（0~4）张指令卡。

        hand_slot 是手牌槽位（左→右 0..4），不是坐标；坐标查 coords.CARD_ROI。
        点完等 CARD_SETTLE_S 再返回：卡会先播「行动N」落位动画，紧接着的下一击
        会被吞掉（实测漏选，见常量注释）。
        """
        ui_slot = hand_slot + 1  # coords 用 1~5 编号
        if ui_slot not in coords.CARD_ROI:
            raise ValueError(f"手牌槽位越界: {hand_slot}")
        ok = self._tap(coords.CARD_CLICK[ui_slot])
        self._pause(CARD_SETTLE_S)
        return ok

    def select_np(self, slot: int) -> bool:
        """点选**第 slot 位从者**的宝具卡。

        ⚠ 宝具卡位置由**从者槽位**决定（slot1/2/3 → 385/628/871），
        不是按「本回合几张」重排。ADR-019 的「右对齐」结论已被实测推翻：
        只有 2 号位满时，卡仍在 628，点 871 会落空（2026-11-14 实机 5 回合的根因）。
        """
        if not coords.NP_CARD_CLICK_VERIFIED:
            raise NotImplementedError("宝具卡坐标未通过验证，拒绝盲点")
        point = coords.np_card_point(slot)
        if point is None:
            raise NotImplementedError(f"slot{slot} 的宝具卡坐标未标定，拒绝盲点")
        ok = self._tap(point)
        self._pause(CARD_SETTLE_S)
        return ok

    # ---- 技能阶段 ----

    def cast_servant_skill(self, servant_slot: int, skill_index: int) -> bool:
        """释放第 servant_slot 名从者的第 skill_index 个技能（均 1~3）。

        点完等 SKILL_SETTLE_S：技能有发动动画，连点会被吞（实测 9 个连点只成 1 个）。
        """
        key = (servant_slot, skill_index)
        if key not in coords.SERVANT_SKILL_CLICK:
            raise ValueError(f"技能槽越界: servant={servant_slot} skill={skill_index}")
        ok = self._tap(coords.SERVANT_SKILL_CLICK[key])
        self._pause(SKILL_SETTLE_S)
        return ok

    def cast_master_skill(self, skill_index: int) -> bool:
        """释放御主礼装技能（1~3）：点菜单按钮展开，等面板出来，再点技能。"""
        if skill_index not in coords.MASTER_SKILL_CLICK:
            raise ValueError(f"御主技能越界: {skill_index}")
        self._tap(coords.MASTER_SKILL_MENU_BTN)
        self._pause(MENU_SETTLE_S)
        ok = self._tap(coords.MASTER_SKILL_CLICK[skill_index])
        # 需要指定对象的御主技能会立刻弹「请选择对象」，给弹层留出可点时间。
        self._pause(TARGET_SETTLE_S)
        return ok

    # ---- 换人（Order Change）----

    def begin_order_change(self) -> bool:
        """展开御主技能面板并点换人服 3 号技能，进入换人界面。

        ⚠ 换人动作自带「开面板」这一步，方案里**不要再单独写**
        `master_skill index=3`：那会把换人界面开两次，第二次点击落在
        换人界面的从者格上，等于乱选人。
        """
        self._tap(coords.MASTER_SKILL_MENU_BTN)
        self._pause(MENU_SETTLE_S)
        ok = self._tap(coords.MASTER_SKILL_CLICK[coords.ORDER_CHANGE_SKILL_INDEX])
        self._pause(ORDER_CHANGE_OPEN_S)
        return ok

    def confirm_order_change(self, from_slot: int, to_slot: int) -> bool:
        """换人界面里点「首发成员」→「候补成员」→「决定」。

        from_slot 是下场的首发位（1~3），to_slot 是上场的候补位（4~6）。
        顺序不能反：先点候补再点首发，游戏会把第一次点击当成取消选择。
        """
        _validate_order_change(from_slot, to_slot)
        self._tap(coords.ORDER_CHANGE_MEMBER[from_slot])
        self._pause(ORDER_CHANGE_STEP_S)
        self._tap(coords.ORDER_CHANGE_MEMBER[to_slot])
        self._pause(ORDER_CHANGE_STEP_S)
        ok = self._tap(coords.ORDER_CHANGE_CONFIRM_BTN)
        self._pause(ORDER_CHANGE_CONFIRM_S)
        return ok

    def order_change(self, from_slot: int, to_slot: int) -> bool:
        """完整换人：开换人界面 → 选首发/候补 → 决定。"""
        _validate_order_change(from_slot, to_slot)
        opened = self.begin_order_change()
        confirmed = self.confirm_order_change(from_slot, to_slot)
        return bool(opened and confirmed)

    # ---- 目标选择 ----

    def select_servant_target(self, slot: int) -> bool:
        """在「请选择对象」弹层里点第 slot（1~3）名从者的大立绘。

        注意不是点战场上的从者小人——弹层是全屏遮罩 + 三张立绘横排。
        """
        if slot not in coords.TARGET_SELECT_PORTRAIT:
            raise ValueError(f"从者目标槽越界: {slot}")
        return self._tap(coords.TARGET_SELECT_PORTRAIT[slot])

    # ---- 目标选择 ----

    def select_enemy(self, slot: int) -> bool:
        """点选第 slot（1~3）个敌方站位（选目标时）。"""
        if slot not in coords.ENEMY_POINT:
            raise ValueError(f"敌方槽位越界: {slot}")
        return self._tap(coords.ENEMY_POINT[slot])


def _select_target(executor: Executor, action: Any) -> str | None:
    """技能/宝具带目标时补一次点击。

    ⚠ **已不从 `execute()` 里调用**：「请选择对象」遮罩有 0.5~1s 弹出延迟，
    定时定点去点会落在战斗画面上——2026-11-14 实机点在武藏立绘上，
    弹出从者详情面板，引擎卡在 `other` 直到超时。
    目标选择现在统一由 runtime 在**确认 TARGET_SELECT 阶段**后点（见 runtime）。

    两类目标走两条路：
    - int（1~3）= 敌方槽位 → 点敌方站位；
    - "self" = 施法者自己 → 点自己那张立绘；
    - "slotN" = 指定友方 → 点第 N 张立绘。

    **未声明的目标不会自动处理**：如果技能自己弹了「请选择对象」而动作里
    target 是空的，就会停在遮罩上（实机踩到过）。所以凡是会弹目标选择的技能，
    方案里必须写 target。
    """
    if isinstance(action.target, int):
        executor.select_enemy(action.target)
        return f"target@enemy{action.target}"
    slot = _friendly_slot(action.target)
    if slot is None and action.target == "self" and action.kind == "skill":
        slot = action.slot
    if slot is not None:
        executor.select_servant_target(slot)
        return f"target@servant{slot}"
    return None


def _friendly_slot(target: Any) -> int | None:
    """把 target="slotN" 解析成从者槽号（1~3）；其它形式返回 None。

    敌方目标用 int（1~3），友方目标用 "slotN" 字符串——两套编号在同一个
    Action.target 里，靠类型区分，避免「点敌方第 2 位」和「给第 2 位从者加 buff」
    混成一个数字。
    """
    if isinstance(target, str) and target.startswith("slot"):
        try:
            slot = int(target[4:])
        except ValueError:
            return None
        return slot if slot in coords.TARGET_SELECT_PORTRAIT else None
    return None


def execute(executor: Executor, plan: object) -> list[str]:
    """按 ActionPlan 逐个执行动作，返回已执行动作的描述（供日志复盘）。

    executor 本身不判断成败；runtime 目前也**没有**用 `plan.expect_phase`
    做校验，只能靠下一帧重新感知阶段。这里只把动作机械地映射到坐标点击。
    """
    from agent.battle.decider import Action  # noqa: PLC0415

    executed: list[str] = []
    for action in plan.actions:
        if not isinstance(action, Action):
            continue
        kind = action.kind
        if kind == "open_cards":
            # 技能阶段点「攻击」= 进入出卡阶段（不是确认攻击！出卡选满 3 张后
            # 游戏会自动开始攻击演出，别把这两个语义混成一个动作）。
            executor.open_command_cards()
            executed.append("open_cards")
        elif kind == "card" and action.slot is not None:
            executor.select_card(action.slot)
            executed.append(f"card@slot{action.slot}")
        elif kind == "np" and action.slot is not None:
            executor.select_np(action.slot)
            executed.append(f"np@slot{action.slot}")
        elif kind == "skill" and action.slot is not None and action.index is not None:
            executor.cast_servant_skill(action.slot, action.index)
            executed.append(f"skill@{action.slot}#{action.index}")
            # ⚠ **不在这里点目标**。「请选择对象」遮罩有 0.5~1s 的弹出延迟，
            # 定时定点去点会落在战斗画面上——2026-11-14 实机点到了武藏立绘，
            # 弹出从者详情面板，引擎卡在 other 直到超时。
            # 目标选择交给 runtime：它每一帧都会判阶段，确认 TARGET_SELECT
            # 出现后才点（见 runtime 的 TARGET_SELECT 分支）。
        elif kind == "master_skill" and action.index is not None:
            executor.cast_master_skill(action.index)
            executed.append(f"master_skill#{action.index}")
        elif kind == "order_change":
            if action.from_ is None or action.to_ is None:
                raise ValueError("换人动作缺少 from/to")
            executor.order_change(action.from_, action.to_)
            executed.append(f"order_change@{action.from_}->{action.to_}")
        else:
            executed.append(f"skip:{kind}")
    return executed
