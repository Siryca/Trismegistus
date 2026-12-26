"""任务级「指定助战」：按任务 entry 单独保存的助战偏好（从者 / 礼装 / 好友）。

**为什么要有它**

设置页的「助战选择」是**全局**助战偏好，对所有任务生效；但「刷量子本」这类
固定副本任务常常想临时指定另一条助战（比如挂某好友的摩根带万华镜），又不该
改掉全局设置。所以：

- 每个任务可以在自己的任务页右侧栏单独指定助战（三项均可留空）；
- 留空 = 该任务没有单独指定，按全局「设置 → 助战选择」执行；
- 填了的话只在**该任务**里生效：任务自己的选关动作把候选写进进程级提示，
  `select_support` 取走后插到候选链最前（找不到仍逐级回退：去掉礼装 →
  全局助战设置 → 客将 → 任意）。

目前「刷量子本」（entry `量子本-调度`）和「魔神柱战」（entry `魔神柱-调度`）
的任务页助战框存这里；「每日任务」的指定助战框复用同一套控件，但保存在
``config/daily.json`` 的 support_* 字段（与副本/难度/次数/果实放在一起）。
存到用户数据目录 ``config/task_support.json``（按 entry 分键）。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from agent.flow.demon_tasks import TASK_ENTRY_BETA, TASK_ENTRY_GAMMA
from agent.infra.fileio import atomic_write_json

#: 「刷量子本」的 interface entry（任务页右侧栏的助战框绑到这个任务上）。
TASK_QP_ENTRY = "量子本-调度"
#: 「魔神柱战」（马亚尔·永恒 追忆战 δ）的 interface entry。
TASK_DEMON_ENTRY = "魔神柱-调度"
#: 「魔神柱战·旋涡γ」（旋涡·剃刀 追忆战 γ）的 interface entry。
TASK_DEMON_GAMMA_ENTRY = TASK_ENTRY_GAMMA
#: 「魔神柱战·阔边帽β」（阔边帽·默示录 追忆战 β）的 interface entry。
TASK_DEMON_BETA_ENTRY = TASK_ENTRY_BETA
#: 提供任务级助战设置框的任务（entry → 展示名）。
TASK_SUPPORT_LABELS: dict[str, str] = {
    TASK_QP_ENTRY: "刷量子本（宝物库 极级 · 固定流程）",
    TASK_DEMON_ENTRY: "魔神柱战（终章 2.0 · 马亚尔·永恒 追忆战 δ）",
    TASK_DEMON_GAMMA_ENTRY: "魔神柱战（终章 2.0 · 旋涡·剃刀 追忆战 γ）",
    TASK_DEMON_BETA_ENTRY: "魔神柱战（终章 2.0 · 阔边帽·默示录 追忆战 β）",
}
SCHEMA_VERSION = 1


def build_support_candidates(
    *,
    servant: str = "",
    servant_ids: tuple[str, ...] | list[str] = (),
    ce: str = "",
    ce_ids: tuple[str, ...] | list[str] = (),
    friend: str = "",
) -> list[dict[str, object]]:
    """把「从者 / 礼装 / 好友」三项展开成 select_support 的候选字典列表。

    三项都可以为空：全空返回 []（走全局助战设置）。只填部分也允许：
    从者 / 好友名 / 礼装组合成一个候选；带礼装时再追加一条「去掉礼装」的
    降级候选（助战页礼装缩略条识别是 fail-closed，认不出时退回只按从者/
    好友名选，和全局 SupportConfig 同一套思路）。
    """
    base: dict[str, object] = {}
    if servant:
        base["servant"] = servant
    if servant_ids:
        base["servant_ids"] = list(servant_ids)
    if friend:
        base["player"] = friend
    # 同组标记：select_support 会把同组候选一起当主目标扫完整个助战列表
    # （带礼装那条认不出来时，还能在任意一屏命中「去掉礼装」的降级版）。
    group = "指定助战"
    out: list[dict[str, object]] = []
    if ce or ce_ids:
        with_ce = dict(base)
        if ce:
            with_ce["ce"] = ce
        if ce_ids:
            with_ce["ce_ids"] = list(ce_ids)
        with_ce["group"] = group
        out.append(with_ce)
        if base:
            degraded = dict(base)
            degraded["group"] = group
            out.append(degraded)
    elif base:
        base["group"] = group
        out.append(base)
    return out


def describe_support_fields(
    *,
    servant: str = "",
    ce: str = "",
    friend: str = "",
    empty_text: str = "指定助战：未指定（按「助战选择」页的全局设置）",
) -> str:
    parts: list[str] = []
    if servant:
        parts.append(f"从者={servant}")
    if ce:
        parts.append(f"礼装={ce}")
    if friend:
        parts.append(f"好友={friend}")
    if not parts:
        return empty_text
    return "指定助战：" + "、".join(parts)


def _clean_ids(raw) -> tuple[str, ...]:
    if isinstance(raw, str):
        raw = (raw,)
    try:
        items = list(raw or ())
    except TypeError:
        return ()
    return tuple(
        dict.fromkeys(str(x).strip() for x in items if str(x).strip().isdigit())
    )


@dataclass
class TaskSupportConfig:
    """某一个任务的「单独指定助战」。三项均可为空。"""

    servant: str = ""
    servant_ids: tuple[str, ...] = ()
    ce: str = ""
    ce_ids: tuple[str, ...] = ()
    friend: str = ""

    def normalized(self) -> "TaskSupportConfig":
        return TaskSupportConfig(
            servant=(self.servant or "").strip(),
            servant_ids=_clean_ids(self.servant_ids),
            ce=(self.ce or "").strip(),
            ce_ids=_clean_ids(self.ce_ids),
            friend=(self.friend or "").strip(),
        )

    def has_support(self) -> bool:
        cfg = self.normalized()
        return bool(
            cfg.servant or cfg.servant_ids or cfg.ce or cfg.ce_ids or cfg.friend
        )

    def candidates(self) -> list[dict[str, object]]:
        cfg = self.normalized()
        return build_support_candidates(
            servant=cfg.servant,
            servant_ids=cfg.servant_ids,
            ce=cfg.ce,
            ce_ids=cfg.ce_ids,
            friend=cfg.friend,
        )

    def describe(self) -> str:
        cfg = self.normalized()
        return describe_support_fields(
            servant=cfg.servant,
            ce=cfg.ce,
            friend=cfg.friend,
            empty_text="未单独指定（使用「设置 → 助战选择」的全局助战）",
        )


def _default_path() -> Path:
    from agent.infra.paths import paths  # noqa: PLC0415

    return paths().config / "task_support.json"


class TaskSupportStore:
    """读写 ``config/task_support.json``：``{"tasks": {entry: {...}}}``。"""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or _default_path()

    @property
    def path(self) -> Path:
        return self._path

    def _read_raw(self) -> dict[str, dict]:
        if not self._path.exists():
            return {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        tasks = raw.get("tasks")
        if not isinstance(tasks, dict):
            return {}
        return {str(k): v for k, v in tasks.items() if isinstance(v, dict)}

    def load_all(self) -> dict[str, TaskSupportConfig]:
        return {key: self._config_from_dict(item) for key, item in self._read_raw().items()}

    @staticmethod
    def _config_from_dict(raw: dict) -> TaskSupportConfig:
        def _ids(key: str) -> tuple[str, ...]:
            value = raw.get(key) or ()
            if isinstance(value, str):
                value = (value,)
            try:
                return tuple(str(x) for x in value if str(x).strip())
            except TypeError:
                return ()

        return TaskSupportConfig(
            servant=str(raw.get("servant", "") or ""),
            servant_ids=_ids("servant_ids"),
            ce=str(raw.get("ce", "") or ""),
            ce_ids=_ids("ce_ids"),
            friend=str(raw.get("friend", "") or ""),
        ).normalized()

    def load(self, task_key: str) -> TaskSupportConfig:
        raw = self._read_raw().get(str(task_key))
        if not raw:
            return TaskSupportConfig()
        return self._config_from_dict(raw)

    def save(self, task_key: str, config: TaskSupportConfig) -> None:
        tasks = self._read_raw()
        key = str(task_key)
        cfg = config.normalized()
        if cfg.has_support():
            tasks[key] = asdict(cfg)
        else:
            tasks.pop(key, None)
        payload = {"schema_version": SCHEMA_VERSION, "tasks": tasks}
        # 原子写：写一半崩溃不会留下半截 JSON（否则下一个任务读回空配置、误用全局助战）
        atomic_write_json(self._path, payload)

    def set(self, task_key: str, config: TaskSupportConfig) -> TaskSupportConfig:
        """保存并返回规范化后的配置（三项全空 = 删除该任务的条目）。"""
        self.save(task_key, config)
        return config.normalized()


__all__ = [
    "SCHEMA_VERSION",
    "TASK_DEMON_BETA_ENTRY",
    "TASK_DEMON_ENTRY",
    "TASK_DEMON_GAMMA_ENTRY",
    "TASK_QP_ENTRY",
    "TASK_SUPPORT_LABELS",
    "TaskSupportConfig",
    "TaskSupportStore",
    "build_support_candidates",
    "describe_support_fields",
]