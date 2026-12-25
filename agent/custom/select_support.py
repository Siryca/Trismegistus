"""Custom Action：选助战（助战选择页触发）。

在「助战选择」页按候选链挑一条助战，**点它的从者名**完成选择。

**确认方式是点从者名**（用户实测确认）：点一下即把该助战填入编队页的助战位，
并自动返回队伍确认页。右侧那个「助战确认人」按钮是**查看该好友各职阶助战位
都放了哪些从者**的信息按钮，**不是确认键**——点它会弹出一个列表，反而选不中。

**助战位不是固定的第 N 格**（用户指出）：编队页 1~6 格都可以是助战位，
判据是**从者职阶图标右侧有「助战」二字标记**的那一格。所以本动作不假设格位，
只负责「选到哪一条」，填到哪个助战位由游戏自己决定。

**落点校验**（ADR-017 补强）：点完从者名之后**不能只判「离开助战页」**——
落到别的页面上也算「离开了助战页」。必须三重确认：

1. 不在助战页（`助战选择界面标记` 不命中）；
2. **在编队页**（右下角「开始任务」按钮命中，实测 0.9995 / 噪声底 0.6118）；
3. **助战位还在**（`support/btn_add_support.png` 命中，实测 1.000 / 噪声 0.353），
   并把它认成第几格记进日志。

另外做一次**职阶交叉核对**：助战位的职阶徽章应该等于所选从者的职阶
（从 `ServantIndex` 查表，100% 准确）。只在识别置信度够高（≥0.95）时才判，
置信度低只记日志不判失败——宁可放过，不可误杀。

pipeline 用法：
    "action": {
      "type": "Custom",
      "param": {
        "custom_action": "select_support",
        "custom_action_param": "{\\"candidates\\": [{\\"servant\\": \\"梅林\\"}]}"
      }
    }

候选链按顺序逐级放宽（用户要求：只能用客将从者时用客将从者，不能卡住）：
    L1 从者 + 宝具 → L2 只要从者 → L3 职阶 → L4 客将从者 → L5 任意一条

**选助战前先切职阶筛选**（2026-12-19 用户指出）：助战页顶部有一排职阶筛选
按钮，页面会记住上次选的职阶。主目标候选（任务级指定助战 / 全局指定从者）
只要能推导出职阶（候选自带 class_name，或从者 ID / 唯一从者名查 ServantIndex），
就先点对应的职阶按钮（`support_select.CLASS_FILTER_CENTERS`）把列表切到该
职阶，再滚动找「指定好友的指定从者」（候选同时带好友名时优先命中）；
职阶切换成功后才开始扫描列表，切换失败只记日志、不中断原查找逻辑。
"""

from __future__ import annotations

from maa.context import Context
from maa.custom_action import CustomAction

from agent.custom import context
from agent.infra.logging import get_logger

log = get_logger("select_support")

#: 整列找不到指定助战时，点「列表更新」刷新列表后从头再找的最大次数。
#: 有时好友的从者刷不出来（列表缓存/好友刚换助战），刷新一次就能出现；
#: 用户要求刷 3 次仍找不到才走全局助战 / 职阶 / 客将 / 任意兜底。
_MAX_LIST_REFRESHES = 3
#: 最多滚几屏。助战列表一屏约 2~3 条；狂阶等热门职阶筛选后好友条目很多
#: （2026-12-19 实机 13 屏仍未见底），上限放到 80 屏，配合「条目重复 / 空屏」
#: 判到底自动提前结束，不再在还没找完列表时就转兜底。
_MAX_SCROLLS = 80
#: 主循环上限。要覆盖「整列滚到底 → 刷新重扫（最多 3 次）→ 反向滑找兜底」。
#: 2026-12-12 实机 12 轮正好等于滚动次数，兜底没机会执行；15 轮又不够回滚。
#: 2026-12-19 实机：切到狂阶筛选后列表仍很长（约 20 屏才到底），上限同步放大。
_DEFAULT_MAX_TURNS = _MAX_SCROLLS * (1 + _MAX_LIST_REFRESHES) + 16

#: 助战列表向下滚一屏（手指上移）。x 取列表中部、y 从下往上，
#: 起点避开发呆/按钮区，避免被当成点击。
_SUPPORT_SWIPE = (640, 600, 640, 350)
#: 兜底阶段如果滚到列表底部、OCR 一条都读不到，反向滑一屏回到有内容的区域。
#: 2026-12-12 实机第二次跑每日任务：滚 12 屏到底后连续 3 轮读空，
#: 兜底候选（客将）明明在列表里，却因为没有条目可点而整条任务失败。
_SUPPORT_SWIPE_BACK = (640, 350, 640, 600)
#: 最多反向滑几屏找兜底。列表总长有限，3 屏足够回到有好友条目的位置。
_MAX_BACK_SCROLLS = 3
_SCROLL_WAIT_S = 1.1
#: 滑动后等列表停稳：FGO 的助战列表有惯性，扫完立刻点会点到上一屏的位置。
#: 2026-12-12 实机：日志行 y=404，实际已滑到 453，点击落在玩家名上，
#: 看着「回到了编队页」，其实助战没填进去。
_SETTLE_ATTEMPTS = 4
_SETTLE_INTERVAL_S = 0.45

