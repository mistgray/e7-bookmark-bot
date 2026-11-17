"""报告分级、首次现场、恢复链和最终失败优先；独立数据与模拟设备。"""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
import weakref
from unittest.mock import Mock, patch

from PIL import Image

from bot.bot import BookmarkBot, BotStopped
from bot.fast_shop import FastFlowError
from bot.records import DataStore

ROOT = Path(__file__).resolve().parents[1]


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = DataStore(Path(self.directory.name) / 'data')
        self.addCleanup(self.store.close)
        self.session = self.store.start_run('real', 10, 'test')
        self.dev = SimpleNamespace(stop_event=threading.Event(), close=Mock(),
            screenshot=Mock(side_effect=AssertionError('diagnostics must not capture')),
            tap=Mock(side_effect=AssertionError('diagnostics must not tap')),
            back=Mock(side_effect=AssertionError('diagnostics must not send keys')))
        self.bot = BookmarkBot(self.dev, ROOT / 'point_2026.lua',
            cfg={'session':self.session, 'fast_mode':False}, log=self.session.log)
        self.bot.classify_page = Mock(return_value='shop')
        self.bot.shop_ready = Mock(return_value=True)
        self.frame('red')

    def frame(self, color):
        self.image = Image.new('RGB', (3, 3), color)
        self.bot.v.set_frame(self.image)
        self.bot._frame_at = color

    def reports(self):
        return {json.loads(path.read_text(encoding='utf-8'))['tag']:
                (path, json.loads(path.read_text(encoding='utf-8')))
                for path in self.session.diagnostic_dir.glob('*/context.json')}

    def repeat(self, tag, count=3):
        for _ in range(count):
            self.bot.save_anomaly(tag)
            self.bot._diagnostic_recovered()

    def test_single_recovered_problem_keeps_text_logs_without_a_report(self):
        self.session.log('本轮扫描未完成，恢复商店后重扫')
        self.bot.save_anomaly('scan_error')
        self.bot._diagnostic_recovered()
        self.session.log('已恢复并继续刷取')
        self.bot.finish_diagnostics('completed', '')
        self.assertFalse(self.reports())
        log = self.session.log_path.read_text(encoding='utf-8')
        self.assertIn('本轮扫描未完成', log)
        self.assertIn('已恢复并继续刷取', log)
        self.dev.screenshot.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_multiple_navigation_stages_in_one_recovery_are_one_occurrence(self):
        for tag in ('return_lobby_fail', 'soft_recover_timeout', 'restart_game',
                    'enter_shop_fail2', 'enter_shop_fail3'):
            self.bot.save_anomaly(tag)
        self.bot._diagnostic_recovered()
        group = self.bot._diagnostics.groups['navigation']
        self.assertEqual(group.occurrences, 1)
        self.assertEqual(group.recovered, 1)
        self.assertEqual(len(group.tags), 5)
        self.bot.finish_diagnostics('completed', '')
        self.assertFalse(self.reports())

    def test_two_independent_recoveries_still_do_not_generate_a_report(self):
        self.repeat('scan_error', count=2)
        self.bot.finish_diagnostics('stopped', '')
        self.assertFalse(self.reports())

    def test_third_occurrence_saves_first_and_latest_scenes_and_counts(self):
        for color in ('red', 'green', 'blue'):
            self.frame(color)
            self.session.log('异常现场 ' + color)
            self.bot.save_anomaly('scan_error')
            self.bot._diagnostic_recovered()
        path, report = self.reports()['scan']
        self.assertEqual(report['severity'], 'repeated')
        self.assertEqual(report['occurrences'], 3)
        self.assertEqual(report['recovered'], 3)
        self.assertIn('异常现场 red', report['first']['context']['recent_logs'][-1])
        self.assertIn('异常现场 blue', report['latest']['context']['recent_logs'][-1])
        for name, color in (('first_observed.png', (255, 0, 0)),
                            ('latest_observed.png', (0, 0, 255))):
            with Image.open(path.parent / name) as image:
                self.assertEqual(image.getpixel((0, 0)), color)

    def test_repeated_report_updates_the_same_directory(self):
        self.repeat('scan_error')
        original = self.reports()['scan'][0]
        self.frame('blue')
        self.bot.save_anomaly('scan_error2')
        self.bot._diagnostic_recovered()
        self.bot.finish_diagnostics('completed', '')
        path, report = self.reports()['scan']
        self.assertEqual(path, original)
        self.assertEqual(len(self.reports()), 1)
        self.assertEqual(report['occurrences'], 4)
        self.assertEqual(report['tags'], {'scan_error':3, 'scan_error2':1})
        self.assertEqual(report['outcome']['status'], 'completed')

    def test_multiple_scan_notes_without_recovery_do_not_fake_independent_failures(self):
        for _ in range(10):
            self.bot.save_anomaly('scan_error')
        self.assertFalse(self.reports())
        self.assertEqual(self.bot._diagnostics.groups['scan'].occurrences, 1)

    def test_successful_ensure_ready_closes_the_recovery_chain(self):
        self.bot.save_anomaly('return_lobby_fail')
        self.dev.wait_foreground = Mock(return_value=True)
        self.bot.snap = Mock(return_value=True)
        self.bot._nav_page = Mock(return_value='shop')
        self.bot._prepare_shop = Mock(return_value=True)
        self.assertTrue(self.bot.ensure_ready())
        self.assertFalse(self.bot._diagnostics.active)
        self.assertEqual(self.bot._diagnostics.episode, 1)
        self.assertEqual(self.bot._diagnostics.groups['navigation'].recovered, 1)
        self.assertTrue(self.bot.ensure_ready())
        self.assertEqual(self.bot._diagnostics.episode, 1)
        self.dev.tap.assert_not_called()

    def test_final_failure_retains_the_first_warning_and_latest_failure(self):
        self.bot.save_anomaly('scan_error')
        self.frame('blue')
        self.bot.finish_diagnostics('failed', '商品扫描未完成且无法恢复商店')
        path, report = self.reports()['terminal']
        self.assertEqual(report['severity'], 'terminal')
        self.assertEqual(report['first']['tag'], 'scan_error')
        self.assertEqual(report['latest']['tag'], 'run_failed')
        self.assertIn('scan', report['related'])
        self.assertEqual(report['outcome']['reason'], '商品扫描未完成且无法恢复商店')
        self.assertTrue((path.parent / 'first_observed.png').exists())
        self.assertTrue((path.parent / 'latest_observed.png').exists())

    def test_terminal_report_is_not_blocked_by_three_warning_reports(self):
        for tag in ('scan_error', 'return_lobby_fail', 'refresh_nochange'):
            self.repeat(tag)
        self.assertEqual(len(self.reports()), 3)
        self.bot._pending_purchase = dict(name='mul_神秘奖牌', button=(1180, 469),
            refresh_index=7, confirmation_sent=True, started_at='purchase-start')
        self.bot.save_anomaly('purchase_unconfirmed')
        self.assertEqual(len(self.reports()), 4)
        report = self.reports()['terminal'][1]
        self.assertTrue(report['unconfirmed_purchase']['confirmation_sent'])
        self.assertEqual(report['unconfirmed_purchase']['refresh_index'], 7)
        self.assertEqual(self.bot.stats.spent_gold, 0)
        self.dev.tap.assert_not_called()

    def stop_run(self):
        self.bot.ensure_ready = Mock(return_value=True)
        self.bot._confirm_recovered_refresh = Mock(side_effect=BotStopped())
        self.bot.settlement = Mock()
        self.bot.run()

    def test_stop_with_pending_refresh_generates_a_terminal_report_without_new_input(self):
        self.bot._pending_refresh = SimpleNamespace(
            pending={'paid':True, 'before':13050}, observe_refresh=Mock())
        self.stop_run()
        report = self.reports()['terminal'][1]
        self.assertEqual(report['unconfirmed_refresh']['before'], 13050)
        self.assertEqual(report['outcome']['status'], 'stopped')
        self.assertIn('未确认本次刷新', self.bot.end_reason)
        self.assertIn('天空石消耗', self.bot.end_reason)
        self.assertEqual(report['outcome']['reason'], self.bot.end_reason)
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.assertEqual(self.bot.stats.spent_diamond, 0)
        self.dev.screenshot.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_stop_with_pending_free_refresh_also_preserves_an_unconfirmed_reason(self):
        self.bot._pending_refresh = SimpleNamespace(
            pending={'paid':False, 'before':13050}, observe_refresh=Mock())
        self.stop_run()
        self.assertIn('未确认本次免费刷新', self.bot.end_reason)
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.assertEqual(self.bot.stats.spent_diamond, 0)
        self.dev.screenshot.assert_not_called()
        self.dev.tap.assert_not_called()

    def test_pending_refresh_keeps_an_existing_failure_reason(self):
        self.bot._pending_refresh = SimpleNamespace(
            pending={'paid':True, 'before':13050}, observe_refresh=Mock())
        self.bot.end_reason = '无法恢复商店，本次刷新仍待核实'
        self.stop_run()
        self.assertEqual(self.bot.end_reason, '无法恢复商店，本次刷新仍待核实')
        self.assertEqual(self.reports()['terminal'][1]['outcome']['reason'], self.bot.end_reason)

    def test_stop_with_pending_purchase_saves_one_report_and_preserves_stats(self):
        self.bot._pending_purchase = dict(name='mul_神秘奖牌', button=(1180, 469),
            refresh_index=1, confirmation_sent=True, started_at='purchase-start',
            evidence=SimpleNamespace(observe=Mock(return_value=False)))
        self.stop_run()
        report = self.reports()['terminal'][1]
        self.assertEqual(report['tags'], {'purchase_unconfirmed':1})
        self.assertEqual(report['outcome']['status'], 'stopped')
        self.assertEqual(self.bot.stats.spent_gold, 0)
        self.assertEqual(self.bot.stats.found['mul_神秘奖牌'], 0)
        self.dev.tap.assert_not_called()

    def test_unexpected_error_keeps_traceback_and_outer_error_updates_one_report(self):
        self.bot._run = Mock(side_effect=RuntimeError('test failure'))
        try:
            self.bot.run()
        except RuntimeError:
            self.bot.save_anomaly('worker_error')
        else:
            self.fail('the original error must propagate')
        self.bot.finish_diagnostics('failed', 'RuntimeError: test failure')
        self.assertEqual(len(self.reports()), 1)
        report = self.reports()['terminal'][1]
        self.assertIn('RuntimeError: test failure', report['traceback'])
        self.assertIn('worker_error', report['tags'])
        self.assertEqual(report['outcome']['reason'], 'RuntimeError: test failure')

    def test_direct_selfcheck_finalization_uses_actual_completed_status(self):
        self.bot.save_anomaly('return_lobby_fail')
        self.bot.finish_diagnostics('completed', '')
        self.assertEqual(self.bot.end_status, 'failed')
        self.assertFalse(self.reports())

    def test_no_problem_and_normal_stop_do_not_encode_or_save_screenshots(self):
        with patch.object(Image.Image, 'save') as save:
            self.bot.finish_diagnostics('stopped', '')
        save.assert_not_called()
        self.assertFalse(self.reports())

    def test_finalization_is_idempotent(self):
        with patch.object(self.bot._diagnostics, 'writer', wraps=self.bot._write_diagnostic) as write:
            self.bot.finish_diagnostics('failed', 'test')
            self.bot.finish_diagnostics('failed', 'test')
        self.assertEqual(write.call_count, 1)
        self.assertEqual(len(self.reports()), 1)

    def test_no_screenshot_still_saves_reason_and_transaction_context(self):
        self.bot.v.clear_frame()
        self.bot.save_anomaly('network_unavailable')
        report = self.reports()['terminal'][1]
        self.assertTrue(report['screenshot_unavailable'])
        self.assertTrue(report['latest_screenshot_unavailable'])
        self.assertEqual(report['page'], 'capture_failed')
        self.assertNotIn('traceback', report)

    def test_deferred_snapshot_owns_images_stats_and_action(self):
        self.bot._last_action = {'point':'original'}
        self.bot.stats.found['mul_神秘奖牌'] = 1
        self.bot.save_anomaly('scan_error')
        self.image.paste('blue', (0, 0, 3, 3))
        self.bot._last_action['point'] = 'changed'
        self.bot.stats.found['mul_神秘奖牌'] = 9
        self.bot.finish_diagnostics('failed', 'test')
        path, report = self.reports()['terminal']
        self.assertEqual(report['first']['context']['last_action']['point'], 'original')
        self.assertEqual(report['first']['stats']['found']['mul_神秘奖牌'], 1)
        with Image.open(path.parent / 'first_observed.png') as image:
            self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))

    def test_failed_write_can_retry_during_finalization(self):
        with patch.object(self.session, 'incident', return_value=None):
            self.bot.save_anomaly('network_unavailable')
        self.assertFalse(self.reports())
        self.bot.finish_diagnostics('stopped', '')
        self.assertEqual(len(self.reports()), 1)
        self.assertEqual(self.reports()['terminal'][1]['tags'], {'network_unavailable':1})

    def test_failed_final_write_is_retried_by_outer_finalization(self):
        with patch.object(self.session, 'incident', return_value=None):
            self.bot.finish_diagnostics('failed', 'test')
        self.bot.finish_diagnostics('failed', 'test')
        self.assertEqual(len(self.reports()), 1)

    def test_recovery_bookkeeping_advances_even_when_report_write_raises(self):
        self.repeat('scan_error', count=2)
        self.bot.save_anomaly('scan_error')
        with patch.object(self.bot._diagnostics, 'writer', side_effect=OSError('disk error')):
            self.bot._diagnostic_recovered()
        self.assertEqual(self.bot._diagnostics.episode, 3)
        self.assertFalse(self.bot._diagnostics.active)
        self.bot.finish_diagnostics('completed', '')
        report = self.reports()['scan'][1]
        self.assertEqual(report['occurrences'], 3)
        self.assertEqual(report['recovered'], 3)

    def test_report_update_removes_a_stale_latest_image_when_latest_capture_is_missing(self):
        self.bot.save_anomaly('scan_error')
        self.frame('blue')
        self.bot.save_anomaly('network_unavailable')
        path = self.reports()['terminal'][0]
        self.assertTrue((path.parent / 'latest_observed.png').exists())
        self.bot.v.clear_frame()
        self.bot.save_anomaly('worker_error')
        report = self.reports()['terminal'][1]
        self.assertTrue(report['latest_screenshot_unavailable'])
        self.assertFalse((path.parent / 'latest_observed.png').exists())
        self.assertTrue((path.parent / 'first_observed.png').exists())
        with Image.open(path.parent / 'failure_observed.png') as image:
            self.assertEqual(image.getpixel((0, 0)), (0, 0, 255))

    def test_snapshot_failure_is_reported_without_changing_brushing_stats(self):
        with patch.object(Image.Image, 'save', side_effect=OSError('image encode error')):
            self.bot.save_anomaly('scan_error')
        self.assertEqual(self.bot.stats.refreshes, 0)
        self.assertEqual(self.bot.stats.spent_gold, 0)
        self.assertFalse(self.reports())
        self.assertIn('异常现场记录失败', self.session.log_path.read_text(encoding='utf-8'))

    def test_scan_scene_is_preserved_before_fast_recovery_invalidates_the_frame(self):
        self.bot._fast = SimpleNamespace(pending=None, observe_refresh=Mock(),
            scan_stock=Mock(side_effect=FastFlowError('test scan failure')))
        self.bot._start_fast_mode = Mock(return_value=False)
        self.bot.ensure_ready = Mock(side_effect=[True, False])
        self.bot.settlement = Mock()
        self.bot.run()
        report = self.reports()['terminal'][1]
        self.assertEqual(report['first']['context']['page'], 'shop')
        self.assertEqual(report['first']['tag'], 'scan_error')
        self.assertTrue(report['related']['scan']['first']['context']['traceback'])
        self.dev.screenshot.assert_not_called()

    def test_session_terminal_quota_and_update_are_independent_of_warnings(self):
        for tag in ('one', 'two', 'three'):
            self.assertIsNotNone(self.session.incident(tag, {}, [], {}))
        self.assertIsNone(self.session.incident('four', {}, [], {}))
        path = self.session.incident('terminal', {}, [], {'reason':'first'}, terminal=True)
        self.assertIsNotNone(path)
        updated = self.session.incident('terminal', {}, [], {'reason':'latest'},
                                        terminal=True, update=True)
        self.assertEqual(path, updated)
        self.assertEqual(json.loads((path / 'context.json').read_text(encoding='utf-8'))['reason'], 'latest')

    def test_failure_before_core_creation_still_has_text_context(self):
        self.session.log('模拟器连接失败的完整经过')
        self.session.finish({}, 'failed', 'adb 连接失败')
        report = self.reports()['terminal'][1]
        self.assertTrue(report['screenshot_unavailable'])
        self.assertEqual(report['outcome']['reason'], 'adb 连接失败')
        self.assertTrue(any('完整经过' in line for line in report['recent_logs']))
        self.session.finish({}, 'failed', 'adb 连接失败')
        self.assertEqual(len(self.reports()), 1)

    def test_diagnostics_callback_does_not_keep_core_alive_after_worker_exit(self):
        reference = weakref.ref(self.bot)
        diagnostics = self.bot._diagnostics
        self.bot = None
        self.assertIsNone(reference())
        self.assertIsNone(diagnostics.writer('terminal', {}, [], {}, True))

    def test_different_scan_causes_do_not_combine_into_a_repeated_error(self):
        def fail(reason):
            try:
                raise FastFlowError(reason, reason=reason)
            except FastFlowError:
                self.bot.save_anomaly('scan_error')
            self.bot._diagnostic_recovered()
        fail('scroll_position')
        fail('scroll_position')
        fail('shop_unavailable')
        self.assertFalse(self.reports())
        fail('shop_unavailable')
        self.assertFalse(self.reports())
        fail('scroll_position')
        self.bot.finish_diagnostics('completed', '')
        report = self.reports()['scan'][1]
        self.assertEqual(report['occurrences'], 5)
        self.assertEqual(report['reasons'], {'scroll_position':3, 'shop_unavailable':2})


if __name__ == '__main__':
    unittest.main()
