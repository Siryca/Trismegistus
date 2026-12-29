"""每日任务设置：副本类别 + 副本名 + 难度 + 运行次数 + 指定果实 + 指定助战。

**为什么要这个**

「每日任务」（entry `主线调度`）最早的选关逻辑是「在中级→初级→上级→超级里
挑第一个没打过的」，于是默认落在每日任务列表排在最上面的**经验本**（搜集种火）。
2026-12-18 用户要求：每日任务要能选**打哪一类副本**，还要能选**难度**。
2026-12-19 用户进一步要求：把设置收进任务页右侧栏，并新增
**副本选择（按类别筛选副本名）**、**运行次数（1~99）**、**指定果实**
（体力不足时自动吃：黄金 / 白银 / 青铜 / 赤铜果实）和**指定助战**。

实机核对（2026-12-18 / 12-19，国服每日任务页，1280×720）：

- 列表顺序固定为 经验本 → 材料本 → 量子本（每档 5 行）；
- 三类副本的难度与 AP 完全一致：初级 10 / 中级 20 / 上级 30 / 超级 40 / 极级 40；
- 标题写法：
  - 经验本：`每日替换 搜集种火<骑·剑篇> 初级`（篇名每日轮换；2026-12-19 周末
    同时开放了 <骑·剑篇> / <术·弓篇> / <暗·枪篇> / <随机篇>）；
  - 材料本：`每日替换 术之修炼场 初级`（每天只出现当天职阶的 5 档）；
  - 量子本：`打开宝物库之门 初级`。

**副本选择**：`QUEST_OPTIONS` 按类别列出可选的副本名（GUI 下拉的数据源），
每项可带标题匹配关键词（如 <骑·剑篇> → ("骑", "剑")，不要求顺序/分隔符，
避免 OCR 把「骑·剑篇」读成「剑·骑篇」时匹配失败）。每个类别都保留一个
「自动」项（空串），选它时沿用旧行为：只按类别关键字 + 难度匹配。

**材料本是每日轮换本**：每天一个职阶的修炼场。具体周几开哪个职阶还没记录，
`TRAINING_GROUND_ROTATION` 先留空（用户 2026-12-18 明确要求）。留空时材料本
自动项只按「修炼场」+ 难度匹配（当天列表里只有当天职阶的修炼场，不会点错）；
之后把「周几 → 职阶字」逐日补进表里，选关时会额外要求标题包含该职阶字做校验。

**运行次数**：`runs` 1~99，由客户端/CLI 在任务外层把「每日任务」按次数顺序
重复执行（每次都是完整的一轮：归位 → 进本 → 选关 → 助战 → 战斗 → 收尾回主界面）。

**指定果实**：`fruit` 取黄金 / 白银 / 青铜 / 赤铜果实之一，AP 不足时由
`RefillAp` 在行动力回复页按果实**名称 OCR 定位**那一行并自动补到 AP 足够。

**每日任务的指定助战**：三项可选的助战偏好——从者 / 礼装 / 好友，
三项都可以为空（空 = 按「设置 → 助战选择」的全局设置）。填了的话由
`select_daily_quest` 写进进程级提示，`select_support` 把它们插到候选链最前，
找不到仍逐级回退（去礼装 → 全局助战设置 → 客将 → 任意）。

存到用户数据目录 ``config/daily.json``，安装目录保持只读。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

from agent.infra.fileio import atomic_write_json

#: 副本类别（写成英文键，GUI 显示中文）。
CATEGORY_EXP = "exp"  # 经验本：每日替换 搜集种火
CATEGORY_CLASS = "class"  # 材料本：每日替换 X之修炼场（职阶每日轮换）
CATEGORY_QP = "qp"  # 量子本：打开宝物库之门
CATEGORY_CHOICES: tuple[str, ...] = (CATEGORY_EXP, CATEGORY_CLASS, CATEGORY_QP)
CATEGORY_SHORT_LABELS = {
    CATEGORY_EXP: "经验本",
    CATEGORY_CLASS: "材料本",
    CATEGORY_QP: "量子本",
}
CATEGORY_LABELS = {
    CATEGORY_EXP: "经验本（每日替换 搜集种火）",
    CATEGORY_CLASS: "材料本（每日替换 修炼场）",
    CATEGORY_QP: "量子本（打开宝物库之门）",
}

#: 每日任务列表里三类副本标题的固定关键字（不含难度）。
CATEGORY_KEYWORDS = {
    CATEGORY_EXP: "搜集种火",
    CATEGORY_CLASS: "修炼场",
    CATEGORY_QP: "宝物库",
}

#: 难度档位（与每日任务列表里的五档一致，顺序固定）。
DIFFICULTIES: tuple[str, ...] = ("初级", "中级", "上级", "超级", "极级")

#: 各难度 AP 消耗（2026-12-18 实机逐行核对：三类副本一致）。
AP_COST_BY_DIFFICULTY = {
    "初级": 10,
    "中级": 20,
    "上级": 30,
    "超级": 40,
    "极级": 40,
}

#: 「每日任务」在 interface.json / pipeline 里的任务入口节点名。
#: 节点名沿用历史的「主线调度」（pipeline 里 05_main.json 的入口）。
TASK_ENTRY = "主线调度"

#: 指定果实（体力不足时自动使用）。顺序与 GUI 下拉一致。
FRUIT_GOLD = "黄金果实"
FRUIT_SILVER = "白银果实"
FRUIT_BRONZE = "青铜果实"
FRUIT_COPPER = "赤铜果实"
FRUIT_CHOICES: tuple[str, ...] = (FRUIT_GOLD, FRUIT_SILVER, FRUIT_BRONZE, FRUIT_COPPER)
DEFAULT_FRUIT = FRUIT_GOLD

#: 运行次数范围（用户 2026-12-19：最低 1 次，最高 99 次）。
RUNS_MIN = 1
RUNS_MAX = 99
DEFAULT_RUNS = 1

DEFAULT_CATEGORY = CATEGORY_EXP
DEFAULT_DIFFICULTY = "中级"
SCHEMA_VERSION = 2

WEEKDAY_LABELS: tuple[str, ...] = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

#: 修炼场每日轮换表：weekday（0=周一 … 6=周日）→ 当天开放的职阶（取关卡标题里的
#: 那个字，如 "术" 对应「术之修炼场」）。
#:
#: ⚠ 暂时留空（2026-12-18 用户：具体周几开启哪个职阶还需要记录）。
#: 留空时材料本「自动」项只按「修炼场 + 难度」匹配；补全后会在关键词里追加职阶字，
#: 当列表里找不到该职阶的修炼场时直接失败，不会误打别的职阶。
TRAINING_GROUND_ROTATION: dict[int, str] = {}


@dataclass(frozen=True)
class QuestOption:
    """「副本选择」下拉里的一项。

    - ``value``：存进 ``config/daily.json`` 的 ``quest`` 字段（空串 = 自动）；
    - ``label``：GUI 下拉显示名；
    - ``keywords``：选关时追加到标题匹配关键词里的词（如「骑·剑篇」→ ("骑", "剑")）。
    """

    value: str
    label: str
    keywords: tuple[str, ...] = ()


#: 按副本类别筛选的副本名目录（GUI「副本选择」的数据源 + 选关关键词来源）。
#: - 经验本：2026-12-19 周末实机列表里同时开放的篇名；
#: - 材料本：七职阶修炼场（当天只出现当日轮换的那个职阶）；
#: - 量子本：只有「打开宝物库之门」。
QUEST_OPTIONS: dict[str, tuple[QuestOption, ...]] = {
    CATEGORY_EXP: (
        QuestOption("", "自动（当日开放）"),
        QuestOption("骑·剑篇", "搜集种火<骑·剑篇>", ("骑", "剑")),
        QuestOption("术·弓篇", "搜集种火<术·弓篇>", ("术", "弓")),
        QuestOption("暗·枪篇", "搜集种火<暗·枪篇>", ("暗", "枪")),
        QuestOption("随机篇", "搜集种火<随机篇>", ("随机",)),
    ),
    CATEGORY_CLASS: (
        QuestOption("", "自动（当日轮换）"),
        QuestOption("剑之修炼场", "剑之修炼场", ("剑",)),
        QuestOption("枪之修炼场", "枪之修炼场", ("枪",)),
        QuestOption("弓之修炼场", "弓之修炼场", ("弓",)),
        QuestOption("骑之修炼场", "骑之修炼场", ("骑",)),
        QuestOption("术之修炼场", "术之修炼场", ("术",)),
        QuestOption("杀之修炼场", "杀之修炼场", ("杀",)),
        QuestOption("狂之修炼场", "狂之修炼场", ("狂",)),
    ),
    CATEGORY_QP: (
        QuestOption("打开宝物库之门", "打开宝物库之门"),
    ),
}

#: 每个类别「副本选择」缺省值（配置里没写或写了不属于该类别的副本名时回落）。
DEFAULT_QUEST: dict[str, str] = {
    CATEGORY_EXP: "",
    CATEGORY_CLASS: "",
    CATEGORY_QP: "打开宝物库之门",
}


def normalize_category(value: str) -> str:
    return value if value in CATEGORY_CHOICES else DEFAULT_CATEGORY


def today_weekday() -> int:
    """本地日期的 weekday（0=周一 … 6=周日）。单独成函数便于测试打桩。"""
    return date.today().weekday()


def normalize_difficulty(value: str) -> str:
    return value if value in DIFFICULTIES else DEFAULT_DIFFICULTY


def normalize_fruit(value: Any) -> str:
    """指定果实；非法值回落黄金果实。"""
    text = str(value or "").strip()
    return text if text in FRUIT_CHOICES else DEFAULT_FRUIT


def normalize_runs(value: Any) -> int:
    """运行次数：夹到 [RUNS_MIN, RUNS_MAX]，非法值回落 DEFAULT_RUNS。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return DEFAULT_RUNS
    return max(RUNS_MIN, min(RUNS_MAX, number))


