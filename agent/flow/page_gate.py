"""页面校验门（PageGate）：先认页、再干活；页面不对就回主界面重新来。

**背景**（2026-12-19 用户提出）：任务里的导航类 Custom Action（选关 / 助战 …）
以前默认「自己一定停在预期页面上」直接就干；用户手动点走一步、游戏卡顿，
或者延迟弹了个弹窗，就只能等到超时失败并中断任务。

这里把入口统一成一道「页面校验门」：

    1. 用统一页面识别库（`agent/vision/pages.py::PageRecognizer`）看当前画面是哪一页；
    2. **符合预期** → 继续原步骤（`pass`）；
    3. **不符合**（是别的已知页面）→ `recover`：交给 pipeline 的
       `on_error → 页面回退` 节点 → `EnsureHome` 回主界面 → 从任务起点重新走流程
       （`TASK_RESTART_NODE` 决定回到哪个节点；同一任务最多自动回退
       `DEFAULT_MAX_PAGE_RECOVER` 次，避免死循环）；
    4. **认不出**：画面在动（转场 / 加载）→ 等一会再看；画面静止还认不出 →
       `blocked`：**fail-closed**，不点也不自动回退，直接失败交人工。

本模块只放「判定」与「映射」这类纯逻辑（可离线单测）；MaaFW 的
`override_next` / 计数器 / on_error 接线在 `agent/custom/page_gate.py` 与
`agent/custom/page_recover.py`。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from agent.infra.imaging import FRAME_DIFF_THRESHOLD, mean_abs_diff

# ---- 各导航步骤「预期页面」集（PageRecognizer 的规范页面名）----

#: 每日任务列表（选关动作 `select_daily_quest` / `select_fixed_quest` 的前提）
EXPECT_DAILY = frozenset({"daily"})
#: 助战选择页（`select_support` 的前提）
EXPECT_SUPPORT = frozenset({"support_select"})
#: 编队确认页（`identify_formation` 的前提）
EXPECT_FORMATION = frozenset({"formation", "formation_edit"})

#: 任务入口（pipeline 的 entry 节点名）→ 回退后从哪个节点重新开始。
#: 这些节点都是各任务链路的「回主界面（ensure_home）→ 重新进本」起点。
TASK_RESTART_NODE: dict[str, str] = {
    "主线调度": "主线-确保主界面",
    "量子本-调度": "量子本-归位",
    "魔神柱-调度": "魔神柱-归位",
    "魔神柱γ-调度": "魔神柱γ-归位",
    "魔神柱β-调度": "魔神柱β-归位",
    "日常调度": "日常-归位",
    "体力合成": "体力合成-归位",
    "启动游戏": "启动游戏-归位",
}

#: 同一个任务一次运行里，最多自动回退重来的次数（防死循环）
DEFAULT_MAX_PAGE_RECOVER = 2

#: 帧差阈值（平均绝对差，0~255）：≥ 认为画面仍在动（转场 / 加载 / 动画）。
#: 数值来自 `agent.infra.imaging.FRAME_DIFF_THRESHOLD`（全项目唯一一份）；
#: 保留旧名字导出，`goto_daily` 与历史测试还在用它。
FRAME_DIFF_MOVING = FRAME_DIFF_THRESHOLD

#: 认不出页面时最多等多久 / 轮询间隔
DEFAULT_WAIT_S = 6.0
DEFAULT_POLL_S = 0.8


@dataclass
class GateDecision:
    """一次页面校验的结论。"""

    ok: bool
    outcome: str  # "pass" | "recover" | "blocked"
    page: str | None = None
    expect: frozenset[str] = frozenset()
    reason: str = ""
    trace: list[str] = field(default_factory=list)

    def describe(self) -> str:
        expect_text = "/".join(sorted(self.expect)) or "-"
        if self.outcome == "pass":
            return f"页面符合预期（{self.page} ∈ {expect_text}）"
        if self.outcome == "recover":
            return f"当前页面 {self.page} 不在预期 {expect_text}"
        return f"画面未识别（预期 {expect_text}）：{self.reason or 'fail-closed'}"


def check_page(
    screencap: Callable[[], Any],
    recognizer: Any,
    expect: Iterable[str],
    *,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
    wait_s: float = DEFAULT_WAIT_S,
    poll_s: float = DEFAULT_POLL_S,
    moving_threshold: float = FRAME_DIFF_MOVING,
) -> GateDecision:
    """识别当前画面并按 expect 判定：pass / recover / blocked。

    - 命中 expect → pass
    - 命中其它已知页面 → recover（页面不对，交给上层回主界面重来）
    - 认不出：画面在动（转场/加载）→ 在 wait_s 内继续等；静止认不出 → blocked
    """
    wanted = frozenset(expect)
    sleep_fn = sleep or (lambda _s: None)
    clock_fn = clock or time.monotonic
    deadline = clock_fn() + max(0.0, float(wait_s))

    trace: list[str] = []
    prev = None
    moved = False
    polls = 0
    while True:
        frame = screencap()
        if frame is None:
            return GateDecision(
                False, "blocked", None, wanted, "截图失败（设备可能断开）", trace
            )
        result = recognizer.recognize(frame)
        polls += 1
        if result.page is None:
            if prev is not None and mean_abs_diff(prev, frame) >= moving_threshold:
                moved = True
            prev = frame
            trace.append(
                f"第{polls}帧认不出页面（{'画面在动，等待' if moved else '画面静止'}）"
            )
            if clock_fn() >= deadline:
                break
            if not moved and polls >= 2:
                # 连续两帧静止且认不出 → 不空等，直接 fail-closed
                break
            sleep_fn(poll_s)
            continue
        if result.in_pages(wanted):
            return GateDecision(True, "pass", result.page, wanted, result.describe(), trace)
        # 已知页面但不在预期里 → recover
        return GateDecision(False, "recover", result.page, wanted, result.describe(), trace)

    return GateDecision(
        False,
        "blocked",
        None,
        wanted,
        "画面认不出（fail-closed，不点击）",
        trace,
    )


# ---- 任务入口 / 回退目标 ----

def task_entry_of(argv: Any) -> str:
    """从 MaaFW CustomAction.RunArg 里读当前任务入口节点名。"""
    detail = getattr(argv, "task_detail", None)
    entry = getattr(detail, "entry", "") if detail is not None else ""
    return str(entry or "").strip()


def restart_node_for(entry: str) -> str:
    """任务入口 → 回退后重新开始的节点名；未登记的任务返回空串。"""
    return TASK_RESTART_NODE.get(str(entry or "").strip(), "")


__all__ = [
    "DEFAULT_MAX_PAGE_RECOVER",
    "DEFAULT_POLL_S",
    "DEFAULT_WAIT_S",
    "EXPECT_DAILY",
    "EXPECT_FORMATION",
    "EXPECT_SUPPORT",
    "FRAME_DIFF_MOVING",
    "GateDecision",
    "TASK_RESTART_NODE",
    "check_page",
    "mean_abs_diff",
    "restart_node_for",
    "task_entry_of",
]