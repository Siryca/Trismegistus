"""智能通关 GUI 配置持久化（场景 JSON 路径 + 默认策略）。

存到用户数据目录 ``config/smart_plan.json``；不保存账号密码或设备信息。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent.infra.fileio import atomic_write_json
from agent.smart.models import STRATEGY_LABELS, SmartScenario, Strategy

SCHEMA_VERSION = 1
STRATEGY_ALL = "all"


def normalize_strategy_choice(value: Any) -> str:
    """归一策略选择：``all`` 或 Strategy 值；非法值退回 ``all``。"""
    text = str(value or "").strip().lower()
    if not text or text == STRATEGY_ALL:
        return STRATEGY_ALL
    # 兼容中文标签（最速/最稳定/…）
    for strategy, label in STRATEGY_LABELS.items():
        if text == strategy.value or text == label:
            return strategy.value
    return STRATEGY_ALL


def strategy_choices() -> tuple[str, ...]:
    """GUI 下拉选项顺序：全部 + 默认策略顺序。"""
    return (STRATEGY_ALL,) + tuple(s.value for s in (
        Strategy.FASTEST,
        Strategy.STABLE,
        Strategy.FEWEST_TURNS,
        Strategy.LOW_OPS,
        Strategy.BALANCED,
    ))


@dataclass
class SmartPlanConfig:
    """GUI 记忆的智能通关设置。"""

    scenario_path: str = ""
    strategy: str = STRATEGY_ALL

    def normalized(self) -> "SmartPlanConfig":
        return SmartPlanConfig(
            scenario_path=str(self.scenario_path or "").strip(),
            strategy=normalize_strategy_choice(self.strategy),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "scenario_path": self.scenario_path,
            "strategy": self.strategy,
        }


def _default_path() -> Path:
    from agent.infra.paths import paths as get_paths  # noqa: PLC0415

    return get_paths().config / "smart_plan.json"


class SmartPlanConfigStore:
    """读写 config/smart_plan.json（原子写入）。"""

    def __init__(self, path: Path | str | None = None) -> None:
        self._path = Path(path) if path is not None else _default_path()
        self._config = SmartPlanConfig()
        if self._path.exists():
            self.load()

    @property
    def path(self) -> Path:
        return self._path

    @property
    def config(self) -> SmartPlanConfig:
        return self._config

    @property
    def scenario_path(self) -> str:
        return self._config.scenario_path

    @property
    def strategy(self) -> str:
        return self._config.strategy

    def load(self) -> None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            self._config = SmartPlanConfig()
            return
        if not isinstance(raw, dict):
            self._config = SmartPlanConfig()
            return
        self._config = SmartPlanConfig(
            scenario_path=str(raw.get("scenario_path") or ""),
            strategy=normalize_strategy_choice(raw.get("strategy")),
        ).normalized()

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._path, self._config.to_dict())

    def update(
        self,
        *,
        scenario_path: str | None = None,
        strategy: str | None = None,
    ) -> SmartPlanConfig:
        current = self._config
        updated = SmartPlanConfig(
            scenario_path=current.scenario_path if scenario_path is None else scenario_path,
            strategy=current.strategy if strategy is None else strategy,
        ).normalized()
        self._config = updated
        self.save()
        return updated


class SmartBattleSelectionStore:
    """读写 ``config/smart_plan_selected.json``：GUI 选中的智能战斗方案。

    保存完整场景 + 策略，供 ``auto_battle`` 在消费到 ``smart_plan`` 战斗脚本 id
    时构造 :class:`SmartAdaptiveBattle`。文件损坏/非法时 load 返回 ``None``，
    不抛异常、不把坏数据带进战斗。
    """

    def __init__(self, path: Path | str | None = None) -> None:
        self._path = (
            Path(path)
            if path is not None
            else (_default_path().parent / "smart_plan_selected.json")
        )

    @property
    def path(self) -> Path:
        return self._path

    def save(
        self,
        scenario: "SmartScenario",
        strategy: Strategy,
        *,
        title: str = "",
    ) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "strategy": Strategy(strategy).value,
            "title": str(title or ""),
            "scenario": scenario.to_dict(),
        }
        atomic_write_json(self._path, payload)

    def load(self) -> tuple["SmartScenario", Strategy, str] | None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("scenario"), dict):
                return None
            scenario = SmartScenario.from_dict(raw["scenario"])
            strategy = Strategy(str(raw.get("strategy") or Strategy.BALANCED.value))
            return scenario, strategy, str(raw.get("title") or "")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return None


__all__ = [
    "SCHEMA_VERSION",
    "STRATEGY_ALL",
    "SmartBattleSelectionStore",
    "SmartPlanConfig",
    "SmartPlanConfigStore",
    "normalize_strategy_choice",
    "strategy_choices",
]