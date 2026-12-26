"""指定果实补体力：按果名 OCR 定位、滚动查找、多次使用与失败保护。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from agent.flow.daily_roi import ROI_AP
from agent.flow.refill_ap import (
    AP_PLUS,
    CONFIRM_OK,
    CONFIRM_ROI,
    FRUIT_CLICK_X,
    GOLD_ROW,
    RECOVER_CLOSE,
    RECOVER_SWIPE_DOWN,
    ROI_FRUIT_LIST,
    RefillAp,
    find_fruit_row,
)

# 回复页首屏（2026-12-19 真实 OCR 框：圣晶石 / 黄金果实 / 白银果实）
GOLD_BOX = (456, 268, 115, 34)  # 中心 y=285 → 与标定的 GOLD_ROW 重合
SILVER_BOX = (457, 423, 115, 35)  # 中心 y=440
BRONZE_BOX = (456, 273, 115, 35)  # 滚到第二屏后 青铜果实 行的位置
COPPER_BOX = (456, 423, 115, 35)
CRYSTAL_BOX = (455, 127, 88, 36)


class _Hit:
    matched = True


class _Miss:
    matched = False


class _Library:
    def __contains__(self, name):
        return True

    def match(self, frame, name, roi=None):
        # 与真实行动力回复页模板一致：只在行动力回复页命中
        return _Hit() if getattr(frame, "kind", "") == "recover" else _Miss()


class _FakeDevice:
    """模拟行动力回复页的可交互设备：点击/滑动会改变页面状态与 AP。"""

    RESTORE = {"黄金果实": 140, "白银果实": 70, "青铜果实": 30, "赤铜果实": 10}

    def __init__(self, ap=36, screens=None, confirm=True, restore=None, close_swallows=0):
        self.ap = ap
        # 每一屏的果实名称 OCR 结果（滚动会翻到下一页，最后一页重复）
        self.screens = screens or [
            [
                ("圣晶石", CRYSTAL_BOX),
                ("黄金果实", GOLD_BOX),
                ("白银果实", SILVER_BOX),
            ]
        ]
        self.confirm = confirm
        self.restore = dict(self.RESTORE)
        if restore:
            self.restore.update(restore)
        self.recovery_open = False
        self.dialog_open = False
        self.fruit_page = 0
        self.pending_fruit = ""
        # 模拟「决定」动画未结束时点关闭被吞：前 N 次关闭点击不生效
        self.close_swallows = int(close_swallows)
        self.clicks: list[tuple[int, int]] = []
        self.swipes: list[tuple[int, int, int, int, int]] = []

    def _rows(self):
        return list(self.screens[min(self.fruit_page, len(self.screens) - 1)])

    def _row_at_y(self, y):
        for text, box in self._rows():
            _x, by, _w, bh = box
            if by <= y <= by + bh:
                return text
        return ""

    def screencap(self):
        if self.dialog_open:
            kind = "dialog"
        elif self.recovery_open:
            kind = "recover"
        else:
            kind = "main"
        return SimpleNamespace(kind=kind, ap=self.ap, rows=self._rows())

    def click(self, x, y):
        self.clicks.append((int(x), int(y)))
        if (x, y) == AP_PLUS and not self.recovery_open and not self.dialog_open:
            self.recovery_open = True
            self.fruit_page = 0
            return True
        if self.dialog_open and (x, y) == CONFIRM_OK:
            self.dialog_open = False
            self.ap += self.restore.get(self.pending_fruit, 0)
            return True
        if self.recovery_open and not self.dialog_open and (x, y) == RECOVER_CLOSE:
            if self.close_swallows > 0:
                self.close_swallows -= 1
                return True  # 点击已发出，但界面仍停在回复页
            self.recovery_open = False
            return True
        if self.recovery_open and not self.dialog_open and x == FRUIT_CLICK_X:
            row = self._row_at_y(y)
            if row:
                self.pending_fruit = row
                self.dialog_open = True
                return True
        return False

    def swipe(self, x1, y1, x2, y2, duration=400):
        self.swipes.append((int(x1), int(y1), int(x2), int(y2), int(duration)))
        if self.recovery_open and not self.dialog_open:
            if self.fruit_page < len(self.screens) - 1:
                self.fruit_page += 1
            return True
        return False


def _make_ocr(device: _FakeDevice, confirm=True):
    def ocr(frame, roi):
        if roi == ROI_AP:
            if frame.kind == "main":
                return [(f"{frame.ap}/140", (236, 661, 74, 20))]
            return []
        if roi == ROI_FRUIT_LIST:
            if frame.kind == "recover":
                # 只返回果实名称列（与真实 OCR 的 ROI 一致）
                return [(t, b) for t, b in frame.rows if "果实" in t]
            return []
        if roi == CONFIRM_ROI:
            if frame.kind == "dialog" and confirm:
                return [("是否执行？", (540, 272, 180, 43))]
            return []
        return []

    return ocr


def _refill(device: _FakeDevice, *, fruit="黄金果实", required=40, **kwargs):
    refill = RefillAp(
        device.screencap,
        device.click,
        _Library(),
        _make_ocr(device, kwargs.pop("confirm", True)),
        sleep=lambda _s: None,
        fruit=fruit,
        swipe=device.swipe,
        **kwargs,
    )
    return refill.refill(required)


class TestFindFruitRow(unittest.TestCase):
    def test_matches_name_with_whitespace_and_picks_topmost(self):
        items = [
            ("圣晶石", CRYSTAL_BOX),
            ("黄 金 果 实", GOLD_BOX),
            ("黄金果实", (456, 500, 115, 34)),
        ]
        row = find_fruit_row(items, "黄金果实")
        self.assertIsNotNone(row)
        self.assertEqual(row[1], GOLD_BOX)

    def test_missing_returns_none(self):
        self.assertIsNone(find_fruit_row([("白银果实", SILVER_BOX)], "赤铜果实"))


class TestRefillAp(unittest.TestCase):
    def test_refills_gold_and_closes_recover(self):
        device = _FakeDevice(ap=36)
        result = _refill(device)
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.ap_before, 36)
        self.assertEqual(result.ap_after, 176)
        self.assertEqual(result.uses, 1)
        self.assertEqual(
            device.clicks[:4], [AP_PLUS, GOLD_ROW, CONFIRM_OK, RECOVER_CLOSE]
        )
        self.assertIn("黄金果实", result.reason)

    def test_retries_close_when_first_close_click_swallowed(self):
        """点关闭时若回复页未退出必须重试，不能带着弹窗回选关。"""
        device = _FakeDevice(ap=36, close_swallows=1)
        result = _refill(device)
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.ap_after, 176)
        self.assertEqual(device.clicks.count(RECOVER_CLOSE), 2)
        self.assertFalse(device.recovery_open)
        self.assertTrue(any("重试关闭" in line for line in result.trace))

    def test_refill_is_skipped_when_ap_already_enough(self):
        device = _FakeDevice(ap=176)
        result = _refill(device, required=40)
        self.assertTrue(result.ok)
        self.assertEqual(result.uses, 0)
        self.assertIn("已够", result.reason)
        self.assertEqual(device.clicks, [])

    def test_silver_fruit_clicks_its_ocr_row_center(self):
        device = _FakeDevice(ap=20)
        result = _refill(device, fruit="白银果实", required=80)
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.ap_after, 90)
        self.assertEqual(result.uses, 1)
        # 白银果实 OCR 框中心 y=440，点击 x 固定 640（整行可点区）
        self.assertEqual(device.clicks[1], (FRUIT_CLICK_X, 440))
        self.assertIn("白银果实", result.reason)

    def test_scrolls_down_to_find_bronze_fruit(self):
        device = _FakeDevice(
            ap=10,
            screens=[
                [("圣晶石", CRYSTAL_BOX), ("黄金果实", GOLD_BOX), ("白银果实", SILVER_BOX)],
                [("白银果实", SILVER_BOX), ("青铜果实", BRONZE_BOX), ("赤铜果实", COPPER_BOX)],
            ],
        )
        result = _refill(device, fruit="青铜果实", required=40)
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.ap_after, 40)
        self.assertEqual(len(device.swipes), 1)
        self.assertEqual(device.swipes[0], (*RECOVER_SWIPE_DOWN[0], *RECOVER_SWIPE_DOWN[1], 400))
        # 第二屏青铜果实 OCR 框中心 y=273+17=290
        self.assertEqual(device.clicks[1], (FRUIT_CLICK_X, 290))

    def test_uses_fruit_multiple_times_until_ap_enough(self):
        # 赤铜果实 +10：5 → 15 → 25 → 35 → 45，需要 4 次才到 40
        device = _FakeDevice(ap=5, screens=[[("赤铜果实", GOLD_BOX)]])
        result = _refill(device, fruit="赤铜果实", required=40)
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.uses, 4)
        self.assertEqual(result.ap_after, 45)
        self.assertEqual(
            device.clicks,
            [
                AP_PLUS, (FRUIT_CLICK_X, 285), CONFIRM_OK, RECOVER_CLOSE,
                AP_PLUS, (FRUIT_CLICK_X, 285), CONFIRM_OK, RECOVER_CLOSE,
                AP_PLUS, (FRUIT_CLICK_X, 285), CONFIRM_OK, RECOVER_CLOSE,
                AP_PLUS, (FRUIT_CLICK_X, 285), CONFIRM_OK, RECOVER_CLOSE,
            ],
        )
        # 每次重新打开回复页都从首屏开始查（fruit_page 在点 + 时归零）
        self.assertEqual(device.fruit_page, 0)

    def test_stops_at_max_uses_when_ap_still_short(self):
        device = _FakeDevice(ap=5, screens=[[("赤铜果实", GOLD_BOX)]])
        result = _refill(device, fruit="赤铜果实", required=40, max_uses=2)
        self.assertFalse(result.ok)
        self.assertEqual(result.uses, 2)
        self.assertEqual(result.ap_after, 25)
        self.assertIn("仍不足", result.reason)
        self.assertEqual(device.clicks.count(AP_PLUS), 2)

    def test_reads_ap_when_wide_roi_drops_slash(self):
        """2026-12-26 05:50 实机：宽 ROI OCR 丢斜杠也能识别 AP 并完成补体力。"""
        device = _FakeDevice(ap=27)  # 黄金果实 +140 → 167
        base = _make_ocr(device)

        def ocr(frame, roi):
            if (
                roi == ROI_AP
                and getattr(frame, "kind", "") == "main"
                and frame.ap == 27
            ):
                return [
                    ("行动力27140", (180, 663, 131, 20)),
                    ("0/9", (345, 661, 39, 23)),
                ]
            return base(frame, roi)

        refill = RefillAp(
            device.screencap,
            device.click,
            _Library(),
            ocr,
            sleep=lambda _s: None,
            fruit="黄金果实",
            swipe=device.swipe,
        )
        result = refill.refill(40)
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.ap_before, 27)
        self.assertEqual(result.uses, 1)
        self.assertEqual(result.ap_after, 167)
        self.assertEqual(device.clicks[0], AP_PLUS)

    def test_missing_fruit_fails_closed_without_confirm(self):
        device = _FakeDevice(
            ap=10,
            screens=[[("白银果实", SILVER_BOX)], [("白银果实", SILVER_BOX)]],
        )
        result = _refill(device, fruit="青铜果实", required=40)
        self.assertFalse(result.ok)
        self.assertIn("找不到指定果实", result.reason)
        self.assertIn("青铜果实", result.reason)
        self.assertEqual(device.clicks, [AP_PLUS])
        self.assertNotIn(CONFIRM_OK, device.clicks)
        self.assertNotIn(RECOVER_CLOSE, device.clicks)

    def test_missing_confirm_dialog_does_not_click_decide(self):
        device = _FakeDevice(ap=36)
        result = _refill(device, confirm=False)
        self.assertFalse(result.ok)
        self.assertIn("确认弹窗", result.reason)
        self.assertNotIn(CONFIRM_OK, device.clicks)
        self.assertNotIn(RECOVER_CLOSE, device.clicks)

    def test_invalid_fruit_falls_back_to_gold(self):
        device = _FakeDevice(ap=36)
        result = _refill(device, fruit="不存在的果实")
        self.assertTrue(result.ok, result.reason)
        self.assertIn("黄金果实", result.reason)
        self.assertEqual(device.clicks[1], GOLD_ROW)


if __name__ == "__main__":
    unittest.main()