"""Custom Action：在每日任务列表里选**固定关卡**（量子本「打开宝物库之门 极级」）。

逻辑见 `agent/flow/select_fixed_quest.py`；这里只做 MaaFW Context → 句柄的适配，
以及把「AP 不足时补体力」接到 `RefillAp`（黄金果实）。

pipeline 用法（参数写 JSON 对象，不要写字符串——见 agent/custom/params.py）：
    "action": {
      "type": "Custom",
      "param": {
        "custom_action": "select_fixed_quest",
        "custom_action_param": {
          "keywords": ["宝物库", "极级"],
          "ap_cost": 40,
          "task_key": "量子本-调度"
        }
      }
    }

可选 `task_key`：该任务的**单独指定助战**（任务页右侧栏 / config/task_support.json）。
选关成功前读出来写进任务级提示，紧随其后的 `select_support` 会取走并插到
候选链最前；没配/留空则回退到「设置 → 助战选择」的全局助战。
"""

from __future__ import annotations

from maa.context import Context
from maa.custom_action import CustomAction

from agent.custom import context
from agent.custom.params import parse_param
from agent.infra.logging import get_logger

log = get_logger("select_fixed_quest")


def _task_key(argv: CustomAction.RunArg) -> str:
    """读 custom_action_param 里可选的 task_key（任务级指定助战的键）。"""
    data = parse_param(getattr(argv, "custom_action_param", None))
    raw = data.get("task_key")
    return str(raw).strip() if isinstance(raw, str) else ""


def _apply_task_support(task_key: str) -> None:
    """把该任务的「单独指定助战」写进进程级提示（留空则什么都不写=走全局）。"""
    if not task_key:
        return
    try:
        from agent.flow.task_support import TaskSupportStore  # noqa: PLC0415

        task_cfg = TaskSupportStore().load(task_key)
    except Exception as exc:  # noqa: BLE001 - 配置坏不能阻断任务
        log.warning("读取任务指定助战失败（%s），按全局助战设置继续：%s", task_key, exc)
        return
    if task_cfg.has_support():
        context.set_task_support_candidates(task_cfg.candidates())
        log.info("任务 %s 单独指定助战：%s", task_key, task_cfg.describe())
    else:
        log.info("任务 %s 未单独指定助战，使用全局助战选择", task_key)


def _params(argv: CustomAction.RunArg) -> tuple[tuple[str, ...] | None, int | None]:
    """读 custom_action_param 里的 keywords / ap_cost；缺省返回 None 用默认值。"""
    data = parse_param(getattr(argv, "custom_action_param", None))
    raw_keywords = data.get("keywords")
    keywords: tuple[str, ...] | None = None
    if isinstance(raw_keywords, (list, tuple)):
        cleaned = tuple(str(k).strip() for k in raw_keywords if str(k).strip())
        if cleaned:
            keywords = cleaned
    elif isinstance(raw_keywords, str) and raw_keywords.strip():
        keywords = (raw_keywords.strip(),)
    raw_cost = data.get("ap_cost")
    ap_cost: int | None = None
    try:
        if raw_cost is not None and int(raw_cost) > 0:
            ap_cost = int(raw_cost)
    except (TypeError, ValueError):
        ap_cost = None
    return keywords, ap_cost


class SelectFixedQuestAction(CustomAction):
    """Custom Action：按 pipeline 传入的关键词在每日任务列表里找固定关卡（刷量子本用）。"""

    def run(self, context_: Context, argv: CustomAction.RunArg):
        """页校验 → 应用任务级指定助战 → 关键词选关（AP 不足先补体力），返回是否已点击关卡。"""
        import time  # noqa: PLC0415

        try:
            from agent.flow.refill_ap import build_refill_ap  # noqa: PLC0415
            from agent.flow.select_fixed_quest import (  # noqa: PLC0415
                DEFAULT_AP_COST,
                DEFAULT_KEYWORDS,
                build_select_fixed_quest,
            )
            from agent.vision.ocr import MaaFWOcr  # noqa: PLC0415

            # 清掉上一个任务/每日任务设置残留的「指定助战」提示与专用战斗脚本，避免串用。
            context.clear_task_support_candidates()
            context.clear_battle_script()

            # 页面校验：不在每日任务列表就不往下干（节点 on_error → 页面回退 接手）。
            from agent.custom.page_gate import enter_page  # noqa: PLC0415
            from agent.flow.page_gate import EXPECT_DAILY  # noqa: PLC0415

            gate = enter_page(context_, argv, EXPECT_DAILY, logger=log)
            if gate is not None:
                return gate

            # 该任务的单独指定助战（留空则走全局「助战选择」）。
            _apply_task_support(_task_key(argv))

            screencap, click = context.controller_adapters(context_)
            library = context.get_templates()
            swipe = context.swipe_adapter(context_)

            def ocr(frame, roi):
                """把 MaaFW OCR 绑到指定帧上再读 ROI（每帧新建一个绑帧 OCR 实例）。"""
                # MaaFWOcr 必须绑定当前帧；不绑帧会静默返回空串（ADR-018）。
                return MaaFWOcr(context_).with_frame(frame).items(roi)

            keywords, ap_cost = _params(argv)
            refill = build_refill_ap(screencap, click, library, ocr)
            nav = build_select_fixed_quest(
                screencap,
                click,
                library,
                ocr,
                keywords=keywords or DEFAULT_KEYWORDS,
                ap_cost=ap_cost or DEFAULT_AP_COST,
                refill=refill.run,
                swipe=swipe,
                sleep=time.sleep,
            )
            result = nav.run()
            for line in result.trace:
                log.info("固定关卡 %s", line)
            if result.ok:
                log.info("已选固定关卡 %s @ %s（AP=%s）", result.reason, result.point, result.ap)
                return True
            log.warning("固定关卡选择失败：%s", result.reason)
            return False
        except Exception:  # noqa: BLE001
            log.exception("固定关卡选择异常")
            return False