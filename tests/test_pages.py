"""统一页面识别库（agent/vision/pages.py）的回归测试。

页面 → 锚点模板的映射来自 templates.json 的 page_anchor / page_indicator /
phase_indicator + assets/safety/whitelist.json，不手抄第二份；这里用
tests/fixtures/captures 的真实帧把「一帧 → 哪一页」钉死。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CAPTURES = ROOT / "tests" / "fixtures" / "captures"


def _has_cv2() -> bool:
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


needs_cv2 = unittest.skipUnless(_has_cv2(), "需要 cv2 / numpy")


class TestCanonicalPage(unittest.TestCase):
    def test_aliases_merged(self):
        from agent.vision.pages import canonical_page

        self.assertEqual(canonical_page("home_alt"), "home")
        self.assertEqual(canonical_page("daily_quest_list"), "daily")
        self.assertEqual(canonical_page("chaldea_gate"), "quest_gate")
        self.assertEqual(canonical_page("quest_gate_scrolled"), "quest_gate")
        self.assertEqual(canonical_page("login_announcement"), "announcement")
        self.assertEqual(canonical_page("home"), "home")


@needs_cv2
class TestPageRecognizer(unittest.TestCase):
    """真实夹具帧 → 期望页面。"""

    @classmethod
    def setUpClass(cls):
        from agent.vision.matcher import TemplateLibrary
        from agent.vision.pages import PageRecognizer

        cls.lib = TemplateLibrary(
            ROOT / "assets/resource/base/templates.json", ROOT / "assets/resource"
        )
        cls.rec = PageRecognizer(cls.lib)

    def _frame(self, rel: str):
        from agent.infra.imaging import load_image

        return load_image(str(CAPTURES / rel))

    def test_pages_are_canonical(self):
        pages = self.rec.pages()
        for expected in ("home", "daily", "quest_gate", "announcement", "support_select",
                         "formation", "formation_edit", "center_popup", "battle_result"):
            self.assertIn(expected, pages)
        for alias in ("home_alt", "daily_quest_list", "chaldea_gate",
                      "quest_gate_scrolled", "login_announcement"):
            self.assertNotIn(alias, pages, f"{alias} 应已合并到规范页名")

    def test_reference_fixtures_classified(self):
        cases = {
            "enter-quest/04_home.png": "home",
            "enter-quest/01_gate_page.png": "quest_gate",
            "enter-quest/02_daily_list.png": "daily",
            "daily/01_mid_done.png": "daily",
            "enter-quest/03_support.png": "support_select",
            "support/01_list.png": "support_select",
            "support/04_formation.png": "formation",
            "formation/06_user_team.png": "formation",
            "formation/08_empty_support.png": "formation_edit",
            "login/01_announcement.png": "announcement",
            "login/07_announcement_20261219.png": "announcement",
            "login/02_title.png": "login_title",
            "login/08_title_2_0.png": "login_title",
            "login/03_splash.png": "login_splash",
            "login/04_web_popup.png": "web_popup",
            "login/05_login_bonus.png": "center_popup",
            "20261108-154000/battle_skill.png": "battle_skill",
            "20261108-154000/battle_card.png": "battle_card",
            "v3-target-select.png": "battle_card",
            "return-home/01_result_title.png": "battle_result",
            "return-home/02_exp.png": "battle_result",
            "return-home/06_repeat_confirm.png": "battle_result",
            "return-home/07_friend_request.png": "battle_result",
            "v3-result.png": "battle_result",
            "return-home/03_loot.png": "battle_loot",
            "return-home/08_ordeal_call_map.png": "main_story_map",
            # 赛后「关卡列表」帧其实就是每日任务列表（标题「每日任务」+ 底部主菜单条）
            "return-home/04_quest_list.png": "daily",
        }
        for rel, expected in cases.items():
            result = self.rec.recognize(self._frame(rel))
            self.assertEqual(result.page, expected, f"{rel}: {result.describe()}")

    def test_login_pipeline_title_2_0_uses_click_screen_ocr(self):
        """终章 2.0 标题页：调度链必须包含按「点击屏幕」文字的 OCR 与 2.0 模板兜底。"""
        import json

        data = json.loads(
            (ROOT / "assets" / "resource" / "base" / "pipeline" / "10_login.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn("登录-标题页-点击屏幕2OCR", data["登录调度"]["next"])
        self.assertIn("登录-标题页-点击屏幕2模板", data["登录调度"]["next"])
        ocr = data["登录-标题页-点击屏幕2OCR"]["recognition"]
        self.assertEqual(ocr["type"], "OCR")
        self.assertEqual(ocr["param"]["expected"], ["点击屏幕"])
        self.assertTrue(ocr["param"]["only_rec"])
        tpl = data["登录-标题页-点击屏幕2模板"]["recognition"]
        self.assertEqual(tpl["type"], "TemplateMatch")
        self.assertEqual(tpl["param"]["template"], "login/点击屏幕_2.0.png")

    def test_result_title_is_not_login_splash(self):
        """回归：结算页也有「请点击游戏界面」提示（0.93），不能认成 login_splash。

        页面判定对 login/请点击游戏界面.png 用 0.95（PAGE_THRESHOLD_OVERRIDES）：
        蓝色从者信息页 0.99 命中，结算页 0.92~0.93 被隔开 → scene_result 认作
        battle_result。
        """
        from agent.vision.pages import PageResult  # noqa: F401

        result = self.rec.recognize(self._frame("return-home/01_result_title.png"))
        self.assertEqual(result.page, "battle_result")
        self.assertNotIn("login_splash", {h.page for h in result.hits})
        splash = self.rec.recognize(self._frame("login/03_splash.png"))
        self.assertEqual(splash.page, "login_splash")

    def test_popup_wins_over_home(self):
        """终端居中弹窗盖在主界面上时 main_ui 也命中 → 优先级必须让弹窗胜出。"""
        result = self.rec.recognize(self._frame("login/05_login_bonus.png"))
        self.assertEqual(result.page, "center_popup")
        hit_pages = {h.page for h in result.hits}
        self.assertIn("home", hit_pages, "前提：main_ui 在弹窗后面仍命中")
        self.assertEqual(result.hits[0].page, "center_popup")

    def test_friend_request_dialog_wins_over_support_label(self):
        """战后好友申请弹窗：支援「从者」标签会命中 support_select，但它是结算弹窗。

        2026-12-19：battle_result（friend_request_zh 1.000）排在 support_select（label_servant 0.998）之前。
        """
        result = self.rec.recognize(self._frame("return-home/07_friend_request.png"))
        self.assertEqual(result.page, "battle_result")
        hit_pages = {h.page for h in result.hits}
        self.assertIn("support_select", hit_pages, "前提：弹窗里的「从者」标签也会命中 support_select")
        self.assertEqual(result.hits[0].page, "battle_result")

    def test_support_page_is_not_battle_result(self):
        for rel in ("enter-quest/03_support.png", "support/01_list.png", "support/02_list.png"):
            result = self.rec.recognize(self._frame(rel))
            self.assertEqual(result.page, "support_select", rel)
            self.assertNotIn("battle_result", {h.page for h in result.hits}, rel)

    def test_quest_gate_is_not_daily(self):
        """回归（2026-12-19 实机探针）：迦勒底之门页左上角也有同一个「关闭」按钮。

        旧版把 chaldea_gate/daily_close_zh.png 当 daily 的锚点，一帧里同时命中
        quest_gate 与 daily，daily 抢到判定 → goto_daily 把迦勒底之门误当每日任务列表。
        """
        result = self.rec.recognize(self._frame("enter-quest/01_gate_page.png"))
        self.assertEqual(result.page, "quest_gate", result.describe())
        self.assertNotIn("daily", {h.page for h in result.hits})
        self.assertNotIn("chaldea_gate/daily_close_zh.png", self.rec.templates_of("daily"))

    def test_daily_list_still_classified_without_close_button(self):
        for rel in ("enter-quest/02_daily_list.png", "daily/01_mid_done.png", "return-home/04_quest_list.png"):
            result = self.rec.recognize(self._frame(rel))
            self.assertEqual(result.page, "daily", f"{rel}: {result.describe()}")

    def test_hit_evidence_present(self):
        result = self.rec.recognize(self._frame("enter-quest/04_home.png"))
        self.assertIsNotNone(result.hit)
        assert result.hit is not None
        self.assertEqual(result.hit.template, "main_ui.png")
        self.assertGreaterEqual(result.hit.score, result.hit.threshold)
        self.assertEqual(len(result.hit.box), 4)
        self.assertIn("home", result.describe())

    def test_in_pages_accepts_aliases(self):
        result = self.rec.recognize(self._frame("enter-quest/02_daily_list.png"))
        self.assertTrue(result.in_pages(["daily"]))
        self.assertTrue(result.in_pages(["daily_quest_list"]), "别名应被规范化")
        self.assertFalse(result.in_pages(["home"]))
        self.assertFalse(PageResultNone().in_pages(["daily"]))

    def test_blank_frame_is_unknown(self):
        import numpy as np

        frame = np.zeros((720, 1280, 3), dtype="uint8")
        result = self.rec.recognize(frame)
        self.assertIsNone(result.page)
        self.assertEqual(result.kind, "unknown")
        self.assertEqual(result.hits, ())
        self.assertEqual(result.describe(), "未识别页面")


def PageResultNone():
    from agent.vision.pages import PageResult

    return PageResult()


if __name__ == "__main__":
    unittest.main()