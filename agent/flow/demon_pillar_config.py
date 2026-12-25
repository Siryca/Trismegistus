"""终章 2.0「魔神柱战」任务设置：运行次数（1~99 或无限）与 AP 不足时自动吃的果实。

魔神柱战无全局任务级助战（沿用「设置 → 助战选择」全局助战或任务页「魔神柱战 ·
指定助战」），AP 不足 40 时使用这里配置的果实自动补体力（默认黄金果实）。

运行次数由客户端 / CLI 在任务外层展开：每轮都是完整的一遍归位 → 终章入口 →
Lostbelt-No.3 → 选 δ → 助战 → 战斗 → 结算；运行次数 > 1 时非最终轮会在胜利后
的连续作战弹窗选择「连续出击」，下一轮直接从助战选择页继续（AP 不足时则关闭
弹窗回首页，由下一轮选关自动吃果实）。

勾选 ``infinite`` 后不展开有限队列项，而是队列里保留一条「（无限次）」项，
由 TaskWorker / headless 循环执行同一轮流程，直到用户手动停止或任务失败；
每轮胜利后都会选择「连续出击」，AP 不足时仍走自动吃果实/失败退出逻辑。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from agent.flow.daily_config import (
    DEFAULT_FRUIT,
    DEFAULT_RUNS,
    RUNS_MAX,
    RUNS_MIN,
    normalize_fruit,
    normalize_runs,
)
from agent.infra.fileio import atomic_write_json
from agent.infra.paths import paths as get_paths

#: 「魔神柱战」在 interface.json / pipeline 里的任务入口节点名。
TASK_ENTRY = "魔神柱-调度"
SCHEMA_VERSION = 1
#: 无限次数队列项的标签后缀。TaskWorker 靠它识别「这一项要无限循环」，
#: 软停后拼回剩余队列时也靠它保留无限语义。
INFINITE_QUEUE_SUFFIX = "（无限次）"


def _normalize_infinite(value: Any) -> bool:
    """把配置里的无限开关归一为 bool（兼容 JSON 里的字符串写法）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return False


@dataclass(frozen=True)
class DemonPillarConfig:
    """魔神柱战任务设置：运行次数 1~99 或无限 + AP 不足时自动吃的果实。"""

    runs: int = DEFAULT_RUNS
    fruit: str = DEFAULT_FRUIT
    infinite: bool = False
    schema_version: int = SCHEMA_VERSION

    def normalized(self) -> "DemonPillarConfig":
        return DemonPillarConfig(
            runs=normalize_runs(self.runs),
            fruit=normalize_fruit(self.fruit),
            infinite=_normalize_infinite(self.infinite),
            schema_version=SCHEMA_VERSION,
        )

    def describe(self) -> str:
        cfg = self.normalized()
        if cfg.infinite:
            return (
                "马亚尔·永恒 追忆战 δ · 运行 无限次（手动停止；"
                f"AP 不足自动吃{cfg.fruit}）"
            )
        return (
            f"马亚尔·永恒 追忆战 δ · 运行 {cfg.runs} 次"
            f"（AP 不足自动吃{cfg.fruit}）"
        )


class DemonPillarConfigStore:
    """读写 ``config/demon_pillar.json``；文件不存在/损坏时回落默认 1 次。"""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or (get_paths().config / "demon_pillar.json")

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> DemonPillarConfig:
        if not self._path.exists():
            return DemonPillarConfig()
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return DemonPillarConfig()
        if not isinstance(raw, dict):
            return DemonPillarConfig()
        return DemonPillarConfig(
            runs=raw.get("runs", DEFAULT_RUNS),
            fruit=raw.get("fruit", DEFAULT_FRUIT) or DEFAULT_FRUIT,
            infinite=raw.get("infinite", False),
        ).normalized()

    def save(self, config: DemonPillarConfig) -> None:
        config = config.normalized()
        atomic_write_json(self._path, asdict(config))

    def set(self, config: DemonPillarConfig) -> DemonPillarConfig:
        self.save(config)
        return config.normalized()


def runs_for_entry(entry: str, store: DemonPillarConfigStore | None = None) -> int:
    """该入口的运行次数：仅魔神柱任务读配置，其它入口恒为 1。"""
    if str(entry or "").strip() != TASK_ENTRY:
        return DEFAULT_RUNS
    try:
        cfg = (store or DemonPillarConfigStore()).load()
    except Exception:  # noqa: BLE001 - 配置读取失败不阻断任务
        return DEFAULT_RUNS
    return normalize_runs(cfg.runs)


def is_infinite_for_entry(
    entry: str, store: DemonPillarConfigStore | None = None
) -> bool:
    """该入口是否设置为无限运行；仅魔神柱任务读配置，其它入口恒为 False。"""
    if str(entry or "").strip() != TASK_ENTRY:
        return False
    try:
        cfg = (store or DemonPillarConfigStore()).load()
    except Exception:  # noqa: BLE001 - 配置读取失败回退有限次数
        return False
    return bool(cfg.normalized().infinite)


def is_infinite_queue_label(label: str, entry: str) -> bool:
    """判断队列项是否为魔神柱无限运行项（标签以「（无限次）」结尾）。"""
    return (
        str(entry or "").strip() == TASK_ENTRY
        and str(label or "").endswith(INFINITE_QUEUE_SUFFIX)
    )


__all__ = [
    "DEFAULT_FRUIT",
    "DEFAULT_RUNS",
    "INFINITE_QUEUE_SUFFIX",
    "RUNS_MAX",
    "RUNS_MIN",
    "SCHEMA_VERSION",
    "DemonPillarConfig",
    "DemonPillarConfigStore",
    "TASK_ENTRY",
    "is_infinite_for_entry",
    "is_infinite_queue_label",
    "runs_for_entry",
]