def normalize_bool_flag(value: Any) -> bool:
    """布尔开关归一：兼容 JSON 布尔与 "true"/"1" 字符串，非法值按 False。"""
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def quest_options(category: str) -> tuple[QuestOption, ...]:
    """该副本类别下的「副本选择」选项列表（GUI 下拉用）。"""
    return QUEST_OPTIONS[normalize_category(category)]


def normalize_quest(category: str, value: Any) -> str:
    """副本名：不属于该类别的值回落该类别缺省（自动 / 量子本唯一副本）。"""
    cat = normalize_category(category)
    text = str(value or "").strip()
    for option in QUEST_OPTIONS[cat]:
        if option.value == text:
            return option.value
    return DEFAULT_QUEST[cat]


def quest_label(category: str, value: Any) -> str:
    """副本选择的人读名称（日志 / GUI 预览）。"""
    cat = normalize_category(category)
    quest = normalize_quest(cat, value)
    for option in QUEST_OPTIONS[cat]:
        if option.value == quest:
            return option.label
    return quest or "自动"


def training_ground_class(weekday: int | None) -> str | None:
    """当天（0=周一 … 6=周日）开放的修炼场职阶；轮换表留空或未记录时返回 None。"""
    if weekday is None:
        return None
    return TRAINING_GROUND_ROTATION.get(int(weekday))


