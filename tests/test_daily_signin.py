"""每日签到识别与恢复；真实标题截图，设备动作全部模拟。"""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from bot.bot import BookmarkBot, BotStopped, DAILY_SIGNIN, COLLAB_SIGNIN, SHOP_MARKS
from bot.vision import rgb


class DailySigninTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.signin = Image.new("RGB", (1280, 720), (40, 40, 40))
        with Image.open(Path(__file__).parent / "fixtures/daily_signin_header.png") as header:
            self.signin.paste(header, (230, 45))
        self.shop = Image.new("RGB", (1280, 720), (30, 30, 30))
        self.after_back = False
        self.dev = SimpleNamespace(
            stop_event=threading.Event(),
            screenshot=Mock(side_effect=lambda: self.shop if self.after_back else self.signin),
            back=Mock(side_effect=self._back), tap=Mock(), swipe=Mock(),
            wait_foreground=Mock(return_value=True),
        )
        self.logs = []
        self.bot = BookmarkBot(
            self.dev, str(Path(__file__).resolve().parents[1] / "point_2026.lua"),
            cfg={"save_dir": self.directory.name}, log=self.logs.append,
        )
        for mark in SHOP_MARKS:
            for x, y, color in self.bot.p["cmp"][mark]:
                self.shop.putpixel((x, y), rgb(color))
        self.bot._pause = Mock()
        self.bot.v.set_frame(self.signin)
        self.sleep = patch("bot.bot.time.sleep", return_value=None)
        self.sleep.start()
        self.addCleanup(self.sleep.stop)

    def _back(self):
        self.after_back = True
        return True

    def _assert_back_only(self):
        self.dev.back.assert_called_once()
        self.dev.tap.assert_not_called()
        self.dev.swipe.assert_not_called()
        self.assertFalse(self.bot._on_daily_signin())

    def test_real_title_takes_priority_over_background_pages(self):
        with patch.object(self.bot, "in_lobby", return_value=True), \
             patch.object(self.bot, "in_shop", return_value=True):
            self.assertEqual(self.bot.classify_page(), "signin")

    def test_signin_blocks_shop_and_lobby_actions(self):
        for mark in SHOP_MARKS:
            for x, y, color in self.bot.p["cmp"][mark]:
                self.signin.putpixel((x, y), rgb(color))
        with patch.object(self.bot, "_menu_button_visible", return_value=True), \
             patch.object(self.bot.v, "find_template", return_value=(50, 300)):
            self.assertFalse(self.bot.in_lobby())
            self.assertFalse(self.bot.in_shop())

    def test_partial_faded_or_plain_frames_do_not_match(self):
        partial = self.signin.copy()
        x, y, _ = self.bot.p["cmp"][DAILY_SIGNIN][0]
        partial.putpixel((x, y), (0, 0, 0))
        white = Image.new("RGB", (1280, 720), "white")
        black = Image.new("RGB", (1280, 720), "black")
        faded = Image.blend(self.signin, black, .5)
        for frame in (partial, faded, white, black, self.shop):
            with self.subTest(frame=frame):
                self.bot.v.set_frame(frame)
                self.assertFalse(self.bot._on_daily_signin())
                self.assertFalse(self.bot._close_daily_signin())
        self.dev.back.assert_not_called()

    def test_close_uses_back_and_gets_a_fresh_frame(self):
        self.assertTrue(self.bot._close_daily_signin())
        self._assert_back_only()
        self.dev.screenshot.assert_called_once()
        self.assertTrue(self.bot.in_shop())

    def test_failed_capture_never_uses_old_signin_frame(self):
        self.dev.screenshot.return_value = None
        self.dev.screenshot.side_effect = None
        self.assertFalse(self.bot.snap())
        self.assertFalse(self.bot._close_daily_signin())
        self.dev.back.assert_not_called()

    def test_failed_capture_after_back_invalidates_the_frame(self):
        self.dev.screenshot.side_effect = None
        self.dev.screenshot.return_value = None
        self.assertTrue(self.bot._close_daily_signin())
        self.assertIsNone(self.bot.v.img)
        self.assertFalse(self.bot._close_daily_signin())
        self.dev.back.assert_called_once()

    def test_stop_prevents_closing_signin(self):
        self.bot.request_stop()
        with self.assertRaises(BotStopped):
            self.bot._close_daily_signin()
        self.dev.back.assert_not_called()

    def test_final_loading_stage_closes_signin_without_corner_taps(self):
        self.assertTrue(self.bot._tap_until_lobby())
        self._assert_back_only()

    def test_ignored_first_back_is_rechecked_before_retrying(self):
        attempts = []

        def back():
            attempts.append(True)
            self.after_back = len(attempts) >= 2
            return True

        self.dev.back.side_effect = back
        self.assertTrue(self.bot._tap_until_lobby())
        self.assertEqual(self.dev.back.call_count, 2)
        self.dev.tap.assert_not_called()
        self.assertTrue(self.bot.in_shop())

    def test_return_to_lobby_closes_signin_before_navigation(self):
        self.assertTrue(self.bot.return_to_lobby())
        self._assert_back_only()

    def test_popup_sweep_closes_signin(self):
        self.bot.sweep_popups(max_rounds=1)
        self._assert_back_only()

    def test_announcement_wait_hands_signin_to_recovery_without_taps(self):
        self.assertTrue(self.bot._wait_announcement())
        self.dev.tap.assert_not_called()
        self.dev.back.assert_not_called()
        self.assertEqual(self.bot.classify_page(), "signin")

    def test_cold_boot_recognizes_signin_and_closes_it(self):
        self.assertTrue(self.bot._wait_game_boot())
        self._assert_back_only()

    def test_ensure_ready_recovers_from_signin(self):
        with patch.object(self.bot, "scroll_up"):
            self.assertTrue(self.bot.ensure_ready())
        self._assert_back_only()


