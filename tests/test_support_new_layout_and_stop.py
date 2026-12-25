"""2026-12-25 修复回归：助战页新布局读取 + 停止后不再继续操作。

新布局实机帧（1600×900 → 归一 1280×720）特征：
- 「从者」标签在 x≈397（旧布局 x≈250），旧模板匹配不到；
- 左上「概念礼装」文字落在好友名搜索带内；
- 从者名 x≈476（旧布局 x≈360），旧的亮度扫描会点到礼装图标；
- `Ｕ－奥尔加玛丽` 词表项与 OCR 的 `U一奥尔加玛丽` 需经 NFKC/去连字符后归一。

停止回归：MaaFW 的 post_stop 不会打断正在同步执行的 CustomAction，
必须靠进程级停止旗标 + 循环/可中断等待/控制器操作三层检查真正停手。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


class _LayoutFrame:
    """只需要 shape 的假帧（read_entries 不直接读像素）。"""

    shape = (720, 1280, 3)


class _NewLayoutOcr:
    """模拟 2026-12-25 新布局实机 OCR（文本 + 整帧坐标框）。"""

    def __init__(self):
        # 坐标取自实机归一帧：标签 x≈397，名字 x≈476；「概念礼装」在 y≈202。
        self._all = [
            ("概念礼装", (223, 202, 79, 22)),
            ("心随清", (385, 200, 97, 35)),
            ("等级190", (727, 198, 89, 38)),
            ("从者", (398, 295, 38, 28)),
            ("U-奥尔加玛丽", (476, 295, 160, 24)),
            ("等级190", (727, 398, 89, 38)),
            ("从者", (397, 494, 38, 30)),
            ("奥尔加玛丽·阿尼姆斯菲亚", (477, 495, 262, 23)),
            ("炒肉师傅看见了光明", (385, 401, 280, 33)),
            # 半截的第三行：标签 y=694，宝具行已出画面，应被 find_label_rows 过滤。
            ("从者", (400, 694, 37, 26)),
        ]

    def with_frame(self, _frame):
        return self

    def items(self, roi):
        rx, ry, rw, rh = roi
        out = []
        for text, (x, y, w, h) in self._all:
            if x + w <= rx or x >= rx + rw:
                continue
            if y + h <= ry or y >= ry + rh:
                continue
            out.append((text, (x, y, w, h)))
        return out

    def __call__(self, roi):
        rx, ry, _rw, _rh = roi
        if rx == 200 and abs(ry - (295 - 3)) <= 2:
            # 故意模拟整行 OCR 把标签/噪字粘进来，验证优先采用文本框里的干净名字。
            return "🙌从者U一奥尔加玛丽"
        if rx == 200 and abs(ry - (494 - 3)) <= 2:
            return "奥尔加玛丽·阿尼姆斯菲亚"
        if rx == 200 and abs(ry - (295 + 37)) <= 2:
            return "宝具 既已过去的人理之终 等级5"
        if rx == 200 and abs(ry - (494 + 37)) <= 2:
            return "宝具 既已过去的人理之终 等级5"
        return ""


class _NoTemplateLibrary:
    def match_all(self, *_args, **_kwargs):
        return []

    def match(self, *_args, **_kwargs):
        return SimpleNamespace(matched=False)


class TestNewSupportLayout(unittest.TestCase):
    def test_fullwidth_name_and_ocr_variant_resolve_to_beast_olga(self):
        from agent.flow.support_select import load_servant_vocabulary

        vocab = load_servant_vocabulary()
        for text in ("U一奥尔加玛丽", "U-奥尔加玛丽", "Ｕ－奥尔加玛丽"):
            self.assertEqual(vocab.resolve(text), ("4000100",), text)

    def test_find_label_rows_falls_back_to_ocr_labels(self):
        from agent.flow.support_select import find_label_rows

        rows = find_label_rows(
            _LayoutFrame(), _NoTemplateLibrary(), ocr=_NewLayoutOcr()
        )
        self.assertEqual(rows, [295, 494], "应识别两条完整可见行，过滤底部半截行")

    def test_read_entries_new_layout_player_name_and_click_point(self):
        from agent.flow.support_select import (
            SupportCandidate,
            load_servant_vocabulary,
            load_treasure_vocabulary,
            pick_support,
            read_entries,
            servant_name_point,
        )

        frame = _LayoutFrame()
        entries = read_entries(
            frame,
            _NewLayoutOcr(),
            _NoTemplateLibrary(),
            servant_vocab=load_servant_vocabulary(),
            treasure_vocab=load_treasure_vocabulary(),
            servant_index=None,
        )
        self.assertEqual(len(entries), 2)
        first = entries[0]
        self.assertEqual(first.servant_ids, ("4000100",))
        self.assertEqual(first.servant_name, "U奥尔加玛丽")
        self.assertEqual(first.treasure_name, "既已过去的人理之终")
        self.assertEqual(first.player_name, "心随清", "不能把「概念礼装」当好友名")
        self.assertFalse(first.is_guest)

        # 任务级指定助战（从者 ID + 好友名）必须命中第一条。
        cand = SupportCandidate(
            servant="U-奥尔加玛丽",
            servant_ids=("4000100",),
            player="心随清",
            source="friend",
        )
        picked = pick_support(entries, [cand])
        self.assertIsNotNone(picked)
        entry, _matched = picked
        self.assertEqual(entry.player_name, "心随清")

        point = servant_name_point(frame, entry)
        self.assertIsNotNone(point)
        x, y = point
        self.assertTrue(476 <= x <= 636 and 295 <= y <= 319, f"点击点应落在从者名框内: {point}")
        self.assertNotIn(x, range(300, 405), "不能点到「概念礼装」/「从者」标签区")

    def test_missing_ocr_name_point_fails_closed(self):
        from agent.flow.support_select import SupportEntry, servant_name_point

        # OCR 已查过名字框但没找到时，不再退回旧的亮度扫描（避免误点礼装区）。
        entry = SupportEntry(
            row_y=295, name_point=None, name_point_checked=True
        )
        self.assertIsNone(servant_name_point(_LayoutFrame(), entry))


class TestStopSignal(unittest.TestCase):
    def tearDown(self):
        from agent.custom import context as actx

        actx.clear_stop_request()

    def test_request_stop_blocks_controller_click_and_swipe(self):
        from agent.custom import context as actx

        calls = []

        class FakeController:
            def post_click(self, *_a):
                calls.append("click")
                return SimpleNamespace(wait=lambda: SimpleNamespace(status=SimpleNamespace(succeeded=True)))

            def post_swipe(self, *_a):
                calls.append("swipe")
                return SimpleNamespace(wait=lambda: SimpleNamespace(status=SimpleNamespace(succeeded=True)))

        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=FakeController()))
        actx.request_stop()
        _screen, click = actx.controller_adapters(ctx)
        swipe = actx.swipe_adapter(ctx)
        self.assertFalse(click(100, 200))
        self.assertFalse(swipe(640, 600, 640, 350, 400))
        self.assertEqual(calls, [], "停止后控制器点击/滑动都不允许执行")

    def test_interruptible_wait_stops_without_full_sleep(self):
        from agent.custom.select_support import _wait

        sleeps = []
        calls = {"n": 0}

        def stop_probe():
            calls["n"] += 1
            return calls["n"] > 2

        ok = _wait(5.0, sleeps.append, stop_probe=stop_probe)
        self.assertFalse(ok)
        self.assertLessEqual(sum(sleeps), 0.3, "不能等满 5 秒")

    def test_select_support_loop_stops_immediately_after_stop_request(self):
        from agent.custom import context as actx
        from agent.custom.select_support import SelectSupportAction

        clicks = []
        swipes = []
        screencaps = {"n": 0}

        def screencap():
            screencaps["n"] += 1
            return object()

        def click(x, y):
            clicks.append((x, y))
            return True

        def swipe(*args, **kwargs):
            swipes.append(args)
            return True

        class FakeOcr:
            def with_frame(self, _frame):
                return self

            def __call__(self, _roi):
                return ""

        class FakeHit:
            matched = False

        class FakeLibrary:
            def match(self, *_a, **_k):
                return FakeHit()

        def read_and_stop(*_a, **_k):
            actx.request_stop()
            return []

        try:
            with (
                mock.patch("agent.custom.page_gate.enter_page", return_value=None),
                mock.patch.object(actx, "clear_support_hint", lambda: None),
                mock.patch.object(actx, "controller_adapters", lambda c: (screencap, click)),
                mock.patch.object(actx, "get_templates", lambda: FakeLibrary()),
                mock.patch.object(actx, "get_index", lambda: None),
                mock.patch.object(actx, "get_ce_library", lambda: None),
                mock.patch.object(actx, "swipe_adapter", lambda c: swipe),
                mock.patch.object(actx, "take_task_support_candidates", lambda: []),
                mock.patch(
                    "agent.battle.support_config.SupportConfigStore.load",
                    return_value=SimpleNamespace(),
                ),
                mock.patch(
                    "agent.battle.support_config.candidate_dicts", return_value=[]
                ),
                mock.patch("agent.vision.ocr.MaaFWOcr", lambda c: FakeOcr()),
                mock.patch(
                    "agent.flow.support_select.load_servant_vocabulary",
                    return_value=object(),
                ),
                mock.patch(
                    "agent.flow.support_select.load_treasure_vocabulary",
                    return_value=object(),
                ),
                mock.patch(
                    "agent.flow.support_select.read_entries",
                    side_effect=read_and_stop,
                ),
            ):
                argv = SimpleNamespace(
                    custom_action_param=json.dumps({"candidates": [{"source": "any"}]})
                )
                ok = SelectSupportAction().run(SimpleNamespace(), argv)
        finally:
            actx.clear_stop_request()

        self.assertFalse(ok)
        self.assertEqual(screencaps["n"], 1, "停止后不应继续截图重试")
        self.assertEqual(clicks, [], "停止后不应再点击")
        self.assertEqual(swipes, [], "停止后不应再滑动")

    def test_page_recover_does_not_redirect_after_stop(self):
        from agent.custom import context as actx
        from agent.custom.page_recover import PageRecoverAction

        actx.request_stop()
        argv = SimpleNamespace(
            custom_action_param="{}", node_name="助战-选择", task_entry="量子本-调度"
        )
        ctx = SimpleNamespace(override_next=lambda *_a: self.fail("停止后不应重定向"))
        try:
            self.assertFalse(PageRecoverAction().run(ctx, argv))
        finally:
            actx.clear_stop_request()


if __name__ == "__main__":
    unittest.main()