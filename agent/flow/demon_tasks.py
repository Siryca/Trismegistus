"""终章 2.0 魔神柱任务的关卡规格注册表。

项目里有三个共用同一套「归位 → 进终章 → 找魔神柱晶簇 → 读面板难度 → 选关 →
助战 → 固定打法 → 收尾」流程、但目标关卡不同的任务：

- 马亚尔·永恒 追忆战 δ（Lostbelt-No.3，旧任务「魔神柱战」）；
- 旋涡·剃刀 追忆战 γ（Lostbelt-No.4，任务「魔神柱战·旋涡γ」，用户 2026-12-26 固化）；
- 阔边帽·默示录 追忆战 β（Lostbelt-No.2，该魔神柱第五个难度，任务
  「魔神柱战·阔边帽β」，用户 2026-12-26 固化；战斗沿用旋涡 γ 的三回合脚本）。

把差异集中到 :class:`DemonQuestSpec`，导航 / 选关 / 配置 / 队列 / GUI / 自定义
动作都按 spec 取参数，避免在各处散落 ``if quest == "gamma"`` 以及写死关卡名。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DemonQuestSpec:
    """一个魔神柱刷关任务的目标规格。"""

    #: 内部短名，也是 Custom Action 参数 ``{"quest": "..."}`` 的取值。
    key: str
    #: interface.json / pipeline 里的任务入口节点名。
    entry: str
    #: 任务列表里展示的短任务名。
    task_name: str
    #: 任务列表 / 日志里的完整标签。
    task_label: str
    #: 配置 / 状态文案里的关卡短名（含难度符号）。
    quest_label: str
    #: 地图上目标 Lostbelt 编号（Lostbelt-No.N）。
    lostbelt_no: int
    #: 面板行标题必须包含的关键词（全部满足）。
    title_all: tuple[str, ...]
    #: 面板行标题的可选关键词（任一满足即可；为空表示不限制）。
    title_any: tuple[str, ...]
    #: ``classify_difficulty_text`` 使用的难度类别名。
    difficulty: str
    #: 难度符号（用于日志 / 提示）。
    difficulty_symbol: str
    #: 选关成功后写入进程级上下文的战斗脚本 id。
    battle_script: str
    #: 任务级运行设置的 JSON 文件名（放在用户数据 config 目录）。
    config_filename: str
    #: 选关时目标行不在当前屏的滚动方向顺序（"down" / "up"）。
    scroll_directions: tuple[str, ...] = ("up",)
    #: 单次出击 AP 消耗。
    ap_cost: int = 40

    def title_matches(self, text: str) -> bool:
        """规范化后的 OCR 标题是否属于当前魔神柱关卡列表。"""
        normalized = "".join(str(text).split()).upper()
        if not normalized:
            return False
        if any(keyword.upper() not in normalized for keyword in self.title_all):
            return False
        if self.title_any and not any(
            keyword.upper() in normalized for keyword in self.title_any
        ):
            return False
        return True


#: 旧任务「魔神柱战」的入口节点名（保持与历史代码/配置兼容）。
TASK_ENTRY_DELTA = "魔神柱-调度"
#: 新任务「魔神柱战·旋涡γ」的入口节点名。
TASK_ENTRY_GAMMA = "魔神柱γ-调度"
#: 新任务「魔神柱战·阔边帽β」的入口节点名。
TASK_ENTRY_BETA = "魔神柱β-调度"

SPEC_DELTA = DemonQuestSpec(
    key="delta",
    entry=TASK_ENTRY_DELTA,
    task_name="魔神柱战",
    task_label="魔神柱战（终章 2.0 · 马亚尔·永恒 追忆战 δ）",
    quest_label="马亚尔·永恒 追忆战 δ",
    lostbelt_no=3,
    title_all=("马亚尔", "追忆战"),
    title_any=(),
    difficulty="delta",
    difficulty_symbol="δ",
    battle_script="demon_pillar",
    config_filename="demon_pillar.json",
    scroll_directions=("up",),
)

SPEC_GAMMA = DemonQuestSpec(
    key="gamma",
    entry=TASK_ENTRY_GAMMA,
    task_name="魔神柱战·旋涡γ",
    task_label="魔神柱战（终章 2.0 · 旋涡·剃刀 追忆战 γ）",
    quest_label="旋涡·剃刀 追忆战 γ",
    lostbelt_no=4,
    title_all=("追忆战",),
    title_any=("旋涡", "漩涡", "剃刀", "刮刀"),
    difficulty="gamma",
    difficulty_symbol="γ",
    battle_script="demon_pillar_gamma",
    config_filename="demon_pillar_gamma.json",
    scroll_directions=("down", "up"),
)

SPEC_BETA = DemonQuestSpec(
    key="beta",
    entry=TASK_ENTRY_BETA,
    task_name="魔神柱战·阔边帽β",
    task_label="魔神柱战（终章 2.0 · 阔边帽·默示录 追忆战 β）",
    quest_label="阔边帽·默示录 追忆战 β",
    lostbelt_no=2,
    title_all=("追忆战",),
    # 实机面板 OCR 会把标题拆成两段（「阔边帽」/「·默示录追忆战β」），
    # find_target_rows 会先合并同一行相邻 OCR 框再做关键词匹配；
    # 关键词兼容「阔边帽」被 OCR 误读成「国边相 / 宽边帽」等残片。
    title_any=("阔边帽", "阔边", "宽边帽", "国边", "默示录", "默示"),
    difficulty="beta",
    difficulty_symbol="β",
    # 战斗沿用旋涡 γ 的三回合脚本，但脚本 id 独立（用于按任务读取自己的
    # 果实/配置；auto_battle 会把该 id 映射到同一个 DemonPillarGammaBattle）。
    battle_script="demon_pillar_beta",
    config_filename="demon_pillar_beta.json",
    scroll_directions=("down", "up"),
)

SPECS: tuple[DemonQuestSpec, ...] = (SPEC_DELTA, SPEC_GAMMA, SPEC_BETA)
SPEC_BY_KEY: dict[str, DemonQuestSpec] = {spec.key: spec for spec in SPECS}
SPEC_BY_ENTRY: dict[str, DemonQuestSpec] = {spec.entry: spec for spec in SPECS}
DEMON_ENTRIES: tuple[str, ...] = tuple(spec.entry for spec in SPECS)


def is_demon_entry(entry: Any) -> bool:
    """任务入口是否属于任意一个魔神柱任务。"""
    return str(entry or "").strip() in SPEC_BY_ENTRY


def spec_for_entry(entry: Any) -> DemonQuestSpec | None:
    """按任务入口取规格；非魔神柱任务返回 None。"""
    return SPEC_BY_ENTRY.get(str(entry or "").strip())


def spec_for_battle_script(script_id: Any) -> DemonQuestSpec | None:
    """按战斗脚本 id 取规格（auto_battle 用来找当前任务的补体力果实设置）。"""
    key = str(script_id or "").strip()
    for spec in SPECS:
        if spec.battle_script == key:
            return spec
    return None


def resolve_demon_spec(param: Any) -> DemonQuestSpec:
    """从 Custom Action 参数解析关卡规格；未传/非法值回落旧 δ 规格。"""
    from agent.custom.params import parse_param  # noqa: PLC0415

    data = parse_param(param)
    key = str(data.get("quest") or "delta").strip().lower()
    return SPEC_BY_KEY.get(key, SPEC_DELTA)


__all__ = [
    "DEMON_ENTRIES",
    "SPECS",
    "SPEC_BY_ENTRY",
    "SPEC_BY_KEY",
    "SPEC_DELTA",
    "SPEC_GAMMA",
    "SPEC_BETA",
    "TASK_ENTRY_DELTA",
    "TASK_ENTRY_GAMMA",
    "TASK_ENTRY_BETA",
    "DemonQuestSpec",
    "is_demon_entry",
    "resolve_demon_spec",
    "spec_for_battle_script",
    "spec_for_entry",
]