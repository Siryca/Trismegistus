"""Custom Action：在魔神柱关卡面板里选择目标关卡「马亚尔·永恒 追忆战 δ」。

列表顺序 / 难度符号可能变化（2026-12-26 顶部新增「追忆战 5 / ε」，δ 不再是最上方
一行）：逻辑在 ``agent/flow/demon_pillar.py::SelectDemonQuest``，对每个可见行
标题尾部做 OCR 判定难度（δ 直接命中，或按 5→ε→δ / γ 的上一行推断），无法确定
时向上滚动列表查找，仍无法确定就 fail-closed 不点，避免误进其它难度。

选关成功后还会写入两项进程级提示（紧随其后的助战/战斗节点消费）：

1. **任务级指定助战**：读 ``config/task_support.json`` 里本任务（entry
   ``魔神柱-调度``）的从者/礼装/好友（三项均可留空）→ 写入候选提示；留空时
   走「设置 → 助战选择」的全局助战。
2. **固定打法脚本名**（``demon_pillar``）：``auto_battle`` 取走后启用
   ``agent/battle/demon_pillar_script.py`` 的两回合固定技能链与配卡规则。

pipeline 用法::

    "action": {
      "type": "Custom",
      "param": {"custom_action": "select_demon_quest"}
    }
"""

from __future__ import annotations

from maa.context import Context
from maa.custom_action import CustomAction

from agent.custom import context
from agent.infra.logging import get_logger

log = get_logger("select_demon_quest")


def apply_demon_task_support() -> None:
    """把「魔神柱战 · 指定助战」写进进程级提示；留空则走全局助战设置。"""
    from agent.flow.task_support import TASK_DEMON_ENTRY, TaskSupportStore  # noqa: PLC0415

    try:
        task_cfg = TaskSupportStore().load(TASK_DEMON_ENTRY)
    except Exception as exc:  # noqa: BLE001 - 配置坏不能阻断任务
        log.warning("读取魔神柱战指定助战失败，按全局助战继续：%s", exc)
        return
    if task_cfg.has_support():
        context.set_task_support_candidates(task_cfg.candidates())
        log.info("魔神柱战单独指定助战：%s", task_cfg.describe())
    else:
        log.info("魔神柱战未单独指定助战，使用全局助战选择")


# 兼容旧私有名
_apply_task_support = apply_demon_task_support


class SelectDemonQuestAction(CustomAction):
    """MaaFW 胶水：OCR 右侧面板 → 定位 δ 难度行 → 点击进入助战选择。"""

    def run(self, context_: Context, argv: CustomAction.RunArg):
        """选关并点击；成功返回 True，由 pipeline 接到助战/编队/战斗流程。"""
        import time  # noqa: PLC0415

        try:
            from agent.battle.demon_pillar_script import BATTLE_SCRIPT_DEMON_PILLAR  # noqa: PLC0415
            from agent.flow.demon_pillar import (  # noqa: PLC0415
                TARGET_AP_COST,
                build_select_demon_quest,
            )
            from agent.flow.demon_pillar_config import DemonPillarConfigStore  # noqa: PLC0415
            from agent.vision.ocr import MaaFWOcr  # noqa: PLC0415

            # 清掉上一次任务残留的「指定助战」提示与战斗脚本（只有本次选关
            # 成功后才重新写入，失败时不把状态带给下一个任务）。
            context.clear_task_support_candidates()
            context.clear_battle_script()

            cfg = DemonPillarConfigStore().load()
            log.info("魔神柱战设置：%s", cfg.describe())

            screencap, click = context.controller_adapters(context_)
            ocr = MaaFWOcr(context_)

            def read_ocr(frame, roi):
                return ocr.with_frame(frame).items(roi)

            def refill_ap(required: int) -> bool:
                """AP 不足时按魔神柱设置里的指定果实补体力（懒构建，普通情况不开销）。"""
                from agent.flow.refill_ap import build_refill_ap  # noqa: PLC0415

                refill = build_refill_ap(
                    screencap,
                    click,
                    context.get_templates(),
                    read_ocr,
                    fruit=cfg.fruit,
                    swipe=context.swipe_adapter(context_),
                    sleep=time.sleep,
                )
                result = refill.refill(required)
                for line in result.trace:
                    log.info("魔神柱补体力 %s", line)
                if result.ok:
                    log.info("魔神柱补体力完成：%s", result.reason)
                else:
                    log.warning("魔神柱补体力失败：%s", result.reason)
                return result.ok

            selector = build_select_demon_quest(
                screencap,
                click,
                read_ocr,
                sleep=time.sleep,
                refill=refill_ap,
                swipe=context.swipe_adapter(context_),
            )
            result = selector.run()
            for line in result.trace:
                log.info("魔神柱选关 %s", line)
            if result.ok:
                # 任务级指定助战（留空 → 全局助战）与固定打法脚本都在选关成功
                # 后才登记，保证紧接着的 select_support / auto_battle 能取到。
                apply_demon_task_support()
                context.set_battle_script(BATTLE_SCRIPT_DEMON_PILLAR)
                log.info(
                    "已选择魔神柱目标关卡 δ @ %s；固定打法脚本已登记（AP=%s）",
                    result.click_point,
                    TARGET_AP_COST,
                )
                return True
            log.warning("魔神柱选关失败：%s", result.reason)
            return False
        except Exception:  # noqa: BLE001
            log.exception("魔神柱选关异常")
            return False