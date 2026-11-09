"""截图失败回归测试；用模拟画面，不连接模拟器或游戏。"""

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from bot.bot import BookmarkBot, BotStopped, ScanIncomplete, SHOP_MARKS


class ScreenshotTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dev = SimpleNamespace(
            stop_event=threading.Event(), screenshot=Mock(return_value=None),
            tap=Mock(return_value=True), swipe=Mock(return_value=True),
            back=Mock(return_value=True), wait_foreground=Mock(return_value=True),
        )
        self.bot = BookmarkBot(
            self.dev, str(Path(__file__).resolve().parents[1] / "point_2026.lua"),
            cfg={"save_dir": directory.name}, log=lambda line: None,
        )
        self.shop = self._shop_frame(30)
        self._set_frame(self.shop)
        self.addCleanup(patch.stopall)
        patch("bot.bot.time.sleep", return_value=None).start()

    def _shop_frame(self, background):
        img = Image.new("RGB", (1280, 720), (background,) * 3)
        for mark in SHOP_MARKS:
            for x, y, color in self.bot.p["cmp"][mark]:
                img.putpixel((x, y), tuple(int(color[i:i + 2], 16) for i in (0, 2, 4)))
        return img

    def _set_frame(self, img):
        self.bot.v.set_frame(img)
        self.bot._last_region = np.asarray(
            img.crop(self.bot.p["region"]["商店_找色搜索区"]).convert("L"),
            dtype=np.int16,
        )

    def test_failed_screenshot_invalidates_old_shop_frame(self):
        self.assertTrue(self.bot.in_shop())

        self.assertFalse(self.bot.snap())

        self.assertIsNone(self.bot.v.img)
        self.assertEqual((self.bot.v.w, self.bot.v.h), (0, 0))
        self.assertIsNone(self.bot._last_region)
        self.assertFalse(self.bot.in_shop())
        self.assertEqual(self.bot.classify_page(), "unknown")

    def test_screenshot_exception_also_invalidates_old_frame(self):
        self.dev.screenshot.side_effect = RuntimeError("screenshot failed")

        with self.assertRaisesRegex(RuntimeError, "screenshot failed"):
            self.bot.snap()

        self.assertIsNone(self.bot.v.img)
        self.assertIsNone(self.bot._last_region)

    def test_stop_while_capturing_invalidates_frame_without_reporting_capture_failure(self):
        self.bot.log = Mock()

        def stopped_capture():
            self.bot.request_stop()
            return None

        self.dev.screenshot.side_effect = stopped_capture
        with self.assertRaises(BotStopped):
            self.bot.snap()
        self.assertIsNone(self.bot.v.img)
        self.assertIsNone(self.bot._last_region)
        self.bot.log.assert_not_called()

    def test_successful_screenshot_restores_recognition(self):
        self.assertFalse(self.bot.snap())
        self.dev.screenshot.return_value = self.shop

        self.assertTrue(self.bot.snap())

        self.assertTrue(self.bot.in_shop())
        self.assertEqual((self.bot.v.w, self.bot.v.h), (1280, 720))
        self.assertIsNotNone(self.bot._last_region)

    def test_failed_scan_never_searches_or_buys_from_old_frame(self):
        self.bot._find_target = Mock(side_effect=AssertionError("searched old frame"))
        self.bot._buy = Mock(side_effect=AssertionError("bought from old frame"))

        with self.assertRaises(ScanIncomplete):
            self.bot.scan_and_buy()

        self.bot._find_target.assert_not_called()
        self.bot._buy.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_failed_scroll_capture_does_not_retry_swipe(self):
        self.assertFalse(self.bot.scroll_down())

        self.dev.swipe.assert_called_once()
        self.assertIsNone(self.bot._last_region)

    def test_scroll_without_frame_does_not_swipe(self):
        self.bot.snap()

        self.assertFalse(self.bot.scroll_down())

        self.dev.swipe.assert_not_called()

    def test_refresh_without_baseline_does_not_tap(self):
        self.bot.snap()

        self.assertFalse(self.bot.refresh())

        self.dev.tap.assert_not_called()

    def test_failed_refresh_capture_does_not_confirm_or_count(self):
        self.assertFalse(self.bot.refresh())

        self.dev.tap.assert_called_once_with(*self.bot.p["xy"]["商店_立即更新"], jitter=None)
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.assertEqual(self.bot.stats.spent_diamond, 0)

    def test_settled_check_requires_two_valid_frames_after_failure(self):
        prev = self.bot._last_region.copy()
        self.dev.screenshot.side_effect = [None, self.shop, self.shop]

        self.assertTrue(self.bot._digest_settled(prev=prev))

        self.assertEqual(self.dev.screenshot.call_count, 3)

    def test_settled_check_times_out_when_all_captures_fail(self):
        prev = self.bot._last_region.copy()
        with patch("bot.bot.time.time", side_effect=[0, 0, 0, 5]):
            self.assertFalse(self.bot._digest_settled(timeout=4, prev=prev))

        self.assertEqual(self.dev.screenshot.call_count, 2)

    def test_refresh_counts_only_after_valid_settled_frames(self):
        changed = self._shop_frame(80)
        self.dev.screenshot.side_effect = [changed, None, changed, changed]

        self.assertTrue(self.bot.refresh())

        self.assertEqual(self.dev.screenshot.call_count, 4)
        self.assertEqual(self.bot.stats.refreshes, 1)
        self.assertEqual(self.bot.stats.spent_diamond, 0)

    def test_navigation_waits_without_acting_on_failed_capture(self):
        for method in ("return_to_lobby", "_wait_announcement", "_tap_until_lobby",
                       "_wait_game_boot", "ensure_ready"):
            with self.subTest(method=method):
                self.bot._stop.clear()
                self._set_frame(self.shop)
                self.bot._pause = Mock(side_effect=lambda seconds: self.bot._stop.set())

                with self.assertRaises(BotStopped):
                    getattr(self.bot, method)()

                self.dev.tap.assert_not_called()
                self.dev.back.assert_not_called()
                self.dev.swipe.assert_not_called()

    def test_run_does_not_scroll_or_refresh_after_failed_scan(self):
        self.bot.ensure_ready = Mock(side_effect=[True, False])
        self.bot.scroll_down = Mock(side_effect=AssertionError("scrolled after failed scan"))
        self.bot.refresh = Mock(side_effect=AssertionError("refreshed after failed scan"))
        self.bot.settlement = Mock()

        self.bot.run()

        self.assertEqual(self.bot.ensure_ready.call_count, 2)
        self.bot.scroll_down.assert_not_called()
        self.bot.refresh.assert_not_called()
        self.bot.settlement.assert_called_once()


if __name__ == "__main__":
    unittest.main()