#: 职阶徽章的置信门槛：低于它就不拿徽章的职阶去否定「选对了」。
#:
#: 实测 `04_formation.png` 第 3 格的徽章只有 0.886（读成 Berserker，实际不是），
#: 而 `05_guest_filled.png` 是 0.998（Caster=梅林，正确）。
#: 低置信时**只记日志不判失败**——把「读不准」当成「选错了」是更糟的错。
_CLASS_CONFIDENCE = 0.95


def _is_strict_candidate(cand) -> bool:
    """这条候选带不带具体条件（player / 从者 / 宝具 / 职阶 / 等级）。

    **为什么要分严格与兜底**：候选链末尾通常挂着「客将」「任意一条」这类兜底，
    它们在任何一屏都能命中。如果直接在首屏用完整候选链匹配，兜底会立刻抢中
    （实机踩到：目标在第 2 屏，结果第一屏就选了客将）。
    所以先只拿严格条件**滚完整列**去找，穷尽了才启用兜底。
    """
    return bool(
        cand.player
        or cand.servant
        or cand.treasure
        or cand.ce
        or cand.servant_ids
        or cand.treasure_ids
        or cand.ce_ids
        or cand.class_name
        or cand.min_level is not None
    )


def _is_battle_screen(library, frame) -> bool:
    """连续作战选完助战后可能直接进入加载/战斗画面：用战斗主画面标记判定。

    ⚠ `TemplateLibrary.match()` 的签名不接受 `threshold` 参数（阈值取自模板
    清单 `scene_main_battle.png` 自带的 0.98）。之前多传了 `threshold=0.98`，
    抛出的 TypeError 被这里 `except Exception` 吞掉 → 永远返回 False，
    连续作战选完助战后即使已经进入战斗也会被判「既不在编队页也不在战斗页」，
    最终触发页面回退、卡死在关卡首轮（2026-12-25 实机日志确认）。
    """
    try:
        hit = library.match(
            frame,
            "battle/scene_main_battle.png",
            roi=(1000, 470, 260, 120),
        )
    except Exception:  # noqa: BLE001 - 模板异常按未命中处理
        return False
    return bool(getattr(hit, "matched", False))


def _same_frame(a, b) -> bool:
    """两帧是否几乎一样——用来判断助战列表有没有滚到底。

    阈值与流程层的滚动判据保持一致（全项目统一在 `agent.infra.imaging`：
    静止时帧差 <0.5，滚一屏是几十）。
    """
    from agent.infra.imaging import FRAME_DIFF_THRESHOLD, mean_abs_diff  # noqa: PLC0415

    return mean_abs_diff(a, b) < FRAME_DIFF_THRESHOLD


def _wait(seconds: float, sleep, stop_probe=None) -> bool:
    """可中断等待：`stop_probe` 为空时保持原有一次性 sleep（兼容单测）。

    传入 stop_probe 时把等待切成 ≤0.1s 的小段，每段前后检查停止；用户点
    停止后最多 0.1s 就返回 False，不再继续扫描/点击。
    """
    if stop_probe is None:
        sleep(seconds)
        return True
    if stop_probe():
        return False
    remaining = max(0.0, float(seconds))
    while remaining > 0:
        chunk = min(0.1, remaining)
        sleep(chunk)
        remaining -= chunk
        if stop_probe():
            return False
    return True


def _settle_frame(
    screencap, sleep, *, attempts: int = _SETTLE_ATTEMPTS, stop_probe=None
):
    """滑动后连续截图，直到画面不再变化（最多 attempts 次）。

    返回最后一帧；截图失败或收到停止请求返回 None。判据用整帧均值差，和
    滚动到底的判据同源。
    """
    if stop_probe is not None and stop_probe():
        return None
    prev = screencap()
    if prev is None:
        return None
    for _ in range(max(1, attempts)):
        if not _wait(_SETTLE_INTERVAL_S, sleep, stop_probe):
            return None
        if stop_probe is not None and stop_probe():
            return None
        cur = screencap()
        if cur is None:
            return prev
        try:
            if _same_frame(prev, cur):
                return cur
        except Exception:  # noqa: BLE001 - 判稳失败就多等一轮
            pass
        prev = cur
    return prev


