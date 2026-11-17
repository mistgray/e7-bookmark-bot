"""历史累计、筛选、原评价保留及日志清理后的详情；全程使用隔离数据。"""
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtWidgets, QtTest
from bot.records import DataStore
from bot.history import evaluate, record_evaluation, record_stats, record_status
from bot.items import FRIEND_TARGET
from gui import gui_qt as gui


class HistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = DataStore(Path(self.temp.name))

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def run_record(self, n=100, bk=4, md=1, status="completed", mode="real", days=0, reason=""):
        session = self.store.start_run(mode, n, "gui")
        session.finish({"refreshes": n, "found": {"mul_誓约书签": bk, "mul_神秘奖牌": md},
                        "spent_gold": bk * 184000 + md * 280000, "spent_diamond": n * 3,
                        "minutes": n / 10}, status, reason)
        with self.store.connection:
            self.store.connection.execute("UPDATE runs SET started_at=? WHERE id=?",
                ((datetime.now().astimezone() - timedelta(days=days)).isoformat(), session.id))
        return session

    def test_cumulative_uses_all_samples_instead_of_mean_of_percentiles(self):
        first = self.run_record(100, 8, 0)
        second = self.run_record(900, 28, 10, status="stopped")
        result = self.store.history_page()
        summary = result["summary"]
        self.assertEqual((summary["refreshes"], summary["bookmarks"], summary["medals"]), (1000, 36, 10))
        self.assertEqual(summary["diamonds"], 3000)
        self.assertEqual(summary["gold"], 36 * 184000 + 10 * 280000)
        self.assertEqual(summary["evaluation"], evaluate(1000, 36, 10))
        mean = sum(record_evaluation(self.store.history_record(s.id))[0]["total"]["pct"]
                   for s in (first, second)) / 2
        self.assertNotAlmostEqual(summary["evaluation"]["total"]["pct"], mean, places=2)

    def test_friend_purchases_survive_history_and_do_not_change_luck_or_recent_slicing(self):
        session = self.store.start_run('real', 800, 'gui')
        stats = {'refreshes': 200, 'buy_friend': True, 'ref_count': 19,
                 'found': {FRIEND_TARGET: 1}, 'spent_gold': 18000}
        session.snapshot(stats, purchase=FRIEND_TARGET)
        stats.update(refreshes=700, found={FRIEND_TARGET: 2}, spent_gold=36000)
        session.snapshot(stats, purchase=FRIEND_TARGET)
        stats['found']['mul_誓约书签'] = 1
        stats['spent_gold'] += 184000
        session.snapshot(stats, purchase='mul_誓约书签')
        stats['refreshes'] = 800
        session.finish(stats, 'completed')
        failed = self.store.start_run('real', 1, 'gui')
        failed.finish({'refreshes': 1, 'found': {FRIEND_TARGET: 10}}, 'failed', '结果未确认')
        record = self.store.history_record(session.id)
        restored = record_stats(record)
        self.assertTrue(restored['buy_friend'])
        self.assertEqual(restored['found'][FRIEND_TARGET], 2)
        self.assertEqual(record_evaluation(record)[0], evaluate(800, 1, 0))
        page = self.store.history_page(include_abnormal=True)
        overview = self.store.history_overview()
        self.assertEqual(page['summary']['friendship'], 100)
        self.assertEqual(overview['summary']['friendship'], 100)
        self.assertEqual(overview['summary']['gold'], 220000)
        self.assertEqual(overview['recent']['evaluation'], evaluate(500, 1, 0))
        self.assertFalse(overview['recent']['expanded'])
        reopened = DataStore(self.store.root)
        try:
            self.assertEqual(reopened.history_overview()['summary']['friendship'], 100)
        finally:
            reopened.close()
        dialog = gui.HistoryPage(None, self.store)
        try:
            self.assertFalse(any('友情点数' in label.text()
                                 for label in dialog.summary_page.findChildren(QtWidgets.QLabel)))
            dialog.show_record(session.id)
            self.assertTrue(any('100 点' in label.text()
                                for label in dialog.detail_panel.findChildren(QtWidgets.QLabel)))
        finally:
            dialog.close()

    def test_delete_confirmation_can_cancel_and_success_refreshes_summary_and_trend(self):
        first = self.run_record(100, 4, 1)
        second = self.run_record(200, 8, 2)
        dialog = gui.HistoryPage(None, self.store)
        try:
            dialog.show_record(first.id)
            self.assertTrue(dialog.btn_delete.isEnabled())
            with patch.object(dialog, '_confirm_delete', return_value=False):
                dialog.btn_delete.click()
            self.assertIsNotNone(self.store.history_record(first.id))
            self.assertEqual(dialog._selected_id, first.id)
            with patch.object(dialog, '_confirm_delete', return_value=True):
                dialog.btn_delete.click()
            self.assertIsNone(self.store.history_record(first.id))
            self.assertFalse(first.log_path.exists())
            self.assertTrue(second.log_path.exists())
            self.assertEqual(dialog.record_list.count(), 1)
            self.assertEqual(dialog.values['refreshes'].text(), '200 次')
            self.assertEqual([point['id'] for point in dialog.chart.points], [second.id])
            self.assertIs(dialog.stack.currentWidget(), dialog.summary_page)
            self.assertIsNone(dialog.detail_panel)
        finally:
            dialog.close()

    def test_deleting_the_only_record_on_last_page_returns_to_a_valid_page(self):
        sessions = [self.run_record() for _ in range(3)]
        dialog = gui.HistoryPage(None, self.store)
        dialog.PAGE_SIZE = 2
        try:
            dialog.reload()
            dialog._turn_page(1)
            self.assertEqual(dialog._page, 1)
            record = dialog.record_list.item(0).data(gui.QtCore.Qt.UserRole)
            dialog.show_record(record['id'])
            with patch.object(dialog, '_confirm_delete', return_value=True):
                dialog.btn_delete.click()
            self.assertEqual(dialog._page, 0)
            self.assertEqual(dialog.record_list.count(), 2)
            self.assertIs(dialog.stack.currentWidget(), dialog.summary_page)
        finally:
            dialog.close()

    def test_delete_failure_retains_detail_and_reports_failure(self):
        session = self.run_record()
        dialog = gui.HistoryPage(None, self.store)
        try:
            dialog.show_record(session.id)
            with patch.object(dialog, '_confirm_delete', return_value=True), \
                 patch.object(gui.QtWidgets.QMessageBox, 'warning') as warning, \
                 patch.object(self.store, 'delete_history', side_effect=PermissionError('file in use')):
                dialog.btn_delete.click()
            self.assertIn('记录已保留', warning.call_args.args[2])
            self.assertEqual(dialog._selected_id, session.id)
            self.assertIs(dialog.stack.currentWidget(), dialog.detail_page)
            self.assertTrue(session.log_path.exists())
        finally:
            dialog.close()

    def test_delete_warning_defaults_to_cancel_and_requires_explicit_delete(self):
        session = self.run_record()
        dialog = gui.HistoryPage(None, self.store)
        record = self.store.history_record(session.id)
        try:
            for confirmed in (False, True):
                def respond(message):
                    self.assertEqual(message.defaultButton().text(), '取消')
                    self.assertIn('无法恢复', message.informativeText())
                    button = next(button for button in message.buttons()
                                  if button.text() == ('删除记录' if confirmed else '取消'))
                    button.click()
                    return 0
                with self.subTest(confirmed=confirmed), patch.object(QtWidgets.QMessageBox, 'exec', respond):
                    self.assertEqual(dialog._confirm_delete(record), confirmed)
                self.assertTrue(session.log_path.exists())
        finally:
            dialog.close()

    def test_old_reference_validation_is_not_reinterpreted_as_purchased_friendship(self):
        session = self.run_record()
        with self.store.connection:
            self.store.connection.execute('UPDATE runs SET stats_json=? WHERE id=?',
                (json.dumps({'ref_count': 15, 'ref_rows': ['第2排'] * 15}), session.id))
        self.assertEqual(self.store.history_page()['summary']['friendship'], 0)
        self.assertEqual(self.store.history_overview()['summary']['friendship'], 0)
        self.assertEqual(record_stats(self.store.history_record(session.id))['found'][FRIEND_TARGET], 0)

    def test_dry_running_and_abnormal_are_excluded_from_cumulative(self):
        normal = self.run_record()
        stopped = self.run_record(status="stopped")
        self.run_record(mode="dry_run")
        self.run_record(status="failed", reason="连接中断")
        self.run_record(status="interrupted")
        self.run_record(reason="数据写入失败")
        self.store.start_run("real", 100, "gui")
        default = self.store.history_page()
        self.assertEqual({r["id"] for r in default["rows"]}, {normal.id, stopped.id})
        all_rows = self.store.history_page(include_abnormal=True)
        self.assertEqual(all_rows["count"], 5)
        self.assertEqual(all_rows["summary"], default["summary"])

    def test_unconfirmed_stop_is_visible_as_abnormal_and_excluded_from_all_aggregates(self):
        normal = self.run_record(n=20, bk=0, md=0)
        reason = '结束前未确认本次刷新，暂未计入刷取次数和天空石消耗'
        pending = self.run_record(n=16, bk=0, md=0, status='stopped', reason=reason)
        default = self.store.history_page()
        self.assertEqual([row['id'] for row in default['rows']], [normal.id])
        overview = self.store.history_overview()
        self.assertEqual(overview['summary']['refreshes'], 20)
        self.assertEqual(overview['summary']['diamonds'], 60)
        self.assertEqual(overview['recent']['refreshes'], 20)
        self.assertEqual(len(overview['trend']), 1)
        visible = self.store.history_page(include_abnormal=True)
        self.assertEqual({row['id'] for row in visible['rows']}, {normal.id, pending.id})
        record = self.store.history_record(pending.id)
        self.assertEqual(record['refreshes'], 16)
        self.assertEqual(record['diamonds'], 48)
        self.assertEqual(record_status(record), '待核实')
        self.assertEqual(record_status(self.store.history_record(normal.id)), '完成')
        panels = (
            gui.SettlementPanel(None, dict(record_stats(record), end_reason=reason), stopped=True),
            gui.SettlementPanel(None, record_stats(record), stopped=True, history=record),
        )
        try:
            for panel in panels:
                warnings = [label for label in panel.findChildren(QtWidgets.QLabel)
                            if reason in label.text()]
                self.assertEqual(len(warnings), 1)
                self.assertEqual(warnings[0].textFormat(), gui.QtCore.Qt.PlainText)
                self.assertTrue(warnings[0].wordWrap())
                self.assertIn('不计入', warnings[0].text())
        finally:
            for panel in panels:
                panel.close()

    def test_time_filters_affect_rows_and_cumulative_together(self):
        self.run_record(days=1)
        self.run_record(days=10)
        self.run_record(days=40)
        for days, count in ((7, 1), (30, 2), (0, 3)):
            result = self.store.history_page(days=days)
            self.assertEqual(result["count"], count)
            self.assertEqual(result["summary"]["refreshes"], count * 100)

    def test_pagination_keeps_summary_for_entire_filter(self):
        for days in range(6):
            self.run_record(days=days)
        first, second = self.store.history_page(limit=3), self.store.history_page(limit=3, offset=3)
        self.assertEqual(first["count"], 6)
        self.assertEqual(first["summary"], second["summary"])
        self.assertFalse({r["id"] for r in first["rows"]} & {r["id"] for r in second["rows"]})
        self.assertGreater(first["rows"][-1]["started_at"], second["rows"][0]["started_at"])

    def test_historical_rating_is_preserved_when_current_algorithm_differs(self):
        session = self.run_record()
        saved = evaluate(100, 4, 1)
        for rating in saved.values():
            rating.update(pct=77.0, tier="旧称号", color="#123456")
        with self.store.connection:
            self.store.connection.execute("UPDATE runs SET evaluation_json=?,luck_version=? WHERE id=?",
                                          (json.dumps(saved), "old-model", session.id))
        record = self.store.history_record(session.id)
        value, original = record_evaluation(record)
        self.assertTrue(original)
        self.assertEqual(value, saved)
        self.assertNotEqual(self.store.history_page()["summary"]["evaluation"], saved)
        win = gui.App(selftest=True)
        win._store = self.store
        try:
            with patch.object(gui.SettlementDialog, "exec", return_value=0):
                detail = gui.SettlementDialog(win, record_stats(record), history=record)
            self.assertTrue(any("旧称号" in label.text() for label in detail.findChildren(QtWidgets.QLabel)))
            detail.close()
        finally:
            win.close()

    def test_missing_evaluation_and_small_sample_remain_readable(self):
        session = self.run_record(10, 0, 0, status="interrupted")
        with self.store.connection:
            self.store.connection.execute("UPDATE runs SET evaluation_json=NULL WHERE id=?", (session.id,))
        rating, saved = record_evaluation(self.store.history_record(session.id))
        self.assertFalse(saved)
        self.assertFalse(rating["total"]["rated"])

    def test_history_survives_reopen_and_log_cleanup(self):
        session = self.run_record()
        session.log_path.rename(self.store.root / "recycled.log")
        reopened = DataStore(self.store.root)
        try:
            record = reopened.history_record(session.id)
            self.assertEqual(reopened.history_page()["summary"]["refreshes"], 100)
            win = gui.App(selftest=True)
            win._store = reopened
            try:
                with patch.object(gui.SettlementDialog, "exec", return_value=0):
                    detail = gui.SettlementDialog(win, record_stats(record), history=record)
                self.assertEqual(detail.btn_history_log.text(), "日志已清理")
                self.assertFalse(detail.btn_history_log.isEnabled())
                detail.close()
            finally:
                win.close()
        finally:
            reopened.close()

    def test_history_page_filters_and_opens_correct_record(self):
        normal = self.run_record()
        self.run_record(status="failed")
        dialog = gui.HistoryPage(None, self.store)
        try:
            self.assertEqual(dialog.record_list.count(), 1)
            dialog.record_list.setCurrentRow(0)
            self.assertEqual(dialog._selected_id, normal.id)
            self.assertIs(dialog.stack.currentWidget(), dialog.detail_page)
            self.assertIsNotNone(dialog.detail_panel)
            dialog.show_summary()
            dialog.record_list.setCurrentRow(0)
            self.assertIs(dialog.stack.currentWidget(), dialog.detail_page)
            dialog.abnormal.setChecked(True)
            self.assertEqual(dialog.record_list.count(), 2)
            self.assertIn("不计入累计", dialog.notice.text())
        finally:
            dialog.close()

    def test_empty_state_and_new_completed_record_refresh(self):
        win = gui.App(selftest=True)
        win._store = self.store
        try:
            win._open_history()
            dialog = win._history_page
            self.assertIn("暂无", dialog.notice.text())
            self.assertIs(dialog.stack.currentWidget(), dialog.summary_page)
            self.run_record()
            with patch.object(gui, "SettlementDialog"):
                win._on_done({"refreshes": 100, "found": {}, "spent_gold": 0,
                              "spent_diamond": 300, "minutes": 0, "end_status": "completed"})
            self.assertEqual(dialog.record_list.count(), 1)
            self.assertEqual(len(dialog.chart.points), 1)
        finally:
            win.close()

    def test_history_switches_inside_main_window_and_preserves_filters_and_selection(self):
        session = self.run_record()
        self.run_record(mode="simulation")
        win = gui.App(selftest=True)
        win._store = self.store
        win.show()
        self.app.processEvents()
        try:
            geometry = win.geometry()
            log = win.txt_log.toPlainText()
            win.btn_history.click()
            page = win._history_page
            self.app.processEvents()
            self.assertFalse(page.isWindow())
            self.assertIs(page.window(), win)
            self.assertIs(win.stack.currentWidget(), page)
            self.assertEqual(win.geometry(), geometry)
            page.simulation.setChecked(True)
            page.period.setCurrentIndex(1)
            page.show_record(session.id)
            page.btn_back.click()
            self.assertEqual(win.stack.currentIndex(), 0)
            self.assertEqual(win.txt_log.toPlainText(), log)
            win.btn_history.click()
            self.assertIs(win._history_page, page)
            self.assertTrue(page.simulation.isChecked())
            self.assertEqual(page.period.currentData(), 7)
            self.assertEqual(page._selected_id, session.id)
            self.assertIs(page.stack.currentWidget(), page.detail_page)
            self.assertEqual(win.geometry(), geometry)
        finally:
            win.close()

    def test_history_caption_is_clickable_and_log_folder_has_its_own_entry(self):
        win = gui.App(selftest=True)
        win._store = self.store
        win.resize(880, 560)
        win.show()
        self.app.processEvents()
        try:
            caption = next(label for label in win.btn_history.findChildren(QtWidgets.QLabel)
                           if label.text() == "刷取历史")
            self.assertGreaterEqual(caption.width(), caption.sizeHint().width())
            click = win.mapFromGlobal(caption.mapToGlobal(caption.rect().center()))
            QtTest.QTest.mouseClick(win.windowHandle(), gui.QtCore.Qt.LeftButton,
                                   gui.QtCore.Qt.NoModifier, click)
            self.assertIs(win.stack.currentWidget(), win._history_page)
            win._return_to_shop()
            self.assertIsNot(win.btn_logs.parentWidget(), win.btn_history.parentWidget())
            with patch.object(gui.QtGui.QDesktopServices, "openUrl", return_value=True) as opened:
                win.btn_logs.click()
            self.assertEqual(Path(opened.call_args[0][0].toLocalFile()), self.store.root / 'logs')
        finally:
            win.close()

    def test_settlement_keeps_per_item_rates_units_costs_and_optional_friendship(self):
        stats = dict(refreshes=1000, found={'mul_誓约书签': 48, 'mul_神秘奖牌': 6},
                     spent_diamond=3000, spent_gold=10512000, minutes=47.0)
        for enabled in (False, True):
            with self.subTest(friendship=enabled):
                stats['buy_friend'] = enabled
                panel = gui.SettlementPanel(None, stats)
                try:
                    metrics = {metric.caption.text(): metric for metric in panel.findChildren(gui.ResultMetric)}
                    for caption, draws, units, actual, expected in (
                            ('誓约书签', '48', '240', '4.80%', '4%'),
                            ('神秘奖牌', '6', '300', '0.60%', '1%')):
                        self.assertIn(draws, metrics[caption].value.text())
                        self.assertIn(units + ' 个', metrics[caption].value.text())
                        self.assertIn(actual, metrics[caption].note.text())
                        self.assertIn('期望 ' + expected, metrics[caption].note.text())
                    for caption, value in (('天空石消耗', '3,000'), ('金币消耗', '10,512,000'), ('运行时长', '47.0 分钟')):
                        self.assertEqual(metrics[caption].value.text(), value)
                    labels = [label.text() for label in panel.findChildren(QtWidgets.QLabel)]
                    self.assertEqual('友情点数' in labels, enabled)
                    if enabled:
                        self.assertIn('0 点', labels)
                finally:
                    panel.close()

    def test_settlement_large_values_and_extreme_titles_remain_fully_readable(self):
        for n, bk, md, friends in ((500000, 25000, 5000, 360000), (500, 0, 0, 0)):
            stats = dict(refreshes=n, found={'mul_誓约书签': bk, 'mul_神秘奖牌': md, FRIEND_TARGET: friends},
                         spent_diamond=n * 3, spent_gold=bk * 184000 + md * 280000 + friends * 18000,
                         minutes=n * .047, buy_friend=bool(friends))
            with self.subTest(refreshes=n), patch.object(gui.SettlementDialog, 'exec', return_value=0):
                dialog = gui.SettlementDialog(None, stats)
                dialog.show()
                self.app.processEvents()
                try:
                    panel = dialog.findChild(gui.SettlementPanel)
                    for metric in panel.findChildren(gui.ResultMetric):
                        for label in (metric.value, metric.note):
                            if not label.isHidden():
                                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                    overall = panel.findChild(gui.LuckLabel)
                    self.assertIn(overall._extreme, ('超级大欧皇', '超级大非酋'))
                    self.assertLessEqual(overall.fontMetrics().horizontalAdvance(overall.text()), overall.contentsRect().width())
                    self.assertGreaterEqual(panel.height(), panel.heightForWidth(panel.width()))
                finally:
                    dialog.close()

    def test_embedded_history_does_not_enlarge_compact_mode(self):
        win = gui.App(selftest=True)
        win._store = self.store
        win.show()
        self.app.processEvents()
        try:
            normal = win.geometry()
            win._open_history()
            win._return_to_shop()
            win._toggle_compact()
            self.app.processEvents()
            self.assertEqual((win.width(), win.height()), (250, 160))
            win._set_running(True)
            self.app.processEvents()
            self.assertEqual((win.width(), win.height()), (250, 360))
            win._open_history()
            self.app.processEvents()
            self.assertFalse(win._compact)
            self.assertIs(win.stack.currentWidget(), win._history_page)
            self.assertEqual(win.geometry(), normal)
            win._set_running(False)
            win._history_page.btn_back.click()
            self.assertEqual(win.geometry(), normal)
        finally:
            win._set_running(False)
            win.close()

    def test_history_browsing_keeps_task_and_stop_request_reaches_shared_event(self):
        win = gui.App(selftest=True)
        win._store = self.store
        win._stop_event = threading.Event()
        worker = object()
        win.worker = worker
        win._set_running(True)
        try:
            win._open_history()
            page = win._history_page
            self.assertIs(win.worker, worker)
            self.assertFalse(win._stop_event.is_set())
            self.assertFalse(page.run_controls.isHidden())
            self.assertTrue(page.btn_stop.isEnabled())
            page.btn_stop.click()
            self.assertTrue(win._stop_event.is_set())
            self.assertTrue(win._is_running)
            self.assertTrue(win._stopped_by_user)
            self.assertFalse(page.btn_stop.isEnabled())
            self.assertIn("正在停止", page.run_status.text())
            with patch.object(gui, "SettlementDialog"):
                win._on_done({"refreshes": 10, "found": {}, "end_status": "stopped"})
            self.assertFalse(win._is_running)
            self.assertTrue(page.run_controls.isHidden())
            self.assertIs(win.stack.currentWidget(), page)
            page.btn_back.click()
            self.assertTrue(win.btn_start.isEnabled())
        finally:
            win._set_running(False)
            win.close()

    def test_log_button_opens_only_its_run_file(self):
        session = self.run_record()
        win = gui.App(selftest=True)
        win._store = self.store
        try:
            record = self.store.history_record(session.id)
            with patch.object(gui.SettlementDialog, "exec", return_value=0):
                detail = gui.SettlementDialog(win, record_stats(record), history=record)
            with patch.object(gui.QtGui.QDesktopServices, "openUrl", return_value=True) as open_url:
                detail.btn_history_log.click()
            self.assertEqual(Path(open_url.call_args[0][0].toLocalFile()), session.log_path)
            detail.close()
        finally:
            win.close()

    def test_closing_from_history_waits_for_task_before_closing_store(self):
        win = gui.App(selftest=True)
        win._store = self.store
        win._stop_event = threading.Event()
        win._set_running(True)
        win.show()
        win._open_history()
        try:
            self.assertFalse(win.close())
            self.assertTrue(win._stop_event.is_set())
            self.assertTrue(win._closing)
            self.assertIs(win._store, self.store)
            self.assertTrue(win.isVisible())
            with patch.object(gui, "SettlementDialog") as settlement:
                win._on_done(None)
            settlement.assert_not_called()
            self.assertIsNone(win._store)
            self.assertFalse(win.isVisible())
        finally:
            win._set_running(False)
            win.close()

    def test_simulation_filter_controls_both_list_and_cumulative(self):
        real = self.run_record()
        simulation = self.run_record(1000, 80, 30, mode="simulation")
        self.run_record(mode="simulation", status="failed")
        shown = self.store.history_page(include_simulation=True)
        hidden = self.store.history_page(include_simulation=False)
        self.assertEqual({r["id"] for r in shown["rows"]}, {real.id, simulation.id})
        self.assertEqual([r["id"] for r in hidden["rows"]], [real.id])
        self.assertEqual(hidden["summary"]["refreshes"], 100)
        self.assertEqual(shown["summary"]["refreshes"], 1100)
        self.assertEqual(shown["summary"]["evaluation"], evaluate(1100, 84, 31))
        record = self.store.history_record(simulation.id)
        rating, saved = record_evaluation(record)
        self.assertTrue(saved)
        self.assertEqual(rating, evaluate(1000, 80, 30))
        self.assertEqual(self.store.history_page(include_abnormal=True, include_simulation=True)["count"], 3)
        self.assertEqual(self.store.history_page(include_abnormal=True, include_simulation=False)["count"], 1)
        self.assertEqual(self.store.history_page(days=7, include_simulation=False)["count"], 1)

    def test_simulation_toggle_defaults_off_and_resets_pagination(self):
        self.run_record()
        self.run_record(mode="simulation")
        dialog = gui.HistoryPage(None, self.store)
        try:
            self.assertFalse(dialog.simulation.isChecked())
            self.assertEqual(dialog.record_list.count(), 1)
            dialog._page = 3
            dialog.simulation.setChecked(True)
            self.assertEqual(dialog._page, 0)
            self.assertEqual(dialog.record_list.count(), 2)
            self.assertEqual(dialog.values["refreshes"].text(), "200 次")
            dialog.record_list.setCurrentRow(0)
            dialog.simulation.setChecked(False)
            self.assertEqual(dialog.record_list.count(), 1)
            self.assertEqual(dialog.values["refreshes"].text(), "100 次")
        finally:
            dialog.close()

    def test_test_luck_records_independent_runs_and_refreshes_history(self):
        win = gui.App(selftest=True)
        win._store = self.store
        active = self.store.start_run("real", 100, "gui")
        win._active_session = active
        original_log = active.log_path.read_text(encoding="utf-8")
        win.ent_test_luck.setText("100")
        try:
            win._open_history()
            with patch("random.random", return_value=0.005), patch.object(gui, "SettlementDialog") as settlement:
                win._test_luck()
                win._test_luck()
            self.assertEqual(settlement.call_count, 2)
            self.assertIs(win._active_session, active)
            self.assertFalse(active.finished)
            self.assertEqual(active.log_path.read_text(encoding="utf-8"), original_log)
            rows = self.store.history_page(include_simulation=True)["rows"]
            self.assertEqual(len(rows), 2)
            self.assertNotEqual(rows[0]["id"], rows[1]["id"])
            self.assertTrue(all(r["mode"] == "simulation" and r["bookmarks"] == 100 and r["medals"] == 100 for r in rows))
            self.assertEqual(win._history_page.record_list.count(), 0)
            self.assertEqual(win._history_page.values["refreshes"].text(), "0 次")
            win._history_page.simulation.setChecked(True)
            self.assertEqual(win._history_page.record_list.count(), 2)
            self.assertEqual(win._history_page.values["refreshes"].text(), "200 次")
            self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM purchases").fetchone()[0], 0)
            record = self.store.history_record(rows[0]["id"])
            with patch.object(gui.SettlementDialog, "exec", return_value=0):
                detail = gui.SettlementDialog(win, record_stats(record), history=record)
            labels = [label.text() for label in detail.findChildren(QtWidgets.QLabel)]
            self.assertIn("运势模拟记录", labels)
            self.assertIn("金币消耗", labels)
            self.assertFalse(self.store.history_overview(include_simulation=True, recent=200)["recent"]["expanded"])
            detail.close()
        finally:
            win._active_session = None
            win.close()

    def test_simulation_save_failure_still_shows_settlement(self):
        win = gui.App(selftest=True)
        win._store = self.store
        win.ent_test_luck.setText("10")
        try:
            with patch.object(self.store, "start_run", side_effect=OSError("磁盘不可写")), patch.object(gui, "SettlementDialog") as settlement:
                win._test_luck()
            settlement.assert_called_once()
            self.assertIn("模拟结果保存失败", win.txt_log.toPlainText())
            self.assertEqual(self.store.history_page()["count"], 0)
        finally:
            win.close()

    def record_with_positions(self, n, bookmarks, medals, mode="real", days=0):
        session = self.run_record(n, len(bookmarks), len(medals), mode=mode, days=days)
        with self.store.connection:
            if mode == "simulation":
                raw = json.loads(self.store.history_record(session.id)["stats_json"])
                raw["simulation_hits"] = {"bookmarks": bookmarks, "medals": medals}
                self.store.connection.execute("UPDATE runs SET stats_json=? WHERE id=?", (json.dumps(raw), session.id))
            else:
                for item, positions in (("mul_誓约书签", bookmarks), ("mul_神秘奖牌", medals)):
                    self.store.connection.executemany(
                        "INSERT INTO purchases(run_id,occurred_at,refresh_index,item,cumulative_count) VALUES(?,?,?,?,?)",
                        [(session.id, datetime.now().isoformat(), position, item, i + 1) for i, position in enumerate(positions)])
        return session

    def test_recent_exact_boundary_includes_purchase_before_that_refresh(self):
        self.record_with_positions(800, [0, 299, 300, 799], [299, 300])
        recent = self.store.history_overview(recent=500)["recent"]
        self.assertEqual((recent["refreshes"], recent["bookmarks"], recent["medals"]), (500, 2, 1))
        self.assertFalse(recent["expanded"])
        self.assertEqual(recent["evaluation"], evaluate(500, 2, 1))

    def test_recent_spans_runs_and_honors_time_and_simulation_filters(self):
        self.record_with_positions(800, [399, 400, 799], [399, 400], days=10)
        self.record_with_positions(100, [0, 99], [90])
        recent = self.store.history_overview(recent=500)["recent"]
        self.assertEqual((recent["refreshes"], recent["bookmarks"], recent["medals"]), (500, 4, 2))
        self.assertEqual(self.store.history_overview(days=7)["recent"]["refreshes"], 100)
        self.record_with_positions(1000, [499, 500, 999], [500], mode="simulation")
        recent = self.store.history_overview(include_simulation=True)["recent"]
        self.assertEqual((recent["refreshes"], recent["bookmarks"], recent["medals"]), (500, 2, 1))
        self.assertEqual(self.store.history_overview()["summary"]["refreshes"], 900)
        self.assertEqual(self.store.history_overview(include_simulation=True)["summary"]["refreshes"], 1900)

    def test_recent_legacy_boundary_expands_without_fabricating_proportions(self):
        self.run_record(800, 80, 8, mode="simulation", days=1)
        self.run_record(100, 1, 1)
        recent = self.store.history_overview(include_simulation=True)["recent"]
        self.assertTrue(recent["expanded"])
        self.assertEqual((recent["refreshes"], recent["bookmarks"], recent["medals"]), (900, 81, 9))
        self.assertEqual(recent["evaluation"], evaluate(900, 81, 9))

    def test_recent_malformed_or_incomplete_events_fall_back_to_whole_run(self):
        session = self.record_with_positions(800, [0, 300], [], mode="simulation")
        with self.store.connection:
            self.store.connection.execute("UPDATE runs SET stats_json=? WHERE id=?", (
                json.dumps({"simulation_hits": {"bookmarks": [300, 300], "medals": []}}), session.id))
        self.assertTrue(self.store.history_overview(include_simulation=True)["recent"]["expanded"])
        self.assertEqual(self.store.history_overview(include_simulation=True)["recent"]["refreshes"], 800)
        self.run_record(1000, 40, 10)
        self.assertTrue(self.store.history_overview()["recent"]["expanded"])

    def test_recent_controls_default_and_switch_without_resetting_detail(self):
        self.record_with_positions(1200, [199, 200, 699, 700, 999, 1000], [700, 1000])
        dialog = gui.HistoryPage(None, self.store)
        try:
            self.assertEqual(dialog.recent.currentData(), 500)
            self.assertIn("近期实际 500 刷", dialog.recent_note.text())
            dialog.record_list.setCurrentRow(0)
            selected = dialog._selected_id
            dialog.recent.setCurrentIndex(0)
            self.assertEqual(dialog._selected_id, selected)
            self.assertIn("近期实际 200 刷", dialog.recent_note.text())
            dialog.recent.setCurrentIndex(2)
            self.assertIn("近期实际 1,000 刷", dialog.recent_note.text())
            dialog.show_summary()
            self.assertIs(dialog.stack.currentWidget(), dialog.summary_page)
        finally:
            dialog.close()

    def test_overview_has_all_pages_and_excludes_abnormal(self):
        for day in range(55):
            self.run_record(10, 1, 0, days=day)
        self.run_record(500, 100, 20, status="failed")
        overview = self.store.history_overview()
        self.assertEqual(overview["summary"]["refreshes"], 550)
        self.assertEqual(len(overview["trend"]), 55)
        self.assertFalse(overview["trend"][0]["single"]["rated"])
        self.assertTrue(overview["trend"][-1]["recent"]["rated"])
        dialog = gui.HistoryPage(None, self.store)
        try:
            self.assertIn("样本过少", dialog.chart.tooltip_text(0))
            dialog.single_line.setChecked(False)
            self.assertFalse(dialog.chart.show_single)
            self.assertTrue(dialog.chart.show_recent)
        finally:
            dialog.close()

    def test_overview_trend_retains_saved_single_rating(self):
        session = self.run_record()
        saved = evaluate(100, 4, 1)
        saved["total"].update(pct=77.0, tier="旧称号", color="#123456")
        with self.store.connection:
            self.store.connection.execute("UPDATE runs SET evaluation_json=? WHERE id=?", (json.dumps(saved), session.id))
        overview = self.store.history_overview()
        self.assertEqual(overview["trend"][0]["single"]["pct"], 77)
        self.assertEqual(overview["trend"][0]["recent"], evaluate(100, 4, 1)["total"])

    def test_recent_trend_uses_only_the_samples_available_at_each_endpoint(self):
        first = self.record_with_positions(800, [0, 299, 300, 799], [299, 300], days=10)
        second = self.record_with_positions(100, [0, 99], [90], days=2)
        third = self.record_with_positions(1000, [499, 500, 999], [500], mode="simulation")
        overview = self.store.history_overview(include_simulation=True)
        points = overview["trend"]
        self.assertEqual([p["id"] for p in points], [first.id, second.id, third.id])
        for point, counts in zip(points, ((500, 2, 1), (500, 3, 1), (500, 2, 1))):
            sample = point["recent_sample"]
            self.assertEqual(tuple(sample[k] for k in ("refreshes", "bookmarks", "medals")), counts)
            self.assertEqual(point["recent"], evaluate(*counts)["total"])
            self.assertFalse(sample["expanded"])
        self.assertEqual(points[-1]["recent_sample"], overview["recent"])
        filtered = self.store.history_overview(days=1, include_simulation=True)
        self.assertEqual(len(filtered["trend"]), 1)
        self.assertEqual(filtered["trend"][0]["recent_sample"], filtered["recent"])

    def test_recent_trend_changes_window_and_marks_legacy_boundary_at_each_point(self):
        self.run_record(800, 30, 10, mode="simulation", days=2)
        self.record_with_positions(100, [0, 99], [], days=1)
        self.record_with_positions(1000, [0, 799, 800, 999], [799, 800])
        for target, counts in ((200, (200, 2, 1)), (500, (500, 3, 2)), (1000, (1000, 4, 2))):
            overview = self.store.history_overview(include_simulation=True, recent=target)
            sample = overview["trend"][-1]["recent_sample"]
            self.assertEqual(tuple(sample[k] for k in ("refreshes", "bookmarks", "medals")), counts)
            self.assertEqual(sample["target"], target)
            first = overview["trend"][0]["recent_sample"]
            self.assertEqual(first["refreshes"], 800)
            self.assertEqual(first["expanded"], target < 800)
            self.assertEqual(overview["trend"][1]["recent_sample"]["expanded"], target < 900)
        dialog = gui.HistoryPage(None, self.store)
        try:
            dialog.simulation.setChecked(True)
            self.assertIn("旧记录无法拆分", dialog.chart.tooltip_text(0))
            self.assertIn("实际 800 刷", dialog.chart.tooltip_text(0))
            self.assertEqual(dialog.chart.toolTip(), "")
            dialog.recent.setCurrentIndex(0)
            self.assertIn("最近 200 刷", dialog.chart.tooltip_text(2))
            self.assertEqual(dialog.chart.points[-1]["recent"], evaluate(200, 2, 1)["total"])
        finally:
            dialog.close()

    def test_sampled_trend_keeps_full_windows_instead_of_using_only_displayed_runs(self):
        from bot.history import summarize
        records = [dict(id=str(i), started_at="2026-10-09T00:00:00", mode="real", refreshes=10,
                        bookmarks=i % 2, medals=0, gold=0, diamonds=30, minutes=1,
                        evaluation_json=None) for i in range(320, -1, -1)]
        summary, trend = summarize(records, 200)
        self.assertEqual(len(trend), 300)
        self.assertEqual((trend[0]["id"], trend[-1]["id"]), ("0", "320"))
        self.assertEqual(summary["refreshes"], 3210)
        for point in trend:
            last = int(point["id"])
            size = min(last + 1, 20)
            books = sum(i % 2 for i in range(last - size + 1, last + 1))
            self.assertEqual(point["recent"], evaluate(size * 10, books, 0)["total"])

    def test_summary_rates_follow_current_filter_and_show_no_rate_for_empty_history(self):
        self.run_record(100, 8, 2)
        self.run_record(100, 0, 0, mode="simulation")
        dialog = gui.HistoryPage(None, self.store)
        try:
            self.assertIn("8.00%", dialog.values["bookmarks"].text())
            self.assertIn("2.00%", dialog.values["medals"].text())
            dialog.simulation.setChecked(True)
            self.assertIn("4.00%", dialog.values["bookmarks"].text())
            self.assertIn("1.00%", dialog.values["medals"].text())
            with self.store.connection:
                self.store.connection.execute("UPDATE runs SET started_at=?", ((datetime.now().astimezone() - timedelta(days=40)).isoformat(),))
            dialog.period.setCurrentIndex(1)
            self.assertIn("—", dialog.values["bookmarks"].text())
            self.assertIn("—", dialog.values["medals"].text())
        finally:
            dialog.close()

    def test_extreme_summary_effect_resumes_when_returning_from_details(self):
        self.run_record(500, 30, 10)
        dialog = gui.HistoryPage(None, self.store)
        try:
            dialog.show()
            self.app.processEvents()
            for key in ("luck", "recent"):
                label = dialog.values[key]
                self.assertEqual(label._extreme, "超级大欧皇")
                self.assertTrue(label._effect_timer.isActive())
            dialog.record_list.setCurrentRow(0)
            self.app.processEvents()
            self.assertFalse(dialog.values["luck"]._effect_timer.isActive())
            dialog.show_summary()
            self.app.processEvents()
            self.assertTrue(dialog.values["luck"]._effect_timer.isActive())
            label = dialog.values["luck"]
            label._phase = 0
            first = label.grab().toImage()
            label._phase = .4
            second = label.grab().toImage()
            self.assertNotEqual(first, second)
        finally:
            dialog.close()

    def test_simulation_detail_has_only_start_time_and_keeps_original_rating_in_tooltip(self):
        session = self.run_record(mode="simulation")
        win = gui.App(selftest=True)
        win._store = self.store
        try:
            record = self.store.history_record(session.id)
            panel = gui.SettlementPanel(win, record_stats(record), history=record)
            labels = panel.findChildren(QtWidgets.QLabel)
            texts = [label.text() for label in labels]
            self.assertTrue(any(text.startswith("刷取时间：") for text in texts))
            self.assertFalse(any("结束：" in text or "开启模拟显示" in text or "单局运势保留" in text for text in texts))
            self.assertTrue(any(label.toolTip() == "当时保存的运势评价" for label in labels))
            panel.close()
        finally:
            win.close()
