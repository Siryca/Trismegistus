"""Custom Action：识别编队页从者/礼装。

默认走 **头像匹配**：一次截图、固定 6 格、职阶候选 + 窄立绘 ORB，
不需要点进详情页，因此队伍确认页（按钮「开始任务」）和队伍编制/配置变更页
（按钮「决定」）都能用。

识别结果写入进程级 ``servant_map``，供后续 auto_battle 读取；识别不到的
格子记 None（fail-closed），不影响战斗。

pipeline 用法（节点 recognition 识别编队页，action 触发本动作）：
    "action": {
      "type": "Custom",
      "param": {
        "custom_action": "identify_formation",
        "custom_action_param": "{\\"slots\\": [1,2,3,4,5,6]}"
      }
    }

`method` 默认 ``avatar``；``longpress`` 保留旧的 OCR 长按方案作兜底。
"""

from __future__ import annotations

from maa.context import Context
from maa.custom_action import CustomAction

from agent.custom import context
from agent.infra.logging import get_logger

log = get_logger("identify_formation")

#: 默认识别全部 6 格（头像匹配一次截图即可，不再按格子点击）
_DEFAULT_SLOTS = (1, 2, 3, 4, 5, 6)


def _parse_slots(param) -> tuple[int, ...]:
    """从 custom_action_param 解析要识别的槽位，缺省/非法时退回 1..6。"""
    from agent.custom.params import parse_param  # noqa: PLC0415

    raw = parse_param(param).get("slots")
    if not isinstance(raw, list) or not raw:
        return _DEFAULT_SLOTS
    slots: list[int] = []
    for item in raw:
        try:
            slot = int(item)
        except (TypeError, ValueError):
            continue
        # 编队页只有 6 格，越界的一律忽略（不猜）
        if 1 <= slot <= 6:
            slots.append(slot)
    return tuple(sorted(set(slots))) or _DEFAULT_SLOTS


def _classes_with_support_hint(classes: list[str | None]) -> list[str | None]:
    """用 select_support 记录的格位/职阶覆盖编队页读到的职阶。

    助战位徽章在选完后可能仍显示上一只的职阶（2026-12-12：选 Castoria 后
    仍读成 Berserker(0.998)），会让同名多版本按错误职阶消歧。助战是刚选中的，
    它的职阶比这枚小徽章可信。
    """
    out = list(classes)
    try:
        hints = context.get_support_hint()
    except Exception:  # noqa: BLE001
        return out
    for slot_no, (class_name, _ids) in hints.items():
        if class_name and 1 <= int(slot_no) <= len(out):
            before = out[int(slot_no) - 1]
            if before != class_name:
                log.info(
                    "slot%d 职阶用助战提示覆盖：%s → %s",
                    int(slot_no),
                    before or "?",
                    class_name,
                )
            out[int(slot_no) - 1] = class_name
    return out


def _identify_by_name(context_, screencap, click, index, image_root, slots, sleep) -> tuple[dict, str]:
    """长按每格进详情页、OCR 右上角从者名（2026-11-14 打通）。

    **为什么用长按**：队伍确认页点从者格子会进「从者选择」（换人界面），
    那里只有立绘和等级、**没有从者名**；长按则直接打开从者详情，右上角就是大字名字。
    """
    from agent.flow.formation_ocr import identify_formation_ocr  # noqa: PLC0415
    from agent.flow.support_select import load_servant_vocabulary  # noqa: PLC0415
    from agent.vision.formation import read_slots  # noqa: PLC0415
    from agent.vision.ocr import MaaFWOcr  # noqa: PLC0415

    frame = screencap()
    if frame is None:
        raise RuntimeError("截图失败")
    slot_infos = read_slots(frame, image_root)
    if not slot_infos:
        raise RuntimeError("编队页没识别到格子")

    result = identify_formation_ocr(
        screencap,
        context.long_press_adapter(context_),
        MaaFWOcr(context_),
        load_servant_vocabulary(),
        slots,
        [s.box for s in slot_infos],
        classes=_classes_with_support_hint([s.class_name for s in slot_infos]),
        servant_index=index,
        click=click,
        sleep=sleep,
    )
    for line in result.trace:
        log.info("  %s", line)
    return result.servants, result.describe()