def _class_mismatch(entry, slot, cand=None) -> bool:
    """助战位的职阶与所选从者的职阶是否**明确**不符。

    ⚠ 指定了具体从者名/ID 时**不做职阶否决**：名字是强判据，而编队页
    那枚小徽章会读错/沿用旧值。2026-12-12 实机选了「阿尔托莉雅·卡斯特」
    （Caster），编队页徽章读成 Berserker(0.998)，旧逻辑因此反复重选到失败。
    职阶否决只用于「只按职阶选」的候选。
    """
    if cand is not None and (cand.servant or cand.servant_ids):
        return False
    if not entry.class_name or not slot.class_name:
        return False
    if slot.class_score < _CLASS_CONFIDENCE:
        return False
    return slot.class_name != entry.class_name


def _target_class(candidates, servant_index) -> str | None:
    """候选组里第一个能确定职阶的候选 → 英文职阶名（决定先切哪个职阶筛选列表）。

    每日任务/刷量子本的任务级指定助战候选只带从者名 + 从者 ID + 好友名，
    职阶由 ``candidate_class`` 用 ID 查 ServantIndex 得到（能区分同名不同职阶）。
    """
    from agent.flow.support_select import candidate_class  # noqa: PLC0415

    for cand in candidates or ():
        cls = candidate_class(cand, servant_index)
        if cls:
            return cls
    return None


def _apply_class_filter(
    class_name: str, click, screencap, sleep, *, stop_probe=None
) -> tuple[bool, tuple[int, int] | None]:
    """先点助战页顶部的「职阶筛选」按钮，把列表切到指定从者所在的职阶。

    为什么必须先切：FGO 的助战选择页会记住上次选的职阶筛选（可能停在骑阶 /
    上次任务用的职阶）；不切的话只会在错误的职阶列表里翻到底，既找不到指定
    从者、也找不到指定好友的指定从者（2026-12-19 实机复现）。

    返回 ``(是否点击成功, 点击点)``；该职阶没有对应按钮返回 ``(False, None)``。
    点成功后先等列表刷新稳定（``_settle_frame``）再让调用方读条目。
    """
    from agent.flow.support_select import class_filter_point  # noqa: PLC0415

    point = class_filter_point(class_name)
    if point is None:
        return False, None
    if stop_probe is not None and stop_probe():
        return False, point
    if not bool(click(*point)):
        return False, point
    if not _wait(0.8, sleep, stop_probe):
        return False, point
    _settle_frame(screencap, sleep, stop_probe=stop_probe)
    if not _wait(0.4, sleep, stop_probe):
        return False, point
    return True, point


def _refresh_support_list(
    click, screencap, sleep, ocr=None, *, stop_probe=None
) -> bool:
    """点助战页右上角「列表更新」按钮 → 在确认框点「是」→ 等列表刷新稳定。

    实机（2026-12-19）点「列表更新」后会弹确认框：
    「将更新「助战选择」界面的成员列表。是否确认执行？」下方「否 / 是」。
    传入 ``ocr`` 时先用 OCR 确认弹窗标题出现才点「是」（fail-closed，避免弹窗
    没出来时把 (838,565) 盲点到列表卡片上）；离线单测可不传 ``ocr``。
    返回是否完成刷新。刷新会重新拉取好友助战列表（有时好友刚换助战或列表
    缓存里暂时刷不出来，刷新后才会出现）；调用方随后把扫描进度清零、从
    第一屏重新扫一遍。
    """
    from agent.flow.support_select import (  # noqa: PLC0415
        SUPPORT_REFRESH_CONFIRM_POINT,
        SUPPORT_REFRESH_DIALOG_ROI,
        SUPPORT_REFRESH_POINT,
        bind_ocr_frame,
    )

    if stop_probe is not None and stop_probe():
        return False
    if not bool(click(*SUPPORT_REFRESH_POINT)):
        return False
    if ocr is None:
        if not _wait(0.9, sleep, stop_probe):
            return False
    else:
        dialog_seen = False
        for _ in range(3):
            if not _wait(0.5, sleep, stop_probe):
                return False
            frame = screencap()
            if frame is None:
                continue
            try:
                text = bind_ocr_frame(ocr, frame)(SUPPORT_REFRESH_DIALOG_ROI) or ""
            except Exception:  # noqa: BLE001 - OCR 失败按没看到弹窗处理
                text = ""
            if "更新" in text or "列表" in text:
                dialog_seen = True
                break
        if not dialog_seen:
            log.warning("点了「列表更新」但没识别到确认弹窗（不盲点「是」），放弃刷新")
            return False
    if stop_probe is not None and stop_probe():
        return False
    if not bool(click(*SUPPORT_REFRESH_CONFIRM_POINT)):
        log.warning("点击「列表更新」确认框「是」失败")
        return False
    if not _wait(0.9, sleep, stop_probe):
        return False
    _settle_frame(screencap, sleep, stop_probe=stop_probe)
    if not _wait(0.4, sleep, stop_probe):
        return False
    return True