def quest_keywords(
    category: str,
    difficulty: str,
    weekday: int | None = None,
    quest: str = "",
) -> tuple[str, ...]:
    """把（副本类别, 难度, 副本名）翻译成每日任务列表 OCR 行的匹配关键词。

    - 经验本 → ("搜集种火", [副本名关键词], 难度)：<骑·剑篇> 等篇名每天变，
      选了具体篇名时追加两个职阶字（不依赖分隔符/顺序）；自动项不追加；
    - 材料本 → ("修炼场", [职阶字], 难度)：选了具体修炼场追加该职阶字；
      自动项在轮换表填了当天职阶时追加职阶字；
    - 量子本 → ("宝物库", 难度)：「打开宝物库之门 极级」。
    """
    cat = normalize_category(category)
    diff = normalize_difficulty(difficulty)
    chosen = normalize_quest(cat, quest)
    parts: list[str] = [CATEGORY_KEYWORDS[cat]]
    for option in QUEST_OPTIONS[cat]:
        if option.value == chosen:
            parts.extend(option.keywords)
            break
    if cat == CATEGORY_CLASS and chosen == "":
        class_name = training_ground_class(weekday)
        if class_name:
            parts.append(class_name)
    parts.append(diff)
    return tuple(dict.fromkeys(parts))


def ap_cost_for(difficulty: str) -> int:
    """该难度的 AP 消耗；非法难度按默认难度处理。"""
    diff = normalize_difficulty(difficulty)
    return AP_COST_BY_DIFFICULTY[diff]


def _default_path() -> Path:
    from agent.infra.paths import paths  # noqa: PLC0415

    return paths().config / "daily.json"


