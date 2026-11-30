"""网络提示、半透明背景和等待中的重试；只使用模拟设备和时间。"""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageEnhance

from bot.bot import BookmarkBot, BotStopped, PurchaseUnconfirmed
from bot.fast_shop import FastShop, FastFlowError
from bot.fast_vision import load_assets
from bot.network import NetworkRestart, NetworkUnavailable
from wallet_samples import make_wallet
from bot.waiting import ResponseWait

ROOT = Path(__file__).resolve().parents[1]


def prompt_frame(name):
    frame = Image.new('RGB', (1280, 720))
    with Image.open(ROOT / 'tests/fixtures' / ('network_' + name + '.png')) as image:
        frame.paste(image.convert('RGB'), (500, 240) if name == 'loading' else (0, 200))
    return frame


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.ready = prompt_frame('retry_ready')
        self.countdown = prompt_frame('retry_countdown')
        self.disconnected = prompt_frame('server_disconnected')
        with Image.open(ROOT / 'tests/fixtures/fast_shop_top.png') as image:
            self.shop = image.convert('RGB')
        self.frame = self.shop
        self.dev = SimpleNamespace(stop_event=threading.Event(), fast_capture_active=True,
            tap=Mock(return_value=True), screenshot=Mock(side_effect=lambda:self.frame.copy()),
            back=Mock(), close=Mock(), start_fast_capture=Mock(return_value=True),
            wait_foreground=Mock(return_value=True))
        self.bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
            cfg={'save_dir':self.directory.name}, log=Mock())
        # 旧商品样本不含现行导航锚点；为状态机测试补齐，非实机识别证据。
        for key in ('cmp_国服一般商店','cmp_国服神秘商店立即更新'):
            for x,y,color in self.bot.p['cmp'][key]:
                self.shop.putpixel((x,y),tuple(int(color[i:i+2],16) for i in (0,2,4)))
        self.bot._persist_stats = Mock()
        self.bot.v.set_frame(self.shop)
        self.fast = FastShop(self.bot)
        self.fast.balance = 13050
        self.fast.pending = {'paid':True,'before':13050}
        self.clock = 0.
        def pause(seconds):
            self.bot._check_stop()
            self.clock += seconds
        self.bot._pause = Mock(side_effect=pause)
        for name in ('monotonic', 'time'):
            timer = patch('bot.bot.time.' + name, side_effect=lambda:self.clock)
            timer.start()
            self.addCleanup(timer.stop)

    def test_four_supplied_states_have_distinct_routes(self):
        cases = (('loading','network_loading'), ('retry_ready','network_retry'),
                 ('retry_countdown','network_wait'), ('server_disconnected','disconnect'))
        for name, expected in cases:
            with self.subTest(name=name):
                self.bot.v.set_frame(prompt_frame(name))
                self.assertEqual(self.bot.classify_page(),expected)

    def test_brightness_background_mix_and_position_changes_keep_routes(self):
        for name, expected in (('retry_ready','retry_ready'), ('retry_countdown','retry_wait'),
                               ('server_disconnected','disconnect'), ('loading','loading')):
            original = prompt_frame(name)
            frames = [ImageEnhance.Brightness(original).enhance(.6),
                      ImageEnhance.Brightness(original).enhance(1.3),
                      Image.blend(original,self.shop,.25)]
            for dx, dy in ((45,25),(-50,-25),(1,0),(0,1),(1,1)):
                shifted = Image.new('RGB',(1280,720))
                shifted.paste(original,(dx,dy))
                frames.append(shifted)
            for index, image in enumerate(frames):
                with self.subTest(name=name,index=index):
                    self.bot.v.set_frame(image)
                    prompt = self.bot._network_prompt()
                    self.assertIsNotNone(prompt)
                    self.assertEqual(prompt.kind,expected)

    def test_ordinary_game_frames_and_action_without_message_are_not_network_prompts(self):
        for name in ('fast_shop_top','fast_shop_bottom','daily_signin_header',
                     'collaboration_signin_header','announcement_header'):
            with self.subTest(name=name), Image.open(ROOT / 'tests/fixtures' / (name+'.png')) as image:
                frame = Image.new('RGB',(1280,720))
                frame.paste(image.convert('RGB'),(0,0))
                self.bot.v.set_frame(frame)
                self.assertIsNone(self.bot._network_prompt())
        frame = Image.new('RGB',(1280,720))
        frame.paste(self.ready.crop((599,431,682,489)),(599,431))
        self.bot.v.set_frame(frame)
        self.assertIsNone(self.bot._network_prompt())

    def test_action_coordinates_follow_the_popup(self):
        frame = Image.new('RGB',(1280,720))
        frame.paste(self.ready,(45,25))
        self.bot.v.set_frame(frame)
        self.bot._network_step()
        self.dev.tap.assert_called_once_with(685,485,jitter=0)
        self.assertIsNone(self.bot.v.img)

    def test_ready_retry_is_handled_before_thirty_second_timeout_and_commits_once(self):
        self.frame = self.ready
        self.bot.v.set_frame(self.ready)
        def tap(*args, **kwargs):
            self.frame = self.shop
            return True
        self.dev.tap.side_effect = tap
        self.fast.confirm_pending()
        self.fast.confirm_pending()
        self.assertLess(self.clock,1)
        self.assertEqual(self.bot.stats.refreshes,1)
        self.assertEqual(self.bot.stats.spent_diamond,3)
        self.dev.tap.assert_called_once_with(640,460,jitter=0)
        self.dev.back.assert_not_called()
        self.bot._persist_stats.assert_called_once_with()

    def test_countdown_never_clicks_until_action_is_visible(self):
        cleared = []
        clicks = []
        self.dev.screenshot.side_effect = lambda:(self.shop if cleared else
            self.countdown if self.clock < 5 else self.ready).copy()
        def tap(*args, **kwargs):
            clicks.append(self.clock)
            cleared.append(True)
            return True
        self.dev.tap.side_effect = tap
        self.bot.v.set_frame(self.countdown)
        self.fast.confirm_pending()
        self.assertEqual(len(clicks),1)
        self.assertGreaterEqual(clicks[0],5)
        self.assertLess(clicks[0],6)
        self.assertEqual(self.bot.stats.refreshes,1)

    def test_ready_prompt_persisting_after_click_does_not_receive_duplicate_input(self):
        self.dev.screenshot.side_effect = lambda:(self.ready if self.clock < 1 else self.shop).copy()
        self.bot.v.set_frame(self.ready)
        self.fast.confirm_pending()
        self.dev.tap.assert_called_once_with(640,460,jitter=0)
        self.assertEqual(self.bot.stats.refreshes,1)

    def test_network_retry_does_not_itself_prove_paid_refresh_success(self):
        self.fast.reader.read = Mock(return_value=13050)
        self.frame = self.ready
        self.bot.v.set_frame(self.ready)
        self.dev.tap.side_effect = lambda *a,**kw:setattr(self,'frame',self.shop) or True
        with self.assertRaises(FastFlowError):
            self.fast.confirm_pending(timeout=.8)
        self.assertEqual(self.bot.stats.refreshes,0)
        self.assertIsNotNone(self.fast.pending)
        self.dev.tap.assert_called_once_with(640,460,jitter=0)

    def test_consecutive_retry_prompts_have_a_bounded_input_budget(self):
        for _ in range(3):
            self.bot.v.set_frame(self.ready.copy())
            self.assertTrue(self.bot._network_step())
            self.bot.v.set_frame(self.countdown.copy())
            self.assertTrue(self.bot._network_step())
        self.bot.v.set_frame(self.ready.copy())
        with self.assertRaises(NetworkUnavailable):
            self.bot._network_step()
        self.assertEqual(self.dev.tap.call_count,3)

    def test_stop_during_countdown_sends_no_input(self):
        self.frame = self.countdown
        self.bot.v.set_frame(self.countdown)
        def pause(seconds):
            self.clock += seconds
            if self.clock >= 1:
                self.bot.request_stop()
            self.bot._check_stop()
        self.bot._pause.side_effect = pause
        with self.assertRaises(BotStopped):
            self.fast.confirm_pending()
        self.dev.tap.assert_not_called()
        self.assertIsNotNone(self.fast.pending)

    def test_countdown_near_original_deadline_can_finish_then_retry(self):
        self.fast._pending_wait = ResponseWait(self.bot.log,30,'刷新结果')
        self.clock = 29
        cleared = []
        self.bot.v.set_frame(self.countdown)
        self.dev.screenshot.side_effect = lambda:(self.shop if cleared else
            self.countdown if self.clock < 32 else self.ready).copy()
        self.dev.tap.side_effect = lambda *a,**kw:cleared.append(True) or True
        self.fast.confirm_pending()
        self.assertGreaterEqual(self.clock,32)
        self.assertLess(self.clock,33)
        self.assertEqual(self.dev.tap.call_count,1)
        self.assertEqual(self.bot.stats.refreshes,1)

    def test_loading_timeout_uses_network_recovery_and_keeps_pending_refresh(self):
        self.frame = prompt_frame('loading')
        self.bot.v.set_frame(self.frame)
        with self.assertRaises(NetworkRestart):
            self.fast.confirm_pending(timeout=.8)
        self.assertIsNotNone(self.fast.pending)
        self.assertEqual(self.bot.stats.refreshes,0)
        self.dev.tap.assert_not_called()

    def test_purchase_continues_after_retry_without_sending_another_confirmation(self):
        name = 'mul_神秘奖牌'
        sold = self.shop.copy()
        sold.paste(Image.fromarray(load_assets().count_zero).convert('RGB'),(1090,439))
        self.bot.wait_for = Mock(return_value=True)
        confirmed, retried = [], []
        def tap(x,y,**kwargs):
            if (x,y)==(748,526): confirmed.append(True)
            if (x,y)==(640,460): retried.append(True)
            return True
        def screenshot():
            return (sold if retried else self.countdown if self.clock < 5 else self.ready).copy()
        self.dev.tap.side_effect = tap
        self.dev.screenshot.side_effect = screenshot
        self.assertTrue(self.bot._buy(name,(593,421),(1180,469),(540,370,670,510)))
        self.assertEqual(len(confirmed),1)
        self.assertEqual(len(retried),1)
        self.assertEqual(self.bot.stats.found[name],1)
        self.assertEqual(self.bot.stats.spent_gold,280000)

    def test_hard_disconnect_during_purchase_keeps_uncertainty_and_does_not_repay(self):
        self.bot.wait_for = Mock(return_value=True)
        self.frame = self.disconnected
        with self.assertRaises(PurchaseUnconfirmed):
            self.bot._buy('mul_神秘奖牌',(593,421),(1180,469),(540,370,670,510))
        self.assertEqual(sum(c.args==(748,526) for c in self.dev.tap.call_args_list),1)
        self.assertEqual(self.bot.stats.found['mul_神秘奖牌'],0)
        self.assertIsNotNone(self.bot._pending_purchase)

    def test_hard_disconnect_preserves_paid_refresh_for_main_recovery(self):
        self.frame = self.disconnected
        self.bot.v.set_frame(self.disconnected)
        with self.assertRaises(NetworkRestart) as caught:
            self.fast.confirm_pending()
        self.bot._fast = self.fast
        self.bot._disable_fast_mode(caught.exception)
        self.assertIs(self.bot._pending_refresh,self.fast)
        self.assertTrue(self.bot._fast_resume_pending)
        self.assertFalse(self.bot._fast_blocked)
        self.assertEqual(self.bot._fast_failures,0)
        self.assertEqual(self.dev.tap.call_count,1)

    def test_hard_disconnect_after_retry_is_not_blocked_by_previous_click_latch(self):
        self.bot.v.set_frame(self.ready)
        self.bot._network_step()
        self.bot.v.set_frame(self.disconnected)
        with self.assertRaises(NetworkRestart):
            self.bot._network_step()
        self.assertEqual(self.dev.tap.call_count,2)

    def test_navigation_waits_for_countdown_and_does_not_use_unknown_fallback(self):
        cleared = []
        self.bot._prepare_shop = Mock(return_value=True)
        self.bot.return_to_lobby = Mock(return_value=False)
        self.dev.screenshot.side_effect = lambda:(self.shop if cleared else
            self.countdown if self.clock < 5 else self.ready).copy()
        self.dev.tap.side_effect = lambda *a,**kw:cleared.append(True) or True
        self.bot.v.set_frame(self.countdown)
        self.assertTrue(self.bot.ensure_ready())
        self.assertLess(self.clock,6)
        self.assertEqual(self.dev.tap.call_count,1)
        self.bot.return_to_lobby.assert_not_called()
        self.dev.back.assert_not_called()

    def test_unknown_page_still_uses_existing_navigation_fallback(self):
        self.frame = Image.new('RGB',(1280,720),(40,40,40))
        self.bot.v.set_frame(self.frame)
        self.bot._prepare_shop = Mock(return_value=True)
        def fallback():
            self.frame = self.shop
            return True
        self.bot.return_to_lobby = Mock(side_effect=fallback)
        with patch('bot.bot.time.sleep', side_effect=self.bot._pause):
            self.assertTrue(self.bot.ensure_ready())
        self.bot.return_to_lobby.assert_called_once_with()
        self.dev.tap.assert_not_called()

    def test_main_loop_recovers_hard_disconnect_without_error_report_or_fast_failure(self):
        self.bot.cfg['max_refresh'] = 1
        initial = self.shop.copy()
        initial.paste(make_wallet(13050).crop((720,7,980,57)),(720,7))
        health = Image.new('RGB',(1280,720),(255,255,255))
        health.paste((40,40,40),(530,190,650,210))
        self.dev.tap.side_effect = lambda *a,**kw:setattr(self,'frame',health) or True
        entered = []
        def ready():
            if entered:
                self.bot.v.set_frame(self.frame)
                self.assertEqual(self.bot.classify_page(),'health')
            entered.append(True)
            self.frame = initial if len(entered)==1 else self.shop
            self.bot.v.set_frame(self.frame.copy())
            return True
        self.bot.ensure_ready = Mock(side_effect=ready)
        self.bot.settlement = Mock()
        self.bot.save_anomaly = Mock()
        self.bot.scan_and_buy = Mock()
        self.fast.pending = None
        self.fast.activate = Mock(return_value=True)
        self.fast.scan_stock = Mock()
        def interrupted():
            self.fast.pending = {'paid':True,'before':13050}
            self.frame = self.disconnected
            self.bot.v.set_frame(self.disconnected.copy())
            self.bot._network_step()
        self.fast.refresh = Mock(side_effect=interrupted)
        resumed = FastShop(self.bot)
        resumed.activate = Mock(return_value=True)
        resumed.scan_stock = Mock()
        with patch('bot.bot.FastShop',side_effect=[self.fast,resumed]):
            self.bot.run()
        self.assertEqual(self.bot.end_status,'completed')
        self.assertEqual(self.bot.stats.refreshes,1)
        self.assertEqual(self.bot.stats.spent_diamond,3)
        self.assertEqual(self.bot.ensure_ready.call_count,2)
        self.assertEqual(self.bot._fast_failures,0)
        resumed.activate.assert_called_once_with(reconnect=True)
        self.bot.scan_and_buy.assert_not_called()
        self.bot.save_anomaly.assert_not_called()