def _support_hint_from_pick(
    entry, cand, slot, servant_index
) -> tuple[str | None, tuple[str, ...]]:
    """整理写入编队识别的助战提示：(职阶, 精确从者 ID 候选)。

    优先用命中候选的精确 ID 查职阶；OCR 名称解析出的同名多职阶
    （如「阿尔托莉雅·卡斯特」→ Caster/Berserker 两个 ID）不能决定职阶，
    此时退回候选/条目的唯一职阶，最后用编队页「+助战」格读到的职阶。
    """
    from agent.flow.support_select import _class_of, candidate_class  # noqa: PLC0415

    cand_ids = tuple(str(x) for x in (getattr(cand, "servant_ids", ()) or ()) if str(x).strip())
    hint_ids = cand_ids or tuple(str(x) for x in (getattr(entry, "servant_ids", ()) or ()))
    hint_class = (
        _class_of(cand_ids, servant_index)
        or candidate_class(cand, servant_index)
        or _class_of(tuple(entry.servant_ids), servant_index)
        or getattr(entry, "class_name", None)
        or getattr(slot, "class_name", None)
    )
    return hint_class, hint_ids


class SelectSupportAction(CustomAction):
    def run(self, context_: Context, argv: CustomAction.RunArg):
        import time  # noqa: PLC0415

        try:
            from agent.custom.page_gate import enter_page  # noqa: PLC0415
            from agent.flow.page_gate import EXPECT_SUPPORT  # noqa: PLC0415

            stop_probe = lambda: context.stop_requested(context_)
            if stop_probe():
                log.info("检测到停止请求，跳过助战选择")
                return False

            # 页面校验：不是助战选择页就不往下干（回退由节点 on_error → 页面回退 接手）。
            gate = enter_page(context_, argv, EXPECT_SUPPORT, logger=log)
            if gate is not None:
                return gate
            if stop_probe():
                log.info("检测到停止请求，中断助战选择")
                return False
            continuous_mode = context.take_continuous_support()
            if continuous_mode:
                log.info("连续作战助战选择：选完将兼容直接进入战斗加载或回编队确认页")
            context.clear_support_hint()
            screencap, click = context.controller_adapters(context_)
            library = context.get_templates()
            index = context.get_index()

            from agent.flow.formation_popup import close_formation_limit_popup  # noqa: PLC0415
            from agent.flow.support_select import (  # noqa: PLC0415
                SupportCandidate,
                load_servant_vocabulary,
                load_treasure_vocabulary,
                pick_support,
                read_entries,
                servant_name_point,
            )
            from agent.vision.ocr import MaaFWOcr  # noqa: PLC0415
            from agent.vision.support_slot import (  # noqa: PLC0415
                find_support_slot,
                is_formation_page,
            )

            candidates = _parse_candidates(argv.custom_action_param)
            # 用户设置的「指定从者」优先于 pipeline 里的默认候选；
            # 找不到时仍沿用后面的职阶/客将/任意兜底。
            try:
                from agent.battle.support_config import (  # noqa: PLC0415
                    SupportConfigStore,
                    candidate_dicts,
                )

                preference = SupportConfigStore().load()
                candidates = _merge_candidates(
                    candidate_dicts(preference), candidates
                )
                log.info("助战偏好：%s", preference)
            except Exception as exc:  # noqa: BLE001 - 配置坏不能阻断任务
                log.warning("读取助战偏好失败，沿用 pipeline 候选：%s", exc)
            # 任务级「指定助战」（每日任务设置里的从者/礼装/好友，或刷量子本
            # 任务页右侧栏单独配的）插到最前；由选关动作在成功后写入，这里
            # 取走即清空，不串到别的任务。
            try:
                task_extra = context.take_task_support_candidates()
            except Exception as exc:  # noqa: BLE001
                task_extra = []
                log.warning("读取任务指定助战失败：%s", exc)
            if task_extra:
                candidates = _merge_candidates(task_extra, candidates)
                log.info("任务指定助战候选 %d 条已插到候选链最前", len(task_extra))
            if not candidates:
                log.warning("未提供候选条件，退回「任意一条」")
                candidates = [SupportCandidate()]

            ocr = MaaFWOcr(context_)
            servant_vocab = load_servant_vocabulary()
            treasure_vocab = load_treasure_vocabulary()
            # 礼装缩略条识别（只有图片没有文字）：没有索引时传 None，
            # 条目的 ce_ids 留空 → 带礼装条件的候选 fail-closed，由配置链的
            # 去礼装降级级兜住。
            ce_library = context.get_ce_library()

            swipe = context.swipe_adapter(context_)
            # **只为首要条件滚动**，其余条件都算兜底。
            #
            # 为什么不做「每级都滚一遍」：3 级候选 × 10 屏 × 每次 1.5s 要几十秒，
            # 而且用户配的候选链本来就是「主目标 → 退化目标」。
            # 但也不能像最早那样「首屏用完整链匹配」——实测会直接选中首屏的
            # 「任意好友的摩根」，把用户点名的「伊兰迪斯的摩根」跳过。
            #
            # 所以：先拿第一级条件滚完整列找；找不到才用剩下的在当前屏兜底。
            strict = [c for c in candidates if _is_strict_candidate(c)]
            loose = [c for c in candidates if not _is_strict_candidate(c)]
            primary = strict[0] if strict else None
            # 「同一组」的严格候选（例：指定从者+礼装 与它的去礼装降级版）一起作为
            # 主目标滚完整列找：礼装图像识别不可靠（fail-closed），不能只拿带礼装的
            # 那条扫完整列、再把降级版丢到最后一屏碰运气（2026-12-19 实机踩到：
            # 指定「达芬奇+万华镜+我绿方块呢」扫完 12 屏后落到默认 Caster，选错人）。
            primary_group: list = []
            if primary is not None:
                group = getattr(primary, "group", "")
                if group:
                    primary_group = [
                        c
                        for c in strict
                        if getattr(c, "group", "") == group
                    ]
                if primary not in primary_group:
                    primary_group = [primary] + primary_group
            fallback = [
                c for c in strict if all(c is not g for g in primary_group)
            ] + loose
            scrolled = 0
            exhausted = primary is None
            back_scrolls = 0
            # 「滚到底」的主要判据：**本屏条目是否都见过**。
            # 不用帧差——实测在 custom action 里滚动后的帧差判据会误报
            # （第 2 屏就判到底，实际还有 10 屏），而条目重复是确定性的。
            seen_keys: set[tuple[str, str, str]] = set()

            # 优先切到「指定从者」的职阶筛选列表，再在该列表里找
            # 「指定好友的指定从者」（candidate 同时带从者 ID + 好友名）。
            # 页面会记住上次选的职阶（2026-12-19 实机停在骑阶列表，指定从者是
            # 狂阶 阿尔托莉雅·卡斯特，翻 13 屏找不到，兜底错选骑阶欧罗巴）。
            target_class = _target_class(primary_group, index)
            if target_class:
                switched, filter_point = _apply_class_filter(
                    target_class, click, screencap, time.sleep, stop_probe=stop_probe
                )
                if stop_probe():
                    log.info("检测到停止请求，中断助战选择")
                    return False
                if switched:
                    log.info(
                        "已按指定从者职阶切换助战筛选列表：%s（点职阶按钮 %s）",
                        target_class,
                        filter_point,
                    )
                elif filter_point is None:
                    log.info("职阶 %s 没有对应的助战筛选按钮，保持当前列表", target_class)
                else:
                    log.warning(
                        "点击职阶筛选按钮失败：%s @ %s（保持当前列表继续找）",
                        target_class,
                        filter_point,
                    )
            elif primary_group:
                log.info("无法从指定助战候选推导职阶（缺 ID/职阶），保持当前筛选列表")

            refresh_attempts = 0

            def _try_refresh(reason: str) -> bool:
                """整列没找到主目标 → 点「列表更新」刷新列表，清零进度从头再扫。

                最多刷新 ``_MAX_LIST_REFRESHES`` 次；用尽后返回 False，调用方转用
                全局助战 / 职阶 / 客将 / 任意兜底。没有主目标（primary 为空）时不刷新。
                """
                nonlocal refresh_attempts, scrolled, exhausted, back_scrolls, seen_keys
                if stop_probe():
                    return False
                if primary is None or refresh_attempts >= _MAX_LIST_REFRESHES:
                    return False
                refresh_attempts += 1
                log.info(
                    "%s → 点「列表更新」刷新助战列表后从头再找（第 %d/%d 次）",
                    reason,
                    refresh_attempts,
                    _MAX_LIST_REFRESHES,
                )
                if not _refresh_support_list(
                    click, screencap, time.sleep, ocr=ocr, stop_probe=stop_probe
                ):
                    if stop_probe():
                        log.info("检测到停止请求，中断助战列表刷新")
                        return False
                    log.warning("刷新助战列表未生效，转用兜底候选")
                    return False
                scrolled = 0
                exhausted = False
                back_scrolls = 0
                seen_keys = set()
                return True

            for turn in range(_DEFAULT_MAX_TURNS):
                if stop_probe():
                    log.info("检测到停止请求，中断助战选择（第 %d 轮）", turn + 1)
                    return False
                frame = screencap()
                if frame is None:
                    log.warning("截图失败")
                    return False
                entries = read_entries(
                    frame, ocr, library,
                    servant_vocab=servant_vocab,
                    treasure_vocab=treasure_vocab,
                    servant_index=index,
                    ce_library=ce_library,
                )
                if not entries:
                    if not exhausted and scrolled > 0:
                        # 列表比预期短：滚过最后一屏后再滑就是空白页。不能一直「重试」——
                        # 2026-12-18 实机：好友助战只有 2 屏且没有首选职阶，第 3 屏滚空后
                        # 卡在重试 16 轮超时，永远走不到「客将/任意」兜底候选。
                        log.info(
                            "滚到列表底部后无条目（已滚 %d 屏），判为已穷尽",
                            scrolled,
                        )
                        exhausted = True
                    if exhausted and _try_refresh(
                        f"滚到列表底部后无条目（已滚 {scrolled} 屏）仍未找到「{primary.describe() if primary else '主目标'}」"
                    ):
                        continue
                    if stop_probe():
                        log.info("检测到停止请求，中断助战选择")
                        return False
                    if exhausted and back_scrolls < _MAX_BACK_SCROLLS:
                        log.info(
                            "兜底阶段当前屏没有条目，反向滑回找候选（%d/%d）",
                            back_scrolls + 1,
                            _MAX_BACK_SCROLLS,
                        )
                        if stop_probe():
                            return False
                        swipe(*_SUPPORT_SWIPE_BACK, 400)
                        if not _wait(_SCROLL_WAIT_S, time.sleep, stop_probe):
                            log.info("检测到停止请求，中断助战选择")
                            return False
                        _settle_frame(screencap, time.sleep, stop_probe=stop_probe)
                        if stop_probe():
                            log.info("检测到停止请求，中断助战选择")
                            return False
                        back_scrolls += 1
                        continue
                    log.info("助战列表为空或未识别到条目，重试 %d/%d", turn + 1, _DEFAULT_MAX_TURNS)
                    if not _wait(1.2, time.sleep, stop_probe):
                        log.info("检测到停止请求，中断助战选择")
                        return False
                    continue

                keys = {(e.player_name, e.servant_name, e.treasure_name) for e in entries}
                repeated = bool(keys) and keys <= seen_keys
                seen_keys |= keys

                picked = (
                    pick_support(entries, primary_group) if not exhausted else None
                )
                if picked is None and not exhausted:
                    # 主目标可能在下几屏（实测「伊兰迪斯的摩根」在第 2 屏）。
                    log.info(
                        "第 %d 屏没有「%s」（读到 %d 条：%s），下滚",
                        scrolled + 1,
                        primary.describe(),
                        len(entries),
                        "；".join(e.describe() for e in entries),
                    )
                    if repeated:
                        reason = f"助战列表已滚到底（{scrolled} 屏，条目开始重复）仍未找到「{primary.describe()}」"
                    elif scrolled >= _MAX_SCROLLS:
                        reason = f"已滚动 {scrolled} 屏仍未找到「{primary.describe()}」"
                    else:
                        reason = ""
                    if reason:
                        if _try_refresh(reason):
                            continue
                        if stop_probe():
                            log.info("检测到停止请求，中断助战选择")
                            return False
                        if repeated:
                            log.info("助战列表已滚到底（%d 屏，条目开始重复），转用兜底候选", scrolled)
                        else:
                            log.warning("已滚动 %d 屏仍未找到，转用兜底候选", scrolled)
                        exhausted = True
                        continue
                    before = frame
                    if stop_probe():
                        log.info("检测到停止请求，中断助战选择")
                        return False
                    swipe(*_SUPPORT_SWIPE, 400)
                    if not _wait(_SCROLL_WAIT_S, time.sleep, stop_probe):
                        log.info("检测到停止请求，中断助战选择")
                        return False
                    # 等惯性停稳再让下一轮读行；否则行 y 是滑动中的旧值，
                    # 点击会落在上一屏的玩家名上（2026-12-12 实机踩到）。
                    _settle_frame(screencap, time.sleep, stop_probe=stop_probe)
                    if stop_probe():
                        log.info("检测到停止请求，中断助战选择")
                        return False
                    after_scroll = screencap()
                    scrolled += 1
                    # 帧差只作为兜底：条目读不出来时（keys 为空）才用它
                    if not keys and after_scroll is not None and _same_frame(before, after_scroll):
                        log.info("助战列表已滚到底（%d 屏，画面不再变化），转用兜底候选", scrolled)
                        exhausted = True
                    continue

                if picked is None:
                    picked = pick_support(entries, fallback) if fallback else None
                if picked is None:
                    log.warning(
                        "整列都没有满足候选的助战（最后一屏 %d 条：%s）",
                        len(entries),
                        "；".join(e.describe() for e in entries),
                    )
                    return False

                entry, cand = picked
                point = servant_name_point(frame, entry)
                if point is None:
                    log.info("定位不到「从者名」，重试")
                    if not _wait(1.0, time.sleep, stop_probe):
                        log.info("检测到停止请求，中断助战选择")
                        return False
                    continue

                if stop_probe():
                    log.info("检测到停止请求，取消点击助战")
                    return False
                log.info("选定助战：%s（命中条件 %s）→ 点 %s", entry.describe(), cand.describe(), point)
                click(*point)
                if not _wait(1.8, time.sleep, stop_probe):
                    log.info("检测到停止请求，中断助战选择（已停止后续操作）")
                    return False
                # 点从者名即返回队伍确认页。⚠ 光判「离开助战页」不够——
                # 落到别的页面也算「离开了助战页」。必须三重确认（ADR-017）。
                after = screencap()
                if after is None:
                    return True
                # 首次进入未通关关卡时，队伍确认页会先弹「编制限制」提示；
                # 识别标题+关闭按钮后收起，再做落点校验（否则编队页识别会失败）。
                after, closed_popup = close_formation_limit_popup(
                    after,
                    ocr=ocr,
                    click=click,
                    screencap=screencap,
                    sleep=time.sleep,
                    stop_probe=stop_probe,
                )
                if closed_popup:
                    log.info("已关闭队伍确认页「编制限制」提示，继续校验编队页")
                if stop_probe():
                    log.info("检测到停止请求，中断助战选择")
                    return False
                if after is None:
                    log.warning("关闭「编制限制」提示后截图失败，放弃（不盲点）")
                    return False
                if continuous_mode:
                    # 连续作战文案：「将在助战选择之后，使用前次关卡的编队，继续开始战斗」。
                    # 点完从者名后可能直接加载进战斗（跳过编队确认页），也可能回编队页；
                    # 最多等 45s（终章 2.0 战斗加载实测约 33s），期间每 0.5s 兼容检查。
                    state = "unknown"
                    landing = after
                    for attempt in range(90):
                        if stop_probe():
                            log.info("检测到停止请求，中断助战选择")
                            return False
                        # 弹窗可能比画面落地稍晚出现：每 2 秒（4 次循环）检查一次，
                        # 命中「编制限制」就点关闭并刷新落地帧。
                        if landing is not None and attempt % 4 == 0:
                            landing, closed_popup = close_formation_limit_popup(
                                landing,
                                ocr=ocr,
                                click=click,
                                screencap=screencap,
                                sleep=time.sleep,
                                stop_probe=stop_probe,
                            )
                            if closed_popup:
                                log.info("连续作战落地时关闭队伍确认页「编制限制」提示")
                            if stop_probe():
                                log.info("检测到停止请求，中断助战选择")
                                return False
                        if landing is not None:
                            still = library.match(
                                landing, "助战选择界面标记.png", roi=(980, 0, 320, 75)
                            )
                            if still.matched:
                                state = "support"
                                break
                            if is_formation_page(landing, library):
                                state = "formation"
                                break
                            if _is_battle_screen(library, landing):
                                state = "battle"
                                break
                        if attempt == 89:
                            break
                        if not _wait(0.5, time.sleep, stop_probe):
                            log.info("检测到停止请求，中断助战选择")
                            return False
                        landing = screencap()
                    if state == "support":
                        log.info("仍在助战页，重试 %d/%d", turn + 1, _DEFAULT_MAX_TURNS)
                        if not _wait(1.2, time.sleep, stop_probe):
                            log.info("检测到停止请求，中断助战选择")
                            return False
                        continue
                    if state == "battle":
                        log.info("连续作战：选完助战直接进入战斗画面（跳过编队确认）")
                        return True
                    if state != "formation":
                        log.warning(
                            "连续作战：选完助战既未回编队页、也未在 45s 内进入战斗画面，"
                            "放弃（不盲点）"
                        )
                        return False
                    after = landing
                else:
                    still_support = library.match(after, "助战选择界面标记.png", roi=(980, 0, 320, 75))
                    if still_support.matched:
                        log.info("仍在助战页，重试 %d/%d", turn + 1, _DEFAULT_MAX_TURNS)
                        if not _wait(1.2, time.sleep, stop_probe):
                            log.info("检测到停止请求，中断助战选择")
                            return False
                        continue
                    if not is_formation_page(after, library):
                        log.warning("点完既不在助战页、也不在编队页，放弃（不盲点）")
                        return False
                slot = find_support_slot(after, library)
                if slot is None:
                    if continuous_mode:
                        # 连续作战文案说「使用前次关卡的编队」；若游戏仍停在
                        # 编队确认页但已不显示「+助战」占位标记，则直接放行，
                        # 由后续「战斗-识别出战从者 → 点开始任务」继续。
                        log.info(
                            "连续作战：已在编队确认页但未识别到助战位占位标记，"
                            "继续开始任务流程"
                        )
                        return True
                    log.warning("已回编队页，但认不出助战位标记，放弃（不盲点）")
                    return False
                log.info("助战已填入：%s", slot.describe())
                if _class_mismatch(entry, slot, cand):
                    # 不再因为徽章不符而重选：2026-12-12 实机选 Castoria（Caster）
                    # 后，slot 3 徽章仍显示 Berserker(0.998)，但卡面已经是 Castoria。
                    # 这枚徽章会滞后一帧/沿用旧值，继续重试只会把已经填好的助战
                    # 再点掉，最后卡在空列表。这里只记录，不否决。
                    log.warning(
                        "助战位徽章=%s 与所选从者职阶=%s 不符（疑徽章滞后），按已填入继续",
                        slot.class_name,
                        entry.class_name,
                    )
                log.info("助战选择完成，已回到队伍确认页")
                try:
                    hint_class, hint_ids = _support_hint_from_pick(entry, cand, slot, index)
                    context.set_support_hint(slot.slot_index + 1, hint_class, hint_ids)
                    log.info(
                        "助战格位提示：slot%d 职阶=%s 候选ID=%s（依据「+助战」标记 slot_index=%d）",
                        slot.slot_index + 1,
                        hint_class or "?",
                        "/".join(hint_ids) or "-",
                        slot.slot_index,
                    )
                except Exception as exc:  # noqa: BLE001 - hint 只用于纠偏，不能影响主流程
                    log.warning("记录助战格位提示失败：%s", exc)
                return True

            log.warning("助战选择超过 %d 次未成功", _DEFAULT_MAX_TURNS)
            return False
        except Exception:  # noqa: BLE001
            log.exception("助战选择失败")
            return False