class CollaborationSigninTests(DailySigninTests):
    """同一套恢复与停止回归同时覆盖真实联动标题样本。"""

    def setUp(self):
        super().setUp()
        self.signin = Image.new("RGB", (1280, 720), (40, 40, 40))
        with Image.open(Path(__file__).parent / "fixtures/collaboration_signin_header.png") as header:
            self.signin.paste(header, (230, 45))
        self.bot.v.set_frame(self.signin)

    def test_partial_faded_or_plain_frames_do_not_match(self):
        partial = self.signin.copy()
        x, y, _ = self.bot.p["cmp"][COLLAB_SIGNIN][0]
        partial.putpixel((x, y), (0, 0, 0))
        white = Image.new("RGB", (1280, 720), "white")
        black = Image.new("RGB", (1280, 720), "black")
        faded = Image.blend(self.signin, black, .5)
        for frame in (partial, faded, white, black, self.shop):
            with self.subTest(frame=frame):
                self.bot.v.set_frame(frame)
                self.assertFalse(self.bot._on_daily_signin())
                self.assertFalse(self.bot._close_daily_signin())
        self.dev.back.assert_not_called()

    def test_collaboration_uses_its_own_anchor(self):
        self.assertIsNone(self.bot.v.cmp(DAILY_SIGNIN))
        self.assertIsNotNone(self.bot.v.cmp(COLLAB_SIGNIN))

    def test_older_point_dictionary_still_supports_regular_signin(self):
        self.bot.p["cmp"].pop(COLLAB_SIGNIN)
        self.assertFalse(self.bot._on_daily_signin())
        with Image.open(Path(__file__).parent / "fixtures/daily_signin_header.png") as header:
            self.signin.paste(header, (230, 45))
        self.bot.v.set_frame(self.signin)
        self.assertTrue(self.bot._on_daily_signin())


if __name__ == "__main__":
    unittest.main()