@dataclass
class DailyQuestConfig:
    """每日任务设置。

    - 副本类别 + 副本名 + 难度（选关）；
    - 运行次数（1~99，客户端按次数重复执行整条每日任务流程）；
    - 指定果实（AP 不足时自动使用哪一种果实补体力）；
    - 指定助战（从者 / 礼装 / 好友，均可为空；为空走全局「助战选择」）。
    """

    category: str = DEFAULT_CATEGORY
    difficulty: str = DEFAULT_DIFFICULTY
    quest: str = ""
    runs: int = DEFAULT_RUNS
    fruit: str = DEFAULT_FRUIT
    support_servant: str = ""
    support_servant_ids: tuple[str, ...] = ()
    support_ce: str = ""
    support_ce_ids: tuple[str, ...] = ()
    support_friend: str = ""
    #: 是否把本场战斗交给「智能通关」实机执行脚本（实验）：需先在「智能通关」页
    #: 生成并「设为当前战斗方案」；选关成功后写入 `smart_plan` 战斗脚本 id。
    smart_plan: bool = False
    schema_version: int = SCHEMA_VERSION

    def normalized(self) -> "DailyQuestConfig":
        raw_ids = (
            (self.support_servant_ids,)
            if isinstance(self.support_servant_ids, str)
            else (self.support_servant_ids or ())
        )
        servant_ids = tuple(
            dict.fromkeys(
                str(x).strip() for x in raw_ids if str(x).strip().isdigit()
            )
        )
        raw_ce_ids = (
            (self.support_ce_ids,)
            if isinstance(self.support_ce_ids, str)
            else (self.support_ce_ids or ())
        )
        ce_ids = tuple(
            dict.fromkeys(
                str(x).strip() for x in raw_ce_ids if str(x).strip().isdigit()
            )
        )
        category = normalize_category(self.category)
        return DailyQuestConfig(
            category=category,
            difficulty=normalize_difficulty(self.difficulty),
            quest=normalize_quest(category, self.quest),
            runs=normalize_runs(self.runs),
            fruit=normalize_fruit(self.fruit),
            support_servant=(self.support_servant or "").strip(),
            support_servant_ids=servant_ids,
            support_ce=(self.support_ce or "").strip(),
            support_ce_ids=ce_ids,
            support_friend=(self.support_friend or "").strip(),
            smart_plan=normalize_bool_flag(self.smart_plan),
            schema_version=SCHEMA_VERSION,
        )

    def keywords(self, weekday: int | None = None) -> tuple[str, ...]:
        return quest_keywords(self.category, self.difficulty, weekday, self.quest)

    def ap_cost(self) -> int:
        return ap_cost_for(self.difficulty)

    def has_support(self) -> bool:
        """是否填了任意一项「指定助战」。"""
        cfg = self.normalized()
        return bool(
            cfg.support_servant
            or cfg.support_servant_ids
            or cfg.support_ce
            or cfg.support_ce_ids
            or cfg.support_friend
        )

    def support_candidates(self) -> list[dict[str, object]]:
        """把「指定助战」展开成 select_support 的候选字典列表（保持顺序）。

        三项都可以为空：全空返回 []（走全局助战设置）。只填部分也允许：
        从者 / 好友名 / 礼装组合成一个候选；带礼装时再追加一条「去掉礼装」
        的降级候选（与任务级指定助战共用 task_support.build_support_candidates）。
        """
        from agent.flow.task_support import build_support_candidates  # noqa: PLC0415

        cfg = self.normalized()
        return build_support_candidates(
            servant=cfg.support_servant,
            servant_ids=cfg.support_servant_ids,
            ce=cfg.support_ce,
            ce_ids=cfg.support_ce_ids,
            friend=cfg.support_friend,
        )

    def describe_support(self) -> str:
        """指定助战的一段人读文本（日志 / GUI）。"""
        from agent.flow.task_support import describe_support_fields  # noqa: PLC0415

        cfg = self.normalized()
        return describe_support_fields(
            servant=cfg.support_servant,
            ce=cfg.support_ce,
            friend=cfg.support_friend,
        )

    def describe(self, weekday: int | None = None) -> str:
        """给人看的一句话（日志 / GUI 预览）。"""
        cfg = self.normalized()
        kw = "」「".join(cfg.keywords(weekday))
        label = quest_label(cfg.category, cfg.quest)
        text = (
            f"{CATEGORY_SHORT_LABELS[cfg.category]}（{label}） · {cfg.difficulty}"
            f"（匹配含「{kw}」的行，AP {cfg.ap_cost()}；运行 {cfg.runs} 次；"
            f"AP 不足吃{cfg.fruit}）"
        )
        if cfg.smart_plan:
            text += "；战斗：智能通关（实验）"
        if cfg.category == CATEGORY_CLASS and cfg.quest == "":
            class_name = training_ground_class(weekday)
            if class_name:
                text += f"；今日修炼场职阶：{class_name}"
            else:
                text += "；修炼场职阶轮换表暂留空，不限定职阶"
        return text


