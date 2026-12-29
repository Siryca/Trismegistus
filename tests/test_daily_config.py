"""每日任务副本设置：副本类型（经验本/材料本/量子本）+ 难度（初级…极级）。

2026-12-18 实机核对（国服每日任务页，1280×720）：
- 列表顺序 经验本 → 材料本 → 量子本，每类 5 档；
- 难度 AP 全是 初级 10 / 中级 20 / 上级 30 / 超级 40 / 极级 40；
- 标题：`每日替换 搜集种火<剑·骑篇> 初级` / `每日替换 术之修炼场 初级` / `打开宝物库之门 初级`。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

#: 2026-12-18 每日任务页的 OCR 片段（取自实机抓帧，坐标是 1280×720 归一）。
EXP_ROWS = [
    ("每日替换 搜集种火<剑·骑篇> 初级", (781, 133, 295, 17)),
    ("每日替换 搜集种火<剑·骑篇> 中级", (780, 321, 296, 17)),
    ("每日替换 搜集种火<剑·骑篇> 上级", (778, 506, 299, 21)),
]
CLASS_ROWS = [
    ("每日替换 术之修炼场 初级", (790, 150, 290, 20)),
    ("每日替换 术之修炼场 中级", (790, 320, 290, 20)),
    ("每日替换 术之修炼场 极级", (790, 500, 290, 20)),
]
QP_ROWS = [
    ("打开宝物库之门 初级", (800, 184, 230, 24)),
    ("打开宝物库之门 极级", (800, 420, 230, 24)),
]


class TestDailyConfigStore(unittest.TestCase):
    def test_defaults(self):
        from agent.flow.daily_config import DailyQuestConfig

        cfg = DailyQuestConfig()
        self.assertEqual(cfg.category, "exp")
        self.assertEqual(cfg.difficulty, "中级")
        self.assertEqual(cfg.quest, "")
        self.assertEqual(cfg.runs, 1)
        self.assertEqual(cfg.fruit, "黄金果实")
        self.assertEqual(cfg.ap_cost(), 20)
        self.assertEqual(cfg.keywords(), ("搜集种火", "中级"))

    def test_normalized_falls_back_on_bad_values(self):
        from agent.flow.daily_config import DailyQuestConfig

        cfg = DailyQuestConfig(
            category="??", difficulty="地狱", quest="不存在", runs=0, fruit="龙鳞"
        ).normalized()
        self.assertEqual(cfg.category, "exp")
        self.assertEqual(cfg.difficulty, "中级")
        self.assertEqual(cfg.quest, "")
        self.assertEqual(cfg.runs, 1)
        self.assertEqual(cfg.fruit, "黄金果实")

    def test_runs_clamped_to_1_99(self):
        from agent.flow.daily_config import DailyQuestConfig

        self.assertEqual(DailyQuestConfig(runs=0).normalized().runs, 1)
        self.assertEqual(DailyQuestConfig(runs=-5).normalized().runs, 1)
        self.assertEqual(DailyQuestConfig(runs=99).normalized().runs, 99)
        self.assertEqual(DailyQuestConfig(runs=100).normalized().runs, 99)
        self.assertEqual(DailyQuestConfig(runs="abc").normalized().runs, 1)
        self.assertEqual(DailyQuestConfig(runs="37").normalized().runs, 37)

    def test_store_roundtrip_and_defaults(self):
        from agent.flow.daily_config import DailyQuestConfig, DailyQuestConfigStore

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "daily.json"
            store = DailyQuestConfigStore(path)
            self.assertEqual(store.load().category, "exp")
            self.assertFalse(store.load().has_support())
            saved = store.set(
                DailyQuestConfig(
                    category="class",
                    difficulty="极级",
                    quest="术之修炼场",
                    runs=5,
                    fruit="白银果实",
                    support_servant="阿尔托莉雅·卡斯特",
                    support_servant_ids=("504500",),
                    support_ce="万华镜",
                    support_ce_ids=("9400340",),
                    support_friend="我绿方块呢",
                )
            )
            self.assertEqual(saved.category, "class")
            self.assertEqual(saved.difficulty, "极级")
            self.assertEqual(saved.quest, "术之修炼场")
            self.assertEqual(saved.runs, 5)
            self.assertEqual(saved.fruit, "白银果实")
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["category"], "class")
            self.assertEqual(raw["difficulty"], "极级")
            self.assertEqual(raw["quest"], "术之修炼场")
            self.assertEqual(raw["runs"], 5)
            self.assertEqual(raw["fruit"], "白银果实")
            self.assertEqual(raw["support_friend"], "我绿方块呢")
            loaded = store.load()
            self.assertEqual(loaded.difficulty, "极级")
            self.assertEqual(loaded.quest, "术之修炼场")
            self.assertEqual(loaded.runs, 5)
            self.assertEqual(loaded.fruit, "白银果实")
            self.assertEqual(loaded.support_servant, "阿尔托莉雅·卡斯特")
            self.assertEqual(loaded.support_servant_ids, ("504500",))
            self.assertEqual(loaded.support_ce, "万华镜")
            self.assertEqual(loaded.support_ce_ids, ("9400340",))
            self.assertEqual(loaded.support_friend, "我绿方块呢")

    def test_old_config_without_new_fields_loads_defaults(self):
        """0.13 之前的 daily.json（没有 quest/runs/fruit）必须能平滑读入。"""
        from agent.flow.daily_config import DailyQuestConfigStore

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "daily.json"
            path.write_text(
                json.dumps({"category": "qp", "difficulty": "极级", "schema_version": 1}),
                encoding="utf-8",
            )
            cfg = DailyQuestConfigStore(path).load()
            self.assertEqual(cfg.category, "qp")
            self.assertEqual(cfg.difficulty, "极级")
            self.assertEqual(cfg.quest, "打开宝物库之门")
            self.assertEqual(cfg.runs, 1)
            self.assertEqual(cfg.fruit, "黄金果实")

    def test_store_corrupt_file_falls_back(self):
        from agent.flow.daily_config import DailyQuestConfigStore

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "daily.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(DailyQuestConfigStore(path).load().category, "exp")


class TestKeywords(unittest.TestCase):
    def test_categories_and_difficulties(self):
        from agent.flow.daily_config import ap_cost_for, quest_keywords

        self.assertEqual(quest_keywords("exp", "初级"), ("搜集种火", "初级"))
        self.assertEqual(quest_keywords("class", "上级"), ("修炼场", "上级"))
        self.assertEqual(quest_keywords("qp", "极级"), ("宝物库", "极级"))
        self.assertEqual(
            {d: ap_cost_for(d) for d in ("初级", "中级", "上级", "超级", "极级")},
            {"初级": 10, "中级": 20, "上级": 30, "超级": 40, "极级": 40},
        )

    def test_training_ground_rotation_is_empty_for_now(self):
        """用户 2026-12-18：周几→职阶还需要记录，暂时留空。"""
        from agent.flow import daily_config

        self.assertEqual(daily_config.TRAINING_GROUND_ROTATION, {})
        for weekday in range(7):
            self.assertIsNone(daily_config.training_ground_class(weekday))
            self.assertEqual(
                daily_config.quest_keywords("class", "初级", weekday),
                ("修炼场", "初级"),
            )

    def test_filled_rotation_adds_class_keyword(self):
        from agent.flow import daily_config

        with mock.patch.dict(daily_config.TRAINING_GROUND_ROTATION, {4: "术"}, clear=True):
            self.assertEqual(
                daily_config.quest_keywords("class", "初级", weekday=4),
                ("修炼场", "术", "初级"),
            )
            # 未记录的 weekday 仍只按「修炼场」+ 难度
            self.assertEqual(
                daily_config.quest_keywords("class", "初级", weekday=0),
                ("修炼场", "初级"),
            )
            # 其它类别不受轮换表影响
            self.assertEqual(
                daily_config.quest_keywords("exp", "初级", weekday=4),
                ("搜集种火", "初级"),
            )

    def test_describe_mentions_empty_rotation(self):
        from agent.flow.daily_config import DailyQuestConfig

        text = DailyQuestConfig(category="class", difficulty="超级").describe(weekday=4)
        self.assertIn("材料本", text)
        self.assertIn("超级", text)
        self.assertIn("留空", text)


class TestQuestCatalog(unittest.TestCase):
    """副本选择：按副本类别筛选副本名，并把副本名翻译成匹配关键词。"""

    def test_options_are_filtered_by_category(self):
        from agent.flow.daily_config import quest_options

        exp = [o.value for o in quest_options("exp")]
        self.assertEqual(exp, ["", "骑·剑篇", "术·弓篇", "暗·枪篇", "随机篇"])
        cls = [o.value for o in quest_options("class")]
        self.assertEqual(
            cls,
            ["", "剑之修炼场", "枪之修炼场", "弓之修炼场", "骑之修炼场", "术之修炼场", "杀之修炼场", "狂之修炼场"],
        )
        qp = [o.value for o in quest_options("qp")]
        self.assertEqual(qp, ["打开宝物库之门"])
        # 每个选项都有非空显示名
        for category in ("exp", "class", "qp"):
            for option in quest_options(category):
                self.assertTrue(option.label)

    def test_normalize_quest_falls_back_within_category(self):
        from agent.flow import daily_config as dc

        self.assertEqual(dc.normalize_quest("exp", "骑·剑篇"), "骑·剑篇")
        self.assertEqual(dc.normalize_quest("exp", "术之修炼场"), "")
        self.assertEqual(dc.normalize_quest("class", "术之修炼场"), "术之修炼场")
        self.assertEqual(dc.normalize_quest("class", "骑·剑篇"), "")
        self.assertEqual(dc.normalize_quest("qp", ""), "打开宝物库之门")
        self.assertEqual(dc.normalize_quest("qp", "随机篇"), "打开宝物库之门")

    def test_quest_keywords_append_selected_quest(self):
        from agent.flow.daily_config import quest_keywords

        # 选具体篇名：追加两个职阶字（不依赖 <骑·剑篇> / <剑·骑篇> 的写法与顺序）
        self.assertEqual(
            quest_keywords("exp", "中级", quest="骑·剑篇"),
            ("搜集种火", "骑", "剑", "中级"),
        )
        self.assertEqual(
            quest_keywords("exp", "中级", quest="随机篇"),
            ("搜集种火", "随机", "中级"),
        )
        # 自动项不追加篇名
        self.assertEqual(quest_keywords("exp", "中级", quest=""), ("搜集种火", "中级"))
        # 材料本选具体职阶：追加职阶字；自动项才看轮换表
        self.assertEqual(
            quest_keywords("class", "初级", weekday=4, quest="术之修炼场"),
            ("修炼场", "术", "初级"),
        )
        self.assertEqual(
            quest_keywords("class", "初级", weekday=4, quest=""),
            ("修炼场", "初级"),
        )
        self.assertEqual(
            quest_keywords("qp", "极级", quest="打开宝物库之门"),
            ("宝物库", "极级"),
        )

    def test_selected_quest_filters_real_rows(self):
        from agent.flow.daily_config import quest_keywords
        from agent.flow.select_fixed_quest import find_quest

        # EXP_ROWS 是「剑·骑篇」写法；选「骑·剑篇」靠两个字都含命中
        hit = find_quest(EXP_ROWS, quest_keywords("exp", "中级", quest="骑·剑篇"))
        self.assertIsNotNone(hit)
        self.assertIn("搜集种火", hit.text)
        # 选别的篇名不应误打「剑·骑篇」
        self.assertIsNone(find_quest(EXP_ROWS, quest_keywords("exp", "中级", quest="术·弓篇")))
        self.assertIsNone(find_quest(EXP_ROWS, quest_keywords("exp", "中级", quest="随机篇")))
        # 材料本选错职阶就找不到（不会误打 术之修炼场）
        self.assertIsNone(find_quest(CLASS_ROWS, quest_keywords("class", "初级", quest="剑之修炼场")))
        hit = find_quest(CLASS_ROWS, quest_keywords("class", "初级", quest="术之修炼场"))
        self.assertIsNotNone(hit)
        self.assertIn("术之修炼场", hit.text)

    def test_describe_mentions_quest_runs_and_fruit(self):
        from agent.flow.daily_config import DailyQuestConfig

        text = DailyQuestConfig(
            category="exp", quest="骑·剑篇", difficulty="中级", runs=3, fruit="白银果实"
        ).describe(weekday=5)
        self.assertIn("搜集种火<骑·剑篇>", text)
        self.assertIn("运行 3 次", text)
        self.assertIn("白银果实", text)

    def test_runs_for_entry_only_reads_daily_task(self):
        import tempfile

        from agent.flow.daily_config import (
            DailyQuestConfig,
            DailyQuestConfigStore,
            TASK_ENTRY,
            runs_for_entry,
        )

        with tempfile.TemporaryDirectory() as tmp:
            store = DailyQuestConfigStore(Path(tmp) / "daily.json")
            store.set(DailyQuestConfig(runs=12))
            self.assertEqual(runs_for_entry(TASK_ENTRY, store), 12)
            self.assertEqual(runs_for_entry("量子本-调度", store), 1)
            self.assertEqual(runs_for_entry("", store), 1)


class TestFindQuestWithDailyRows(unittest.TestCase):
    def test_exp_class_qp_rows_matched_by_configured_keywords(self):
        from agent.flow.daily_config import quest_keywords
        from agent.flow.select_fixed_quest import find_quest

        items = EXP_ROWS + CLASS_ROWS + QP_ROWS
        hit = find_quest(items, quest_keywords("exp", "上级"))
        self.assertIsNotNone(hit)
        self.assertIn("搜集种火", hit.text)
        hit = find_quest(items, quest_keywords("class", "中级"))
        self.assertIsNotNone(hit)
        self.assertIn("修炼场", hit.text)
        hit = find_quest(items, quest_keywords("qp", "极级"))
        self.assertIsNotNone(hit)
        self.assertEqual(hit.text, "打开宝物库之门 极级")

    def test_difficulty_must_match(self):
        from agent.flow.daily_config import quest_keywords
        from agent.flow.select_fixed_quest import find_quest

        self.assertIsNone(find_quest(CLASS_ROWS, quest_keywords("class", "超级")))
        self.assertIsNone(find_quest(EXP_ROWS, quest_keywords("exp", "极级")))

    def test_split_line_joins_adjacent_segments(self):
        from agent.flow.daily_config import quest_keywords
        from agent.flow.select_fixed_quest import find_quest

        items = [
            ("每日替换 术之修炼场", (800, 184, 200, 24)),
            ("初级", (1010, 190, 40, 20)),
        ]
        hit = find_quest(items, quest_keywords("class", "初级"))
        self.assertIsNotNone(hit)
        self.assertIn("修炼场", hit.text)

    def test_rotation_class_filters_wrong_class(self):
        from agent.flow import daily_config
        from agent.flow.select_fixed_quest import find_quest

        with mock.patch.dict(daily_config.TRAINING_GROUND_ROTATION, {4: "剑"}, clear=True):
            keywords = daily_config.quest_keywords("class", "初级", weekday=4)
            self.assertEqual(keywords, ("修炼场", "剑", "初级"))
            self.assertIsNone(find_quest(CLASS_ROWS, keywords))


class TestSupportCandidates(unittest.TestCase):
    """每日任务的「指定助战」：从者 / 礼装 / 好友，三项均可为空。"""

    def test_all_empty_returns_no_candidates(self):
        from agent.flow.daily_config import DailyQuestConfig

        cfg = DailyQuestConfig()
        self.assertFalse(cfg.has_support())
        self.assertEqual(cfg.support_candidates(), [])
        self.assertIn("未指定", cfg.describe_support())

    def test_any_single_field_is_allowed(self):
        from agent.flow.daily_config import DailyQuestConfig

        g = {"group": "指定助战"}
        cfg = DailyQuestConfig(support_servant="摩根")
        self.assertEqual(cfg.support_candidates(), [{"servant": "摩根", **g}])

        cfg = DailyQuestConfig(support_friend="伊兰迪斯")
        self.assertEqual(cfg.support_candidates(), [{"player": "伊兰迪斯", **g}])

        cfg = DailyQuestConfig(support_ce="万华镜")
        self.assertEqual(cfg.support_candidates(), [{"ce": "万华镜", **g}])

    def test_servant_ce_friend_builds_chain_without_ce_fallback(self):
        from agent.flow.daily_config import DailyQuestConfig

        g = {"group": "指定助战"}
        cfg = DailyQuestConfig(
            support_servant="阿尔托莉雅·卡斯特",
            support_servant_ids=("504500",),
            support_ce="万华镜",
            support_ce_ids=("9400340",),
            support_friend="我绿方块呢",
        )
        self.assertTrue(cfg.has_support())
        self.assertEqual(
            cfg.support_candidates(),
            [
                {
                    "servant": "阿尔托莉雅·卡斯特",
                    "servant_ids": ["504500"],
                    "player": "我绿方块呢",
                    "ce": "万华镜",
                    "ce_ids": ["9400340"],
                    **g,
                },
                {
                    "servant": "阿尔托莉雅·卡斯特",
                    "servant_ids": ["504500"],
                    "player": "我绿方块呢",
                    **g,
                },
            ],
        )
        self.assertIn("从者=阿尔托莉雅·卡斯特", cfg.describe_support())
        self.assertIn("礼装=万华镜", cfg.describe_support())
        self.assertIn("好友=我绿方块呢", cfg.describe_support())

    def test_ce_only_has_no_empty_fallback(self):
        from agent.flow.daily_config import DailyQuestConfig

        cfg = DailyQuestConfig(support_ce="万华镜", support_ce_ids=("9400340",))
        self.assertEqual(
            cfg.support_candidates(),
            [{"ce": "万华镜", "ce_ids": ["9400340"], "group": "指定助战"}],
        )

    def test_normalized_strips_bad_ids(self):
        from agent.flow.daily_config import DailyQuestConfig

        cfg = DailyQuestConfig(
            support_servant=" 摩根 ",
            support_servant_ids=("abc", " 100 ", ""),
            support_ce="  ",
            support_ce_ids=(" 9400340 ",),
            support_friend=" 玩家 ",
        ).normalized()
        self.assertEqual(cfg.support_servant, "摩根")
        self.assertEqual(cfg.support_servant_ids, ("100",))
        self.assertEqual(cfg.support_ce, "")
        self.assertEqual(cfg.support_ce_ids, ("9400340",))
        self.assertEqual(cfg.support_friend, "玩家")

    def test_daily_candidates_prepend_in_select_support_merge(self):
        from agent.custom.select_support import _merge_candidates
        from agent.flow.support_select import SupportCandidate

        merged = _merge_candidates(
            [{"servant": "摩根", "player": "伊兰迪斯"}],
            [SupportCandidate(class_name="Caster")],
        )
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0].servant, "摩根")
        self.assertEqual(merged[0].player, "伊兰迪斯")
        self.assertEqual(merged[1].class_name, "Caster")


class TestDailySupportHint(unittest.TestCase):
    def tearDown(self):
        from agent.custom import context

        context.clear_task_support_candidates()

    def test_set_take_and_clear(self):
        from agent.custom import context

        context.clear_task_support_candidates()
        self.assertEqual(context.take_task_support_candidates(), [])
        context.set_task_support_candidates([{"servant": "摩根"}])
        self.assertEqual(context.take_task_support_candidates(), [{"servant": "摩根"}])
        # 取走即清空，不串到下一次任务
        self.assertEqual(context.take_task_support_candidates(), [])
        context.set_task_support_candidates([{"player": "A"}])
        context.clear_task_support_candidates()
        self.assertEqual(context.take_task_support_candidates(), [])


class TestCustomActionConfig(unittest.TestCase):
    def _argv(self, param=None):
        return SimpleNamespace(custom_action_param=param)

    def test_reads_store_config(self):
        from agent.custom.select_daily import _config_from
        from agent.flow.daily_config import DailyQuestConfig

        with mock.patch(
            "agent.flow.daily_config.DailyQuestConfigStore.load",
            return_value=DailyQuestConfig(category="qp", difficulty="超级"),
        ):
            cfg = _config_from(self._argv(None))
        self.assertEqual((cfg.category, cfg.difficulty), ("qp", "超级"))

    def test_param_overrides_store_and_keeps_support(self):
        from agent.custom.select_daily import _config_from
        from agent.flow.daily_config import DailyQuestConfig

        stored = DailyQuestConfig(
            category="exp",
            difficulty="中级",
            support_servant="摩根",
            support_friend="伊兰迪斯",
        )
        with mock.patch(
            "agent.flow.daily_config.DailyQuestConfigStore.load",
            return_value=stored,
        ):
            cfg = _config_from(
                self._argv({"category": "class", "difficulty": "极级"})
            )
        self.assertEqual((cfg.category, cfg.difficulty), ("class", "极级"))
        self.assertEqual(cfg.quest, "")
        self.assertEqual(cfg.support_servant, "摩根")
        self.assertEqual(cfg.support_friend, "伊兰迪斯")

    def test_param_overrides_quest_and_fruit(self):
        from agent.custom.select_daily import _config_from
        from agent.flow.daily_config import DailyQuestConfig

        stored = DailyQuestConfig(
            category="exp",
            quest="骑·剑篇",
            fruit="黄金果实",
            runs=7,
            support_friend="伊兰迪斯",
        )
        with mock.patch(
            "agent.flow.daily_config.DailyQuestConfigStore.load",
            return_value=stored,
        ):
            cfg = _config_from(
                self._argv({"quest": "术·弓篇", "fruit": "赤铜果实"})
            )
        self.assertEqual(cfg.quest, "术·弓篇")
        self.assertEqual(cfg.fruit, "赤铜果实")
        # 运行次数与助战保持不变
        self.assertEqual(cfg.runs, 7)
        self.assertEqual(cfg.support_friend, "伊兰迪斯")


class TestSelectDailyQuestAction(unittest.TestCase):
    def setUp(self):
        from agent.custom import context

        context.clear_task_support_candidates()

    def tearDown(self):
        from agent.custom import context

        context.clear_task_support_candidates()

    def _run_action(self, param=None, *, ok=True, stored=None, selection=None):
        from agent.custom import context
        from agent.custom.select_daily import SelectDailyQuestAction
        from agent.flow.daily_config import DailyQuestConfig

        captured = {}

        class _FakeNav:
            def __init__(self, kwargs):
                self.kwargs = kwargs

            def run(self):
                return SimpleNamespace(
                    ok=ok,
                    trace=["trace-line"],
                    point=(900, 200),
                    ap=120,
                    reason="找不到" if not ok else "ok",
                )

        def fake_build(screencap, click, library, ocr, **kwargs):
            captured.update(kwargs)
            return _FakeNav(kwargs)

        def fake_refill(*args, **kwargs):
            captured["refill_kwargs"] = dict(kwargs)
            return SimpleNamespace(run=lambda n: True)

        fake_ctx = SimpleNamespace(
            tasker=SimpleNamespace(controller=object())
        )
        cfg = stored or DailyQuestConfig(category="class", difficulty="初级")
        with (
            mock.patch("agent.custom.page_gate.enter_page", return_value=None),
            mock.patch.object(context, "controller_adapters", return_value=(lambda: None, lambda x, y: True)),
            mock.patch.object(context, "get_templates", return_value=object()),
            mock.patch.object(context, "swipe_adapter", return_value=lambda *a, **k: True),
            mock.patch("agent.flow.refill_ap.build_refill_ap", side_effect=fake_refill),
            mock.patch("agent.flow.select_fixed_quest.build_select_fixed_quest", side_effect=fake_build),
            mock.patch(
                "agent.flow.daily_config.DailyQuestConfigStore.load",
                return_value=cfg,
            ),
            mock.patch("agent.custom.select_daily._today_weekday", return_value=4),
            mock.patch(
                "agent.smart.config.SmartBattleSelectionStore.load",
                return_value=selection,
            ),
        ):
            result = SelectDailyQuestAction().run(fake_ctx, SimpleNamespace(custom_action_param=param))
        return result, captured

    def test_action_passes_config_keywords_and_ap_cost(self):
        result, captured = self._run_action()
        self.assertTrue(result)
        self.assertEqual(captured["keywords"], ("修炼场", "初级"))
        self.assertEqual(captured["ap_cost"], 10)
        self.assertIsNotNone(captured.get("refill"))
        self.assertIsNotNone(captured.get("swipe"))
        self.assertIsNotNone(captured.get("sleep"))
        # 补体力按配置的指定果实 + 注入滚动/等待能力
        self.assertEqual(captured["refill_kwargs"].get("fruit"), "黄金果实")
        self.assertIsNotNone(captured["refill_kwargs"].get("swipe"))
        self.assertIsNotNone(captured["refill_kwargs"].get("sleep"))

    def test_action_uses_selected_quest_and_fruit(self):
        from agent.flow.daily_config import DailyQuestConfig

        stored = DailyQuestConfig(
            category="class",
            quest="术之修炼场",
            difficulty="初级",
            fruit="青铜果实",
        )
        result, captured = self._run_action(stored=stored)
        self.assertTrue(result)
        self.assertEqual(captured["keywords"], ("修炼场", "术", "初级"))
        self.assertEqual(captured["refill_kwargs"].get("fruit"), "青铜果实")

    def test_action_param_override(self):
        result, captured = self._run_action({"category": "qp", "difficulty": "极级"})
        self.assertTrue(result)
        self.assertEqual(captured["keywords"], ("宝物库", "极级"))
        self.assertEqual(captured["ap_cost"], 40)

    def test_action_returns_false_when_selector_fails(self):
        result, _captured = self._run_action(ok=False)
        self.assertFalse(result)

    def test_smart_plan_flag_requires_selection_and_sets_battle_script(self):
        from agent.custom import context
        from agent.flow.daily_config import DailyQuestConfig

        context.clear_battle_script()
        try:
            # 启用智能通关但未保存当前方案：选关前明确失败，不浪费 AP。
            result, _ = self._run_action(
                stored=DailyQuestConfig(smart_plan=True), selection=None
            )
            self.assertFalse(result)
            # 有已保存方案：选关成功后写入 smart_plan 战斗脚本 id。
            selection = (
                object(),
                SimpleNamespace(value="balanced"),
                "均衡方案（3回合）",
            )
            result, _ = self._run_action(
                stored=DailyQuestConfig(smart_plan=True), selection=selection
            )
            self.assertTrue(result)
            self.assertEqual(context.get_battle_script(), "smart_plan")
            # 未启用时保持清空，不串用。
            result, _ = self._run_action(stored=DailyQuestConfig(smart_plan=False))
            self.assertTrue(result)
            self.assertEqual(context.get_battle_script(), "")
        finally:
            context.clear_battle_script()

    def test_action_sets_daily_support_hint_after_success(self):
        from agent.custom import context
        from agent.flow.daily_config import DailyQuestConfig

        stored = DailyQuestConfig(
            category="qp",
            difficulty="极级",
            support_servant="阿尔托莉雅·卡斯特",
            support_servant_ids=("504500",),
            support_ce="万华镜",
            support_ce_ids=("9400340",),
            support_friend="我绿方块呢",
        )
        result, _captured = self._run_action(stored=stored)
        self.assertTrue(result)
        self.assertEqual(
            context.take_task_support_candidates(),
            stored.support_candidates(),
        )
        # 取走即清空
        self.assertEqual(context.take_task_support_candidates(), [])

    def test_action_leaves_hint_empty_when_no_support_configured(self):
        from agent.custom import context

        result, _captured = self._run_action()
        self.assertTrue(result)
        self.assertEqual(context.take_task_support_candidates(), [])

    def test_action_does_not_set_hint_on_failure(self):
        from agent.custom import context
        from agent.flow.daily_config import DailyQuestConfig

        stored = DailyQuestConfig(support_servant="摩根")
        result, _captured = self._run_action(ok=False, stored=stored)
        self.assertFalse(result)
        self.assertEqual(context.take_task_support_candidates(), [])


class TestPipelineWiring(unittest.TestCase):
    def _nodes(self):
        nodes = {}
        for path in (ROOT / "assets/resource/base/pipeline").glob("*.json"):
            nodes.update(json.loads(path.read_text(encoding="utf-8")))
        return nodes

    def test_daily_selector_reads_config_without_params(self):
        nodes = self._nodes()
        node = nodes["日常-选择可用难度"]
        param = node["action"]["param"]
        self.assertEqual(param["custom_action"], "select_daily_quest")
        # 不写死 custom_action_param：运行时读用户设置（config/daily.json）
        self.assertNotIn("custom_action_param", param)

    def test_interface_daily_task_describes_settings(self):
        data = json.loads((ROOT / "interface.json").read_text(encoding="utf-8"))
        tasks = {t["entry"]: t for t in data["task"]}
        task = tasks["主线调度"]
        # 任务名已改为「每日任务」（不再叫「刷每日任务」）
        self.assertEqual(task["name"], "每日任务")
        self.assertTrue(all(t["name"] != "刷每日任务" for t in data["task"]))
        for word in ("难度", "经验本", "材料本", "量子本"):
            self.assertIn(word, task["description"])
        joined = "\n".join(task["features"])
        for word in ("副本选择", "运行次数", "指定果实", "指定助战"):
            self.assertIn(word, joined)


if __name__ == "__main__":
    unittest.main()