def _candidate_from_dict(item: dict) -> "SupportCandidate":
    from agent.flow.support_select import SupportCandidate  # noqa: PLC0415

    return SupportCandidate(
        servant=str(item.get("servant", "") or ""),
        treasure=str(item.get("treasure", "") or ""),
        ce=str(item.get("ce", "") or ""),
        servant_ids=tuple(str(x) for x in (item.get("servant_ids") or ())),
        treasure_ids=tuple(str(x) for x in (item.get("treasure_ids") or ())),
        ce_ids=tuple(str(x) for x in (item.get("ce_ids") or ())),
        class_name=item.get("class_name") or None,
        min_level=item.get("min_level"),
        player=str(item.get("player", "") or ""),
        source=str(item.get("source", "any") or "any"),
        label=str(item.get("label", "") or ""),
        group=str(item.get("group", "") or ""),
    )


def _merge_candidates(preferred: list[dict], existing: list["SupportCandidate"]):
    """把用户偏好插到最前，并去重（保持顺序）。"""
    out: list["SupportCandidate"] = []
    seen: set[tuple] = set()

    def key_of(cand) -> tuple:
        return (
            cand.servant,
            cand.servant_ids,
            cand.treasure,
            cand.treasure_ids,
            cand.ce,
            cand.ce_ids,
            cand.player,
            cand.class_name,
            cand.source,
            cand.min_level,
        )

    for item in preferred:
        cand = _candidate_from_dict(item)
        key = key_of(cand)
        if key in seen:
            continue
        seen.add(key)
        out.append(cand)
    for cand in existing:
        key = key_of(cand)
        if key in seen:
            continue
        seen.add(key)
        out.append(cand)
    return out


def _parse_candidates(param: str) -> list[SupportCandidate]:
    """解析 custom_action_param 里的候选链。

    格式（JSON）：
        {"candidates": [
            {"player": "伊兰迪斯", "servant": "摩根", "source": "friend"},
            {"servant": "梅林", "treasure": "永世隔绝的理想乡"},
            {"class_name": "Caster"},
            {"source": "guest"}
        ]}

    `player` 是**好友（玩家）名**，子串匹配、忽略装饰符号。
    列表里有两只同名从者时（不同好友各挂一只），靠它区分。
    """
    from agent.custom.params import parse_param  # noqa: PLC0415
    from agent.flow.support_select import SupportCandidate  # noqa: PLC0415

    data = parse_param(param)
    if not data:
        return []
    raw = data.get("candidates")
    if not isinstance(raw, list):
        return []

    out: list[SupportCandidate] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        out.append(_candidate_from_dict(item))
    return out
