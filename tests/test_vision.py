"""识别层测试：绿幕掩码、逐模板阈值、短间隔循环。

需要 cv2 的用例在无 cv2 的解释器上自动跳过（系统 Python 没装 cv2，
用 MaaFGO 自带 Python 跑全量）。

    G:\\FGO_Auto\\MaaFGO\\python\\python.exe -m unittest tests.test_vision -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.fake.frame_source import FakeFrameSource, ListStopToken  # noqa: E402

MANIFEST = ROOT / "assets" / "resource" / "base" / "templates.json"
IMAGE_ROOT = ROOT / "assets" / "resource"
# 测试帧一律取自入库的 tests/fixtures/captures（不再依赖 gitignored 的 captures/）
FIXTURES = ROOT / "tests" / "fixtures" / "captures"
CAPTURES = FIXTURES / "20261108-161000"
# 编队页（有「开始任务」按钮）与每日任务列表的真实夹具帧
FORMATION_FRAME = FIXTURES / "formation" / "06_user_team.png"
DAILY_FRAME = FIXTURES / "daily" / "01_mid_done.png"


def _has_cv2() -> bool:
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


HAS_CV2 = _has_cv2()
needs_cv2 = unittest.skipUnless(HAS_CV2, "需要 cv2/numpy，用 MaaFGO 自带 Python 跑")


class TestLoopSemantics(unittest.TestCase):
    """不依赖 cv2 的部分：循环的帧数、停止、超时语义。"""

    def test_empty_names_is_error(self):
        from agent.vision.watcher import watch

        result = watch(FakeFrameSource([]), _StubLibrary(), [])
        self.assertEqual(result.reason, "error")
        self.assertEqual(result.frames, 0)

    def test_timeout_counts_frames(self):
        from agent.vision.watcher import watch

        source = FakeFrameSource([object()])
        result = watch(source, _StubLibrary(), ["x"], timeout=0.05)
        self.assertEqual(result.reason, "timeout")
        self.assertGreater(result.frames, 0, "超时前必须真的截过帧，不能空转")

    def test_stop_is_honoured(self):
        from agent.vision.watcher import watch

        source = FakeFrameSource([object()])
        result = watch(source, _StubLibrary(), ["x"], timeout=10, stop=ListStopToken(2).should_stop)
        self.assertEqual(result.reason, "stopped")
        self.assertLess(result.frames, 10, "收到停止信号后必须立刻退出")

    def test_screenshot_failure_does_not_crash(self):
        from agent.vision.watcher import watch

        source = FakeFrameSource([None, None])
        result = watch(source, _StubLibrary(), ["x"], timeout=0.05)
        self.assertIn(result.reason, {"error", "timeout"})


class _StubLibrary:
    """watch 只用 first_hit，这里给一个永远不命中的桩。"""

    def first_hit(self, frame, names, *, seq=0, ts=0.0):
        return None, {}


@needs_cv2
class TestGreenMask(unittest.TestCase):
    def test_detects_pure_green_chroma_key(self):
        import numpy as np
        from agent.vision.matcher import green_mask_of

        image = np.full((40, 40, 3), 255, dtype=np.uint8)
        image[:, :20] = (0, 255, 0)  # BGR 纯绿
        mask, ratio = green_mask_of(image)
        self.assertIsNotNone(mask, "纯绿背景必须被识别为抠图模板")
        self.assertAlmostEqual(ratio, 0.5, places=2)
        self.assertEqual(int(mask[0, 0]), 0, "绿幕像素应被置为透明")
        self.assertEqual(int(mask[0, -1]), 255, "前景像素应参与匹配")

    def test_plain_template_has_no_mask(self):
        import numpy as np
        from agent.vision.matcher import green_mask_of

        image = np.random.default_rng(0).integers(0, 255, (40, 40, 3), dtype=np.uint8)
        mask, ratio = green_mask_of(image)
        self.assertIsNone(mask)
        self.assertLess(ratio, 0.15)


@needs_cv2
class TestWhiteMask(unittest.TestCase):
    def test_detects_white_text_only(self):
        import numpy as np
        from agent.vision.matcher import white_mask_of

        image = np.zeros((30, 40, 3), np.uint8)  # 黑底
        image[8:18, 12:28] = 255  # 白字
        mask, ratio = white_mask_of(image)
        self.assertEqual(int(mask[10, 20]), 255, "白字像素应参与匹配")
        self.assertEqual(int(mask[2, 2]), 0, "背景像素应忽略")
        self.assertGreater(ratio, 0.1)

    def test_title_2_0_template_only_matches_new_theme(self):
        """终章 2.0 白底小字号「点击屏幕」：只认文字框，不误伤旧主题/其它页。"""
        from agent.infra.imaging import load_image
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        new_frame = load_image(str(FIXTURES / "login" / "08_title_2_0.png"))
        hit = lib.match(new_frame, "login/点击屏幕_2.0.png")
        self.assertTrue(hit.matched, f"2.0 标题页应命中，实际 {hit.score:.3f}")
        self.assertGreaterEqual(hit.score, 0.99)
        cx, cy = hit.center
        self.assertTrue(600 <= cx <= 681 and 536 <= cy <= 553, f"点击落点应在文字内: {hit.box}")
        for rel in (
            "tests/fixtures/captures/20261108-195814/title.png",
            "tests/fixtures/captures/20261108-223440/title.png",
            "tests/fixtures/captures/login/02_title.png",
            "tests/fixtures/captures/return-home/05_home.png",
        ):
            old_frame = load_image(str(ROOT / rel))
            miss = lib.match(old_frame, "login/点击屏幕_2.0.png")
            self.assertFalse(miss.matched, f"{rel}: 2.0 模板不应误命中，实际 {miss.score:.3f}")

    def test_title_templates_match_both_states(self):
        """标题页换肤（LB6 前/后），白字掩码跨页匹配。

        背景从浅蓝白变深蓝紫、按钮位置上下偏移，但白字本身稳定。
        """
        from agent.infra.imaging import load_image
        from agent.vision.matcher import TemplateLibrary

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        for rel in ("tests/fixtures/captures/20261108-195814/title.png", "tests/fixtures/captures/20261108-223440/title.png"):
            frame = load_image(str(ROOT / rel))
            for name in ("login/点击屏幕.png", "login/清除缓存.png"):
                hit = lib.match(frame, name)
                self.assertTrue(hit.matched, f"{rel}: {name} 应命中，实际 {hit.score:.3f}")


@needs_cv2
class TestLibrary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)

    def test_all_specs_have_threshold(self):
        """已验证的模板必须有独立阈值；未验证的允许为空（它们还不参与决策）。"""
        import json

        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
        verified = {
            name for name, meta in data["templates"].items()
            if meta.get("status") == "verified"
        }
        missing = [n for n in self.lib.missing_threshold() if n in verified]
        self.assertEqual(missing, [], "已验证的模板必须给出阈值，否则可能退化成全局阈值")

    def test_manifest_declares_green_templates(self):
        green = [n for n in self.lib.names() if self.lib.spec(n).needs_green_mask]
        self.assertIn("菜单.png", green)
        self.assertIn("battle/scene_main_battle.png", green)
        # 反例：普通模板不应被误判成绿幕
        self.assertNotIn("main_ui.png", green)

    def test_green_template_only_works_with_mask(self):
        """核心回归：绿幕模板若漏掉掩码，分值会崩到阈值以下。"""
        from agent.infra.imaging import load_image
        import numpy as np
        import cv2

        spec = self.lib.spec("菜单.png")
        image = load_image(str(CAPTURES / "home.png"))
        hit = self.lib.match(image, "菜单.png")
        self.assertTrue(hit.green_masked, "匹配时必须走掩码路径")
        self.assertTrue(hit.matched, f"加掩码应命中，实际 {hit.score}")

        tpl = load_image(str(spec.path))
        plain = float(cv2.matchTemplate(image, tpl, cv2.TM_CCOEFF_NORMED).max())
        self.assertLess(plain, spec.threshold, "不加掩码本就该匹配不上，这正是守卫要拦的情况")

    def test_known_scores_match_manifest(self):
        """清单里记录的实测值必须能复现，否则说明模板或阈值漂了。

        帧文件全部取自 tests/fixtures/captures（入库的真实截图）。
        """
        from agent.infra.imaging import load_image

        cases = [
            ("main_ui.png", "20261108-161000/home.png", 0.95),
            ("chaldea_gate/主界面页签-迦勒底之门.png", "20261108-161000/home.png", 0.95),
            ("chaldea_gate/日常副本.png", "enter-quest/01_gate_page.png", 0.95),
            ("chaldea_gate/scene_gate_title.png", "enter-quest/01_gate_page.png", 0.95),
            ("battle/开始任务.png", "formation/06_user_team.png", 0.95),
            ("battle/scene_main_battle.png", "20261108-161000/battle_skill.png", 0.98),
            ("battle/scene_command_selection.png", "20261108-161000/battle_card.png", 0.98),
        ]
        for name, frame, threshold in cases:
            with self.subTest(template=name):
                image = load_image(str(FIXTURES / frame))
                hit = self.lib.match(image, name)
                self.assertGreaterEqual(hit.score, threshold, f"{name} 在 {frame} 上掉分了")

    def test_first_hit_respects_priority(self):
        """next 列表语义：先命中的先返回，而不是分值最高的。"""
        from agent.infra.imaging import load_image

        image = load_image(str(CAPTURES / "home.png"))
        hit, hits = self.lib.first_hit(image, ["main_ui.png", "菜单.png"])
        self.assertIsNotNone(hit)
        self.assertEqual(hit.name, "main_ui.png")
        self.assertTrue(hits["菜单.png"].matched, "两个都命中时，仍按顺序取第一个")

    def test_frame_size_mismatch_is_miss_not_crash(self):
        import numpy as np

        tiny = np.zeros((40, 40, 3), dtype=np.uint8)
        hit = self.lib.match(tiny, "chaldea_gate/日常副本.png")
        self.assertFalse(hit.matched)
        self.assertEqual(hit.score, 0.0)

    def test_for_page_lookup(self):
        names = self.lib.for_page("home")
        self.assertIn("main_ui.png", names)
        self.assertIn("菜单.png", names)
        self.assertNotIn("battle/开始任务.png", names)

    def test_page_candidates_exclude_shared(self):
        names = self.lib.page_candidates()
        self.assertNotIn("菜单.png", names, "共享 UI 不能当页面锚点")
        self.assertNotIn("back.png", names, "返回按钮多页共用，不是页面特征")
        self.assertIn("main_ui.png", names)
        self.assertIn("chaldea_gate/scene_gate_title.png", names)

    def test_page_candidates_prefer_anchors(self):
        names = self.lib.page_candidates()
        first_page_anchor = min(
            i for i, n in enumerate(names) if self.lib.spec(n).role == "page_anchor"
        )
        first_click_target = min(
            (i for i, n in enumerate(names) if self.lib.spec(n).role == "click_target"),
            default=len(names),
        )
        self.assertLess(first_page_anchor, first_click_target,
                        "页面标题应排在入口按钮之前，否则页面名会报成一个按钮名")


@needs_cv2
class TestWatchWithRealFrames(unittest.TestCase):
    def test_hits_after_n_frames(self):
        from agent.infra.imaging import load_image
        from agent.vision.matcher import TemplateLibrary
        from agent.vision.watcher import watch

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        miss = load_image(str(CAPTURES / "battle_card.png"))
        hit_frame = load_image(str(CAPTURES / "home.png"))

        source = FakeFrameSource([miss, miss, hit_frame])
        result = watch(source, lib, ["main_ui.png"], timeout=5.0)
        self.assertEqual(result.reason, "hit")
        self.assertEqual(result.frames, 3, "必须在前两帧未命中后继续，第三帧命中")
        self.assertEqual(result.hit.name, "main_ui.png")
        self.assertGreater(result.hit.score, 0.95)

    def test_no_fixed_sleep_between_frames(self):
        """两帧之间不允许固定 sleep。

        假帧源会无限重复最后一帧，所以轮次由超时决定而不是帧数。
        判据是「帧率」：固定 sleep 1s 的轮询只能跑到 1 帧/秒，
        这里必须高两个数量级。
        """
        from agent.infra.imaging import load_image
        from agent.vision.matcher import TemplateLibrary
        from agent.vision.watcher import watch

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        miss = load_image(str(CAPTURES / "battle_card.png"))
        source = FakeFrameSource([miss])
        result = watch(source, lib, ["main_ui.png"], timeout=0.4, min_interval=0.0)
        self.assertEqual(result.reason, "timeout")
        fps = result.frames / result.elapsed
        self.assertGreater(fps, 200, f"识别循环只有 {fps:.0f} 帧/秒，说明中间插了固定延时")

    def test_min_interval_throttles(self):
        from agent.infra.imaging import load_image
        from agent.vision.matcher import TemplateLibrary
        from agent.vision.watcher import watch

        lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        miss = load_image(str(CAPTURES / "battle_card.png"))
        source = FakeFrameSource([miss] * 20)
        result = watch(source, lib, ["main_ui.png"], timeout=0.25, min_interval=0.05)
        self.assertLessEqual(result.frames, 8, "min_interval 应把轮次压下来")
        self.assertGreaterEqual(result.elapsed, 0.2)


@needs_cv2
class TestClassify(unittest.TestCase):
    """「认不出」必须分两种：画面在动（过场）vs 画面静止（未知页）。"""

    @classmethod
    def setUpClass(cls):
        from agent.infra.imaging import load_image
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        cls.home = load_image(str(CAPTURES / "home.png"))
        cls.formation = load_image(str(FORMATION_FRAME))
        cls.battle_card = load_image(str(CAPTURES / "battle_card.png"))

    def test_page_on_first_frame(self):
        from agent.vision.classify import PAGE, snapshot

        source = FakeFrameSource([self.home])
        snap = snapshot(source, self.lib, ["main_ui.png"], timeout=1.0)
        self.assertEqual(snap.state, PAGE)
        self.assertEqual(snap.frames, 1, "命中就该立刻返回，不应多截")
        self.assertEqual(snap.page, "main_ui.png")

    def test_transition_when_screen_keeps_changing(self):
        from agent.vision.classify import TRANSITION, snapshot

        # 两帧交替 → 一直有差异；「日常副本」在这两页都不会命中
        source = FakeFrameSource([self.home, self.formation])
        snap = snapshot(source, self.lib, ["chaldea_gate/日常副本.png"], timeout=0.4, static_grace=0.1)
        self.assertEqual(snap.state, TRANSITION)
        self.assertTrue(snap.moving)

    def test_unidentified_exits_early_when_static(self):
        from agent.vision.classify import UNIDENTIFIED, snapshot

        source = FakeFrameSource([self.home])  # 同一帧重复，画面完全静止
        snap = snapshot(source, self.lib, ["chaldea_gate/日常副本.png"],
                        timeout=3.0, static_grace=0.2)
        self.assertEqual(snap.state, UNIDENTIFIED)
        self.assertFalse(snap.moving)
        self.assertLess(snap.elapsed, 1.5, "静止未知页必须提前退出，不能等满 timeout")

    def test_black_frame_is_not_a_hit(self):
        """黑帧/纯色帧不能因为相关系数除零被判成命中。"""
        import numpy as np

        black = np.zeros((720, 1280, 3), dtype=np.uint8)
        for name in ("main_ui.png", "菜单.png", "battle/scene_main_battle.png"):
            with self.subTest(template=name):
                hit = self.lib.match(black, name)
                self.assertFalse(hit.matched, f"{name} 在黑帧上误命中 {hit.score}")


class _ListFakeSource:
    """列表假帧源：画面只由「滑动」改变，截图本身不推进位置。

    这样才能测出 scan_list 的边界判据——如果截图自己就换帧，
    帧间差异永远非零，边界永远检测不到。
    """

    def __init__(self, frames):
        import time as _time

        self._frames = list(frames)
        self._i = 0
        self._seq = 0
        self._time = _time

    @property
    def index(self) -> int:
        return self._i

    def advance(self) -> None:
        self._i = min(self._i + 1, len(self._frames) - 1)

    def capture(self):
        from agent.infra.frame_source import Frame

        self._seq += 1
        return Frame(self._frames[self._i], self._time.monotonic(), self._seq, "fake")

    def latest(self, max_age: float = 0.5):
        from agent.infra.frame_source import Frame

        return Frame(self._frames[self._i], self._time.monotonic(), self._seq, "fake")


@needs_cv2
class TestScanList(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agent.infra.imaging import load_image
        from agent.vision.matcher import TemplateLibrary

        cls.lib = TemplateLibrary(MANIFEST, IMAGE_ROOT)
        cls.battle = load_image(str(CAPTURES / "battle_card.png"))
        cls.home = load_image(str(CAPTURES / "home.png"))
        cls.daily = load_image(str(DAILY_FRAME))

    def test_finds_target_after_swiping(self):
        from agent.vision.scan import scan_list

        source = _ListFakeSource([self.battle, self.home, self.daily])
        result = scan_list(
            source, self.lib, "chaldea_gate/scene_daily_title.png",
            swipe_back=source.advance, swipe_forward=source.advance, max_steps=6,
        )
        self.assertTrue(result.found, "第三屏有目标，扫描必须继续直到命中")
        self.assertEqual(result.steps, 2, f"应在 2 步后命中，实际 {result.steps}")

    def test_detects_boundary_when_screen_stops_changing(self):
        from agent.vision.scan import scan_list

        source = _ListFakeSource([self.battle])  # 怎么滑都不变
        result = scan_list(
            source, self.lib, "chaldea_gate/scene_daily_title.png",
            swipe_back=source.advance, swipe_forward=source.advance, max_steps=5,
        )
        self.assertFalse(result.found)
        self.assertIn("back", result.boundaries)
        self.assertIn("forward", result.boundaries)
        self.assertLessEqual(result.steps, 2, "两个方向都到边界就该停，不该空转到 max_steps")


@needs_cv2
class TestServantLibrary(unittest.TestCase):
    """从者识别：立绘库自检 + 合成画面召回 + 空白图拒绝。

    合成画面是这套算法的核心验收：把库里的立绘按 alpha 合成到一张
    1280x720 的深色背景上，再走完整识别流程。5/5 命中才算过 ——
    这正是当初否定 TM_CCORR_NORMED、改用掩码 NCC 的那条判据。
    """

    @classmethod
    def setUpClass(cls):
        import tempfile

        from agent.vision.servant import ServantLibrary

        cls._tmp = tempfile.TemporaryDirectory()
        cls.lib = ServantLibrary(
            ROOT / "assets" / "resource" / "base" / "image",
            cache_dir=cls._tmp.name,
        )

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_library_shape(self):
        self.assertEqual(len(self.lib), 1566, "立绘库张数应与磁盘一致")
        self.assertGreater(len(self.lib.servant_ids()), 400, "从者数应覆盖全图鉴")

    def test_synthetic_paste_recall(self):
        import cv2
        import numpy as np

        from agent.vision.servant import _read_rgba

        # 均匀抽 5 个不同从者，跨越库的前中后段
        picks = [0, len(self.lib) // 4, len(self.lib) // 2, len(self.lib) * 3 // 4, len(self.lib) - 1]
        hits = 0
        detail: list[str] = []
        for k, index in enumerate(picks):
            path = self.lib._files[index]  # noqa: SLF001
            bgr, alpha = _read_rgba(path)

            portrait = cv2.resize(bgr, (200, 200), interpolation=cv2.INTER_AREA)
            mask = cv2.resize(alpha, (200, 200), interpolation=cv2.INTER_AREA)
            canvas = np.full((720, 1280, 3), 28, np.uint8)
            x, y = 520 + k % 3 * 8, 250 + k % 2 * 10
            roi = canvas[y : y + 200, x : x + 200]
            roi[mask > 127] = portrait[mask > 127]

            hit = self.lib.identify_in(canvas, (x - 6, y - 6, 16, 16), sizes=(200,), step=3)
            ok = hit is not None and hit.servant_id == path.parent.name
            hits += int(ok)
            detail.append(
                f"{path.parent.name}: "
                + (hit.describe() if hit else "无结果")
                + ("" if ok else f"  ← 期望 {path.parent.name}")
            )

        self.assertEqual(hits, 5, "合成画面召回必须 5/5：\n" + "\n".join(detail))

    def test_blank_image_is_rejected(self):
        import numpy as np

        blank = np.full((200, 200, 3), 40, np.uint8)
        self.assertIsNone(self.lib.identify_crop(blank), "纯色块不应识别出从者")

    def test_margin_is_meaningful(self):
        """同图近满分、次名 0.33：差值必须显著，否则阈值形同虚设。

        原 `.probe/detail_1280.png` 已随临时目录清理，改用立绘库素材按实测几何
        合成的等价详情页画面（见 tests/fake/servant_frame.py），断言不变。
        """
        from tests.fake.servant_frame import synthetic_detail_canvas

        hit = self.lib.identify_detail_panel(synthetic_detail_canvas(IMAGE_ROOT / "base" / "image"))
        self.assertIsNotNone(hit)
        self.assertEqual(hit.servant_id, "4000100")
        self.assertGreaterEqual(hit.score, 0.85)
        self.assertGreaterEqual(hit.margin, 0.30)


if __name__ == "__main__":
    unittest.main()