class DailyQuestConfigStore:
    """读写 ``config/daily.json``；文件不存在时使用默认值（经验本 · 中级 · 1 次 · 黄金果实）。"""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or _default_path()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> DailyQuestConfig:
        if not self._path.exists():
            return DailyQuestConfig()
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return DailyQuestConfig()
        if not isinstance(raw, dict):
            return DailyQuestConfig()

        def _ids(key: str) -> tuple[str, ...]:
            value = raw.get(key) or ()
            if isinstance(value, str):
                value = (value,)
            try:
                return tuple(str(x) for x in value if str(x).strip())
            except TypeError:
                return ()

        return DailyQuestConfig(
            category=str(raw.get("category", DEFAULT_CATEGORY) or DEFAULT_CATEGORY),
            difficulty=str(raw.get("difficulty", DEFAULT_DIFFICULTY) or DEFAULT_DIFFICULTY),
            quest=str(raw.get("quest", "") or ""),
            runs=raw.get("runs", DEFAULT_RUNS),
            fruit=str(raw.get("fruit", DEFAULT_FRUIT) or DEFAULT_FRUIT),
            support_servant=str(raw.get("support_servant", "") or ""),
            support_servant_ids=_ids("support_servant_ids"),
            support_ce=str(raw.get("support_ce", "") or ""),
            support_ce_ids=_ids("support_ce_ids"),
            support_friend=str(raw.get("support_friend", "") or ""),
            smart_plan=normalize_bool_flag(raw.get("smart_plan", False)),
        ).normalized()

    def save(self, config: DailyQuestConfig) -> None:
        """规范化后原子写入 config/daily.json（写一半崩溃不会留下半截 JSON）。"""
        config = config.normalized()
        atomic_write_json(self._path, asdict(config))

    def set(self, config: DailyQuestConfig) -> DailyQuestConfig:
        self.save(config)
        return config.normalized()


def runs_for_entry(
    entry: str,
    store: DailyQuestConfigStore | None = None,
    demon_store: Any = None,
) -> int:
    """该任务入口的运行次数：每日任务 / 魔神柱战各读自己的配置，其它任务恒为 1。"""
    key = str(entry or "").strip()
    if key != TASK_ENTRY:
        # 终章 2.0 魔神柱任务（δ / γ）各有独立配置（运行次数 1~99）。
        try:
            from agent.flow.demon_pillar_config import (  # noqa: PLC0415
                is_demon_entry,
                runs_for_entry as demon_runs_for_entry,
            )
        except Exception:  # noqa: BLE001 - 可选模块异常不影响每日任务
            return DEFAULT_RUNS
        if is_demon_entry(key):
            return demon_runs_for_entry(key, demon_store)
        return DEFAULT_RUNS
    try:
        cfg = (store or DailyQuestConfigStore()).load()
    except Exception:  # noqa: BLE001 - 配置读取失败不能阻断任务
        return DEFAULT_RUNS
    return normalize_runs(cfg.runs)


__all__ = [
    "AP_COST_BY_DIFFICULTY",
    "CATEGORY_CHOICES",
    "CATEGORY_CLASS",
    "CATEGORY_EXP",
    "CATEGORY_KEYWORDS",
    "CATEGORY_LABELS",
    "CATEGORY_QP",
    "CATEGORY_SHORT_LABELS",
    "DEFAULT_CATEGORY",
    "DEFAULT_DIFFICULTY",
    "DEFAULT_FRUIT",
    "DEFAULT_QUEST",
    "DEFAULT_RUNS",
    "DIFFICULTIES",
    "DailyQuestConfig",
    "DailyQuestConfigStore",
    "FRUIT_BRONZE",
    "FRUIT_CHOICES",
    "FRUIT_COPPER",
    "FRUIT_GOLD",
    "FRUIT_SILVER",
    "QUEST_OPTIONS",
    "QuestOption",
    "RUNS_MAX",
    "RUNS_MIN",
    "SCHEMA_VERSION",
    "TASK_ENTRY",
    "TRAINING_GROUND_ROTATION",
    "WEEKDAY_LABELS",
    "ap_cost_for",
    "normalize_category",
    "normalize_difficulty",
    "normalize_fruit",
    "normalize_bool_flag",
    "normalize_quest",
    "normalize_runs",
    "quest_keywords",
    "quest_label",
    "quest_options",
    "runs_for_entry",
    "today_weekday",
    "training_ground_class",
]