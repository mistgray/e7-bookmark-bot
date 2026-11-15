"""快刷识别、计数与购买边界；使用随源码携带的固定样本。"""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from PIL import Image

from bot.bot import BookmarkBot,BotStopped
from bot.fast_shop import FastShop,FastFlowError
from bot.fast_vision import load_assets,SkyReader,TopGate,ViewportGate,TOP_REGIONS
from bot.records import DataStore
from bot.items import FRIEND_TARGET

ROOT=Path(__file__).resolve().parents[1]


class FastVisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.assets=load_assets()
        with Image.open(ROOT/'tests/fixtures/fast_shop_top.png') as im:cls.top=im.convert('RGB')
        with Image.open(ROOT/'tests/fixtures/fast_shop_bottom.png') as im:cls.bottom=im.convert('RGB')

    def test_wallet_values_from_real_frames_and_unreadable_frame(self):
        reader=SkyReader(self.assets)
        self.assertEqual(reader.read(self.top),13047)
        self.assertEqual(reader.read(self.bottom),13308)
        self.assertIsNone(reader.read(Image.new('RGB',(1280,720))))

    def test_bottom_requires_absolute_position_and_short_stability(self):
        gate=ViewportGate(self.assets)
        self.assertTrue(all(gate.features(self.bottom)))
        self.assertFalse(gate.update(self.bottom,True,0))
        self.assertTrue(gate.update(self.bottom,True,.1))
        moved=self.bottom.copy()
        moved.paste(self.bottom.crop((540,80,1250,710)),(540,86))
        self.assertFalse(gate.update(moved,True,.14))
        self.assertFalse(gate.update(self.top,True,.18))

    def test_erased_leading_digit_is_not_a_smaller_complete_wallet(self):
        reader=SkyReader(self.assets)
        image=self.top.copy()
        # Remove the leftmost "1" from the actual 13047 header, retaining the other glyphs.
        import cv2
        import numpy as np
        pixels=np.asarray(image.crop((880,19,958,48))).astype(np.int16)
        mask=((pixels.min(axis=2)>200)&(pixels.max(axis=2)-pixels.min(axis=2)<50)).astype('uint8')
        _,_,stats,_=cv2.connectedComponentsWithStats(mask)
        digits=sorted((x,y,w,h) for x,y,w,h,area in stats[1:] if h>=10 and w>=3)
        x,y,w,h=digits[0]
        image.paste((0,0,0),(880+x,19+y,880+x+w,19+y+h))
        self.assertIsNone(reader.read(image))

    def test_gap_and_obscuring_restart_stability(self):
        gate=ViewportGate(self.assets,upper=True)
        self.assertFalse(gate.update(self.top,True,0))
        self.assertFalse(gate.update(self.top,True,.5))
        self.assertFalse(gate.update(self.top,False,.55))
        self.assertFalse(gate.update(self.top,True,.6))
        self.assertTrue(gate.update(self.top,True,.7))

    def test_dim_available_row_does_not_count_as_sold(self):
        gate=ViewportGate(self.assets,upper=True)
        missing=self.top.copy()
        missing.paste((15,15,15),(550,100,650,190))
        self.assertFalse(gate.features(missing)[0])
        missing.paste(Image.fromarray(self.assets.count_zero),(1090,149))
        self.assertTrue(gate.features(missing)[0])

    def test_top_cannot_accept_same_stock_even_if_wallet_changed(self):
        gate=TopGate(self.assets)
        self.assertFalse(gate.ready(self.top,self.top,True,True,0))
        self.assertFalse(gate.ready(self.top,self.top,True,True,.1))

    def test_new_top_icons_can_precede_wallet_but_require_stability(self):
        gate=TopGate(self.assets)
        old=self.top.copy()
        old.paste(self.top.crop((550,385,650,480)),(550,95))
        old.paste(self.top.crop((550,530,650,625)),(550,240))
        self.assertFalse(gate.ready(self.top,old,True,False,0))
        self.assertTrue(gate.ready(self.top,old,True,False,.1))
        gate.reset()
        self.assertTrue(gate.ready(self.top,old,True,True,.2))


class FastFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stop=threading.Event()
        self.dev=SimpleNamespace(stop_event=self.stop,fast_capture_active=True,
            screenshot=Mock(),tap=Mock(return_value=True),close=Mock())
        self.bot=BookmarkBot(self.dev,ROOT/'point_2026.lua',cfg={'save_dir':self.tmp.name,'result_timeout':.8},log=Mock())
        self.fast=FastShop(self.bot);self.bot._fast=self.fast
        with Image.open(ROOT/'tests/fixtures/fast_shop_top.png') as im:self.top=im.convert('RGB')
        self.dev.screenshot.return_value=self.top
        self.bot.shop_ready=Mock(return_value=True)
        self.clock=0.
        def pause(seconds):
            self.bot._check_stop();self.clock+=seconds
        self.bot._pause=Mock(side_effect=pause)
        timer=patch('bot.fast_shop.time.monotonic',side_effect=lambda:self.clock)
        timer.start();self.addCleanup(timer.stop)

    def test_no_target_has_no_purchase_wait(self):
        self.fast.buy_slot(1,upper=True)
        self.bot._pause.assert_not_called();self.dev.tap.assert_not_called()

    def test_friend_purchase_waits_and_relocates_before_using_shared_buy(self):
        self.bot.cfg['targets'].append(FRIEND_TARGET)
        self.bot._buy = Mock(return_value=True)
        self.bot._ref_validate = Mock()
        self.fast.buy_slot(2, upper=True)
        self.assertGreaterEqual(self.clock, 1)
        self.bot._buy.assert_called_once()
        self.assertEqual(self.bot._buy.call_args.args[0], FRIEND_TARGET)
        self.assertIn(2, self.fast.purchased)
        self.bot._ref_validate.assert_not_called()

    def test_friend_reference_waits_for_animation_and_uses_fresh_location(self):
        self.bot.cfg['ref_enabled'] = True
        self.bot._ref_validate = Mock()
        self.fast.buy_slot(2, upper=True)
        self.assertGreaterEqual(self.clock, 1)
        self.bot._ref_validate.assert_called_once_with((600, 280))
        self.dev.tap.assert_not_called()

    def test_friend_reference_does_not_click_when_target_disappears_during_wait(self):
        self.bot.cfg['ref_enabled'] = True
        self.bot._ref_validate = Mock()
        missing = self.top.copy()
        missing.paste(self.top.crop((550, 385, 650, 480)), (550, 240))
        self.dev.screenshot.side_effect = lambda: self.top.copy() if self.clock < 1 else missing.copy()
        self.fast.buy_slot(2, upper=True)
        self.bot._ref_validate.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_sold_friend_reference_is_skipped_without_waiting_or_recovery(self):
        self.bot.cfg['ref_enabled'] = True
        self.bot._ref_validate = Mock()
        sold = self.top.copy()
        sold.paste(Image.fromarray(self.fast.assets.count_zero).convert('RGB'), (1090, 294))
        self.dev.screenshot.return_value = sold
        self.fast.buy_slot(2, upper=True)
        self.bot._pause.assert_not_called()
        self.bot._ref_validate.assert_not_called()

    def test_fast_scroll_uses_independent_gesture_and_waits_for_real_bottom(self):
        self.dev.swipe=Mock(return_value=True)
        with Image.open(ROOT/'tests/fixtures/fast_shop_bottom.png') as image:
            self.dev.screenshot.return_value=image.convert('RGB')
        # Shared navigation points are deliberately different; fast calibration stays independent.
        self.bot.p['xy']['商店_下滑起点']=(460,610)
        self.bot.p['xy']['商店_下滑终点']=(460,180)
        self.bot.p['int']['商店_下滑时长ms']=350
        self.fast.scroll_bottom()
        self.dev.swipe.assert_called_once_with(470,620,470,360,ms=180)
        self.assertGreaterEqual(self.clock,.08)
        self.assertGreaterEqual(self.dev.screenshot.call_count,2)
        self.assertEqual(self.bot.p['xy']['商店_下滑终点'],(460,180))
        self.assertEqual(self.bot.p['int']['商店_下滑时长ms'],350)

    def test_ordinary_scroll_and_return_to_top_keep_original_gestures(self):
        self.dev.swipe=Mock(return_value=True)
        self.bot.in_shop=Mock(return_value=True)
        self.bot.snap()
        with Image.open(ROOT/'tests/fixtures/fast_shop_bottom.png') as image:
            self.dev.screenshot.return_value=image.convert('RGB')
        with patch('bot.bot.time.sleep',return_value=None):
            self.assertTrue(self.bot.scroll_down())
            self.bot.scroll_up()
        self.assertEqual(self.dev.swipe.call_args_list,
            [unittest.mock.call(470,620,470,200,ms=280),
             unittest.mock.call(470,200,470,620,ms=280)])

    def test_shorter_fast_scroll_does_not_accept_a_view_still_at_top(self):
        self.dev.swipe=Mock(return_value=True)
        with self.assertRaisesRegex(FastFlowError,'下滑后商品列表位置仍未到位') as caught:
            self.fast.scroll_bottom()
        self.assertEqual(caught.exception.reason, 'scroll_position')
        self.dev.swipe.assert_called_once_with(470,620,470,360,ms=180)
        self.assertGreaterEqual(self.clock,4)
        self.assertEqual(self.bot.stats.refreshes,0)

    def test_leaving_shop_during_scroll_has_a_different_reason_without_more_inputs(self):
        self.dev.swipe = Mock(return_value=True)
        self.bot.shop_ready.return_value = False
        with self.assertRaisesRegex(FastFlowError, '商店画面不可扫描') as caught:
            self.fast.scroll_bottom()
        self.assertEqual(caught.exception.reason, 'shop_unavailable')
        self.dev.swipe.assert_called_once_with(470, 620, 470, 360, ms=180)
        self.dev.tap.assert_not_called()
        self.assertGreaterEqual(self.clock, 4)

    def test_free_refresh_does_not_use_previously_unloaded_lower_rows_as_change(self):
        self.fast.old_top=self.top.copy()
        self.fast.old_top.paste((0,0,0),(550,385,650,480))
        self.assertFalse(self.fast.changed_unpurchased_row(self.top))
        self.fast.purchased={1,2}
        changed=self.top.copy()
        changed.paste((0,0,0),(550,95,650,335))
        self.assertFalse(self.fast.changed_unpurchased_row(changed))

    def test_wallet_confirmation_before_purchase_preserves_history_index(self):
        store=DataStore(Path(self.tmp.name)/'history')
        self.addCleanup(store.close)
        session=store.start_run('real',10,'test')
        self.bot.session=session
        self.fast.balance=13050;self.fast.pending={'paid':True,'before':13050}
        self.fast.reader.read=Mock(side_effect=lambda image:13050 if self.clock<1 else 13047)
        bought=[]
        def purchase(name,*args):
            bought.append((self.clock,self.bot.stats.refreshes))
            self.bot.stats.found[name]+=1
            self.bot.stats.spent_gold+=280000
            self.bot._persist_stats(purchase=name)
            return True
        self.bot._buy=Mock(side_effect=purchase)
        self.bot._button_available=Mock(side_effect=lambda *args:not bought)
        self.fast.buy_slot(3,upper=True)
        self.assertGreaterEqual(bought[0][0],1)
        self.assertEqual(bought[0][1],1)
        event=store.connection.execute('SELECT refresh_index FROM purchases').fetchone()
        self.assertEqual(event['refresh_index'],1)
        self.assertEqual(self.bot.stats.spent_diamond,3)
        self.assertTrue(self.fast.top_extra)
        self.assertIn(3,self.fast.purchased)

    def test_already_bought_upper_third_item_is_not_revisited_at_bottom(self):
        self.fast.purchased={3}
        self.fast.buy_slot(3,upper=False)
        self.dev.screenshot.assert_not_called();self.dev.tap.assert_not_called()

    def test_previously_seen_target_cannot_be_silently_skipped(self):
        self.fast.expected_targets={3:'mul_神秘奖牌'}
        self.bot.iter_targets=Mock(return_value=iter([]))
        with self.assertRaisesRegex(FastFlowError,'已发现第3件目标'):
            self.fast.buy_slot(3,upper=True)
        self.assertGreater(self.dev.screenshot.call_count,1)
        self.dev.tap.assert_not_called()

    def test_stop_during_purchase_wait_prevents_input(self):
        self.bot._pause.side_effect=BotStopped()
        with self.assertRaises(BotStopped):self.fast.buy_slot(3,upper=True)
        self.dev.tap.assert_not_called()

    def test_temporarily_unavailable_button_waits_instead_of_skipping_target(self):
        bought=[]
        self.bot._button_available=Mock(side_effect=lambda *args:self.clock>=1 and not bought)
        self.bot._buy=Mock(side_effect=lambda *args:bought.append(self.clock) or True)
        self.fast.buy_slot(3,upper=True)
        self.assertTrue(bought)
        self.assertGreaterEqual(bought[0],1)

    def test_missing_target_after_wait_never_uses_original_position(self):
        self.bot.iter_targets=Mock(side_effect=lambda region:iter([('mul_神秘奖牌',(593,421))]) if self.clock<1 else iter([]))
        with self.assertRaises(FastFlowError):self.fast.buy_slot(3,upper=True)
        self.dev.tap.assert_not_called()

    def test_failed_new_capture_never_clicks_using_old_detection(self):
        self.dev.screenshot.side_effect=[self.top,None]
        with self.assertRaises(FastFlowError):self.fast.buy_slot(3,upper=True)
        self.dev.tap.assert_not_called();self.assertIsNone(self.bot.v.img)

    def test_observed_debit_commits_once_even_at_stop(self):
        self.fast.pending={'paid':True,'before':13050}
        self.bot.v.set_frame(self.top)
        self.stop.set()
        self.fast.observe_refresh();self.fast.observe_refresh()
        self.assertEqual(self.bot.stats.refreshes,1)
        self.assertEqual(self.bot.stats.spent_diamond,3)
        self.dev.screenshot.assert_not_called()

    def test_unobserved_debit_is_not_invented(self):
        self.fast.pending={'paid':True,'before':13060}
        self.bot.v.set_frame(self.top)
        self.fast.observe_refresh()
        self.assertEqual(self.bot.stats.refreshes,0)

    def test_explicit_mode_shutdown_preserves_refresh_for_recovery_confirmation(self):
        self.fast.pending={'paid':True,'before':13050}
        self.dev.fast_capture_active=False
        self.bot._disable_fast_mode('test explicit shutdown')
        self.assertIsNone(self.bot._fast)
        self.assertEqual(self.bot.stats.refreshes,0)
        self.assertIsNone(self.bot.v.img)
        self.assertIs(self.bot._pending_refresh,self.fast)
        self.dev.screenshot.assert_not_called()
        self.bot.snap()
        self.assertTrue(self.bot._confirm_recovered_refresh())
        self.assertEqual(self.bot.stats.refreshes,1)
        self.dev.tap.assert_not_called()

    def test_fast_flow_error_invalidates_frame_before_page_recovery(self):
        self.bot.v.set_frame(self.top)
        self.fast.can_paid_refresh=Mock(return_value=True)
        self.fast.refresh=Mock(side_effect=FastFlowError('refresh result not confirmed'))
        self.assertFalse(self.bot.refresh())
        self.assertIsNone(self.bot._fast)
        self.assertIsNone(self.bot.v.img)
        self.assertIsNone(self.bot._last_region)
        self.dev.tap.assert_not_called()

    def test_explicit_mode_shutdown_blocks_refresh_until_pending_result_is_confirmed(self):
        self.fast.pending={'paid':True,'before':13060}
        self.dev.fast_capture_active=False
        self.bot._disable_fast_mode('test explicit shutdown')
        self.assertIs(self.bot._pending_refresh,self.fast)
        self.assertFalse(self.bot.refresh())
        self.assertEqual(self.bot.stats.refreshes,0)
        self.dev.tap.assert_not_called()

    def test_capture_failure_invalidates_old_frame(self):
        self.bot.v.set_frame(self.top)
        self.dev.screenshot.return_value=None
        with self.assertRaises(FastFlowError):self.fast.snap()
        self.assertIsNone(self.bot.v.img)


class EntryTests(unittest.TestCase):
    setUp = FastFlowTests.setUp
    def test_entry_retry_once_and_no_payment(self):
        self.fast.purchase_context={'name':'mul_神秘奖牌','region':TOP_REGIONS[2],'center':469}
        self.bot.v.cmp=Mock(return_value=None)
        self.assertFalse(self.fast.open_purchase('mul_神秘奖牌',(593,421),(1180,468)))
        self.assertEqual(self.dev.tap.call_count,2)
        self.assertTrue(all(call.args[0]>1000 for call in self.dev.tap.call_args_list))

    def test_already_open_popup_needs_no_second_entry(self):
        self.fast.purchase_context={'name':'mul_神秘奖牌','region':TOP_REGIONS[2],'center':469}
        self.bot.v.cmp=Mock(return_value=(1,1))
        self.assertTrue(self.fast.open_purchase('mul_神秘奖牌',(593,421),(1180,468)))
        self.dev.tap.assert_called_once()


if __name__=='__main__':unittest.main()
