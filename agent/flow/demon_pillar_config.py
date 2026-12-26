"""终章 2.0「魔神柱战」任务设置：运行次数（1~99 或无限）与 AP 不足时自动吃的果实。

支持多个魔神柱任务（马亚尔·永恒 追忆战 δ / 旋涡·剃刀 追忆战 γ /
阔边帽·默示录 追忆战 β），每个任务按 entry 单独读写自己的配置文件（旧 δ 仍是
``config/demon_pillar.json``，γ 使用 ``config/demon_pillar_gamma.json``，β 使用
``config/demon_pillar_beta.json``），互不影响。

AP 不足时使用这里配置的果实自动补体力（默认黄金果实）。运行次数由客户端 /
CLI 在任务外层展开：每轮都是完整的一遍归位 → 终章入口 → 目标 Lostbelt →
选目标难度 → 助战 → 战斗 → 结算；运行次数 > 1 时非最终轮会在胜利后的连续作战
弹窗选择「连续出击」，若 AP 不足则点连续出击进入行动力回复页，用指定果实补
体力后直接进入下一轮助战选择页（连续战斗无队伍确认页）。

勾选 ``infinite`` 后不展开有限队列项，而是队列里保留一条「（无限次）」项，
由 TaskWorker / headless 循环执行同一轮流程，直到用户手动停止或任务失败。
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
from agent.flow.demon_tasks import (
    DEMON_ENTRIES,
    SPEC_DELTA,
    TASK_ENTRY_BETA as _TASK_ENTRY_BETA,
    TASK_ENTRY_DELTA,
    TASK_ENTRY_GAMMA as _TASK_ENTRY_GAMMA,
    is_demon_entry,
    spec_for_entry,
)
from agent.infra.fileio import atomic_write_json
from agent.infra.paths import paths as get_paths

#: 「魔神柱战」在 interface.json / pipeline 里的任务入口节点名（旧 δ 任务）。
TASK_ENTRY = TASK_ENTRY_DELTA
#: 新「魔神柱战·旋涡γ」任务入口节点名。
TASK_ENTRY_GAMMA = _TASK_ENTRY_GAMMA
#: 新「魔神柱战·阔边帽β」任务入口节点名。
TASK_ENTRY_BETA = _TASK_ENTRY_BETA
#: 所有魔神柱任务的入口节点名。
TASK_ENTRIES = DEMON_ENTRIES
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
    """魔神柱任务设置：运行次数 1~99 或无限 + AP 不足时自动吃的果实。"""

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

    def describe(self, quest_label: str | None = None) -> str:
        """人类可读的设置摘要；``quest_label`` 可覆盖默认的旧 δ 关卡名。"""
        cfg = self.normalized()
        label = str(quest_label or SPEC_DELTA.quest_label)
        if cfg.infinite:
            return (
                f"{label} · 运行 无限次（手动停止；"
                f"AP 不足自动吃{cfg.fruit}）"
            )
        return (
            f"{label} · 运行 {cfg.runs} 次"
            f"（AP 不足自动吃{cfg.fruit}）"
        )


class DemonPillarConfigStore:
    """按任务入口读写对应配置文件；文件不存在/损坏时回落默认 1 次。"""

    def __init__(self, path: Path | None = None, *, entry: str = TASK_ENTRY) -> None:
        spec = spec_for_entry(entry) or SPEC_DELTA
        self._entry = spec.entry
        self._spec = spec
        self._path = path or (get_paths().config / spec.config_filename)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def entry(self) -> str:
        """该存储对应的任务入口节点名。"""
        return self._entry

    @property
    def quest_label(self) -> str:
        """该存储对应的目标关卡短名（含难度符号）。"""
        return self._spec.quest_label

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

    def describe(self, config: DemonPillarConfig | None = None) -> str:
        """用本任务的目标关卡名描述当前配置（给 GUI/日志用）。"""
        return (config or self.load()).describe(quest_label=self._spec.quest_label)


def _store_for(entry: str, store: DemonPillarConfigStore | None) -> DemonPillarConfigStore:
    """返回该入口对应的配置存储（传入的旧 store 仅在入口一致时复用）。"""
    if store is not None and getattr(store, "entry", TASK_ENTRY) == entry:
        return store
    return DemonPillarConfigStore(entry=entry)


def runs_for_entry(entry: str, store: DemonPillarConfigStore | None = None) -> int:
    """该入口的运行次数：仅魔神柱任务读各任务自己的配置，其它入口恒为 1。"""
    key = str(entry or "").strip()
    if not is_demon_entry(key):
        return DEFAULT_RUNS
    try:
        cfg = _store_for(key, store).load()
    except Exception:  # noqa: BLE001 - 配置读取失败不阻断任务
        return DEFAULT_RUNS
    return normalize_runs(cfg.runs)


def is_infinite_for_entry(
    entry: str, store: DemonPillarConfigStore | None = None
) -> bool:
    """该入口是否设置为无限运行；仅魔神柱任务读配置，其它入口恒为 False。"""
    key = str(entry or "").strip()
    if not is_demon_entry(key):
        return False
    try:
        cfg = _store_for(key, store).load()
    except Exception:  # noqa: BLE001 - 配置读取失败回退有限次数
        return False
    return bool(cfg.normalized().infinite)


def is_infinite_queue_label(label: str, entry: str) -> bool:
    """判断队列项是否为魔神柱无限运行项（标签以「（无限次）」结尾）。"""
    return is_demon_entry(entry) and str(label or "").endswith(INFINITE_QUEUE_SUFFIX)


__all__ = [
    "DEFAULT_FRUIT",
    "DEFAULT_RUNS",
    "INFINITE_QUEUE_SUFFIX",
    "RUNS_MAX",
    "RUNS_MIN",
    "SCHEMA_VERSION",
    "DemonPillarConfig",
    "DemonPillarConfigStore",
    "TASK_ENTRIES",
    "TASK_ENTRY",
    "TASK_ENTRY_BETA",
    "TASK_ENTRY_GAMMA",
    "is_demon_entry",
    "is_infinite_for_entry",
    "is_infinite_queue_label",
    "runs_for_entry",
]