def _report_3t_team(servants: dict) -> None:
    """按宝具范围给出「这队能不能打 3T」的提示。

    用户 2026-11-14 明确：3T 速刷要求**三人都是群体（全体）伤害宝具**。
    这里**只告警不阻塞**——同一条流水线也可能在打主线/高难，
    那种场合单体与辅助宝具是正常的。真正确认要不要 3T 由方案决定。
    """
    from agent.battle.np_types import check_3t_team  # noqa: PLC0415

    front = [servants.get(slot) for slot in (1, 2, 3)]
    if any(not sid for sid in front):
        log.info("前 3 位没识别全，跳过 3T 编队检查")
        return
    ok, problems = check_3t_team([sid for sid in front if sid])
    if ok:
        log.info("3T 编队检查通过：前 3 位都是全体伤害宝具")
    else:
        log.warning("这队打不了 3T：%s", "；".join(problems))


def _describe_with_names(
    result, index, atlas
) -> str:
    """把 slot→id 的 trace 补成“ID 名称”，方便实机日志核对。"""
    parts: list[str] = []
    for slot, sid in sorted(result.servants.items()):
        name = ""
        try:
            entry = index.get(int(sid)) if index is not None else None
            name = entry.display_name if entry is not None else ""
        except Exception:  # noqa: BLE001
            name = ""
        parts.append(f"slot{slot}={sid}{f'({name})' if name else ''}")
    for slot, ce_id in sorted(result.craft_essences.items()):
        name = ""
        try:
            entry = atlas.get("craft_essence", int(ce_id)) if atlas is not None else None
            name = entry.display_name if entry is not None else ""
        except Exception:  # noqa: BLE001
            name = ""
        parts.append(f"slot{slot}CE={ce_id}{f'({name})' if name else ''}")
    if not parts:
        return "未识别到从者/礼装"
    return " ".join(parts)


class IdentifyFormationAction(CustomAction):
    """Custom Action：识别编队 6 格的出战从者（+ 礼装），结果写入进程级 map 供自动战斗使用。"""

    def run(self, context_: Context, argv: CustomAction.RunArg):
        """按 method 参数选识别方式（avatar 头像 / longpress 长按看详情），成功后 set_servant_map。"""
        import time  # noqa: PLC0415

        try:
            screencap, click = context.controller_adapters(context_)
            index = context.get_index()
            image_root = context._get_paths().resource / "base" / "image"

            from agent.custom.params import parse_param  # noqa: PLC0415

            slots = _parse_slots(argv.custom_action_param)
            method = str(parse_param(argv.custom_action_param).get("method") or "avatar")

            if method == "longpress":
                servants, describe = _identify_by_name(
                    context_, screencap, click, index, image_root, slots, time.sleep
                )
            else:
                from agent.battle.formation_identify import identify_formation  # noqa: PLC0415
                from agent.data.atlas_index import load_atlas  # noqa: PLC0415

                support_hint = context.get_support_hint()
                class_overrides = {
                    int(slot): class_name
                    for slot, (class_name, _ids) in support_hint.items()
                    if class_name
                }
                # 精确从者 ID 候选同样传给编队识别：助战位立绘常被「+助战」
                # 标记/技能栏遮挡，仅靠职阶 ORB 容易在同名或同职阶里认错。
                servant_overrides = {
                    int(slot): ids
                    for slot, (_class_name, ids) in support_hint.items()
                    if ids
                }
                result = identify_formation(
                    screencap,
                    click,
                    None,
                    index,
                    image_root,
                    sleep=time.sleep,
                    slots_to_identify=slots,
                    face_library=context.get_face_library(),
                    ce_library=context.get_ce_library(),
                    class_overrides=class_overrides,
                    servant_overrides=servant_overrides,
                )
                servants = result.servants
                describe = _describe_with_names(result, index, load_atlas())

            context.set_servant_map(servants)
            log.info("出战从者识别完成（识别 %s）: %s", list(slots), describe)
            _report_3t_team(servants)
            return True
        except Exception:  # noqa: BLE001
            log.exception("出战从者识别失败")
            return False
