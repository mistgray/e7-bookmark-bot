"""开始界面的小块实图与模拟进入流程；不连接游戏、不消耗资源。"""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageEnhance

from bot.bot import BookmarkBot, BotStopped, ANNOUNCE, SHOP_MARKS, REFRESH_POPUP
from bot.title import ResourcePatchUnavailable
from bot.vision import rgb

ROOT = Path(__file__).resolve().parents[1]
BOXES = {'age':(35,35,126,154), 'control':(1119,652,1143,676), 'prompt':(584,583,696,609)}


class TitleEntryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.clock = 0.
        self.actions, self.logs = [], []
        with Image.open(ROOT / 'tests/fixtures/title_anchors.png') as image:
            self.title = image.convert('RGB')
        self.popup = Image.new('RGB',(1280,720),(40,40,40))
        self.frame = self.title
        self.source = lambda:self.frame.copy() if self.frame is not None else None
        self.hook = lambda kind,position:True
        self.dev = SimpleNamespace(stop_event=threading.Event(),
            screenshot=Mock(side_effect=lambda:self.source()), wait_foreground=Mock(return_value=True),
            tap=Mock(side_effect=lambda x,y,**kw:self.input('tap',(x,y))),
            back=Mock(side_effect=lambda:self.input('back',None)))
        self.bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
            cfg={'save_dir':directory.name},log=self.logs.append)
        self.bot._pause = self.pause
        self.bot.save_anomaly = Mock()
        self.bot._prepare_shop = Mock(return_value=True)
        self.shop = self.popup.copy()
        for mark in SHOP_MARKS:
            for x,y,color in self.bot.p['cmp'][mark]:
                self.shop.putpixel((x,y),rgb(color))
        self.health = Image.new('RGB',(1280,720),'white')
        self.health.paste((40,40,40),(530,190,650,210))
        self.announcement = self.popup.copy()
        for x,y,color in self.bot.p['cmp'][ANNOUNCE]:
            self.announcement.putpixel((x,y),rgb(color))
        self.signin = self.popup.copy()
        with Image.open(ROOT / 'tests/fixtures/daily_signin_header.png') as image:
            self.signin.paste(image,(230,45))
        self.countdown, self.retry, self.disconnect = [self.network_frame(name) for name in
            ('retry_countdown','retry_ready','server_disconnected')]
        self.loading = self.network_frame('loading')
        for name in ('time','monotonic'):
            timer = patch('bot.bot.time.'+name,side_effect=lambda:self.clock)
            timer.start()
            self.addCleanup(timer.stop)
        sleeper = patch('bot.bot.time.sleep',side_effect=self.pause)
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def network_frame(self,name):
        frame = Image.new('RGB',(1280,720))
        with Image.open(ROOT / 'tests/fixtures' / ('network_'+name+'.png')) as image:
            frame.paste(image,(500,240) if name=='loading' else (0,200))
        return frame

    def pause(self,seconds):
        self.bot._check_stop()
        self.clock += seconds
        self.bot._check_stop()

    def input(self,kind,position):
        self.actions.append(dict(kind=kind,position=position,at=self.clock,
            page=self.bot.classify_page(),captures=self.dev.screenshot.call_count))
        return self.hook(kind,position)

    def without(self,*names):
        image = self.title.copy()
        for name in names:
            image.paste((0,0,0),BOXES[name])
        return image

    def ordinary_entry(self,kind,position):
        self.frame = self.popup if self.actions[-1]['page']=='title' else self.shop
        return True

    def patch_frame(self, *features, shift=(0, 0)):
        positions = {'title': (574, 131), 'cancel': (485, 533), 'proceed': (748, 533),
                     'downloading': (541, 605), 'applying': (557, 605)}
        frame = self.title.copy()
        for feature in features:
            x, y = positions[feature]
            path = ROOT / 'bot/templates' / ('patch_' + feature + '.png')
            with Image.open(path) as template:
                frame.paste(template.convert('RGB'), (x + shift[0], y + shift[1]))
        return frame

    def test_patch_takes_priority_over_title_and_requires_both_buttons(self):
        partial = self.patch_frame('title', 'proceed')
        self.assertEqual(self.bot.classify_page(partial), 'patch_wait')
        complete = self.patch_frame('title', 'cancel', 'proceed', shift=(8, 6))
        darker = ImageEnhance.Brightness(complete).enhance(.7)
        self.assertEqual(self.bot.classify_page(darker), 'patch_confirm')
        for feature, page in (('downloading', 'patch_download'), ('applying', 'patch_install')):
            self.assertEqual(self.bot.classify_page(self.patch_frame(feature)), page)
        self.assertEqual(self.bot.classify_page(self.title), 'title')

    def test_boot_handles_patch_then_waits_through_both_progress_pages(self):
        popup = self.patch_frame('title', 'cancel', 'proceed')
        download = self.patch_frame('downloading')
        apply = self.patch_frame('applying')
        self.assertEqual(self.bot.classify_page(popup), 'patch_confirm')
        self.assertEqual(self.bot._return_state(), 'recover')

        def source():
            if not self.actions:
                return popup.copy()
            if self.clock < 1:
                return download.copy()
            if self.clock < 2:
                return apply.copy()
            if self.clock < 3:
                return self.popup.copy()
            return (self.title if len(self.actions) == 1 else self.shop).copy()

        self.source = source
        self.assertTrue(self.bot._wait_game_boot())
        self.assertEqual([(a['page'], a['position']) for a in self.actions],
                         [('patch_confirm', (772, 545)), ('title', (200, 660))])
        self.dev.back.assert_not_called()

    def test_stuck_patch_fails_without_generic_navigation(self):
        self.frame = self.patch_frame('title', 'cancel', 'proceed')
        self.bot.snap()
        with self.assertRaisesRegex(ResourcePatchUnavailable, '仍未开始'):
            self.bot._wait_resource_patch('patch_confirm', timeout=10)
        self.assertEqual([action['position'] for action in self.actions], [(772, 545)] * 2)
        self.dev.back.assert_not_called()

    def test_stuck_download_waits_until_patch_timeout_without_clicking(self):
        self.frame = self.patch_frame('downloading')
        self.bot.snap()
        with self.assertRaisesRegex(ResourcePatchUnavailable, '等待游戏补丁超时'):
            self.bot._wait_resource_patch('patch_download', timeout=1)
        self.assertEqual(self.actions, [])

    def test_any_two_features_identify_page_including_prompt_dark_phase(self):
        for missing in ((),('age',),('control',),('prompt',)):
            self.assertEqual(self.bot.classify_page(self.without(*missing)),'title')

    def test_single_feature_only_allows_waiting(self):
        for only in BOXES:
            image = self.without(*(name for name in BOXES if name != only))
            self.assertEqual(self.bot.classify_page(image),'title_wait')

    def test_brightness_small_shift_and_unrelated_background_keep_detection(self):
        changed = Image.new('RGB',(1280,720),(30,50,80))
        shifted = Image.new('RGB',(1280,720))
        for box in BOXES.values():
            changed.paste(self.title.crop(box),box[:2])
            shifted.paste(self.title.crop(box),(box[0]+8,box[1]+6))
        for image in (changed,shifted,ImageEnhance.Brightness(self.title).enhance(.65),
                      ImageEnhance.Brightness(self.title).enhance(1.25)):
            self.assertEqual(self.bot.classify_page(image),'title')

    def test_current_title_uses_strokes_when_legacy_prompt_is_obscured_by_artwork(self):
        with Image.open(ROOT / 'tests/fixtures/title_current_ready.png') as sample:
            for brightness in (.65, 1, 1.12):
                with self.subTest(brightness=brightness):
                    frame = ImageEnhance.Brightness(sample.convert('RGB')).enhance(brightness)
                    self.bot.v.set_frame(frame)
                    self.assertIsNone(self.bot.v.find_template(
                        'title_prompt', region=(510, 540, 770, 640), thresh=.88))
                    self.assertEqual(self.bot.classify_page(), 'title')
                    self.assertTrue(self.bot._title_features().prompt)

    def test_current_title_strokes_require_both_fixed_features(self):
        with Image.open(ROOT / 'tests/fixtures/title_current_ready.png') as sample:
            image = sample.convert('RGB')
        for region in ((0, 0, 180, 190), (1030, 20, 1265, 82)):
            with self.subTest(region=region):
                frame = image.copy()
                frame.paste((0, 0, 0), region)
                self.assertEqual(self.bot.classify_page(frame), 'title_wait')
                self.assertFalse(self.bot._title_features().prompt)

    def test_current_title_waits_for_bright_frame_then_clicks_once(self):
        with Image.open(ROOT / 'tests/fixtures/title_current_dark.png') as sample:
            dark = sample.convert('RGB')
        with Image.open(ROOT / 'tests/fixtures/title_current_ready.png') as sample:
            self.frame = sample.convert('RGB')
        self.assertEqual(self.bot.classify_page(dark), 'title')
        self.assertFalse(self.bot._title_features().prompt)
        self.source = lambda: (dark if self.clock < 1 else self.frame).copy()
        self.hook = lambda *args: setattr(self, 'frame', self.shop) or True
        self.assertTrue(self.bot._tap_until_lobby())
        self.dev.tap.assert_called_once_with(200, 660, jitter=0)
        self.assertGreaterEqual(self.actions[0]['at'], 1)
        self.dev.back.assert_not_called()

    def test_existing_shop_network_signin_and_announcement_are_not_title(self):
        for image in (self.shop,self.health,self.announcement,self.signin,self.countdown,
                      self.retry,self.disconnect,self.loading,self.popup):
            self.assertNotEqual(self.bot.classify_page(image),'title')
        for name in ('fast_shop_top','fast_shop_bottom'):
            with Image.open(ROOT / 'tests/fixtures' / (name+'.png')) as image:
                self.assertNotEqual(self.bot.classify_page(image.convert('RGB')),'title')

    def test_first_start_click_waits_for_prompt_to_appear(self):
        dark = self.without('prompt')
        self.source = lambda:(dark if self.clock < 1 else self.frame).copy()
        self.hook = self.ordinary_entry
        self.assertTrue(self.bot._tap_until_lobby())
        self.assertGreaterEqual(self.actions[0]['at'],1)
        self.assertEqual(self.dev.tap.call_count,2)
        self.dev.back.assert_not_called()
        self.assertTrue(any('轻触画面开始提示就绪' in line for line in self.logs))

    def test_prompt_never_appears_means_no_clicks_or_returns(self):
        self.frame = self.without('prompt')
        self.assertFalse(self.bot._tap_until_lobby(timeout=4))
        self.assertEqual(self.actions,[])
        self.assertEqual(sum('轻触画面开始提示就绪' in line for line in self.logs),1)

    def test_blinking_prompt_never_allows_return_while_title_remains(self):
        dark = self.without('prompt')
        self.source = lambda:(self.frame if self.clock >= 4 else
            self.title if int(self.clock*5)%2==0 else dark).copy()
        def hook(kind,position):
            self.frame = self.popup if self.actions[-1]['page']=='title' else self.shop
            return True
        self.hook = hook
        self.assertTrue(self.bot._tap_until_lobby())
        corners = [a for a in self.actions if a['page']=='unknown']
        self.assertGreaterEqual(corners[0]['at'],4)
        self.dev.back.assert_not_called()

    def test_title_retries_are_spaced_bounded_and_only_when_prompt_visible(self):
        self.assertFalse(self.bot._tap_until_lobby(timeout=9))
        taps = [a for a in self.actions if a['kind']=='tap']
        self.assertEqual(len(taps),3)
        self.assertTrue(all(b['at']-a['at'] >= 2 for a,b in zip(taps,taps[1:])))
        self.dev.back.assert_not_called()

    def test_retry_waits_for_prompt_to_be_visible_again(self):
        count = []
        dark = self.without('prompt')
        self.source = lambda:(dark if self.clock < 1 or 1.2 <= self.clock < 5 else self.frame).copy()
        def hook(kind,position):
            if self.actions[-1]['page']=='title':
                count.append(True)
                if len(count)==2:
                    self.frame = self.popup
            else:
                self.frame = self.shop
            return True
        self.hook = hook
        self.assertTrue(self.bot._tap_until_lobby())
        taps = [a for a in self.actions if a['page']=='title']
        self.assertEqual(len(taps),2)
        self.assertGreaterEqual(taps[0]['at'],1)
        self.assertLess(taps[0]['at'],1.2)
        self.assertGreaterEqual(taps[1]['at'],5)

    def test_partial_title_after_click_does_not_trigger_back_or_slow_fallback(self):
        partial = self.without('control','prompt')
        self.source = lambda:(partial if self.actions and self.clock < 6 else self.frame).copy()
        self.hook = self.ordinary_entry
        self.assertTrue(self.bot._tap_until_lobby())
        self.assertEqual(sum(a['page']=='title' for a in self.actions),1)
        self.assertGreaterEqual(next(a['at'] for a in self.actions if a['page']=='unknown'),6)
        self.dev.back.assert_not_called()

    def test_unknown_popups_use_corner_with_new_frames_and_stop_as_soon_as_shop_appears(self):
        count = []
        def hook(kind,position):
            if self.actions[-1]['page']=='title':
                self.frame = self.popup
            else:
                count.append(True)
                self.frame = self.shop if len(count)==3 else Image.new('RGB',(1280,720),(40+20*len(count),)*3)
            return True
        self.hook = hook
        self.assertTrue(self.bot._tap_until_lobby())
        corners = [a for a in self.actions if a['page']=='unknown']
        self.assertEqual(len(corners),3)
        self.assertTrue(all(b['at']-a['at'] >= 5 for a,b in zip(corners,corners[1:])))
        self.assertTrue(all(b['captures'] > a['captures'] for a,b in zip(self.actions,self.actions[1:])))
        self.assertLess(self.clock-corners[-1]['at'],1)
        self.dev.back.assert_not_called()

    def test_unchanged_corner_inputs_stay_spaced_without_early_restarting(self):
        classify = self.bot.classify_page
        self.assertEqual(classify(self.popup), 'unknown')
        self.source = lambda: self.frame
        self.hook = lambda kind,position:setattr(self,'frame',self.popup) or True

        def classify_static_popup():
            # 此用例的弹窗画面始终相同，复用已核对的识别结果，继续验证完整的动作间隔。
            return 'unknown' if self.bot.v.img is self.popup else classify()

        with patch.object(self.bot, 'classify_page', side_effect=classify_static_popup):
            self.assertFalse(self.bot._tap_until_lobby(timeout=35))
        times = [a['at'] for a in self.actions if a['page']=='unknown']
        gaps = [b-a for a,b in zip(times,times[1:])]
        self.assertTrue(gaps and all(g >= 5 for g in gaps))
        self.assertGreaterEqual(self.clock,35)
        self.bot.save_anomaly.assert_not_called()
        self.dev.back.assert_not_called()

    def test_black_loading_after_start_receives_no_inputs(self):
        self.hook = self.ordinary_entry
        self.source = lambda:(self.title if not self.actions else
            Image.new('RGB',(1280,720),'black')
            if self.clock < 4 else self.frame).copy()
        self.assertTrue(self.bot._tap_until_lobby())
        self.assertGreaterEqual(next(a['at'] for a in self.actions if a['page']=='unknown'),4)
        self.dev.back.assert_not_called()

    def test_white_and_network_loading_after_start_receive_no_inputs(self):
        self.hook = self.ordinary_entry
        self.source = lambda:(self.title if not self.actions else self.loading if self.clock < 2 else
            Image.new('RGB',(1280,720),'white') if self.clock < 4 else self.frame).copy()
        self.assertTrue(self.bot._tap_until_lobby())
        self.assertGreaterEqual(next(a['at'] for a in self.actions if a['page']=='unknown'),4)
        self.dev.back.assert_not_called()

    def test_network_countdown_and_retry_preempt_unknown_corner_inputs(self):
        retried = []
        self.source = lambda:(self.title if not self.actions else self.countdown if self.clock < 5 else
            self.retry if not retried else self.frame).copy()
        def hook(kind,position):
            if position==(640,460):
                retried.append(True)
            self.frame = self.shop if self.actions[-1]['page']=='unknown' else self.popup
            return True
        self.hook = hook
        self.assertTrue(self.bot._tap_until_lobby())
        self.assertEqual(self.dev.tap.call_count,3)
        self.assertGreaterEqual(next(a['at'] for a in self.actions if a['page']=='unknown'),5)
        self.dev.back.assert_not_called()

    def test_hard_disconnect_resets_start_phase_and_recovers_through_health_without_icon(self):
        phase = ['title']
        starts = []
        def source():
            if phase[0]=='health' and self.clock >= 2:
                phase[0] = 'title_again'
            return {'title':self.title,'disconnect':self.disconnect,'health':self.health,
                    'title_again':self.title,'popup':self.popup,'shop':self.shop}[phase[0]].copy()
        def hook(kind,position):
            page = self.actions[-1]['page']
            if page=='title':
                starts.append(True)
                phase[0] = 'disconnect' if len(starts)==1 else 'popup'
            elif page=='disconnect':
                phase[0] = 'health'
            else:
                self.assertEqual(kind,'tap')
                phase[0] = 'shop'
            return True
        self.source, self.hook = source, hook
        self.assertTrue(self.bot._tap_until_lobby())
        self.assertEqual(len(starts),2)
        self.assertEqual([a['page'] for a in self.actions],['title','disconnect','title','unknown'])

    def test_signin_uses_back_and_following_unknown_popup_uses_corner(self):
        count = []
        def hook(kind,position):
            if self.actions[-1]['page']=='title':
                self.frame = self.signin
            elif self.actions[-1]['page']=='unknown':
                self.frame = self.shop
            else:
                count.append(True)
                self.frame = self.popup if len(count)==1 else self.shop
            return True
        self.hook = hook
        self.assertTrue(self.bot._tap_until_lobby())
        self.assertEqual(self.dev.tap.call_count,2)
        self.assertEqual(self.dev.back.call_count,1)
        self.assertEqual([a['page'] for a in self.actions if a['kind']=='back'],['signin'])

    def test_signin_without_recognized_title_then_unknown_popup_uses_corner(self):
        self.frame = self.signin
        count = []
        def hook(kind,position):
            count.append(True)
            self.frame = self.popup if len(count)==1 else self.shop
            return True
        self.hook = hook
        self.assertTrue(self.bot._tap_until_lobby())
        self.assertEqual(self.dev.tap.call_count,1)
        self.assertEqual(self.dev.back.call_count,1)

    def test_unrecognized_title_keeps_original_slow_corner_fallback(self):
        self.frame = self.popup
        count = []
        def hook(kind,position):
            count.append(True)
            if len(count)==2:
                self.frame = self.shop
            return True
        self.hook = hook
        self.assertTrue(self.bot._tap_until_lobby())
        self.dev.back.assert_not_called()
        self.assertEqual(self.dev.tap.call_count,2)
        self.assertGreaterEqual(self.actions[1]['at']-self.actions[0]['at'],5)

    def test_capture_failure_after_start_never_uses_old_title_to_click_again(self):
        self.source = lambda:self.title.copy() if not self.actions else None
        def pause(seconds):
            self.clock += seconds
            if self.clock >= 1:
                self.bot.request_stop()
            self.bot._check_stop()
        self.bot._pause = pause
        with self.assertRaises(BotStopped):
            self.bot._tap_until_lobby()
        self.assertEqual(self.dev.tap.call_count,1)
        self.dev.back.assert_not_called()
        self.assertIsNone(self.bot.v.img)

    def test_stop_during_prompt_wait_sends_no_input(self):
        self.frame = self.without('prompt')
        self.bot._pause = lambda seconds:self.bot.request_stop()
        with self.assertRaises(BotStopped):
            self.bot._tap_until_lobby()
        self.assertEqual(self.actions,[])

    def test_direct_start_page_can_enter_guide_without_health_or_announcement(self):
        self.hook = self.ordinary_entry
        self.assertTrue(self.bot._wait_game_boot())
        self.dev.back.assert_not_called()
        self.assertEqual(self.dev.tap.call_count,2)

    def test_return_to_lobby_hands_start_page_to_guide_without_back(self):
        self.assertEqual(self.bot.return_to_lobby(),'recover')
        self.assertEqual(self.actions,[])

    def test_wait_announcement_hands_start_page_over_without_clicking(self):
        self.assertTrue(self.bot._wait_announcement())
        self.assertEqual(self.actions,[])

    def test_network_overlay_wins_over_visible_title_features(self):
        frame = self.title.copy()
        with Image.open(ROOT / 'tests/fixtures/network_loading.png') as image:
            frame.paste(image,(500,240))
        self.frame = frame
        self.assertEqual(self.bot.classify_page(frame),'network_loading')
        self.assertFalse(self.bot._tap_until_lobby(timeout=1))
        self.assertEqual(self.actions,[])

    def test_partial_title_before_prompt_waits_without_premature_unknown_click(self):
        partial = self.without('age','prompt')
        self.source = lambda:(partial if self.clock < 3 else self.frame).copy()
        self.hook = self.ordinary_entry
        self.assertTrue(self.bot._tap_until_lobby())
        self.assertGreaterEqual(self.actions[0]['at'],3)
        self.assertEqual(self.actions[0]['page'],'title')

    def test_exit_confirmation_colors_cannot_finish_navigation_as_shop(self):
        frame = self.popup.copy()
        with Image.open(ROOT / 'tests/fixtures/exit_prompt.png') as image:
            frame.paste(image,(430,300))
        self.bot.v.set_frame(frame)
        self.assertIsNotNone(self.bot.v.cmp(REFRESH_POPUP))
        self.assertTrue(self.bot.in_shop())
        self.assertFalse(self.bot.shop_ready())
        self.assertEqual(self.bot.classify_page(),'unknown')
        self.frame = frame
        self.hook = lambda kind,position:setattr(self,'frame',self.shop) or True
        self.assertTrue(self.bot._tap_until_lobby())
        self.dev.back.assert_not_called()
        self.dev.tap.assert_called_once_with(200,660,jitter=0)

    def test_support_friend_popup_is_not_treated_with_back(self):
        self.frame = self.popup.copy()
        with Image.open(ROOT / 'tests/fixtures/support_friend_header.png') as image:
            self.frame.paste(image,(490,100))
        self.hook = lambda kind,position:setattr(self,'frame',self.shop) or True
        self.assertTrue(self.bot._tap_until_lobby())
        self.dev.back.assert_not_called()
        self.dev.tap.assert_called_once_with(200,660,jitter=0)

    def support_frame(self):
        frame = self.popup.copy()
        with Image.open(ROOT / 'tests/fixtures/support_friend_header.png') as image:
            frame.paste(image,(490,100))
        return frame

    def lobby_frame(self, dim=False):
        frame = self.popup.copy()
        with Image.open(ROOT / 'bot/templates/lobby.png') as template:
            frame.paste(template.convert('RGB'), (0, 180))
        # 2026-11-15 实测增益弹窗首帧与无弹窗大厅的菜单像素；不包含个人信息。
        colors = ([(30,48,75)] * 3 + [(22,30,43)] if dim else
                  [(68,135,235)] * 3 + [(39,68,114)])
        for point, color in zip(((1230,35),(1235,45),(1247,35),(1240,45)), colors):
            frame.putpixel(point, color)
        frame.putpixel(self.bot.p['xy']['菜单按钮'], colors[0])
        return frame

    def test_dim_visible_menu_over_popup_is_not_a_ready_lobby(self):
        self.bot.v.set_frame(self.lobby_frame(dim=True))
        self.assertEqual(self.bot.v.color_at(*self.bot.p['xy']['菜单按钮']), (30,48,75))
        self.assertIsNotNone(self.bot.v.find_template('lobby', region=(0,100,110,600)))
        self.assertFalse(self.bot.in_lobby())
        self.assertEqual(self.bot.classify_page(), 'unknown')
        self.dev.screenshot.assert_not_called()

    def test_clear_lobby_accepts_three_lit_samples_without_another_capture(self):
        self.bot.v.set_frame(self.lobby_frame())
        self.assertTrue(self.bot.in_lobby())
        self.assertEqual(self.bot.classify_page(), 'lobby')
        self.dev.screenshot.assert_not_called()

    def test_signin_then_dim_lobby_popup_keeps_corner_route_until_clear_lobby(self):
        self.frame = self.signin
        def hook(kind, position):
            if kind == 'back':
                self.frame = self.lobby_frame(dim=True)
            else:
                self.assertEqual(position, (200,660))
                self.frame = self.lobby_frame()
            return True
        self.hook = hook
        self.assertTrue(self.bot._wait_game_boot())
        self.assertEqual([action['kind'] for action in self.actions], ['back','tap'])
        self.assertEqual([action['page'] for action in self.actions], ['signin','unknown'])
        self.assertEqual(self.bot.classify_page(), 'lobby')

    def test_starting_assistant_on_support_notice_closes_it_before_generic_return(self):
        self.frame = self.support_frame()
        self.hook = lambda kind,position:setattr(self,'frame',self.shop) or True
        self.bot.return_to_lobby = Mock(side_effect=AssertionError('Must not back through support notice'))
        self.assertTrue(self.bot.ensure_ready())
        self.bot.return_to_lobby.assert_not_called()
        self.dev.back.assert_not_called()
        self.dev.tap.assert_called_once_with(200,660,jitter=0)

    def test_generic_return_route_recognizes_support_notice_before_back(self):
        self.frame = self.support_frame()
        self.hook = lambda kind,position:setattr(self,'frame',self.shop) or True
        self.assertTrue(self.bot.return_to_lobby())
        self.dev.back.assert_not_called()
        self.dev.tap.assert_called_once_with(200,660,jitter=0)

    def test_foreground_confirmation_is_cancelled_before_support_notice(self):
        frame = self.support_frame()
        with Image.open(ROOT / 'tests/fixtures/exit_prompt.png') as image:
            frame.paste(image,(430,300))
        self.frame = frame
        cancel = self.bot.p['xy']['商店_刷新弹窗_取消']
        def hook(kind,position):
            self.frame = self.support_frame() if position==cancel else self.shop
            return True
        self.hook = hook
        self.assertTrue(self.bot.ensure_ready())
        self.assertEqual([call.args for call in self.dev.tap.call_args_list],[cancel,(200,660)])
        self.dev.back.assert_not_called()


if __name__ == '__main__':
    unittest.main()
