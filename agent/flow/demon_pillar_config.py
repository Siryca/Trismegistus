"""终章 2.0「魔神柱战」任务设置：目前只有运行次数（1~99）。

魔神柱战没有任务级指定助战（沿用「设置 → 助战选择」全局助战），也不自动吃果实；
用户 2026-12-24 明确要求提供「运行次数」，因此配置存 ``config/demon_pillar.json``。

运行次数由客户端 / CLI 在任务外层展开：每轮都是完整的一遍
归位 → 终章入口 → Lostbelt-No.3 → 选 δ → 助战 → 战斗 → 结算回主界面。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from agent.flow.daily_config import DEFAULT_RUNS, RUNS_MAX, RUNS_MIN, normalize_runs
from agent.infra.fileio import atomic_write_json
from agent.infra.paths import paths as get_paths

#: 「魔神柱战」在 interface.json / pipeline 里的任务入口节点名。
TASK_ENTRY = "魔神柱-调度"
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class DemonPillarConfig:
    """魔神柱战任务设置（当前只有运行次数 1~99）。"""

    runs: int = DEFAULT_RUNS
    schema_version: int = SCHEMA_VERSION

    def normalized(self) -> "DemonPillarConfig":
        return DemonPillarConfig(
            runs=normalize_runs(self.runs),
            schema_version=SCHEMA_VERSION,
        )

    def describe(self) -> str:
        cfg = self.normalized()
        return f"马亚尔·永恒 追忆战 δ · 运行 {cfg.runs} 次（不自动吃果实）"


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
        return DemonPillarConfig(runs=raw.get("runs", DEFAULT_RUNS)).normalized()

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


__all__ = [
    "DEFAULT_RUNS",
    "RUNS_MAX",
    "RUNS_MIN",
    "SCHEMA_VERSION",
    "DemonPillarConfig",
    "DemonPillarConfigStore",
    "TASK_ENTRY",
    "runs_for_entry",
]