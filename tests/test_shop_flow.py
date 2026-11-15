"""商店就绪、异常重扫及共享检测入口；设备动作全部模拟。"""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance

from bot.bot import BookmarkBot, BotStopped, ScanIncomplete, Stats, SHOP_MARKS, BUY_POPUP, REFRESH_POPUP
from bot.vision import rgb
from bot.items import FRIEND_TARGET


ROOT = Path(__file__).resolve().parents[1]


class ShopFlowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.shop = Image.new("RGB", (1280, 720), (30, 30, 30))
        self.frame = self.shop
        self.actions = []
        self.dev = SimpleNamespace(
            stop_event=threading.Event(), screenshot=Mock(side_effect=lambda: self.frame),
            wait_foreground=Mock(return_value=True),
            tap=Mock(side_effect=lambda *args, **kwargs: self.actions.append("tap") or True),
            swipe=Mock(side_effect=lambda *args, **kwargs: self.actions.append("swipe") or True),
            back=Mock(return_value=True),
        )
        self.bot = BookmarkBot(self.dev, str(ROOT / "point_2026.lua"),
                               cfg={"save_dir": directory.name}, log=lambda line: None)
        for mark in SHOP_MARKS:
            self._paint(self.shop, mark)
        self.bot.snap()
        for target in ("bot.bot.time.sleep", "bot.bot.rand_sleep"):
            patcher = patch(target, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _paint(self, image, mark):
        for x, y, color in self.bot.p["cmp"][mark]:
            image.putpixel((x, y), rgb(color))

    def _final_round(self):
        self.bot.end_status = "failed"
        self.bot.end_reason = ""
        self.bot.cfg["max_refresh"] = 1
        self.bot.stats.refreshes = 1
        self.bot.ensure_ready = Mock(return_value=True)
        self.bot.save_anomaly = Mock()
        self.bot.settlement = Mock()
        self.bot.refresh = Mock(side_effect=AssertionError("extra refresh after target"))

    def test_ordinary_free_and_paid_refresh_count_separately(self):
        for paid in (False, True):
            with self.subTest(paid=paid):
                self.bot.stats = Stats()
                self.bot._last_region = np.zeros((2, 2), dtype=np.int16)
                captures = [0]

                def snap():
                    captures[0] += 1
                    if not paid or captures[0] > 1:
                        self.bot._last_region = np.full((2, 2), 10, dtype=np.int16)
                    return True

                with patch.object(self.bot, 'in_shop', return_value=True), \
                     patch.object(self.bot, '_digest_settled', return_value=True), \
                     patch.object(self.bot, 'snap', side_effect=snap), \
                     patch.object(self.bot, 'tap', return_value=True) as taps, \
                     patch.object(self.bot.v, 'cmp', side_effect=lambda name: paid and captures[0] == 1):
                    self.assertTrue(self.bot.refresh())
                self.assertEqual(self.bot.stats.refreshes, 1)
                self.assertEqual(self.bot.stats.spent_diamond, 3 if paid else 0)
                confirmations = [call for call in taps.call_args_list
                                 if call.args[0] == '商店_刷新弹窗_确认']
                self.assertEqual(len(confirmations), 1 if paid else 0)

    def test_popup_is_cancelled_before_recovery_returns_ready(self):
        for mark, cancel in ((BUY_POPUP, "商店_购买弹窗_取消"),
                             (REFRESH_POPUP, "商店_刷新弹窗_取消")):
            with self.subTest(mark=mark):
                popup = self.shop.copy()
                self._paint(popup, mark)
                self.frame = popup
                self.actions.clear()
                self.bot.snap()
                self.assertTrue(self.bot.in_shop())
                self.assertFalse(self.bot.shop_ready())

                def tap(x, y, **kwargs):
                    self.actions.append("tap")
                    self.assertEqual((x, y), self.bot.p["xy"][cancel])
                    self.frame = self.shop
                    return True

                self.dev.tap.side_effect = tap
                self.assertTrue(self.bot.ensure_ready())
                self.assertTrue(self.bot.shop_ready())
                self.assertLess(self.actions.index("tap"), self.actions.index("swipe"))

    def test_stuck_popup_does_not_swipe_or_claim_ready(self):
        popup = self.shop.copy()
        self._paint(popup, BUY_POPUP)
        self.frame = popup
        self.bot.snap()
        self.assertFalse(self.bot._prepare_shop())
        self.dev.swipe.assert_not_called()
        self.assertFalse(self.bot.shop_ready())

    def test_capture_failure_after_return_to_top_is_not_ready(self):
        self.dev.screenshot.side_effect = None
        self.dev.screenshot.return_value = None
        self.assertFalse(self.bot._prepare_shop())
        self.assertIsNone(self.bot.v.img)

    def test_scan_rejects_popup_without_searching_or_buying(self):
        popup = self.shop.copy()
        self._paint(popup, BUY_POPUP)
        self.frame = popup
        with patch.object(self.bot, "_find_target") as find, patch.object(self.bot, "_buy") as buy:
            with self.assertRaises(ScanIncomplete):
                self.bot.scan_and_buy()
        find.assert_not_called()
        buy.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_scan_error_recovers_before_final_round_can_complete(self):
        for failed_call in (0, 1):
            with self.subTest(failed_call=failed_call):
                self._final_round()
                calls = []

                def scan():
                    calls.append(self.bot._scroll_offset)
                    if len(calls) - 1 == failed_call:
                        raise RuntimeError("synthetic scan error")

                self.bot.scan_and_buy = Mock(side_effect=scan)
                self.bot.scroll_down = Mock(return_value=True)
                self.bot.run()
                self.assertEqual(self.bot.end_status, "completed")
                self.assertEqual(self.bot.ensure_ready.call_count, 2)
                self.assertEqual(calls, [0, 0, 290] if failed_call == 0 else [0, 290, 0, 290])
                self.assertEqual(self.bot.stats.refreshes, 1)
                self.bot.refresh.assert_not_called()

    def test_failed_swipe_never_triggers_lower_scan_before_recovery(self):
        for failure in (False, RuntimeError("synthetic swipe error")):
            with self.subTest(failure=failure):
                self._final_round()
                offsets = []
                self.bot.scan_and_buy = Mock(side_effect=lambda: offsets.append(self.bot._scroll_offset))
                self.bot.scroll_down = Mock(side_effect=[failure, True])
                self.bot.run()
                self.assertEqual(offsets, [0, 0, 290])
                self.assertEqual(self.bot.ensure_ready.call_count, 2)
                self.assertEqual(self.bot.end_status, "completed")
                self.bot.refresh.assert_not_called()

    def test_repeated_scan_or_swipe_failure_ends_without_claiming_complete(self):
        for stage in ("scan", "swipe"):
            with self.subTest(stage=stage):
                self._final_round()
                self.bot.end_status = "failed"
                self.bot.stats.found["mul_誓约书签"] = 1
                self.bot.scan_and_buy = Mock(side_effect=RuntimeError("scan failed")) if stage == "scan" else Mock()
                self.bot.scroll_down = Mock(return_value=False)
                self.bot.run()
                self.assertEqual(self.bot.end_status, "failed")
                self.assertIn("恢复重扫", self.bot.end_reason)
                self.assertEqual(self.bot.ensure_ready.call_count, 2)
                self.assertEqual(self.bot.stats.found["mul_誓约书签"], 1)
                self.bot.refresh.assert_not_called()
                self.bot.settlement.assert_called_once()

    def test_scan_recovery_failure_ends_immediately(self):
        self._final_round()
        self.bot.ensure_ready.side_effect = [True, False]
        self.bot.scan_and_buy = Mock(side_effect=ScanIncomplete("capture failed"))
        self.bot.scroll_down = Mock()
        self.bot.run()
        self.assertEqual(self.bot.end_status, "failed")
        self.assertIn("无法恢复商店", self.bot.end_reason)
        self.bot.scroll_down.assert_not_called()
        self.bot.refresh.assert_not_called()

    def test_stop_during_scan_does_not_trigger_recovery(self):
        self._final_round()
        self.bot.scan_and_buy = Mock(side_effect=BotStopped())
        self.bot.scroll_down = Mock()
        self.bot.run()
        self.assertEqual(self.bot.end_status, "stopped")
        self.assertEqual(self.bot.ensure_ready.call_count, 1)
        self.bot.save_anomaly.assert_not_called()
        self.bot.scroll_down.assert_not_called()

    def test_shared_detection_keeps_color_priority_and_template_fallback(self):
        medal, bookmark = self.bot.cfg["targets"]
        self.bot.v.find_all = Mock(side_effect=lambda name, **kwargs: [(600, 400)] if name == medal else [])
        self.bot.v.find_template = Mock(return_value=(600, 140))
        detected = list(self.bot.iter_targets())
        self.assertEqual(detected, [(medal, (600, 400)), (bookmark, (600, 140))])
        self.assertEqual(self.bot._find_target(None, set()), detected[0])
        for call in self.bot.v.find_all.call_args_list:
            self.assertEqual(call.kwargs["tol"], 20)

    def test_shared_detection_finds_dimmed_template_when_color_misses(self):
        with Image.open(ROOT / "bot/templates/bookmark.png") as raw:
            icon = raw.convert("RGB")
        frame = Image.new("RGB", (1280, 720), (25, 25, 25))
        frame.paste(ImageEnhance.Brightness(icon).enhance(0.5), (570, 110))
        self.bot.v.set_frame(frame)
        region = self.bot.p["region"]["商店_找色搜索区"]
        self.assertEqual(self.bot.v.find_all("mul_誓约书签", region=region, tol=20), [])
        detected = list(self.bot.iter_targets(region))
        self.assertIn(("mul_誓约书签", (606, 146)), detected)
        self.assertEqual(self.bot._find_target(region, set()), detected[0])

    def test_scan_skips_unbuyable_top_match_and_finds_dimmed_second_row(self):
        with Image.open(ROOT / "bot/templates/bookmark.png") as raw:
            icon = raw.convert("RGB")
        frame = self.shop.copy()
        frame.paste(icon, (570, 110))
        frame.paste(ImageEnhance.Brightness(icon).enhance(0.5), (570, 255))
        ImageDraw.Draw(frame).rectangle((1062, 320, 1249, 340), fill=(45, 130, 45))
        self.frame = frame
        self.bot._buy = Mock(return_value=True)
        self.assertTrue(self.bot.scan_and_buy())
        self.bot._buy.assert_called_once_with("mul_誓约书签", (606, 291), (1180, 330),
                                               self.bot.p["region"]["商店_找色搜索区"])
        self.dev.tap.assert_not_called()

    def test_friend_reference_also_moves_past_previously_tried_match(self):
        with Image.open(ROOT / "bot/templates/friend.png") as raw:
            icon = raw.convert("RGB")
        frame = self.shop.copy()
        frame.paste(icon, (570, 110))
        frame.paste(ImageEnhance.Brightness(icon).enhance(0.5), (570, 255))
        self.frame = frame
        self.bot.cfg["ref_enabled"] = True
        self.bot._ref_validate = Mock()
        self.bot._buy = Mock()
        self.assertFalse(self.bot.scan_and_buy())
        self.assertEqual([call.args[0] for call in self.bot._ref_validate.call_args_list],
                         [(606, 146), (606, 291)])
        self.bot._buy.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_friend_purchase_is_opt_in_and_overrides_reference_without_changing_defaults(self):
        for enabled in (False, True, False):
            with self.subTest(enabled=enabled):
                bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
                                  cfg={'save_dir': self.bot.cfg['save_dir'],
                                       'buy_friend': enabled, 'ref_enabled': True}, log=Mock())
                with Image.open(ROOT / 'tests/fixtures/fast_shop_top.png') as image:
                    bot.v.set_frame(image.convert('RGB'))
                names = [name for name, pos in bot.iter_targets()]
                self.assertEqual(FRIEND_TARGET in names, enabled)
                self.assertEqual(bot.cfg['ref_enabled'], not enabled)
                self.assertEqual(bot.stats.as_dict()['buy_friend'], enabled)

    def test_ordinary_scan_buys_friend_using_same_target_loop_without_reference_cancel(self):
        with Image.open(ROOT / 'tests/fixtures/fast_shop_top.png') as image:
            self.frame = image.convert('RGB')
        self.bot.cfg['targets'] = [FRIEND_TARGET]
        self.bot.shop_ready = Mock(return_value=True)
        self.bot._buy = Mock(return_value=True)
        self.bot._ref_validate = Mock()
        self.assertTrue(self.bot.scan_and_buy())
        self.bot._buy.assert_called_once()
        self.assertEqual(self.bot._buy.call_args.args[0], FRIEND_TARGET)
        self.bot._ref_validate.assert_not_called()

    def test_next_template_candidate_without_purchase_button_is_not_bought(self):
        with Image.open(ROOT / "bot/templates/bookmark.png") as raw:
            icon = raw.convert("RGB")
        frame = self.shop.copy()
        frame.paste(icon, (570, 110))
        frame.paste(ImageEnhance.Brightness(icon).enhance(0.5), (570, 255))
        self.frame = frame
        self.bot._buy = Mock()
        self.assertFalse(self.bot.scan_and_buy())
        self.bot._buy.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_stop_before_confirmation_is_sent_does_not_record_purchase(self):
        self.bot.wait_for = Mock(return_value=True)
        self.bot._persist_stats = Mock()

        def tap(*args, **kwargs):
            if self.dev.tap.call_count == 2:
                self.bot.request_stop()
                return False
            return True

        self.dev.tap.side_effect = tap
        with self.assertRaises(BotStopped):
            self.bot._buy("mul_誓约书签", (606, 140), (1180, 180), (540, 80, 670, 715))
        self.assertEqual(self.bot.stats.found["mul_誓约书签"], 0)
        self.assertEqual(self.bot.stats.spent_gold, 0)
        self.bot._persist_stats.assert_not_called()

    def test_stop_after_confirmation_without_result_does_not_guess_purchase(self):
        self.bot.wait_for = Mock(return_value=True)
        self.bot._persist_stats = Mock()

        def tap(*args, **kwargs):
            if self.dev.tap.call_count == 2:
                self.bot.request_stop()
            return True

        self.dev.tap.side_effect = tap
        with self.assertRaises(BotStopped):
            self.bot._buy("mul_誓约书签", (606, 140), (1180, 180), (540, 80, 670, 715))
        self.assertEqual(self.bot.stats.found["mul_誓约书签"], 0)
        self.assertEqual(self.bot.stats.spent_gold, 0)
        self.bot._persist_stats.assert_not_called()

    def test_stop_before_reference_cancel_is_sent_does_not_count_validation(self):
        self.bot.wait_for = Mock(return_value=True)
        self.bot._persist_stats = Mock()
        self.bot._locate_button = Mock(return_value=(1180, 180))
        self.bot._button_available = Mock(return_value=True)

        def tap(*args, **kwargs):
            if self.dev.tap.call_count == 2:
                self.bot.request_stop()
                return False
            return True

        self.dev.tap.side_effect = tap
        with self.assertRaises(BotStopped):
            self.bot._ref_validate((606, 140))
        self.assertEqual(self.bot.stats.ref_count, 0)
        self.bot._persist_stats.assert_not_called()

    def _prepare_reference_cancel(self, failure=None):
        popup = self.shop.copy()
        self._paint(popup, BUY_POPUP)
        self.bot._persist_stats = Mock()
        self.bot._locate_button = Mock(return_value=(1180, 180))
        self.bot._button_available = Mock(return_value=True)

        def opened(*args, **kwargs):
            self.frame = popup
            self.bot.v.set_frame(popup)
            return True

        def tap(x, y, **kwargs):
            if (x, y) == self.bot.p['xy']['商店_购买弹窗_取消']:
                if failure == 'send':
                    return False
                self.frame = popup if failure == 'popup' else self.shop
            return True

        self.bot.wait_for = Mock(side_effect=opened)
        self.dev.tap.side_effect = tap
        self.dev.screenshot = Mock(side_effect=lambda:None if failure == 'capture' else self.frame)

    def test_reference_cancel_reads_fresh_shop_before_counting_last_row(self):
        self._prepare_reference_cancel()
        self.bot._ref_validate((606, 575))
        self.assertTrue(self.bot.shop_ready())
        self.assertEqual(self.bot.stats.ref_count, 1)
        self.assertEqual(self.bot.stats.spent_gold, 0)
        self.dev.screenshot.assert_called_once()
        self.bot._persist_stats.assert_called_once_with()

    def test_reference_cancel_failures_do_not_count_validation(self):
        for failure in ('send', 'capture', 'popup'):
            with self.subTest(failure=failure):
                self._prepare_reference_cancel(failure)
                self.bot._ref_validate((606, 575))
                self.assertEqual(self.bot.stats.ref_count, 0)
                self.bot._persist_stats.assert_not_called()
                if failure == 'capture':
                    self.assertIsNone(self.bot.v.img)


if __name__ == "__main__":
    unittest.main()
