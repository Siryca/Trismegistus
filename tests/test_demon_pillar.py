"""终章 2.0「魔神柱战」回归测试。

覆盖：
- 进本导航状态机（主界面/Ordeal Call → Lostbelt 地图 OCR 找 No.3 晶簇，不硬记坐标）；
- 选关（按列表 y 序取最上方 δ 行，兼容 OCR 漏读希腊字母后缀）；
- 行动力不足保护（不点进 AP 回复弹窗）；
- 2.0 新结算画面的 OCR 识别与收尾回主界面链路；
- 运行次数配置、任务队列展开、interface / pipeline 接线。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MANIFEST = ROOT / "assets" / "resource" / "base" / "templates.json"
IMAGE_ROOT = ROOT / "assets" / "resource"
DEMON_FIXTURES = ROOT / "tests" / "fixtures" / "captures" / "demon-pillar"


def _has_cv2() -> bool:
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


needs_cv2 = unittest.skipUnless(_has_cv2(), "需要 cv2/numpy")


class _Hit:
    """TemplateLibrary.match 的最小替身。"""

    def __init__(self, center: tuple[int, int] | None) -> None:
        self.center = center or (0, 0)
        self.matched = center is not None
        self.score = 1.0 if center is not None else 0.0


class _FakeLibrary:
    """frame → {template: center}；没登记的模板视为不命中。"""

    def __init__(self, hits: dict[str, dict[str, tuple[int, int]]]) -> None:
        self._hits = hits

    def match(self, frame, tpl, roi=None):
        return _Hit(self._hits.get(frame, {}).get(tpl))


#: 模拟 2026-12-24 录制帧的 OCR 结果（与真实 MaaFW OCR 输出同坐标）。
_MAP_TITLE = [("人理诈称天球马里斯·迦勒底亚斯", (674, 2, 598, 45))]
_OCR_TABLE: dict[str, dict[tuple[int, int, int, int], list[tuple[str, tuple[int, int, int, int]]]]] = {
    "map1": {
        (480, 0, 800, 70): _MAP_TITLE,
        (160, 80, 1120, 620): [("oelt-No.1", (620, 391, 120, 35))],
    },
    "map3": {
        (480, 0, 800, 70): _MAP_TITLE,
        (160, 80, 1120, 620): [("Lostbelt-No.3", (498, 379, 205, 32))],
    },
    "panel": {
        (620, 80, 660, 600): [
            ("编制需符合要求", (637, 220, 128, 20)),
            ("马亚尔·永恒追忆战", (778, 131, 187, 22)),
            ("AP40", (785, 204, 59, 25)),
            ("马亚尔·永恒追忆战", (779, 318, 188, 23)),
            ("AP40", (783, 389, 62, 29)),
            ("马亚尔·永恒追忆战8", (780, 507, 189, 21)),
            ("AP40", (784, 577, 60, 28)),
        ],
        (165, 645, 180, 48): [("行动力93/140", (179, 660, 130, 26))],
    },
    "panel_after": {
        (620, 80, 660, 600): [
            ("上次执行", (620, 164, 68, 29)),
            ("马亚尔·永恒追忆战8", (779, 178, 190, 20)),
            ("AP40", (785, 249, 59, 26)),
            ("马亚尔·永恒追忆战", (779, 366, 187, 20)),
            ("马亚尔·永恒追忆战β", (778, 551, 191, 26)),
        ],
        # 第一行（δ）的标题尾部难度 OCR：新区块必须显式识别出 δ，
        # 不能再依赖「最上方一行就是 δ」。
        (909, 172, 90, 34): [("追忆战δ", (0, 0, 12, 12))],
        (924, 172, 80, 34): [("忆战δ", (0, 0, 12, 12))],
        (165, 645, 180, 48): [("行动力54/140", (178, 660, 133, 26))],
    },
    "panel_low_ap": {
        (620, 80, 660, 600): [
            ("马亚尔·永恒追忆战", (778, 131, 187, 22)),
        ],
        (165, 645, 180, 48): [("行动力 39/140", (179, 660, 130, 26))],
    },
    "wrong_panel": {
        (620, 80, 660, 600): [("编制需符合要求", (637, 220, 128, 20))],
        (480, 0, 800, 70): _MAP_TITLE,
    },
}


def _fake_ocr(frame: str, roi: tuple[int, int, int, int]):
    return _OCR_TABLE.get(frame, {}).get(tuple(roi), [])


class TestDemonPillarHelpers(unittest.TestCase):
    def test_find_target_rows_sorts_by_y_and_ignores_greek_suffix(self):
        import agent.flow.demon_pillar as dp

        items = _OCR_TABLE["panel"][dp.ROI_QUEST_PANEL]
        rows = dp.find_target_rows(items)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0], (778, 131, 187, 22), "最上方一行是 δ")
        self.assertEqual(rows[-1], (780, 507, 189, 21), "β 被读成 8 也要能识别")
        # 乱序输入也按 y 排序
        shuffled = list(reversed(items))
        self.assertEqual(dp.find_target_rows(shuffled)[0], (778, 131, 187, 22))

    def test_find_lostbelt_no3_label_accepts_ocr_variants(self):
        import agent.flow.demon_pillar as dp

        self.assertEqual(
            dp.find_lostbelt_no3_label([("Lostbelt-No.3", (498, 379, 205, 32))]),
            (498, 379, 205, 32),
        )
        self.assertEqual(
            dp.find_lostbelt_no3_label([("oelt-No.3", (620, 380, 110, 35))]),
            (620, 380, 110, 35),
        )
        # No.1 / No.13 不能误匹配 No.3
        self.assertIsNone(dp.find_lostbelt_no3_label([("Lostbelt-No.1", (490, 390, 200, 32))]))
        self.assertIsNone(dp.find_lostbelt_no3_label([("Lostbelt-No.13", (490, 390, 200, 32))]))

    def test_parse_ap(self):
        import agent.flow.demon_pillar as dp

        self.assertEqual(dp.parse_ap([("行动力93/140", (179, 660, 130, 26))]), 93)
        self.assertEqual(dp.parse_ap([("行动力 54/140", (178, 660, 133, 26))]), 54)
        self.assertEqual(dp.parse_ap([("57/140", (178, 660, 133, 26))]), 57)
        self.assertIsNone(dp.parse_ap([("等级138/190", (212, 609, 163, 36))]))

    def test_row_click_point_inside_row_blank_area(self):
        import agent.flow.demon_pillar as dp

        self.assertEqual(dp.row_click_point((778, 131, 187, 22)), (1040, 182))
        self.assertEqual(dp.row_click_point((779, 178, 190, 20)), (1040, 228))


class TestGotoDemonPillar(unittest.TestCase):
    def _hits(self):
        import agent.flow.demon_pillar as dp

        return {
            "home": {dp.TPL_TITLE_BANNER: (870, 350)},
            "ordeal": {dp.TPL_TITLE_BANNER: (870, 190)},
        }

    def test_home_to_target_panel_full_path(self):
        """主界面 → Ordeal Call → Lostbelt 地图 → 滑一次看到 No.3 → 点晶簇 → 目标面板。"""
        import agent.flow.demon_pillar as dp

        frames = ["home", "ordeal", "map1", "map1", "map1", "map3", "panel"]
        state = {"i": 0}
        clicks: list[tuple[int, int]] = []
        swipes: list[tuple] = []

        def grab():
            return frames[min(state["i"], len(frames) - 1)]

        def click(x, y):
            clicks.append((x, y))
            state["i"] += 1
            return True

        def swipe(*args):
            swipes.append(args)
            # 模拟第一次平移后地图露出 No.3（进入 frames[5] = map3）
            if len(swipes) == 1:
                state["i"] = 5
            return True

        nav = dp.GotoDemonPillar(
            grab, click, _FakeLibrary(self._hits()), _fake_ocr,
            swipe=swipe, sleep=lambda _s: None,
        )
        result = nav.run()
        self.assertTrue(result.ok, f"{result.reason} / {result.trace}")
        self.assertEqual(
            clicks,
            [(870, 350), (870, 190), (600, 309)],
            "两次终章入口 + 一次 Lostbelt-No.3 晶簇（标签中心 x，上沿 -70）",
        )
        self.assertEqual(swipes, [(900, 450, 500, 350, 400)], "第一滑后已看到 No.3，不应继续滑")
        self.assertTrue(any("Lostbelt-No.3" in line for line in result.trace))

    def test_wrong_panel_closes_and_retries(self):
        """误开其它面板：先点左上角关闭，再重新找 No.3 晶簇。"""
        import agent.flow.demon_pillar as dp

        frames = ["wrong_panel", "map3", "panel"]
        state = {"i": 0}
        clicks: list[tuple[int, int]] = []

        def grab():
            return frames[min(state["i"], len(frames) - 1)]

        def click(x, y):
            clicks.append((x, y))
            state["i"] += 1
            return True

        nav = dp.GotoDemonPillar(
            grab, click, _FakeLibrary(self._hits()), _fake_ocr,
            swipe=lambda *_a: True, sleep=lambda _s: None,
        )
        result = nav.run()
        self.assertTrue(result.ok, f"{result.reason} / {result.trace}")
        self.assertEqual(clicks[0], dp.PANEL_CLOSE_FALLBACK)
        self.assertEqual(clicks[1], (600, 309))
        self.assertTrue(any("关闭" in line for line in result.trace))

    def test_unknown_screens_wait_without_clicking(self):
        """认不出画面只等待不点击，超过预算 fail-closed。"""
        import agent.flow.demon_pillar as dp

        clicks: list[tuple[int, int]] = []
        nav = dp.GotoDemonPillar(
            lambda: "blank", lambda x, y: clicks.append((x, y)) or True,
            _FakeLibrary(self._hits()), _fake_ocr,
            sleep=lambda _s: None, max_unknown=3,
        )
        result = nav.run()
        self.assertFalse(result.ok)
        self.assertEqual(clicks, [])
        self.assertIn("未识别", result.reason)

    def test_no_label_fails_after_all_swipes(self):
        """整张地图滑完仍找不到 No.3：明确失败，不乱点。"""
        import agent.flow.demon_pillar as dp

        clicks: list[tuple[int, int]] = []
        swipes: list[tuple] = []
        nav = dp.GotoDemonPillar(
            lambda: "map1", lambda x, y: clicks.append((x, y)) or True,
            _FakeLibrary(self._hits()), _fake_ocr,
            swipe=lambda *a: swipes.append(a) or True,
            sleep=lambda _s: None,
        )
        result = nav.run()
        self.assertFalse(result.ok)
        self.assertEqual(clicks, [])
        self.assertEqual(len(swipes), len(dp.PAN_SWIPES))
        self.assertIn("Lostbelt-No.3", result.reason)


class TestSelectDemonQuest(unittest.TestCase):
    def test_selects_topmost_row_delta(self):
        import agent.flow.demon_pillar as dp

        clicks: list[tuple[int, int]] = []
        sel = dp.SelectDemonQuest(
            lambda: "panel_after", lambda x, y: clicks.append((x, y)) or True, _fake_ocr,
            sleep=lambda _s: None,
        )
        result = sel.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.row_box, (779, 178, 190, 20))
        self.assertEqual(clicks, [(1040, 228)])

    def _new_list_ocr(self, items_by_frame, suffix_by_y):
        """构造带「追忆战 5 / ε / δ」新列表的 OCR 替身（支持尾部难度 ROI）。"""
        import agent.flow.demon_pillar as dp

        def ocr(frame, roi):
            if roi == dp.ROI_QUEST_PANEL:
                return list(items_by_frame.get(frame, []))
            if roi == dp.ROI_AP_READOUT:
                return [("行动力168/140", (179, 660, 130, 26))]
            # 难度后缀 ROI：y 约为行框 y - 6
            ry = int(roi[1])
            table = suffix_by_y.get(frame, {})
            for row_y, text in table.items():
                if abs(ry - (row_y - dp.SUFFIX_OCR_TOP_PAD)) <= 3:
                    return [(text, (0, 0, 20, 12))] if text else []
            return []

        return ocr

    def test_classify_difficulty_text_variants(self):
        import agent.flow.demon_pillar as dp

        self.assertEqual(dp.classify_difficulty_text("马亚尔·永恒追忆战δ"), "delta")
        self.assertEqual(dp.classify_difficulty_text("忆战δ"), "delta")
        self.assertEqual(dp.classify_difficulty_text("追忆战ε"), "epsilon")
        self.assertEqual(dp.classify_difficulty_text("忆战E"), "epsilon")
        self.assertEqual(dp.classify_difficulty_text("追忆战γ"), "gamma")
        self.assertEqual(dp.classify_difficulty_text("追忆战β"), "beta")
        self.assertEqual(dp.classify_difficulty_text("追忆战5"), "five")
        # 8 既可能是 β 也可能是 δ/ε 的 OCR 误读，不能直接判 δ
        self.assertEqual(dp.classify_difficulty_text("追忆战8"), "unknown")

    def test_selects_delta_row_under_new_top_rows(self):
        """顶部新增追忆战5/ε后，必须选第三行 δ，不能取最上方行。"""
        import agent.flow.demon_pillar as dp

        items = [
            ("编制需符合要求", (634, 224, 130, 25)),
            ("马亚尔·永恒追忆战", (778, 139, 185, 20)),  # 5（整行 OCR 漏后缀）
            ("马亚尔·永恒追忆战", (779, 325, 188, 22)),  # ε（整行 OCR 漏后缀）
            ("马亚尔·永恒追忆战δ", (779, 514, 190, 19)),  # δ
        ]
        suffix = {
            "new_panel": {139: "追忆战V", 325: "忆战E", 514: "忆战δ"},
        }
        clicks: list[tuple[int, int]] = []
        sel = dp.SelectDemonQuest(
            lambda: "new_panel",
            lambda x, y: clicks.append((x, y)) or True,
            self._new_list_ocr({"new_panel": items}, suffix),
            sleep=lambda _s: None,
        )
        result = sel.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.row_box, (779, 514, 190, 19))
        self.assertEqual(clicks, [dp.row_click_point((779, 514, 190, 19))])
        self.assertTrue(any("δ" in line for line in result.trace))

    def test_selects_delta_after_epsilon_when_delta_suffix_missing(self):
        """δ 后缀本身没读出来时，可用 ε 的下一行推断 δ。"""
        import agent.flow.demon_pillar as dp

        items = [
            ("马亚尔·永恒追忆战", (778, 139, 185, 20)),
            ("马亚尔·永恒追忆战", (779, 325, 188, 22)),
            ("马亚尔·永恒追忆战", (779, 514, 190, 19)),
        ]
        suffix = {"new_panel": {139: "追忆战V", 325: "忆战E", 514: ""}}
        clicks: list[tuple[int, int]] = []
        sel = dp.SelectDemonQuest(
            lambda: "new_panel",
            lambda x, y: clicks.append((x, y)) or True,
            self._new_list_ocr({"new_panel": items}, suffix),
            sleep=lambda _s: None,
        )
        result = sel.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.row_box, (779, 514, 190, 19))
        self.assertIn("ε 的下一行", " ".join(result.trace))

    def test_scrolls_up_when_only_gamma_beta_visible(self):
        """列表停在下方只看到 γ/β 时，向上滚动找到 δ 再点击。"""
        import agent.flow.demon_pillar as dp

        frames = {
            "scrolled": [
                ("马亚尔·永恒追忆战γ", (779, 139, 188, 20)),
                ("马亚尔·永恒追忆战β", (779, 325, 188, 20)),
            ],
            "top": [
                ("马亚尔·永恒追忆战", (778, 139, 185, 20)),
                ("马亚尔·永恒追忆战", (779, 325, 188, 22)),
                ("马亚尔·永恒追忆战δ", (779, 514, 190, 19)),
            ],
        }
        suffix = {
            "scrolled": {139: "追忆战Γ", 325: "追忆战Β"},
            "top": {139: "追忆战V", 325: "忆战E", 514: "忆战δ"},
        }
        state = {"frame": "scrolled"}
        swipes: list[tuple] = []
        clicks: list[tuple[int, int]] = []

        def swipe(x1, y1, x2, y2, duration=400):
            swipes.append((x1, y1, x2, y2, duration))
            state["frame"] = "top"
            return True

        sel = dp.SelectDemonQuest(
            lambda: state["frame"],
            lambda x, y: clicks.append((x, y)) or True,
            self._new_list_ocr(frames, suffix),
            sleep=lambda _s: None,
            swipe=swipe,
        )
        result = sel.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(swipes, [dp.PANEL_SCROLL_UP])
        self.assertEqual(result.row_box, (779, 514, 190, 19))

    def test_ambiguous_visible_rows_fails_closed_without_click(self):
        """只看得到非 δ 行且推不出 δ 时，拒绝点选其它难度。"""
        import agent.flow.demon_pillar as dp

        items = [("马亚尔·永恒追忆战β", (779, 139, 188, 20))]
        suffix = {"only_beta": {139: "追忆战Β"}}
        clicks: list[tuple[int, int]] = []
        sel = dp.SelectDemonQuest(
            lambda: "only_beta",
            lambda x, y: clicks.append((x, y)) or True,
            self._new_list_ocr({"only_beta": items}, suffix),
            sleep=lambda _s: None,
        )
        result = sel.run()
        self.assertFalse(result.ok)
        self.assertEqual(clicks, [])
        self.assertIn("无法确定 δ", result.reason)

    def test_polls_rows_after_refill_to_wait_recover_dialog_close(self):
        """补体力后前几帧仍停在行动力回复页（无行）时要等待，不能立刻判失败。"""
        import agent.flow.demon_pillar as dp

        items = [
            ("马亚尔·永恒追忆战", (778, 139, 185, 20)),
            ("马亚尔·永恒追忆战", (779, 325, 188, 22)),
            ("马亚尔·永恒追忆战δ", (779, 514, 190, 19)),
        ]
        suffix = {"top": {139: "追忆战V", 325: "忆战E", 514: "忆战δ"}}
        state = {"refilled": False, "empty_frames": 2}

        def screencap():
            if not state["refilled"]:
                return "low_ap"
            if state["empty_frames"] > 0:
                state["empty_frames"] -= 1
                return "recovering"
            return "top"

        def ocr(frame, roi):
            if frame == "low_ap":
                if roi == dp.ROI_QUEST_PANEL:
                    return [("马亚尔·永恒追忆战", (778, 131, 187, 22))]
                if roi == dp.ROI_AP_READOUT:
                    return [("行动力 28/140", (179, 660, 130, 26))]
                return []
            if frame == "recovering":
                return []
            if roi == dp.ROI_AP_READOUT:
                return [("行动力168/140", (179, 660, 130, 26))]
            return self._new_list_ocr({"top": items}, suffix)("top", roi)

        clicks: list[tuple[int, int]] = []

        def refill(required):
            state["refilled"] = True
            return True

        sel = dp.SelectDemonQuest(
            screencap,
            lambda x, y: clicks.append((x, y)) or True,
            ocr,
            sleep=lambda _s: None,
            refill=refill,
        )
        result = sel.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.row_box, (779, 514, 190, 19))
        self.assertEqual(clicks, [dp.row_click_point((779, 514, 190, 19))])

    def test_low_ap_fails_without_click(self):
        import agent.flow.demon_pillar as dp

        clicks: list[tuple[int, int]] = []
        sel = dp.SelectDemonQuest(
            lambda: "panel_low_ap", lambda x, y: clicks.append((x, y)) or True, _fake_ocr,
            sleep=lambda _s: None,
        )
        result = sel.run()
        self.assertFalse(result.ok)
        self.assertEqual(clicks, [])
        self.assertIn("行动力不足", result.reason)

    def test_missing_rows_fails_closed(self):
        import agent.flow.demon_pillar as dp

        clicks: list[tuple[int, int]] = []
        sel = dp.SelectDemonQuest(
            lambda: "wrong_panel", lambda x, y: clicks.append((x, y)) or True, _fake_ocr,
            sleep=lambda _s: None,
        )
        result = sel.run()
        self.assertFalse(result.ok)
        self.assertEqual(clicks, [])

    def test_low_ap_refills_then_selects(self):
        """AP<40 时调用补体力回调，补完重读面板 AP 足够再点击关卡行。"""
        import agent.flow.demon_pillar as dp

        state = {"frame": "panel_low_ap"}
        refill_calls: list[int] = []
        clicks: list[tuple[int, int]] = []

        def refill(required):
            refill_calls.append(required)
            state["frame"] = "panel_after"
            return True

        sel = dp.SelectDemonQuest(
            lambda: state["frame"],
            lambda x, y: clicks.append((x, y)) or True,
            _fake_ocr,
            sleep=lambda _s: None,
            refill=refill,
        )
        result = sel.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(refill_calls, [dp.TARGET_AP_COST])
        self.assertEqual(clicks, [(1040, 228)])
        self.assertTrue(any("吃果实补体力" in line for line in result.trace))

    def test_refill_failure_does_not_click(self):
        import agent.flow.demon_pillar as dp

        clicks: list[tuple[int, int]] = []
        sel = dp.SelectDemonQuest(
            lambda: "panel_low_ap", lambda x, y: clicks.append((x, y)) or True, _fake_ocr,
            sleep=lambda _s: None,
            refill=lambda required: False,
        )
        result = sel.run()
        self.assertFalse(result.ok)
        self.assertEqual(clicks, [])
        self.assertIn("补体力失败", result.reason)


class TestDemonPillarConfig(unittest.TestCase):
    def test_config_clamps_and_roundtrip(self):
        from agent.flow.demon_pillar_config import DemonPillarConfig, DemonPillarConfigStore

        self.assertEqual(DemonPillarConfig(runs=0).normalized().runs, 1)
        self.assertEqual(DemonPillarConfig(runs=100).normalized().runs, 99)
        self.assertEqual(DemonPillarConfig(runs="37").normalized().runs, 37)
        self.assertFalse(DemonPillarConfig().infinite)
        self.assertTrue(DemonPillarConfig(infinite="true").normalized().infinite)
        self.assertFalse(DemonPillarConfig(infinite="false").normalized().infinite)
        self.assertIn("无限次", DemonPillarConfig(infinite=True).describe())
        self.assertIn("AP 不足自动吃黄金果实", DemonPillarConfig().describe())
        self.assertIn("AP 不足自动吃白银果实", DemonPillarConfig(fruit="白银果实").describe())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "demon_pillar.json"
            store = DemonPillarConfigStore(path)
            self.assertEqual(store.load().runs, 1)
            self.assertEqual(store.load().fruit, "黄金果实")
            self.assertFalse(store.load().infinite)
            saved = store.set(DemonPillarConfig(runs=7, fruit="赤铜果实"))
            self.assertEqual(saved.runs, 7)
            self.assertEqual(saved.fruit, "赤铜果实")
            loaded = store.load()
            self.assertEqual(loaded.runs, 7)
            self.assertEqual(loaded.fruit, "赤铜果实")
            self.assertFalse(loaded.infinite)
            # 打开无限次数：持久化并回读
            saved_inf = store.set(
                DemonPillarConfig(runs=7, fruit="赤铜果实", infinite=True)
            )
            self.assertTrue(saved_inf.infinite)
            loaded_inf = store.load()
            self.assertTrue(loaded_inf.infinite)
            self.assertEqual(loaded_inf.runs, 7)
            self.assertIn("无限次", loaded_inf.describe())
            # 旧版本配置（没有 infinite 字段）仍按有限次数读取
            path.write_text(
                json.dumps({"runs": 5, "fruit": "黄金果实", "schema_version": 1}),
                encoding="utf-8",
            )
            old = store.load()
            self.assertEqual(old.runs, 5)
            self.assertFalse(old.infinite)
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(store.load().runs, 1, "损坏配置回落默认 1 次")
            self.assertEqual(store.load().fruit, "黄金果实", "损坏配置回落默认黄金果实")
            self.assertFalse(store.load().infinite)

    def test_runs_for_entry_dispatches_demon_task(self):
        from agent.flow.daily_config import TASK_ENTRY as DAILY_ENTRY, runs_for_entry
        from agent.flow.demon_pillar_config import (
            DemonPillarConfig,
            DemonPillarConfigStore,
            TASK_ENTRY as DEMON_ENTRY,
            is_infinite_for_entry,
        )

        with tempfile.TemporaryDirectory() as tmp:
            store = DemonPillarConfigStore(Path(tmp) / "demon.json")
            store.set(DemonPillarConfig(runs=6))
            from agent.flow.daily_config import DailyQuestConfigStore

            daily_store = DailyQuestConfigStore(Path(tmp) / "daily.json")
            self.assertEqual(runs_for_entry(DEMON_ENTRY, daily_store, store), 6)
            self.assertEqual(runs_for_entry(DAILY_ENTRY, daily_store, store), 1)
            self.assertEqual(runs_for_entry("量子本-调度", daily_store, store), 1)
            self.assertFalse(is_infinite_for_entry(DEMON_ENTRY, store))
            store.set(DemonPillarConfig(infinite=True))
            self.assertTrue(is_infinite_for_entry(DEMON_ENTRY, store))
            self.assertFalse(is_infinite_for_entry(DAILY_ENTRY, store))
            self.assertFalse(is_infinite_for_entry("量子本-调度", store))

    def test_expand_task_queue_supports_both_daily_and_demon(self):
        from agent.flow.daily_config import TASK_ENTRY as DAILY_ENTRY
        from agent.flow.demon_pillar_config import TASK_ENTRY as DEMON_ENTRY
        from app.client import expand_task_queue

        tasks = [("每日任务", DAILY_ENTRY), ("魔神柱战", DEMON_ENTRY), ("回主界面", "回主界面")]
        out = expand_task_queue(tasks, daily_runs=2, demon_runs=3)
        self.assertEqual(
            out,
            [
                ("每日任务（第 1/2 次）", DAILY_ENTRY),
                ("每日任务（第 2/2 次）", DAILY_ENTRY),
                ("魔神柱战（第 1/3 次）", DEMON_ENTRY),
                ("魔神柱战（第 2/3 次）", DEMON_ENTRY),
                ("魔神柱战（第 3/3 次）", DEMON_ENTRY),
                ("回主界面", "回主界面"),
            ],
        )
        # 默认 demon_runs=1 不影响每日任务的旧行为
        self.assertEqual(
            [x for x in expand_task_queue(tasks, daily_runs=2) if x[1] == DEMON_ENTRY],
            [("魔神柱战", DEMON_ENTRY)],
        )
        # 无限次数：魔神柱只保留一条无限队列项，每日任务仍按有限次数展开
        out_inf = expand_task_queue(
            tasks, daily_runs=2, demon_runs=5, demon_infinite=True
        )
        self.assertEqual(
            out_inf,
            [
                ("每日任务（第 1/2 次）", DAILY_ENTRY),
                ("每日任务（第 2/2 次）", DAILY_ENTRY),
                ("魔神柱战（无限次）", DEMON_ENTRY),
                ("回主界面", "回主界面"),
            ],
        )
        from agent.flow.demon_pillar_config import is_infinite_queue_label

        self.assertTrue(is_infinite_queue_label("魔神柱战（无限次）", DEMON_ENTRY))
        self.assertFalse(is_infinite_queue_label("魔神柱战", DEMON_ENTRY))
        self.assertFalse(is_infinite_queue_label("魔神柱战（无限次）", DAILY_ENTRY))


class TestDemonPillarWiring(unittest.TestCase):
    def test_pipeline_and_restart_node_registered(self):
        from agent.flow.page_gate import TASK_RESTART_NODE

        nodes = json.loads(
            (IMAGE_ROOT / "base" / "pipeline" / "80_demon_pillar.json").read_text(encoding="utf-8")
        )
        self.assertEqual(nodes["魔神柱-调度"]["next"], ["魔神柱-续战入口"])
        self.assertEqual(
            nodes["魔神柱-续战入口"]["action"]["param"]["custom_action"],
            "demon_run_entry",
        )
        self.assertEqual(nodes["魔神柱-续战入口"]["next"], ["魔神柱-归位"])
        self.assertEqual(nodes["魔神柱-归位"]["action"]["param"]["custom_action"], "ensure_home")
        self.assertEqual(nodes["魔神柱-进入副本"]["action"]["param"]["custom_action"], "goto_demon_pillar")
        self.assertEqual(nodes["魔神柱-选关卡"]["action"]["param"]["custom_action"], "select_demon_quest")
        self.assertEqual(TASK_RESTART_NODE["魔神柱-调度"], "魔神柱-归位")

    def test_interface_has_demon_task_with_features(self):
        data = json.loads((ROOT / "interface.json").read_text(encoding="utf-8"))
        task = next(t for t in data["task"] if t.get("entry") == "魔神柱-调度")
        self.assertEqual(task["name"], "魔神柱战")
        self.assertGreaterEqual(len(task["features"]), 4)

    def test_battle_start_node_waits_for_slow_2_0_loading(self):
        nodes = json.loads(
            (IMAGE_ROOT / "base" / "pipeline" / "20_battle.json").read_text(encoding="utf-8")
        )
        # 2.0 进入战斗加载实测约 33s，超时挂在前置节点上（控制 next 识别等待）
        self.assertGreaterEqual(nodes["战斗-点开始任务"]["timeout"], 60000)
        self.assertGreaterEqual(nodes["战斗-点决定"]["timeout"], 60000)


@needs_cv2
class TestDemonPillarFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)

    def _frame(self, name: str):
        from agent.infra.imaging import load_image

        return load_image(str(DEMON_FIXTURES / name))

    def test_banner_template_matches_home_and_ordeal_only(self):
        import agent.flow.demon_pillar as dp

        for name in ("01_home.jpg", "02_ordeal_map.jpg"):
            hit = self.lib.match(self._frame(name), dp.TPL_TITLE_BANNER, roi=dp.ROI_TITLE_BANNER)
            self.assertTrue(hit.matched, f"{name} 应命中终章入口")
            self.assertGreaterEqual(hit.score, 0.99)
        hit = self.lib.match(self._frame("05_quest_panel.jpg"), dp.TPL_TITLE_BANNER, roi=dp.ROI_TITLE_BANNER)
        self.assertFalse(hit.matched)
        self.assertLess(hit.score, 0.5)

    def test_new_result_screens_detected_by_ocr_boxes(self):
        from agent.battle import end_screens as es

        end = self._frame("07_battle_end.jpg")
        bond = self._frame("08_bond.jpg")
        exp = self._frame("09_exp.jpg")
        loot = self._frame("10_loot.jpg")
        boxes = {
            id(end): {es.RESULT_TITLE_ROI: [("战", (143, 292, 124, 132)), ("束", (982, 290, 124, 140))]},
            id(bond): {es.BOND_ROI: [("与从者的牵绊", (73, 164, 229, 44))]},
            id(exp): {es.EXP_ROI: [("获得经验值", (648, 184, 183, 39))]},
        }

        def ocr(frame, roi):
            return boxes.get(id(frame), {}).get(tuple(roi), [])

        self.assertTrue(es.has_battle_end_title(ocr, end))
        self.assertFalse(es.has_battle_end_title(ocr, bond))
        self.assertTrue(es.has_bond_panel(ocr, bond))
        self.assertFalse(es.has_bond_panel(ocr, end))
        self.assertTrue(es.has_exp_panel(ocr, exp))
        self.assertFalse(es.has_exp_panel(ocr, bond))
        for frame in (end, bond, exp):
            self.assertTrue(es.is_new_result_stage(ocr, frame))
        self.assertFalse(es.is_new_result_stage(ocr, loot))

    def test_bond_levelup_screen_is_clicked_through(self):
        from agent.battle import end_screens as es
        from agent.battle.perception import BattlePhase, perceive_phase
        from agent.flow.return_home import ReturnHome

        loot = self._frame("10_loot.jpg")
        home = self._frame("01_home.jpg")
        title_boxes = {
            id(loot): {
                es.BOND_LEVELUP_TITLE_ROI: [("牵绊等级提升", (488, 76, 754, 159))],
                es.BOND_LEVELUP_PROMPT_ROI: [("清点击游戏界面", (500, 624, 274, 45))],
            }
        }

        def ocr(frame, roi):
            return title_boxes.get(id(frame), {}).get(tuple(roi), [])

        self.assertTrue(es.has_bond_levelup(ocr, loot))
        self.assertTrue(es.is_new_result_stage(ocr, loot))
        self.assertTrue(hasattr(es, "BOND_LEVELUP_PROMPT_ROI"))
        self.assertEqual(perceive_phase(loot, self.lib, ocr).phase, BattlePhase.RESULT)

        state = {"i": 0}
        clicks: list[tuple[int, int]] = []

        def grab():
            return loot if state["i"] == 0 else home

        def click(x, y):
            clicks.append((x, y))
            state["i"] += 1
            return True

        rh = ReturnHome(grab, click, self.lib, sleep=lambda _s: None, ocr=ocr)
        result = rh.run()
        self.assertTrue(result.ok, f"{result.reason} / {result.trace}")
        self.assertEqual(clicks, [(637, 646)])  # 点底部「请点击游戏界面」中心，不点画面中央

    def test_bond_levelup_with_ce_reward_clicks_prompt_not_card(self):
        """2026-12-26 07:30 实机：升级同时奖励牵绊礼装时，点画面中央会打开礼装详情页卡死。"""
        from agent.battle import end_screens as es
        from agent.flow.return_home import ReturnHome

        loot = self._frame("10_loot.jpg")
        home = self._frame("01_home.jpg")
        reward_boxes = {
            id(loot): {
                # 实机 OCR：标题「绊」被读成「继」，提示正常
                es.BOND_LEVELUP_TITLE_ROI: [("牵继等级提升", (487, 80, 757, 147))],
                es.BOND_LEVELUP_PROMPT_ROI: [("请点击游戏界面", (505, 626, 269, 42))],
                es.BOND_ROI: [("与从者", (117, 162, 96, 47))],
            }
        }

        def ocr(frame, roi):
            return reward_boxes.get(id(frame), {}).get(tuple(roi), [])

        point = es.bond_levelup_tap_point(ocr, loot)
        self.assertEqual(point, (639, 647))
        self.assertNotEqual(point, (640, 400))
        self.assertTrue(es.has_bond_levelup(ocr, loot))

        state = {"i": 0}
        clicks: list[tuple[int, int]] = []

        def grab():
            return loot if state["i"] == 0 else home

        def click(x, y):
            clicks.append((x, y))
            state["i"] += 1
            return True

        rh = ReturnHome(grab, click, self.lib, sleep=lambda _s: None, ocr=ocr)
        result = rh.run()
        self.assertTrue(result.ok, f"{result.reason} / {result.trace}")
        self.assertEqual(clicks, [(639, 647)])

        # 只认出容错标题（没读出底部提示）时仍退到底部安全点，不点中央
        title_only = {
            id(loot): {es.BOND_LEVELUP_TITLE_ROI: [("牵继等级提升", (487, 80, 757, 147))]}
        }
        self.assertEqual(
            es.bond_levelup_tap_point(
                lambda frame, roi: title_only.get(id(frame), {}).get(tuple(roi), []),
                loot,
            ),
            es.BOND_LEVELUP_SAFE_TAP,
        )

    def test_concept_essence_detail_page_is_closed_when_present(self):
        """2026-12-26 20:41 实机：满羁绊解锁专属概念礼装后弹出礼装详情页，需点左上角关闭。

        该页不是每场结算都有，识别不到时应返回 None 跳过，不阻塞正常收尾。
        """
        from agent.battle import end_screens as es
        from agent.flow.return_home import ReturnHome

        ce_page = self._frame("08_bond.jpg")  # 仅作无其它模板命中的占位帧
        home = self._frame("01_home.jpg")
        ce_boxes = {
            id(ce_page): {
                # 实机应用预览缩放帧 OCR：页签/技能标签正常，关闭按钮文字被读成「美间」
                es.CE_DETAIL_TAB_ROI: [
                    ("能力", (561, 105, 73, 36)),
                    ("详细信息", (734, 104, 108, 37)),
                ],
                es.CE_DETAIL_SKILL_ROI: [("持有技能", (525, 444, 83, 24))],
                es.CE_DETAIL_CLOSE_ROI: [("美间", (52, 19, 44, 23))],
            }
        }

        def ocr(frame, roi):
            return ce_boxes.get(id(frame), {}).get(tuple(roi), [])

        # 页面特征成立时返回左上角关闭按钮 OCR 框中心
        self.assertEqual(es.concept_essence_close_point(ocr, ce_page), (74, 30))
        # 不是该页（无礼装页签/技能标签）时返回 None，跳过不误点
        self.assertIsNone(es.concept_essence_close_point(ocr, home))

        # 只有「能力/详细信息」页签但没有「持有技能」：结构不完整也不认
        tabs_only = {
            id(ce_page): {es.CE_DETAIL_TAB_ROI: ce_boxes[id(ce_page)][es.CE_DETAIL_TAB_ROI]}
        }
        self.assertIsNone(
            es.concept_essence_close_point(
                lambda frame, roi: tabs_only.get(id(frame), {}).get(tuple(roi), []),
                ce_page,
            )
        )

        # 收尾：遇到礼装详情页点关闭，下一帧主界面即收工
        state = {"i": 0}
        clicks: list[tuple[int, int]] = []

        def grab():
            return ce_page if state["i"] == 0 else home

        def click(x, y):
            clicks.append((x, y))
            state["i"] += 1
            return True

        rh = ReturnHome(grab, click, self.lib, sleep=lambda _s: None, ocr=ocr)
        result = rh.run()
        self.assertTrue(result.ok, f"{result.reason} / {result.trace}")
        self.assertEqual(clicks, [(74, 30)])

    def test_perceive_phase_uses_ocr_for_2_0_result(self):
        from agent.battle import end_screens as es
        from agent.battle.perception import BattlePhase, perceive_phase

        end = self._frame("07_battle_end.jpg")
        loot = self._frame("10_loot.jpg")

        def ocr(frame, roi):
            if frame is end and tuple(roi) == es.RESULT_TITLE_ROI:
                return [("战", (143, 292, 124, 132)), ("束", (982, 290, 124, 140))]
            return []

        self.assertEqual(perceive_phase(end, self.lib, ocr).phase, BattlePhase.RESULT)
        self.assertEqual(perceive_phase(end, self.lib, None).phase, BattlePhase.OTHER)
        self.assertEqual(perceive_phase(loot, self.lib, ocr).phase, BattlePhase.OTHER)

    def test_return_home_walks_2_0_result_and_maps_to_home(self):
        from agent.battle import end_screens as es
        from agent.flow.return_home import ReturnHome

        names = [
            "07_battle_end.jpg",
            "08_bond.jpg",
            "09_exp.jpg",
            "10_loot.jpg",
            "06_quest_panel_after.jpg",
            "04_lostbelt_map_no3.jpg",
            "02_ordeal_map.jpg",
            "01_home.jpg",
        ]
        frames = [self._frame(n) for n in names]
        boxes = {
            id(frames[0]): {es.RESULT_TITLE_ROI: [("战", (143, 292, 124, 132)), ("束", (982, 290, 124, 140))]},
            id(frames[1]): {es.BOND_ROI: [("与从者的牵绊", (73, 164, 229, 44))]},
            id(frames[2]): {es.EXP_ROI: [("获得经验值", (648, 184, 183, 39))]},
        }

        def ocr(frame, roi):
            return boxes.get(id(frame), {}).get(tuple(roi), [])

        state = {"i": 0}
        clicks: list[tuple[int, int]] = []

        def grab():
            return frames[min(state["i"], len(frames) - 1)]

        def click(x, y):
            clicks.append((x, y))
            state["i"] += 1
            return True

        rh = ReturnHome(grab, click, self.lib, sleep=lambda _s: None, ocr=ocr)
        result = rh.run()
        self.assertTrue(result.ok, f"{result.reason} / {result.trace}")
        self.assertEqual(len(clicks), 7, f"3 次中央 + 下一步 + 列表关闭 + 两张地图返回: {clicks}")
        self.assertEqual(clicks[:3], [(640, 400)] * 3)
        self.assertTrue(1000 <= clicks[3][0] <= 1200 and 595 <= clicks[3][1] <= 680)
        for point in clicks[4:]:
            self.assertLess(point[0], 200)
            self.assertLess(point[1], 100)


if __name__ == "__main__":
    unittest.main()