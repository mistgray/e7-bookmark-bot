"""前台启动与导航分流；仅用样本、合成状态和模拟设备，不连接游戏。"""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageEnhance

from bot.bot import BookmarkBot, BotStopped, ANNOUNCE, SHOP_MARKS
from bot.vision import rgb

ROOT = Path(__file__).resolve().parents[1]


class NavigationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.clock = 0.
        self.logs, self.actions = [], []
        self.unknown = Image.new('RGB', (1280,720), (40,40,40))
        self.frame = self.unknown
        self.source = lambda:self.frame.copy()
        self.dev = SimpleNamespace(stop_event=threading.Event(),
            screenshot=Mock(side_effect=lambda:self.source()), wait_foreground=Mock(return_value=True),
            back=Mock(side_effect=lambda:self.input('back')), tap=Mock(side_effect=self.input))
        self.bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
            cfg={'save_dir':directory.name}, log=self.logs.append)
        self.bot.save_anomaly = Mock()
        self.bot._prepare_shop = Mock(return_value=True)
        self.bot._pause = self.pause
        self.shop = self.unknown.copy()
        for mark in SHOP_MARKS:
            for x,y,color in self.bot.p['cmp'][mark]:
                self.shop.putpixel((x,y),rgb(color))
        # 只补齐页面锚点用于状态机测试，不作为真实公告识别证据。
        self.announcement = self.unknown.copy()
        for x,y,color in self.bot.p['cmp'][ANNOUNCE]:
            self.announcement.putpixel((x,y),rgb(color))
        self.health = Image.new('RGB',(1280,720),'white')
        self.health.paste((40,40,40),(530,190,650,210))
        self.white = Image.new('RGB',(1280,720),'white')
        self.startup = Image.new('RGB',(1280,720),(48,48,48))
        with Image.open(ROOT / 'tests/fixtures/startup_icon.png') as icon:
            self.startup.paste(icon,(500,235))
        self.retry = Image.new('RGB',(1280,720))
        with Image.open(ROOT / 'tests/fixtures/network_retry_ready.png') as pane:
            self.retry.paste(pane,(0,200))
        self.menu = self.unknown.copy()
        for point in ((1230,35),(1235,45),(1247,35),(1240,45)):
            self.menu.putpixel(point,(68,135,235))
        for name in ('time','monotonic'):
            timer = patch('bot.bot.time.'+name,side_effect=lambda:self.clock)
            timer.start()
            self.addCleanup(timer.stop)
        sleeper = patch('bot.bot.time.sleep',side_effect=self.pause)
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def pause(self, seconds):
        self.bot._check_stop()
        self.clock += seconds
        self.bot._check_stop()

    def input(self, *args, **kwargs):
        self.actions.append((self.clock,args,self.dev.screenshot.call_count))
        return True

    def test_supplied_startup_icon_brightness_and_small_shift(self):
        images = [self.startup, ImageEnhance.Brightness(self.startup).enhance(.6),
                  ImageEnhance.Brightness(self.startup).enhance(1.3)]
        shifted = Image.new('RGB',(1280,720),(48,48,48))
        shifted.paste(self.startup.crop((500,235,780,485)),(520,250))
        images.append(shifted)
        for image in images:
            self.assertEqual(self.bot.classify_page(image),'startup')
        for image in (self.unknown,self.white,self.health,self.announcement,self.shop):
            self.assertNotEqual(self.bot.classify_page(image),'startup')
        for name in ('fast_shop_top','fast_shop_bottom'):
            with Image.open(ROOT / 'tests/fixtures' / (name+'.png')) as image:
                self.assertNotEqual(self.bot.classify_page(image.convert('RGB')),'startup')

    def test_startup_requires_matching_icon_and_uniform_surroundings(self):
        other = self.startup.copy()
        other.paste((100,50,20),(80,130,140,180))
        self.assertNotEqual(self.bot.classify_page(other),'startup')
        other = self.startup.copy()
        other.paste((48,48,48),(500,235,780,485))
        self.assertNotEqual(self.bot.classify_page(other),'startup')

    def test_foreground_startup_runs_real_guide_before_return_or_corner_input(self):
        closed, advanced = [], []
        self.source = lambda:(self.shop if advanced else self.unknown if closed else
            self.startup if self.clock < 1 else self.health if self.clock < 2 else self.announcement).copy()
        def back():
            self.assertEqual(self.bot.classify_page(),'announce')
            self.input('back')
            closed.append(True)
            return True
        def tap(*args,**kwargs):
            self.assertTrue(closed)
            self.input(*args,**kwargs)
            advanced.append(True)
            return True
        self.dev.back.side_effect = back
        self.dev.tap.side_effect = tap
        with patch.object(self.bot,'_wait_game_boot',wraps=self.bot._wait_game_boot) as guide:
            self.assertTrue(self.bot.ensure_ready())
        guide.assert_called_once_with(timeout=60)
        self.dev.back.assert_called_once()
        self.dev.tap.assert_called_once()
        self.assertIn('游戏启动画面',' '.join(self.logs))
        self.assertIn('健康游戏忠告',' '.join(self.logs))
        self.assertIn('公告',' '.join(self.logs))
        self.assertEqual(self.bot._last_action['purpose'],'尝试点击左下角推进游戏，第 1/20 次')

    def test_ensure_ready_resamples_white_until_it_becomes_shop(self):
        self.source = lambda:(self.white if self.clock < 2 else self.shop).copy()
        self.assertTrue(self.bot.ensure_ready())
        self.assertGreaterEqual(self.dev.screenshot.call_count,3)
        self.dev.back.assert_not_called()
        self.dev.tap.assert_not_called()
        self.assertEqual(sum('白屏或白色过渡画面' in line for line in self.logs),1)

    def test_return_startup_hands_back_to_guide_without_input(self):
        self.frame = self.startup
        self.assertEqual(self.bot.return_to_lobby(),'recover')
        self.dev.back.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_return_white_waits_without_back_or_corner_taps(self):
        self.source = lambda:(self.white if self.clock < 3 else self.shop).copy()
        self.assertTrue(self.bot.return_to_lobby())
        self.dev.back.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_announcement_appearing_during_both_observation_stages_preempts_fallback(self):
        before = self.announcement.copy()
        x,y,_ = self.bot.p['cmp'][ANNOUNCE][0]
        before.putpixel((x,y),(0,0,0))
        for appearance in (2,9):
            with self.subTest(appearance=appearance):
                self.clock = 0
                self.dev.back.reset_mock()
                self.dev.tap.reset_mock()
                self.source = lambda:(before if self.clock < appearance else self.announcement).copy()
                self.assertEqual(self.bot.return_to_lobby(),'recover')
                self.dev.back.assert_called_once()
                self.dev.tap.assert_not_called()
                self.assertEqual(self.bot._last_action['point'],'系统返回')

    def test_menu_rechecks_new_announcement_or_startup_before_tavern(self):
        for interrupted in (self.announcement,self.startup):
            with self.subTest(interrupted=interrupted):
                self.frame = self.menu
                self.dev.tap.reset_mock()
                self.dev.tap.side_effect = lambda *a,**kw:setattr(self,'frame',interrupted) or True
                self.assertEqual(self.bot.return_to_lobby(),'recover')
                self.dev.tap.assert_called_once_with(*self.bot.p['xy']['菜单按钮'],jitter=0)

    def test_menu_rechecks_network_before_tavern_and_returns_after_retry(self):
        self.frame = self.menu
        def tap(x,y,**kwargs):
            self.input(x,y)
            self.frame = self.retry if (x,y)==self.bot.p['xy']['菜单按钮'] else self.shop
            return True
        self.dev.tap.side_effect = tap
        self.assertTrue(self.bot.return_to_lobby())
        self.assertEqual([call.args for call in self.dev.tap.call_args_list],
            [self.bot.p['xy']['菜单按钮'],(640,460)])
        self.dev.back.assert_not_called()

    def test_menu_path_reads_a_new_frame_and_records_action_before_tavern(self):
        self.frame = self.menu
        def tap(x,y,**kwargs):
            self.input(x,y)
            self.frame = self.unknown if (x,y)==self.bot.p['xy']['菜单按钮'] else self.shop
            return True
        self.dev.tap.side_effect = tap
        self.assertTrue(self.bot.return_to_lobby())
        self.assertEqual(len(self.actions),2)
        self.assertGreater(self.actions[1][2],self.actions[0][2])
        self.assertEqual(self.bot._last_action['point'],'菜单_回大厅')
        self.assertIn('酒馆',self.bot._last_action['purpose'])
        self.assertTrue(any('秘密商店' in line for line in self.logs))

    def test_capture_failure_after_menu_does_not_send_tavern_input(self):
        self.frame = self.menu
        def screenshot():
            if self.dev.screenshot.call_count > 1:
                self.bot.request_stop()
                return None
            return self.menu.copy()
        self.source = screenshot
        with self.assertRaises(BotStopped):
            self.bot.return_to_lobby()
        self.dev.tap.assert_called_once_with(*self.bot.p['xy']['菜单按钮'],jitter=0)
        self.assertIsNone(self.bot.v.img)

    def test_stop_after_menu_capture_prevents_tavern_input(self):
        def screenshot():
            if self.dev.screenshot.call_count > 1:
                self.bot.request_stop()
                return self.unknown.copy()
            return self.menu.copy()
        self.source = screenshot
        with self.assertRaises(BotStopped):
            self.bot.return_to_lobby()
        self.assertEqual(self.dev.tap.call_count,1)

    def test_unknown_static_page_keeps_bounded_generic_fallback(self):
        self.assertEqual(self.bot.classify_page(self.unknown), 'unknown')
        with patch.object(self.bot, 'classify_page', return_value='unknown'):
            self.assertFalse(self.bot.return_to_lobby(timeout=80))
        self.assertEqual(self.dev.tap.call_count,3)
        self.assertGreater(self.dev.back.call_count,0)
        self.assertTrue(any('系统返回' in line for line in self.logs))
        self.assertTrue(any('关闭未知窗口' in line for line in self.logs))
        self.assertTrue(any('失败' in line or '超时' in line for line in self.logs))

    def test_stop_during_white_wait_sends_no_input(self):
        self.frame = self.white
        def pause(seconds):
            self.bot.request_stop()
            self.bot._check_stop()
        self.bot._pause = pause
        with self.assertRaises(BotStopped):
            self.bot.return_to_lobby()
        self.dev.back.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_announcement_recovery_waits_through_startup_health_and_white(self):
        frames = [self.startup,self.health,self.white,self.shop]
        self.source = lambda:frames[min(int(self.clock),3)].copy()
        self.assertTrue(self.bot._tap_until_lobby())
        self.dev.back.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_announcement_wait_never_corner_taps_on_known_loading_frames(self):
        self.source = lambda:(self.startup if self.clock < 3 else
            self.white if self.clock < 8 else self.announcement).copy()
        self.assertTrue(self.bot._wait_announcement())
        self.dev.back.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_failed_back_invalidates_frame_and_records_attempt_without_claiming_success(self):
        self.bot.v.set_frame(self.unknown)
        self.dev.back.side_effect = None
        self.dev.back.return_value = False
        self.assertFalse(self.bot._nav_input('尝试按系统返回'))
        self.assertIsNone(self.bot.v.img)
        self.assertEqual(self.bot._last_action['point'],'系统返回')
        self.assertTrue(any('未返回成功' in line for line in self.logs))


if __name__ == '__main__':
    unittest.main()
