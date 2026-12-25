"""导航类 Custom Action 的入口「页面校验」胶水（MaaFW 层）。

用法（在 select_daily_quest / select_fixed_quest / select_support 的 run() 开头）：

    blocked = enter_page(context_, argv, EXPECT_DAILY, logger=log)
    if blocked is not None:
        return blocked

返回：
    None  → 页面符合预期，继续原逻辑；
    False → 页面不符合 / 认不出 → 本动作失败 → 引擎按节点的 on_error 进「页面回退」
            （认不出是 fail-closed：会留 blocked 标记，page_recover 看到就直接
            结束任务、不自动回退）。
"""

from __future__ import annotations

from agent.custom import context
from agent.infra.logging import get_logger

log = get_logger("page_gate")


def enter_page(context_, argv, expect, *, logger=None):
    """先认页、再干活。返回 None 表示可以继续原逻辑，否则直接返回该布尔值。"""
    import time  # noqa: PLC0415

    from agent.flow.page_gate import check_page  # noqa: PLC0415

    lg = logger or log
    if context.stop_requested(context_):
        lg.info("已收到停止请求，跳过页面校验")
        return False
    try:
        screencap, _click = context.controller_adapters(context_)
        pages = context.get_pages()
    except Exception:  # noqa: BLE001 - 校验不了就不能乱点
        lg.exception("页面校验初始化失败")
        context.set_page_gate("blocked", "页面校验初始化失败")
        return False

    decision = check_page(screencap, pages, expect, sleep=time.sleep)
    for line in decision.trace:
        lg.info("页面校验 %s", line)
    if context.stop_requested(context_):
        lg.info("页面校验期间收到停止请求，放弃后续动作")
        return False
    if decision.outcome == "pass":
        context.clear_page_gate()
        lg.info("页面校验通过：%s", decision.describe())
        return None
    context.set_page_gate(decision.outcome, decision.page or decision.reason)
    lg.warning("页面校验未通过：%s", decision.describe())
    return False


__all__ = ["enter_page"]