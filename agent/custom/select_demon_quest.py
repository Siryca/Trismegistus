"""Custom Action：在目标魔神柱关卡面板里选择指定难度的关卡。

目标关卡由参数 ``{"quest": "delta" | "gamma"}`` 指定（缺省 delta）：
- ``delta``：Lostbelt-No.3「马亚尔·永恒 追忆战 δ」；
- ``gamma``：Lostbelt-No.4「旋涡·剃刀 追忆战 γ」（2026-12-26 固化）。

列表顺序 / 难度符号可能变化：逻辑在 ``agent/flow/demon_pillar.py::SelectDemonQuest``，
对每个可见行标题尾部做 OCR 判定难度（δ / γ 直接命中，γ 兼容 OCR 的 ``Y``，
或按固定顺序 5→ε→δ→γ→β 从相邻行换算），可见行无法确定时按规格方向滚动列表
查找（δ 向上、γ 先向下再向上），仍无法确定就 fail-closed 不点，避免误进其它难度。

选关成功后写入两项进程级提示（紧随其后的助战/战斗节点消费）：

1. **任务级指定助战**：读 ``config/task_support.json`` 里当前任务 entry 的从者 /
   礼装 / 好友（三项均可留空）→ 写入候选提示；留空时走全局助战设置。
2. **固定打法脚本名**（``demon_pillar`` / ``demon_pillar_gamma``）：``auto_battle``
   取走后启用对应任务的固定打法脚本。
"""

from __future__ import annotations

from maa.context import Context
from maa.custom_action import CustomAction

from agent.custom import context
from agent.infra.logging import get_logger

log = get_logger("select_demon_quest")


def apply_demon_task_support(entry: str | None = None) -> None:
    """把指定魔神柱任务的「指定助战」写进进程级提示；留空则走全局助战设置。"""
    from agent.flow.demon_tasks import TASK_ENTRY_DELTA  # noqa: PLC0415
    from agent.flow.task_support import TaskSupportStore  # noqa: PLC0415

    task_entry = str(entry or TASK_ENTRY_DELTA)
    try:
        task_cfg = TaskSupportStore().load(task_entry)
    except Exception as exc:  # noqa: BLE001 - 配置坏不能阻断任务
        log.warning("读取 %s 指定助战失败，按全局助战继续：%s", task_entry, exc)
        return
    if task_cfg.has_support():
        context.set_task_support_candidates(task_cfg.candidates())
        log.info("魔神柱任务单独指定助战（%s）：%s", task_entry, task_cfg.describe())
    else:
        log.info("魔神柱任务未单独指定助战（%s），使用全局助战选择", task_entry)


# 兼容旧私有名
_apply_task_support = apply_demon_task_support


class SelectDemonQuestAction(CustomAction):
    """MaaFW 胶水：OCR 右侧面板 → 定位目标难度行 → 点击进入助战选择。"""

    def run(self, context_: Context, argv: CustomAction.RunArg):
        """选关并点击；成功返回 True，由 pipeline 接到助战/编队/战斗流程。"""
        import time  # noqa: PLC0415

        try:
            from agent.flow.demon_pillar import build_select_demon_quest  # noqa: PLC0415
            from agent.flow.demon_pillar_config import DemonPillarConfigStore  # noqa: PLC0415
            from agent.flow.demon_tasks import resolve_demon_spec  # noqa: PLC0415
            from agent.vision.ocr import MaaFWOcr  # noqa: PLC0415

            spec = resolve_demon_spec(getattr(argv, "custom_action_param", None))

            # 清掉上一次任务残留的「指定助战」提示与战斗脚本（只有本次选关
            # 成功后才重新写入，失败时不把状态带给下一个任务）。
            context.clear_task_support_candidates()
            context.clear_battle_script()

            cfg = DemonPillarConfigStore(entry=spec.entry).load()
            log.info("%s设置：%s", spec.task_name, cfg.describe(quest_label=spec.quest_label))

            screencap, click = context.controller_adapters(context_)
            ocr = MaaFWOcr(context_)

            def read_ocr(frame, roi):
                return ocr.with_frame(frame).items(roi)

            def refill_ap(required: int) -> bool:
                """AP 不足时按当前魔神柱设置里的指定果实补体力（懒构建）。"""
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
                spec=spec,
            )
            result = selector.run()
            for line in result.trace:
                log.info("魔神柱选关(%s) %s", spec.quest_label, line)
            if result.ok:
                # 任务级指定助战（留空 → 全局助战）与固定打法脚本都在选关成功
                # 后才登记，保证紧接着的 select_support / auto_battle 能取到。
                apply_demon_task_support(spec.entry)
                context.set_battle_script(spec.battle_script)
                log.info(
                    "已选择目标关卡 %s @ %s；固定打法脚本已登记（AP=%s）",
                    spec.quest_label,
                    result.click_point,
                    spec.ap_cost,
                )
                return True
            log.warning("魔神柱选关失败（%s）：%s", spec.quest_label, result.reason)
            return False
        except Exception:  # noqa: BLE001
            log.exception("魔神柱选关异常")
            return False