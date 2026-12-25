"""Custom Action：页面回退（导航类节点的 on_error 兜底）。

链路：`<导航节点>`（选关卡 / 助战-选择 …）入口页面校验没通过 → 动作返回 False
→ MaaFW 按该节点的 `on_error` 进本节点 → 这里用 `override_next` 把本节点的
next 指到「本次任务的重来起点」（`agent/flow/page_gate.py::TASK_RESTART_NODE`，
例如 量子本-调度 → 量子本-归位，主线调度 → 主线-确保主界面）→ 返回 True →
引擎从重来起点重新跑：归位（ensure_home 回主界面）→ 确认主界面 → 重新进本。

限制：
- 同一任务一次运行最多自动回退 `max_recover`（默认 2）次，超过直接失败
  （防死循环；计数在 `agent.custom.context`，每次任务开跑前清零）；
- 页面校验结论是「认不出（blocked）」时不回退：fail-closed，直接失败交人工
  （blocked 标记由 `agent.custom.page_gate.enter_page` 写入）。
"""

from __future__ import annotations

from maa.context import Context
from maa.custom_action import CustomAction

from agent.custom import context
from agent.custom.params import parse_param
from agent.infra.logging import get_logger

log = get_logger("page_recover")


def _max_recover(argv: CustomAction.RunArg) -> int:
    """读节点参数 max_recover（非负整数）；缺省或非法时回落到 DEFAULT_MAX_PAGE_RECOVER。"""
    from agent.flow.page_gate import DEFAULT_MAX_PAGE_RECOVER  # noqa: PLC0415

    data = parse_param(getattr(argv, "custom_action_param", None))
    raw = data.get("max_recover")
    try:
        if raw is not None and int(raw) >= 0:
            return int(raw)
    except (TypeError, ValueError):
        pass
    return DEFAULT_MAX_PAGE_RECOVER


class PageRecoverAction(CustomAction):
    """页面回退：导航节点 on_error 进到这里，用 override_next 把流程改道回本次任务的重来起点。"""

    def run(self, context_: Context, argv: CustomAction.RunArg):
        """决定是否回退并改道。

        返回 True = 已把本节点 next 指到重来节点（引擎继续跑：归位 → 重新进本）；
        返回 False = 不回退（blocked 标记 / 未登记任务 / 超过回退上限 / override 失败），任务失败。
        """
        try:
            if context.stop_requested(context_):
                log.info("页面回退：已收到停止请求，不再重定向回主界面")
                return False
            from agent.flow.page_gate import (  # noqa: PLC0415
                restart_node_for,
                task_entry_of,
            )

            flag = context.take_page_gate()
            if flag and flag.get("kind") == "blocked":
                log.warning(
                    "页面回退：上一步因画面认不出而失败（%s），不自动回退，任务失败",
                    flag.get("detail", ""),
                )
                return False

            entry = task_entry_of(argv)
            restart = restart_node_for(entry)
            if not restart:
                log.error("页面回退：未登记的任务入口 %r，不知道回哪个节点重来", entry)
                return False

            max_recover = _max_recover(argv)
            count = context.bump_page_recover(entry)
            if count > max_recover:
                log.error(
                    "页面回退：任务 %s 自动回退已达上限 %d 次，停止重试",
                    entry,
                    max_recover,
                )
                return False

            node = str(getattr(argv, "node_name", "") or "")
            ok = False
            if node:
                try:
                    ok = bool(context_.override_next(node, [restart]))
                except Exception:  # noqa: BLE001
                    log.exception("页面回退：override_next 异常")
                    ok = False
            if not ok:
                log.error("页面回退：把节点「%s」的 next 指到「%s」失败", node, restart)
                return False

            log.warning(
                "页面回退：任务 %s 第 %d/%d 次回主界面重新走流程（从「%s」重新开始）",
                entry,
                count,
                max_recover,
                restart,
            )
            return True
        except Exception:  # noqa: BLE001
            log.exception("页面回退异常")
            return False


__all__ = ["PageRecoverAction"]