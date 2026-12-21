"""主线闭环的接线测试（ADR-017）。

**这次修的是什么**

实机跑之前先做静态审计，发现三件事：

1. `interface.json` 里「自动推主线」和「清日常」的 `entry`
   （`主线调度` / `日常调度`）**在 pipeline 里根本不存在**——点任务直接
   `entry not found`。
2. 主线链路上有**四处 `next` 是空的**，走到那里链就断了：
   `进入迦勒底之门-已到达` / `日常-每日任务-已进入` /
   `日常-选择可用难度`（指回了上一页）/ `助战-选择`。
3. 日常链路的三个子流程（友情十连 / 礼物盒 / 种树）也是 `next: []`，
   而且没有「子任务之间复位回主界面」的环节。

这些都是**运行时才炸**的洞——不点任务根本发现不了。
所以这里用静态测试把「入口存在 + 链路连通 + 终点回到主界面」钉死。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PIPELINE_DIR = ROOT / "assets/resource/base/pipeline"
INTERFACE = ROOT / "interface.json"


def _load_nodes() -> dict[str, dict]:
    nodes: dict[str, dict] = {}
    for path in sorted(PIPELINE_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for name, node in data.items():
            if isinstance(node, dict):
                nodes[name] = node
    return nodes


def _next_of(node: dict) -> list[str]:
    nxt = node.get("next") or []
    if isinstance(nxt, str):
        return [nxt]
    return list(nxt)


def _real_library():
    """真实模板库（base 清单 + 资源根）。真实帧回归用。"""
    from agent.vision.matcher import TemplateLibrary

    return TemplateLibrary(
        ROOT / "assets/resource/base/templates.json", ROOT / "assets/resource"
    )


class TestInterfaceEntries(unittest.TestCase):
    """interface.json 的任务入口必须真的存在。"""

    @classmethod
    def setUpClass(cls):
        cls.nodes = _load_nodes()
        cls.interface = json.loads(INTERFACE.read_text(encoding="utf-8"))

    def test_every_task_entry_exists(self):
        """入口缺失 = 点任务直接 entry not found。"""
        missing = []
        for task in self.interface.get("task", []):
            entry = task.get("entry")
            if entry and entry not in self.nodes:
                missing.append(f"{task.get('name')}({entry})")
        self.assertEqual(missing, [], f"这些任务入口在 pipeline 里不存在: {missing}")

    def test_main_and_daily_entries_present(self):
        """两个主任务必须有入口节点。"""
        for entry in ("主线调度", "日常调度"):
            self.assertIn(entry, self.nodes, f"缺少入口节点 {entry}")

    def test_option_overrides_target_existing_nodes(self):
        """选项的 pipeline_override 必须指向真实节点。

        2026-12-12 审查发现：6 个选项全部指向不存在的
        `任务配置` / `主线-配置` / `日常-配置`，选中后完全不生效。
        """
        missing = []
        for name, option in (self.interface.get("option") or {}).items():
            targets = []
            for case in option.get("cases") or []:
                targets += list(case.get("pipeline_override") or {})
            targets += list(option.get("pipeline_override") or {})
            for target in targets:
                if target not in self.nodes:
                    missing.append(f"{name} -> {target}")
        self.assertEqual(missing, [], f"这些选项覆盖目标不存在: {missing}")


class TestPipelineChains(unittest.TestCase):
    """链路连通性。"""

    @classmethod
    def setUpClass(cls):
        cls.nodes = _load_nodes()

    def _reachable(self, entry: str) -> set[str]:
        seen: set[str] = set()
        stack = [entry]
        while stack:
            name = stack.pop()
            if name in seen or name not in self.nodes:
                continue
            seen.add(name)
            stack.extend(_next_of(self.nodes[name]))
        return seen

    def test_no_dangling_next(self):
        """所有 next 指向的节点都必须存在。"""
        dangling = []
        for name, node in self.nodes.items():
            for target in _next_of(node):
                if target not in self.nodes:
                    dangling.append(f"{name} -> {target}")
        self.assertEqual(dangling, [], f"有 next 指向不存在的节点: {dangling}")

    def test_main_chain_is_connected(self):
        """主线必须一路走到战斗和收尾。"""
        reach = self._reachable("主线调度")
        for expected in (
            "主线-确保主界面",
            "主线-进入每日任务",
            "日常-选择可用难度",
            "助战-选择",
            "战斗-识别出战从者",
            "战斗-点开始任务",
            "战斗-进入战斗",
            "收尾-调度",
        ):
            self.assertIn(expected, reach, f"主线链路缺 {expected}")

    def test_main_chain_order(self):
        """顺序不能乱：选关卡 → 选助战 → 识别出战 → 开始任务 → 战斗。"""
        order = [
            "日常-选择可用难度",
            "助战-选择",
            "战斗-识别出战从者",
            "战斗-点开始任务",
            "战斗-进入战斗",
        ]
        # 用「A 的 next 里能不能走到 B」判断先后，避免受遍历顺序影响
        for a, b in zip(order, order[1:]):
            reach = self._reachable(a)
            self.assertIn(b, reach, f"{a} 之后到不了 {b}")

    def test_main_chain_ends_at_main_ui(self):
        """闭环终点是主界面（收尾-已在主界面 是终点，没有 next）。"""
        node = self.nodes["收尾-已在主界面"]
        self.assertEqual(_next_of(node), [], "收尾终点不该有 next")
        reach = self._reachable("主线调度")
        self.assertIn("收尾-已在主界面", reach)

    def test_support_selection_continues_to_battle(self):
        """选完助战必须接回编队页继续，否则永远打不了。"""
        self.assertIn("战斗-识别出战从者", _next_of(self.nodes["助战-选择"]))

    def test_daily_chain_resets_between_subtasks(self):
        """日常三个子任务之间必须复位回主界面。"""
        reach = self._reachable("日常调度")
        for expected in ("友情十连", "礼物盒整理", "种树", "日常-复位-1", "日常-复位-2", "日常-复位-3"):
            self.assertIn(expected, reach, f"日常链路缺 {expected}")

    def test_daily_subtasks_do_not_block_each_other(self):
        """子流程认不出来时要能落到复位节点继续往下（失败不阻塞后续）。"""
        for entry in ("友情十连", "礼物盒整理", "种树"):
            nxt = _next_of(self.nodes[entry])
            self.assertGreaterEqual(
                len(nxt), 2, f"{entry} 只有一个 next，子流程失败会中断整条日常链"
            )
            self.assertTrue(
                any(t.startswith("日常-复位") for t in nxt),
                f"{entry} 认不出时没有落到复位节点",
            )


class TestEnsureHome(unittest.TestCase):
    """归位状态机（agent/flow/ensure_home.py）。"""

    def _nav(self, pages, clicks=None):
        from agent.flow.ensure_home import EnsureHome

        frames = list(pages)
        clicked: list[tuple[int, int]] = []
        sleeps: list[float] = []

        def screencap():
            # 最后一帧重复返回：主界面要「复核」一帧才算归位完成（confirm_main_frames=2），
            # 其余用例的末帧都是主界面，不重复的话复核那步会拿到 None（截图失败）。
            if not frames:
                return None
            if len(frames) > 1:
                return frames.pop(0)
            return frames[0]

        def click(x, y):
            clicked.append((x, y))
            return True

        nav = EnsureHome(screencap, click, _FakeLibrary(), sleep=sleeps.append, max_steps=10)
        return nav, clicked, sleeps

    def test_already_home_does_nothing(self):
        """已经在主界面 → 不点任何东西。"""
        nav, clicked, _ = self._nav([_FakeFrame(main_ui=True)])
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(clicked, [])

    def test_title_page_is_tapped(self):
        """标题页 → 点标题提示推进。"""
        nav, clicked, _ = self._nav(
            [_FakeFrame(title=True), _FakeFrame(main_ui=True)]
        )
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(len(clicked), 1)
        self.assertTrue(any("title" in line for line in result.trace))

    def test_popup_is_closed(self):
        """公告弹窗 → 点右上角关闭。"""
        nav, clicked, _ = self._nav(
            [_FakeFrame(close=True), _FakeFrame(main_ui=True)]
        )
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(len(clicked), 1)
        self.assertTrue(any("close_popup" in line for line in result.trace))

    def test_web_popup_variant_is_closed(self):
        """网页活动弹窗的「×」是**另一个变体**，也要能关（实机曾卡在这里 45 步）。"""
        nav, clicked, _ = self._nav(
            [_FakeFrame(close_web=True), _FakeFrame(main_ui=True)]
        )
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(len(clicked), 1)
        self.assertTrue(any("close_web_popup" in line for line in result.trace))

    def test_stamina_done_dialog_is_closed(self):
        """体力合成成功弹窗没有左上角返回，归位要先点底部「关闭」。"""
        nav, clicked, _ = self._nav(
            [_FakeFrame(stamina_done=True), _FakeFrame(main_ui=True)]
        )
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(clicked, [(640, 552)])
        self.assertTrue(any("stamina_done_close" in line for line in result.trace))

    def test_stamina_exchange_dialog_is_cancelled(self):
        """兑换弹窗先点「取消」退回行动力回复页，再走关闭。"""
        nav, clicked, _ = self._nav(
            [_FakeFrame(stamina_cancel=True), _FakeFrame(main_ui=True)]
        )
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(len(clicked), 1)
        self.assertTrue(any("stamina_exchange_cancel" in line for line in result.trace))

    def test_stamina_recover_page_is_closed(self):
        """行动力回复页底部「关闭」也要被归位状态机识别。"""
        nav, clicked, _ = self._nav(
            [_FakeFrame(stamina_recover=True), _FakeFrame(main_ui=True)]
        )
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(clicked, [(640, 616)])
        self.assertTrue(any("stamina_recover_close" in line for line in result.trace))

    def test_stamina_dialog_wins_over_main_ui_anchor(self):
        """弹窗盖在主界面上时，左上角「通知」仍可见，不能误判已归位。

        实机回归（2026-12-12）：兑换弹窗打开时 main_ui 命中，归位直接返回
        「已在主界面」，随后点行动力加号被弹窗挡住，体力合成 20s 超时。
        """
        nav, clicked, _ = self._nav(
            [
                _FakeFrame(main_ui=True, stamina_cancel=True),
                _FakeFrame(main_ui=True),
            ]
        )
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(len(clicked), 1)
        self.assertTrue(any("stamina_exchange_cancel" in line for line in result.trace))
        self.assertEqual(result.trace[-1], "[3] 已在主界面")

    def test_center_popup_dialog_wins_over_main_ui_anchor(self):
        """终端居中弹窗（登录奖励等）也盖在终端上（左上「通知」仍可见），不能误判已归位。

        实机回归（2026-12-17）：冷启动到终端后弹出「连续登录奖励」，main_ui 在
        弹窗后面仍命中 0.993 → 旧版归位直接返回「已在主界面」，弹窗留给后续任务。
        """
        nav, clicked, _ = self._nav(
            [
                _FakeFrame(main_ui=True, center_popup=True),
                _FakeFrame(main_ui=True),
            ]
        )
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(len(clicked), 1)
        self.assertTrue(any("center_popup_close" in line for line in result.trace))
        self.assertEqual(result.trace[-1], "[3] 已在主界面")

    def test_center_popup_real_frames(self):
        """真实帧回归：登录奖励弹窗帧先点「关闭」，再在主界面帧结束。"""
        from agent.flow.ensure_home import EnsureHome
        from agent.infra.imaging import load_image

        frames = [
            load_image(str(ROOT / "tests/fixtures/captures/login/05_login_bonus.png")),
            load_image(str(ROOT / "tests/fixtures/captures/enter-quest/04_home.png")),
        ]
        clicked: list[tuple[int, int]] = []
        nav = EnsureHome(
            lambda: frames[0] if len(frames) == 1 else (frames.pop(0) if frames else None),
            lambda x, y: clicked.append((x, y)) or True,
            _real_library(),
            sleep=lambda _s: None,
            max_steps=5,
        )
        result = nav.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(len(clicked), 1, f"应点一次居中弹窗「关闭」: {clicked}")
        self.assertTrue(any("center_popup_close" in line for line in result.trace))
        self.assertEqual(result.trace[-1], "[3] 已在主界面")

    def test_announcement_popping_after_main_ui_is_closed_then_confirmed(self):
        """实机回归（2026-12-19 14:51）：「游戏公告」在主界面出现后才延迟弹出 0.5s。

        旧版 EnsureHome 看到一帧主界面就返回，0.5s 后公告才弹出来，后续
        「确认主界面」节点只认 main_ui 连续 20s 全 miss（公告页 0.31）→ 任务失败。
        现在看到主界面要隔 1.5s 复核：弹出了公告就点 ×，然后重新确认主界面。
        """
        nav, clicked, _ = self._nav(
            [
                _FakeFrame(main_ui=True),
                _FakeFrame(ann_title=True, close=True),
                _FakeFrame(main_ui=True),
            ]
        )
        result = nav.run()
        self.assertTrue(result.ok, result.trace)
        self.assertEqual(len(clicked), 1, f"应点一次公告「×」: {clicked}")
        self.assertTrue(any("复核" in line for line in result.trace), result.trace)
        self.assertTrue(any("close_popup" in line for line in result.trace), result.trace)
        self.assertEqual(result.trace[-1], "[4] 已在主界面")

    def test_announcement_title_without_close_button_does_not_click(self):
        """公告页标题在、但找不到关闭按钮 → fail-closed，不乱点。"""
        nav, clicked, _ = self._nav([_FakeFrame(ann_title=True)])
        result = nav.run()
        self.assertFalse(result.ok)
        self.assertEqual(clicked, [])
        self.assertTrue(any("未识别" in line for line in result.trace))

    def test_announcement_real_frame_is_closed_then_confirmed(self):
        """真实帧回归（2026-12-19 实机抓帧「终章开幕」公告，内容与 11-07 夹具完全不同）。

        主界面帧 → 新公告帧（只认标题+×）→ 点 × @ (1241,32) → 主界面复核完成。
        """
        from agent.flow.ensure_home import EnsureHome
        from agent.infra.imaging import load_image

        home = load_image(str(ROOT / "tests/fixtures/captures/enter-quest/04_home.png"))
        ann = load_image(
            str(ROOT / "tests/fixtures/captures/login/07_announcement_20261219.png")
        )
        frames = [home, ann, home]
        clicked: list[tuple[int, int]] = []
        nav = EnsureHome(
            lambda: frames[0] if len(frames) == 1 else frames.pop(0),
            lambda x, y: clicked.append((x, y)) or True,
            _real_library(),
            sleep=lambda _s: None,
            max_steps=6,
        )
        result = nav.run()
        self.assertTrue(result.ok, result.reason + " " + " | ".join(result.trace))
        self.assertEqual(len(clicked), 1, f"应点一次公告「×」: {clicked}")
        self.assertTrue(any("close_popup" in line for line in result.trace), result.trace)
        self.assertEqual(result.trace[-1], "[4] 已在主界面")

    def test_title_2_0_real_frame_is_tapped_then_home(self):
        """终章 2.0 白底小字号标题页：归位必须点中央推进，不能因导航缺口空转。"""
        from agent.flow.ensure_home import EnsureHome, TAP_CENTER
        from agent.infra.imaging import load_image

        title = load_image(str(ROOT / "tests/fixtures/captures/login/08_title_2_0.png"))
        home = load_image(str(ROOT / "tests/fixtures/captures/enter-quest/04_home.png"))
        frames = [title, home]
        clicked: list[tuple[int, int]] = []
        nav = EnsureHome(
            lambda: frames[0] if len(frames) == 1 else frames.pop(0),
            lambda x, y: clicked.append((x, y)) or True,
            _real_library(),
            sleep=lambda _s: None,
            max_steps=6,
        )
        result = nav.run()
        self.assertTrue(result.ok, result.reason + " " + " | ".join(result.trace))
        self.assertEqual(clicked, [TAP_CENTER], result.trace)
        self.assertTrue(any("title_center" in line for line in result.trace), result.trace)

    def test_unknown_frame_does_not_click(self):
        """认不出的画面**不点**（fail-closed）。"""
        nav, clicked, sleeps = self._nav([_FakeFrame(), _FakeFrame(main_ui=True)])
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(len(clicked), 0, "认不出的画面不能点")
        self.assertTrue(any("未识别" in line for line in result.trace))

    def test_chinese_back_button_is_recognized(self):
        """编队页/助战页的左上角是**中文「◀ 返回」**，不是日文「戻る」。"""
        nav, clicked, _ = self._nav(
            [_FakeFrame(back_zh=True), _FakeFrame(main_ui=True)]
        )
        result = nav.run()
        self.assertTrue(result.ok)
        self.assertEqual(len(clicked), 1)
        self.assertTrue(any("back_zh" in line for line in result.trace))

    def test_gives_up_after_max_steps(self):
        """一直认不出 → 失败，不无限等。"""
        nav, _, _ = self._nav([_FakeFrame() for _ in range(20)])
        result = nav.run()
        self.assertFalse(result.ok)
        self.assertIn("步内未回到主界面", result.reason)


class _FakeFrame:
    """只带标记的假帧。"""

    def __init__(
        self,
        *,
        main_ui=False,
        title=False,
        close=False,
        splash=False,
        back=False,
        back_zh=False,
        close_web=False,
        stamina_done=False,
        stamina_cancel=False,
        stamina_recover=False,
        center_popup=False,
        ann_title=False,
    ):
        self.main_ui = main_ui
        self.title = title
        self.close = close
        self.splash = splash
        self.back = back
        self.back_zh = back_zh
        self.close_web = close_web
        self.stamina_done = stamina_done
        self.stamina_cancel = stamina_cancel
        self.stamina_recover = stamina_recover
        self.center_popup = center_popup
        self.ann_title = ann_title


class _FakeHit:
    def __init__(self, matched: bool):
        self.matched = matched
        self.score = 1.0 if matched else 0.0
        self.center = (100, 100)


class _FakeLibrary:
    """按假帧的标记决定命中与否。"""

    def match(self, frame, tpl, roi=None, seq=0, ts=0.0):
        from agent.flow import ensure_home as eh

        if tpl == eh.TPL_MAIN_UI:
            return _FakeHit(bool(getattr(frame, "main_ui", False)))
        if tpl == eh.TPL_TITLE:
            return _FakeHit(bool(getattr(frame, "title", False)))
        if tpl == eh.TPL_CLOSE:
            return _FakeHit(bool(getattr(frame, "close", False)))
        if tpl == eh.TPL_CLOSE_WEB:
            return _FakeHit(bool(getattr(frame, "close_web", False)))
        if tpl == eh.TPL_STAMINA_DONE:
            return _FakeHit(bool(getattr(frame, "stamina_done", False)))
        if tpl == eh.TPL_STAMINA_DONE_CLOSE:
            return _FakeHit(bool(getattr(frame, "stamina_done", False)))
        if tpl == eh.TPL_STAMINA_EXCHANGE_CANCEL:
            return _FakeHit(bool(getattr(frame, "stamina_cancel", False)))
        if tpl == eh.TPL_STAMINA_RECOVER_CLOSE:
            return _FakeHit(bool(getattr(frame, "stamina_recover", False)))
        if tpl == eh.TPL_CENTER_POPUP_CLOSE:
            return _FakeHit(bool(getattr(frame, "center_popup", False)))
        if tpl == eh.TPL_ANN_TITLE:
            return _FakeHit(bool(getattr(frame, "ann_title", False)))
        if tpl == eh.TPL_SPLASH:
            return _FakeHit(bool(getattr(frame, "splash", False)))
        if tpl == eh.TPL_CLEAR_CACHE:
            return _FakeHit(False)
        if tpl == eh.TPL_BACK_ZH:
            return _FakeHit(bool(getattr(frame, "back_zh", False)))
        if tpl == eh.TPL_BACK:
            return _FakeHit(bool(getattr(frame, "back", False)))
        return _FakeHit(False)


class TestBackTemplates(unittest.TestCase):
    """中文「◀ 返回」和日文「戻る」必须是两个模板，且各自判别力够用。

    实机踩坑（2026-11-10）：归位模块只认日文 back.png，在编队页上
    连续 30 步「画面未识别」——中文客户端的编队页/助战页用的是中文「◀ 返回」。
    """

    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(
            ROOT / "assets/resource/base/templates.json", ROOT / "assets/resource"
        )
        cls.support = ROOT / "tests/fixtures/captures/support"
        cls.enter = ROOT / "tests/fixtures/captures/enter-quest"

    def _frame(self, path):
        from agent.infra.imaging import load_image

        return load_image(str(path))

    def test_chinese_back_hits_formation_and_support_pages(self):
        """编队页 / 助战选择页 → 中文「返回」命中。"""
        for name in ("04_formation.png", "05_guest_filled.png", "01_list.png"):
            hit = self.lib.match(
                self._frame(self.support / name), "back_zh.png", roi=(40, 0, 140, 80)
            )
            self.assertGreaterEqual(hit.score, 0.95, f"{name} 应命中中文返回")

    def test_chinese_back_does_not_hit_other_pages(self):
        """日文页面 / 主界面上不能误命中。"""
        for name in ("01_gate_page.png", "02_daily_list.png", "04_home.png"):
            hit = self.lib.match(
                self._frame(self.enter / name), "back_zh.png", roi=(40, 0, 140, 80)
            )
            self.assertLess(hit.score, 0.8, f"{name} 不该命中中文返回")

    def test_japanese_back_hits_quest_list_pages(self):
        """日文「戻る」在关卡列表类页面命中（原有模板不能退化）。"""
        for name in ("01_gate_page.png", "02_daily_list.png"):
            hit = self.lib.match(
                self._frame(self.enter / name), "back.png", roi=(40, 0, 140, 80)
            )
            self.assertGreaterEqual(hit.score, 0.95, f"{name} 应命中日文返回")


class TestReturnHomeChapterMap(unittest.TestCase):
    """章节地图左上角是「管理室」，不是「返回」。

    实机踩坑（2026-12-12）：Traum 章节地图上 back.png 最高 0.542、
    main_ui 0.802，旧版「回主界面」空转到 20s 超时失败；点「管理室」
    会经加载页回主界面。这里把模板判别力和 pipeline 接线一起钉死。
    """

    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(
            ROOT / "assets/resource/base/templates.json", ROOT / "assets/resource"
        )
        cls.frames = ROOT / "tests/fixtures/captures/return-home"

    def _frame(self, name):
        from agent.infra.imaging import load_image

        return load_image(str(self.frames / name))

    def test_chapter_map_hits_myroom_template(self):
        hit = self.lib.match(
            self._frame("07_chapter_map.png"), "btn_myroom_zh.png", roi=(0, 0, 280, 110)
        )
        self.assertGreaterEqual(hit.score, 0.99, "章节地图应命中「管理室」")

    def test_home_does_not_hit_myroom_template(self):
        hit = self.lib.match(
            self._frame("05_home.png"), "btn_myroom_zh.png", roi=(0, 0, 280, 110)
        )
        self.assertLess(hit.score, 0.85, "主界面「通知」不应误命中「管理室」")

    def test_return_home_has_myroom_branch(self):
        nodes = _load_nodes()
        self.assertIn("回主界面-管理室", nodes)
        self.assertIn("回主界面-管理室", _next_of(nodes["回主界面"]))
        node = nodes["回主界面-管理室"]
        self.assertEqual(node["recognition"]["param"]["template"], "btn_myroom_zh.png")
        self.assertGreaterEqual(node["recognition"]["param"]["threshold"], 0.9)


class TestReturnHomeOrdealCall(unittest.TestCase):
    """终章地图用中文「返回」，退回地球地图后用第二个「管理室」变体。

    实机踩坑（2026-12-12）：
    - 终章入口（南极海上空）左上角是中文「◀ 返回」，back.png 只有 0.454；
    - 点返回落到 Ordeal Call 地球地图，那里 `btn_myroom_zh.png` 只有 0.8976
      （低于 0.92），管理室分支不命中，任务仍会失败。
    两个地图各有一个「管理室」视觉变体，必须都挂上。
    """

    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(
            ROOT / "assets/resource/base/templates.json", ROOT / "assets/resource"
        )
        cls.frames = ROOT / "tests/fixtures/captures/return-home"

    def _frame(self, name):
        from agent.infra.imaging import load_image

        return load_image(str(self.frames / name))

    def test_ordeal_call_map_uses_chinese_back(self):
        hit = self.lib.match(
            self._frame("08_ordeal_call_map.png"), "back_zh.png", roi=(40, 0, 140, 80)
        )
        self.assertGreaterEqual(hit.score, 0.99, "终章地图应命中中文返回")
        jp = self.lib.match(
            self._frame("08_ordeal_call_map.png"), "back.png", roi=(40, 0, 140, 80)
        )
        self.assertLess(jp.score, 0.6, "终章地图不该命中日文戻る")

    def test_earth_map_needs_second_myroom_variant(self):
        frame = self._frame("09_earth_map.png")
        old = self.lib.match(frame, "btn_myroom_zh.png", roi=(0, 0, 280, 110))
        new = self.lib.match(frame, "btn_myroom_oc_zh.png", roi=(0, 0, 280, 110))
        self.assertLess(old.score, 0.92, "旧模板在地球地图应低于阈值")
        self.assertGreaterEqual(new.score, 0.99, "地球地图应命中新变体")

    def test_traum_map_still_uses_first_variant(self):
        frame = self._frame("07_chapter_map.png")
        old = self.lib.match(frame, "btn_myroom_zh.png", roi=(0, 0, 280, 110))
        new = self.lib.match(frame, "btn_myroom_oc_zh.png", roi=(0, 0, 280, 110))
        self.assertGreaterEqual(old.score, 0.99, "Traum 地图应继续命中旧模板")
        self.assertLess(new.score, 0.92, "新变体在 Traum 地图应低于阈值")

    def test_return_home_has_both_myroom_branches(self):
        nodes = _load_nodes()
        self.assertIn("回主界面-管理室-终章", nodes)
        self.assertIn("回主界面-返回中文", nodes)
        nxt = _next_of(nodes["回主界面"])
        self.assertIn("回主界面-返回中文", nxt)
        self.assertIn("回主界面-管理室", nxt)
        self.assertIn("回主界面-管理室-终章", nxt)
        node = nodes["回主界面-管理室-终章"]
        self.assertEqual(
            node["recognition"]["param"]["template"], "btn_myroom_oc_zh.png"
        )


if __name__ == "__main__":
    unittest.main()
