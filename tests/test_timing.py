"""用可控时钟核对计时边界、嵌套、异常、轮次分组及清理保护。"""
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from bot.bot import BookmarkBot, BotStopped, Stats
from bot.records import DataStore
from bot.timing import RunTiming, measured, stage

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.timing = RunTiming(self.clock)
        self.stats = Stats()

    def test_stage_and_operation_are_separate_views_and_nested_self_time_is_not_duplicated(self):
        with self.timing.active():
            with stage("scan_upper"):
                self.clock.advance(1)
                with stage("purchase"):
                    with self.timing.span("operations", "capture"):
                        self.clock.advance(2)
                    self.clock.advance(3)
                self.clock.advance(4)
        report = self.timing.report()
        self.assertEqual(report['wall_seconds'], 10)
        self.assertEqual(report['stages']['scan_upper']['total_seconds'], 10)
        self.assertEqual(report['stages']['scan_upper']['self_seconds'], 5)
        self.assertEqual(report['stages']['purchase']['self_seconds'], 5)
        self.assertEqual(report['operations']['capture']['total_seconds'], 2)
        self.assertEqual(report['unclassified_seconds'], 0)

    def test_startup_navigation_and_nested_recovery_are_not_counted_twice(self):
        with self.timing.active():
            with stage('startup', flatten=True):
                with stage('recovery', flatten=True):
                    self.clock.advance(10)
            with stage('recovery', flatten=True):
                self.clock.advance(2)
                with stage('recovery', flatten=True):
                    with stage('scroll'):
                        self.clock.advance(3)
        report = self.timing.report()
        self.assertEqual(report['stages']['startup']['total_seconds'], 10)
        self.assertEqual(report['stages']['recovery']['total_seconds'], 5)
        self.assertEqual(report['events']['recovery_segments'], 1)
        self.assertNotIn('scroll', report['stages'])

    def test_nested_operations_exclude_connection_from_capture_self_time(self):
        with self.timing.active():
            with self.timing.span('operations', 'capture'):
                self.clock.advance(7)
                with self.timing.span('operations', 'connection'):
                    self.clock.advance(3)
        report = self.timing.report()
        self.assertEqual(report['operations']['capture']['total_seconds'], 10)
        self.assertEqual(report['operations']['capture']['self_seconds'], 7)
        self.assertEqual(report['operations']['connection']['self_seconds'], 3)

    def test_events_only_cover_active_run_and_reuse_starts_new_measurement(self):
        self.timing.event('capture_native')
        self.assertFalse(self.timing.events)
        with self.timing.active():
            self.timing.event('capture_native')
            self.clock.advance(2)
        with self.timing.active():
            self.timing.event('capture_adb')
            self.clock.advance(1)
        report = self.timing.report()
        self.assertEqual(report['wall_seconds'], 1)
        self.assertEqual(report['events'], {'capture_adb': 1})

    def test_round_classification_and_confirmed_purchase_are_independent(self):
        with self.timing.active():
            self.timing.set_mode('fast')
            self.timing.begin_round(self.stats, initial=True)
            self.clock.advance(2)
            self.timing.end_round(self.stats, scanned=True)
            self.timing.begin_round(self.stats)
            with stage('refresh'):
                self.clock.advance(1)
                self.stats.refreshes += 1
            with stage('scan_upper'):
                with stage('purchase'):
                    with stage('purchase'):
                        self.clock.advance(3)
            self.timing.end_round(self.stats, scanned=True)
        groups = self.timing.report()['round_groups']
        self.assertEqual(groups['initial/fast/completed/without_purchase']['duration']['calls'], 1)
        group = groups['refresh/fast/completed/with_purchase']
        self.assertEqual(group['purchase_attempts'], 1)
        self.assertEqual(group['purchases'], 0)
        self.assertEqual(group['duration']['mean_seconds'], 4)

    def test_mode_change_recovery_reference_and_unfinished_rounds_are_separate(self):
        with self.timing.active():
            self.timing.set_mode('fast')
            self.timing.begin_round(self.stats)
            with stage('recovery', flatten=True):
                self.timing.set_mode('ordinary')
                self.clock.advance(5)
                self.timing.set_mode('fast')
            self.stats.refreshes += 1
            self.timing.end_round(self.stats, scanned=True)
            self.timing.begin_round(self.stats)
            with stage('reference'):
                self.clock.advance(1)
            self.stats.refreshes += 1
            self.timing.end_round(self.stats, scanned=True)
            self.timing.begin_round(self.stats)
            self.clock.advance(2)
            self.timing.end_round(self.stats)
        groups = self.timing.report()['round_groups']
        self.assertIn('refresh/mixed/recovered/without_purchase', groups)
        self.assertIn('refresh/fast/completed/with_reference', groups)
        self.assertIn('refresh/fast/incomplete/without_purchase', groups)
        self.assertNotIn('refresh/fast/completed/without_purchase', groups)

    def test_base_exception_preserves_elapsed_time_and_resets_context(self):
        @measured('operations', 'capture')
        def stop():
            self.clock.advance(2)
            raise BotStopped()
        with self.assertRaises(BotStopped):
            with self.timing.active():
                stop()
        report = self.timing.report()
        self.assertEqual(report['operations']['capture']['interrupted_calls'], 1)
        with self.assertRaises(BotStopped):
            stop()
        self.assertEqual(self.timing.report()['operations']['capture']['calls'], 1)

    def test_only_final_summary_is_written(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / 'session.performance.json'
            with self.timing.active():
                with stage('refresh'):
                    self.clock.advance(1)
                self.assertFalse(list(Path(folder).iterdir()))
            self.timing.write(destination, app_version='test')
            self.assertEqual([p.name for p in Path(folder).iterdir()], [destination.name])


class RunTimingIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dev = SimpleNamespace(stop_event=threading.Event(), close=Mock())
        self.bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
            cfg={'save_dir': self.temp.name, 'max_refresh': 2, 'fast_mode': False}, log=Mock())
        self.clock = Clock()
        self.bot.timings = RunTiming(self.clock)
        self.bot.v.set_frame(Image.new('RGB', (1280, 720)))
        self.bot.ensure_ready = Mock(return_value=True)
        self.bot._start_fast_mode = Mock(return_value=False)
        self.bot.scan_and_buy = Mock(side_effect=lambda: self.clock.advance(.2))
        self.bot.scroll_down = Mock(side_effect=lambda: self.clock.advance(.3) or True)
        self.bot.shop_ready = Mock(return_value=True)
        self.bot.in_shop = Mock(return_value=True)
        self.bot.settlement = Mock()

    def test_initial_and_last_stock_are_separate_from_two_complete_refresh_rounds(self):
        def refresh():
            self.clock.advance(1.5)
            self.bot.stats.refreshes += 1
            return True
        self.bot.refresh = Mock(side_effect=refresh)
        result = self.bot.run()
        groups = self.bot.timings.report()['round_groups']
        self.assertIs(result, self.bot.stats)
        self.assertEqual(self.bot.end_status, 'completed')
        self.assertEqual(groups['initial/ordinary/completed/without_purchase']['duration']['calls'], 1)
        normal = groups['refresh/ordinary/completed/without_purchase']['duration']
        self.assertEqual(normal['calls'], 2)
        self.assertAlmostEqual(normal['mean_seconds'], 2.2)
        self.dev.close.assert_called_once_with()

    def test_failed_refresh_does_not_enter_normal_speed_average(self):
        self.bot.cfg['max_refresh'] = 1
        def refresh():
            self.clock.advance(1)
            if self.bot.refresh.call_count > 1:
                self.bot.stats.refreshes += 1
                return True
            return False
        self.bot.refresh = Mock(side_effect=refresh)
        self.bot.run()
        groups = self.bot.timings.report()['round_groups']
        self.assertEqual(groups['refresh/ordinary/unconfirmed/without_purchase']['duration']['calls'], 1)
        self.assertEqual(groups['refresh/ordinary/completed/without_purchase']['duration']['calls'], 1)

    def test_stop_closes_partial_round_and_keeps_confirmed_statistics(self):
        def refresh():
            self.clock.advance(2)
            raise BotStopped()
        self.bot.refresh = Mock(side_effect=refresh)
        self.bot.run()
        self.assertEqual(self.bot.end_status, 'stopped')
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.assertIn('refresh/ordinary/incomplete/without_purchase', self.bot.timings.report()['round_groups'])
        self.dev.close.assert_called_once_with()

    def test_performance_write_failure_does_not_change_run_result(self):
        self.bot._run = Mock(return_value=self.bot.stats)
        self.bot.end_status = 'completed'
        with patch.object(self.bot.timings, 'write', side_effect=OSError('disk full')):
            self.assertIs(self.bot.run(), self.bot.stats)
        self.assertEqual(self.bot.end_status, 'completed')

    def test_cleanup_preserves_active_performance_sidecars(self):
        store = DataStore(Path(self.temp.name) / 'history')
        self.addCleanup(store.close)
        session = store.start_run('real', 1, 'test')
        performance = session.log_path.with_suffix('.performance.json')
        temporary = performance.with_suffix('.tmp')
        performance.write_text('{}', encoding='utf-8')
        temporary.write_text('{}', encoding='utf-8')
        self.assertNotIn(performance, store.cleanup_candidates())
        self.assertNotIn(temporary, store.cleanup_candidates())
        session.finish({}, 'completed')
        self.assertIn(performance, store.cleanup_candidates())
        self.assertIn(temporary, store.cleanup_candidates())
