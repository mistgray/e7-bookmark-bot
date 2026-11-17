"""购买结果证据、只付款一次和记账顺序；全部使用模拟设备。"""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageEnhance

from bot.bot import BookmarkBot, BotStopped, PurchaseUnconfirmed
from bot.fast_vision import load_assets
from bot.purchase import PurchaseEvidence
from bot.records import DataStore
from bot.items import FRIEND_TARGET

ROOT = Path(__file__).resolve().parents[1]
NAME = 'mul_神秘奖牌'
BUTTON = (1180, 469)


class PurchaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        with Image.open(ROOT / 'tests/fixtures/fast_shop_top.png') as im:
            self.before = im.convert('RGB')
        self.sold = self.before.copy()
        self.sold.paste(Image.fromarray(load_assets().count_zero).convert('RGB'), (1090, 439))
        self.frame = self.sold
        self.dev = SimpleNamespace(stop_event=threading.Event(),
            tap=Mock(return_value=True), screenshot=Mock(side_effect=lambda: self.frame.copy()))
        self.bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
                               cfg={'save_dir': self.temp.name, 'result_timeout': .8}, log=Mock())
        self.bot.v.set_frame(self.before)
        self.bot.shop_ready = Mock(return_value=True)
        self.bot.wait_for = Mock(return_value=True)
        self.bot._persist_stats = Mock()
        self.clock = 0.
        def pause(seconds):
            self.bot._check_stop()
            self.clock += seconds
        self.bot._pause = Mock(side_effect=pause)
        timer = patch('bot.bot.time.monotonic', side_effect=lambda: self.clock)
        timer.start()
        self.addCleanup(timer.stop)

    def buy(self):
        return self.bot._buy(NAME, (593, 421), BUTTON, (540, 370, 670, 510))

    def test_success_is_recorded_only_after_two_fresh_sold_frames(self):
        self.assertTrue(self.buy())
        self.assertGreaterEqual(self.dev.screenshot.call_count, 2)
        self.assertEqual(self.bot.stats.found[NAME], 1)
        self.assertEqual(self.bot.stats.spent_gold, 280000)
        self.assertIsNone(self.bot._pending_purchase)
        self.bot._persist_stats.assert_called_once_with(purchase=NAME)
        self.assertFalse(self.bot._observe_purchase())
        self.assertEqual(self.bot.stats.found[NAME], 1)
        self.assertEqual(self.dev.tap.call_count, 2)
        self.assertFalse(any('金币余额' in call.args[0] for call in self.bot.log.call_args_list))

    def test_failed_confirmation_input_never_records_unsold_item_or_retries_payment(self):
        self.dev.tap.side_effect = [True, False]
        self.frame = self.before
        with self.assertRaises(PurchaseUnconfirmed):
            self.buy()
        self.assertEqual(self.bot.stats.found[NAME], 0)
        self.assertEqual(self.bot.stats.spent_gold, 0)
        self.bot._persist_stats.assert_not_called()
        self.assertEqual(self.dev.tap.call_count, 2)

    def test_friend_purchase_uses_shared_delivery_evidence_and_counts_gold_once(self):
        self.sold = self.before.copy()
        self.sold.paste(Image.fromarray(load_assets().count_zero).convert('RGB'), (1090, 280))
        self.frame = self.sold
        self.assertTrue(self.bot._buy(FRIEND_TARGET, (600, 280), (1180, 310), (540, 225, 670, 365)))
        self.assertFalse(self.bot._observe_purchase())
        self.assertEqual(self.bot.stats.found[FRIEND_TARGET], 1)
        self.assertEqual(self.bot.stats.spent_gold, 18000)
        self.bot._persist_stats.assert_called_once_with(purchase=FRIEND_TARGET)
        self.assertEqual(self.dev.tap.call_count, 2)
        self.assertIn('50 点', self.bot.log.call_args.args[0])

    def test_unconfirmed_friend_purchase_never_counts_or_sends_payment_again(self):
        self.frame = self.before
        for attempt in range(2):
            with self.assertRaises(PurchaseUnconfirmed):
                self.bot._buy(FRIEND_TARGET, (600, 280), (1180, 310), (540, 225, 670, 365))
        self.assertEqual(self.bot.stats.found.get(FRIEND_TARGET, 0), 0)
        self.assertEqual(self.bot.stats.spent_gold, 0)
        self.bot._persist_stats.assert_not_called()
        self.assertEqual(self.dev.tap.call_count, 2)

    def test_failed_acknowledgement_can_still_record_visually_confirmed_delivery(self):
        self.dev.tap.side_effect = [True, False]
        self.assertTrue(self.buy())
        self.assertEqual(self.bot.stats.found[NAME], 1)
        self.assertEqual(self.dev.tap.call_count, 2)

    def test_popup_remaining_or_obscured_shop_cannot_confirm_purchase(self):
        self.bot.shop_ready.return_value = False
        with self.assertRaises(PurchaseUnconfirmed):
            self.buy()
        self.assertEqual(self.bot.stats.found[NAME], 0)
        self.bot._persist_stats.assert_not_called()

    def test_dim_unsold_item_does_not_count_as_sold(self):
        self.frame = ImageEnhance.Brightness(self.before).enhance(.6)
        with self.assertRaises(PurchaseUnconfirmed):
            self.buy()
        self.assertEqual(self.bot.stats.found[NAME], 0)

    def test_sold_badge_on_other_row_does_not_confirm_selected_row(self):
        self.frame = self.before.copy()
        self.frame.paste(Image.fromarray(load_assets().count_zero).convert('RGB'), (1090, 149))
        with self.assertRaises(PurchaseUnconfirmed):
            self.buy()
        self.assertEqual(self.bot.stats.found[NAME], 0)

    def test_other_item_at_same_position_does_not_confirm_selected_item(self):
        self.frame = self.sold.copy()
        self.frame.paste(self.before.crop((550, 240, 650, 335)), (550, 385))
        with self.assertRaises(PurchaseUnconfirmed):
            self.buy()
        self.assertEqual(self.bot.stats.found[NAME], 0)

    def test_same_cached_frame_does_not_accumulate_stability(self):
        evidence = PurchaseEvidence(self.before, BUTTON)
        self.assertFalse(evidence.observe(self.sold, 0))
        self.assertFalse(evidence.observe(self.sold, 1))
        self.assertTrue(evidence.observe(self.sold.copy(), 1.2))

    def test_real_medal_sold_frame_retains_identity_despite_darkening(self):
        frames = []
        for name in ('purchase_medal_before.png', 'purchase_medal_sold.png'):
            frame = Image.new('RGB', (1280, 720))
            with Image.open(ROOT / 'tests/fixtures' / name) as image:
                frame.paste(image.convert('RGB'), (540, 380))
            frames.append(frame)
        evidence = PurchaseEvidence(frames[0], (1180, 468))
        self.assertFalse(evidence.observe(frames[1].copy(), 0))
        self.assertTrue(evidence.observe(frames[1].copy(), .2))

    def test_edge_fallback_rejects_other_items_in_same_row(self):
        for top in (95, 240, 530):
            with self.subTest(other_icon_y=top):
                wrong = self.sold.copy()
                wrong.paste(self.before.crop((550, top, 650, top + 95)), (550, 385))
                evidence = PurchaseEvidence(self.before, BUTTON)
                self.assertFalse(evidence.observe(wrong.copy(), 0))
                self.assertFalse(evidence.observe(wrong.copy(), .2))

    def test_late_server_result_is_counted_once_without_more_payment(self):
        for delay in (5, 10, 20):
            with self.subTest(delay=delay):
                self.clock = 0.
                self.bot.cfg['result_timeout'] = 30
                self.bot.v.set_frame(self.before)
                self.dev.tap.reset_mock()
                self.bot._persist_stats.reset_mock()
                count = self.bot.stats.found[NAME]
                self.dev.screenshot.side_effect = lambda: (self.before if self.clock < delay else self.sold).copy()
                self.assertTrue(self.buy())
                self.assertGreaterEqual(self.clock, delay)
                self.assertEqual(self.bot.stats.found[NAME], count + 1)
                self.assertEqual(self.dev.tap.call_count, 2)
                self.bot._persist_stats.assert_called_once_with(purchase=NAME)

    def test_transient_capture_failure_then_delivery_requires_new_evidence(self):
        self.bot.cfg['result_timeout'] = 30
        self.dev.screenshot.side_effect = [self.sold.copy(), None, self.sold.copy(), self.sold.copy()]
        self.assertTrue(self.buy())
        self.assertEqual(self.dev.screenshot.call_count, 4)
        self.assertEqual(self.bot.stats.found[NAME], 1)
        self.assertEqual(self.dev.tap.call_count, 2)

    def test_stop_during_extended_purchase_observation_sends_no_more_input(self):
        self.bot.cfg['result_timeout'] = 30
        self.frame = self.before
        def pause(seconds):
            self.clock += seconds
            if self.clock >= 10:
                self.bot.request_stop()
            self.bot._check_stop()
        self.bot._pause.side_effect = pause
        with self.assertRaises(BotStopped):
            self.buy()
        self.assertLess(self.clock, 30)
        self.assertEqual(self.dev.tap.call_count, 2)
        self.assertIsNotNone(self.bot._pending_purchase)

    def test_failed_new_capture_invalidates_frame_and_cannot_use_first_sold_sample(self):
        self.dev.screenshot.side_effect = [self.sold.copy(), None]
        with self.assertRaises(PurchaseUnconfirmed):
            self.buy()
        self.assertIsNone(self.bot.v.img)
        self.assertEqual(self.bot.stats.found[NAME], 0)
        self.assertFalse(self.bot._observe_purchase())

    def test_capture_exception_is_purchase_uncertainty_not_scan_retry(self):
        self.dev.screenshot.side_effect = RuntimeError('capture failed')
        with self.assertRaises(PurchaseUnconfirmed):
            self.buy()
        self.assertIsNone(self.bot.v.img)
        self.assertEqual(self.dev.tap.call_count, 2)

    def test_stop_before_payment_sends_no_confirmation_and_records_nothing(self):
        def pause(seconds):
            self.bot.request_stop()
            self.bot._check_stop()
        self.bot._pause.side_effect = pause
        with self.assertRaises(BotStopped):
            self.buy()
        self.dev.tap.assert_called_once_with(*BUTTON)
        self.assertIsNone(self.bot._pending_purchase)
        self.assertEqual(self.bot.stats.found[NAME], 0)

    def test_stop_after_payment_preserves_uncertainty_instead_of_guessing(self):
        def tap(*args):
            if self.dev.tap.call_count == 2:
                self.bot.request_stop()
            return True
        self.dev.tap.side_effect = tap
        with self.assertRaises(BotStopped):
            self.buy()
        self.assertIsNotNone(self.bot._pending_purchase)
        self.assertEqual(self.bot.stats.found[NAME], 0)
        self.assertEqual(self.bot.stats.spent_gold, 0)

    def test_stop_after_confirmed_result_keeps_counted_purchase(self):
        self.bot._persist_stats.side_effect = lambda **kwargs: self.bot.request_stop()
        self.assertTrue(self.buy())
        self.assertEqual(self.bot.stats.found[NAME], 1)
        self.assertEqual(self.bot.stats.spent_gold, 280000)
        self.assertIsNone(self.bot._pending_purchase)

    def test_uncertainty_blocks_another_purchase_and_refresh(self):
        self.frame = self.before
        with self.assertRaises(PurchaseUnconfirmed):
            self.buy()
        calls = self.dev.tap.call_count
        with self.assertRaises(PurchaseUnconfirmed):
            self.buy()
        with self.assertRaises(PurchaseUnconfirmed):
            self.bot.refresh()
        self.assertEqual(self.dev.tap.call_count, calls)

    def test_uncertainty_ends_run_without_automatic_recovery_or_repayment(self):
        self.frame = self.before
        self.bot.cfg['fast_mode'] = False
        self.bot.ensure_ready = Mock(return_value=True)
        self.bot.scan_and_buy = Mock(side_effect=self.buy)
        self.bot.refresh = Mock()
        self.bot.save_anomaly = Mock()
        self.bot.settlement = Mock()
        self.bot.run()
        self.assertEqual(self.bot.end_status, 'failed')
        self.bot.ensure_ready.assert_called_once()
        self.bot.scan_and_buy.assert_called_once()
        self.bot.refresh.assert_not_called()
        self.assertEqual(self.dev.tap.call_count, 2)
        self.assertIn('未确认', self.bot.end_reason)
        self.assertEqual(self.bot.stats.found[NAME], 0)
        self.assertTrue(any('金币余额' in call.args[0] for call in self.bot.log.call_args_list))
        self.assertNotIn('金币不足', self.bot.end_reason)

    def test_history_event_uses_confirmed_refresh_index_and_is_written_once(self):
        store = DataStore(Path(self.temp.name) / 'data')
        self.addCleanup(store.close)
        session = store.start_run('real', 10, 'test')
        self.bot.session = session
        self.bot._persist_stats = lambda purchase=None: session.snapshot(self.bot.stats.as_dict(), purchase)
        self.bot.stats.refreshes = 7
        self.assertTrue(self.buy())
        self.bot._observe_purchase()
        rows = store.connection.execute('SELECT * FROM purchases').fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['refresh_index'], 7)
        self.assertEqual(rows[0]['cumulative_count'], 1)
        self.assertEqual(store.connection.execute('SELECT medals FROM runs WHERE id=?',
                                                 (session.id,)).fetchone()['medals'], 1)

    def test_already_sold_source_is_rejected_before_any_input(self):
        self.bot.v.set_frame(self.sold)
        with self.assertRaises(ValueError):
            self.buy()
        self.dev.tap.assert_not_called()
        self.assertEqual(self.bot.stats.found[NAME], 0)

    def test_stopping_with_unconfirmed_purchase_is_recorded_with_explicit_reason(self):
        self.bot.cfg['fast_mode'] = False
        self.bot.ensure_ready = Mock(return_value=True)
        self.bot.scan_and_buy = Mock(side_effect=self.buy)
        self.bot.save_anomaly = Mock()
        self.bot.settlement = Mock()
        def tap(*args):
            if self.dev.tap.call_count == 2:
                self.bot.request_stop()
            return True
        self.dev.tap.side_effect = tap
        self.bot.run()
        self.assertEqual(self.bot.end_status, 'stopped')
        self.assertIn('未确认', self.bot.end_reason)
        self.assertEqual(self.bot.stats.found[NAME], 0)
        self.assertEqual(self.dev.tap.call_count, 2)


if __name__ == '__main__':
    unittest.main()
