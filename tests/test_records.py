"""记录持久化与清理回归，不连接设备、不访问真实用户数据。"""
import json
import os
import tempfile
import subprocess
import sys
import time
import sqlite3
import shutil
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from bot import paths
from bot.records import DataStore, save_incident
from bot.bot import BookmarkBot


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = DataStore(self.root / "data")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def row(self, session):
        return dict(self.store.connection.execute("SELECT * FROM runs WHERE id=?", (session.id,)).fetchone())

    def stats(self):
        return {"refreshes": 100, "found": {"mul_誓约书签": 5, "mul_神秘奖牌": 1},
                "spent_gold": 1200000, "spent_diamond": 300, "minutes": 2.3, "ref_count": 4}

    def fake_remove(self, file):
        file.unlink()

    def test_entry_locations_do_not_change_shared_root(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / 'appdata')}, clear=True), \
             patch.object(paths, 'app_root', return_value=self.root / 'assistant'):
            with patch.object(paths, "FROZEN", False):
                source = paths.data_root()
            with patch.object(paths, "FROZEN", True):
                self.assertEqual(source, paths.data_root())
            self.assertEqual(source, self.root / 'assistant/data')

    def test_snapshot_is_durable_and_purchase_is_idempotent(self):
        session = self.store.start_run("real", 100, "gui")
        session.snapshot(self.stats(), "mul_誓约书签")
        session.snapshot(self.stats(), "mul_誓约书签")
        other = DataStore(self.store.root)
        try:
            row = other.connection.execute("SELECT * FROM runs WHERE id=?", (session.id,)).fetchone()
            self.assertEqual(row["bookmarks"], 5)
            self.assertEqual(row["status"], "running")
            self.assertEqual(other.connection.execute("SELECT COUNT(*) FROM purchases").fetchone()[0], 1)
        finally:
            other.close()

    def test_finish_once_preserves_raw_stats_and_evaluation(self):
        session = self.store.start_run("real", 100, "console")
        session.log("购买 <书签> 完成")
        session.finish(self.stats(), "stopped")
        session.finish({}, "completed")
        row = self.row(session)
        self.assertEqual(row["status"], "stopped")
        self.assertEqual(json.loads(row["stats_json"]), self.stats())
        self.assertIsNotNone(row["ended_at"])
        self.assertIn("pct", json.loads(row["evaluation_json"])["total"])
        text = session.log_path.read_text(encoding="utf-8")
        self.assertIn("购买 <书签> 完成", text)
        self.assertEqual(text.count("本局结束"), 1)

    def test_dry_run_has_no_luck_evaluation(self):
        session = self.store.start_run("dry_run", 100, "gui")
        session.finish(self.stats(), "completed")
        self.assertIsNone(self.row(session)["evaluation_json"])

    def test_crash_marks_interrupted_without_inventing_end_time(self):
        session = self.store.start_run("real", 100, "gui")
        session.snapshot(self.stats())
        with patch("bot.records.process_alive", return_value=False):
            self.store.reconcile()
        row = self.row(session)
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(row["refreshes"], 100)
        self.assertIsNone(row["ended_at"])

    def test_cleanup_preserves_active_runs_database_and_old_stats(self):
        active = self.store.start_run("real", 100, "gui")
        old = self.store.start_run("real", 20, "gui")
        old.finish({}, "completed")
        self.store.log("程序日志")
        legacy = self.store.root / "legacy" / "old"
        legacy.mkdir(parents=True)
        (legacy / "last_state.json").write_text("{}")
        (legacy / "old.png").write_bytes(b"old")
        moved, failed = self.store.cleanup()
        self.assertFalse(failed)
        self.assertTrue(active.log_path.exists())
        self.assertTrue(self.store.app_log.exists())
        self.assertTrue((self.store.root / "history.sqlite").exists())
        self.assertTrue((legacy / "last_state.json").exists())
        self.assertFalse(old.log_path.exists())
        self.assertFalse((legacy / "old.png").exists())
        self.assertEqual(len(moved), 2)

    def test_import_preserves_changed_same_name_and_never_creates_history(self):
        source = self.root / "old"
        source.mkdir()
        file = source / "last_state.json"
        file.write_text('{"refreshes":50}')
        self.assertEqual(self.store.import_legacy(source), 1)
        self.assertEqual(self.store.import_legacy(source), 0)
        file.write_text('{"refreshes":60}')
        self.assertEqual(self.store.import_legacy(source), 1)
        self.assertEqual(len(list((self.store.root / "legacy").rglob("last_state*.json"))), 2)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)

    def test_incident_keeps_before_and_observed_frames_recent_logs_and_limits(self):
        session = self.store.start_run("real", 100, "gui")
        session.log("刷新失败")
        before, observed = Image.new("RGB", (3, 3), "red"), Image.new("RGB", (3, 3), "blue")
        frames = [("before", before, "t1"), ("observed", observed, "t2")]
        target = session.incident("refresh", self.stats(), frames, {"page": "shop"})
        report = json.loads((target / "context.json").read_text(encoding="utf-8"))
        self.assertEqual(report["run_id"], session.id)
        self.assertEqual(len(report["images"]), 2)
        self.assertIn("刷新失败", report["recent_logs"][-1])
        self.assertIsNone(session.incident("refresh", {}, frames, {}))
        session.incident("scan", {}, [], {})
        session.incident("recover", {}, [], {})
        self.assertIsNone(session.incident("extra", {}, [], {}))

    def test_missing_capture_still_has_context(self):
        target = save_incident(self.root / "incident", "capture", {}, [], {"page": "capture_failed"})
        report = json.loads((target / "context.json").read_text(encoding="utf-8"))
        self.assertTrue(report["screenshot_unavailable"])

    def test_bot_failure_before_loop_still_settles(self):
        bot = BookmarkBot(SimpleNamespace(stop_event=threading.Event()), str(paths.points_file()),
                          cfg={"save_dir": str(self.root / "bot")}, log=lambda _: None)
        bot.ensure_ready = lambda: False
        with patch.object(bot, "settlement", wraps=bot.settlement) as settlement:
            bot.run()
        settlement.assert_called_once()
        self.assertEqual(bot.end_status, "failed")
        self.assertTrue(bot.end_reason)

    def test_gui_connection_failure_finalizes_once(self):
        from gui import gui_qt as gui
        session = self.store.start_run("real", 20, "gui")
        done = []
        app = SimpleNamespace(_active_session=session, _cfg={}, bot=None, _log=session.log,
                              bridge=SimpleNamespace(done_sig=SimpleNamespace(emit=done.append)))
        dev = SimpleNamespace(is_running=lambda: True, connect=lambda: False, close=lambda: None)
        with patch.object(gui, "Device", return_value=dev):
            gui.App._worker(app, 20, False, threading.Event())
        self.assertEqual(done, [None])
        self.assertEqual(self.row(session)["status"], "failed")
        self.assertEqual(self.row(session)["error"], "adb 连接失败")

    def test_console_connection_failure_uses_same_store(self):
        from console import run_bot
        dev = SimpleNamespace(is_running=lambda: True, connect=lambda: False, close=lambda: None)
        with patch.object(run_bot, "open_store", return_value=self.store), \
             patch.object(self.store, "close"), patch.object(run_bot, "Device", return_value=dev), \
             patch("sys.argv", ["run_bot.py"]), patch("builtins.print"):
            self.assertEqual(run_bot.main(), 2)
        row = self.store.connection.execute("SELECT * FROM runs").fetchone()
        self.assertEqual(row["source"], "console")
        self.assertEqual(row["error"], "adb 连接失败")

    def test_qt_windows_exit_without_native_crash(self):
        environment = dict(os.environ, QT_QPA_PLATFORM="offscreen",
                           E7_HELPER_DATA_DIR=str(self.root / "qt"), PYTHONIOENCODING="utf-8")
        script = ("import ctypes,unittest,sys; "
                  "ctypes.windll.kernel32.SetErrorMode(3); "
                  "r=unittest.TextTestRunner().run(unittest.defaultTestLoader.discover('tests',pattern='test_preferences.py')); "
                  "sys.exit(not r.wasSuccessful())")
        result = subprocess.run([sys.executable, "-B", "-X", "faulthandler", "-c", script],
                                cwd=str(paths.app_root()), env=environment, capture_output=True,
                                text=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_gui_clear_deletes_logs_and_preserves_history(self):
        from PySide6 import QtWidgets
        from gui import gui_qt as gui
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        win = gui.App(selftest=True)
        win._store = self.store
        old = self.store.start_run("real", 100, "gui")
        old.finish(self.stats(), "completed")
        try:
            win._append_log("原文 <bookmarks> & medals")
            self.assertIn("<bookmarks> & medals", win.txt_log.toPlainText())
            self.assertIn("<bookmarks> & medals", self.store.app_log.read_text(encoding="utf-8"))
            with patch.object(QtWidgets.QMessageBox, "question", return_value=QtWidgets.QMessageBox.Yes) as question:
                win._clear_logs()
            self.assertFalse(old.log_path.exists())
            self.assertEqual(self.row(old)["refreshes"], 100)
            self.assertIn("不可恢复", question.call_args[0][2])
            self.assertRegex(question.call_args[0][2], r"\d+\.\d{2} (B|KiB|MiB)")
            self.assertNotIn("回收站", question.call_args[0][2])
            self.assertFalse((self.root / "recycle").exists())
        finally:
            win.close()
            app.processEvents()

    def test_delete_failure_preserves_original_file_and_history(self):
        old = self.store.start_run("real", 100, "gui")
        old.finish(self.stats(), "completed")
        moved, failed = self.store.cleanup(lambda file: self.raise_delete_error())
        self.assertFalse(moved)
        self.assertEqual(len(failed), 1)
        self.assertTrue(old.log_path.exists())
        self.assertEqual(self.row(old)["refreshes"], 100)

    @staticmethod
    def raise_delete_error():
        raise OSError("文件被占用")

    def test_gui_delete_wrapper_raises_on_failure(self):
        from gui import gui_qt as gui
        with patch.object(Path, "unlink", side_effect=OSError("文件被占用")):
            with self.assertRaisesRegex(OSError, "文件被占用"):
                gui.App._delete_log_file(self.root / "probe.log")

    def test_cleanup_size_format_has_two_decimals_and_does_not_round_small_files_to_zero(self):
        from gui.history_ui import format_size
        self.assertEqual(format_size(1), "1.00 B")
        self.assertEqual(format_size(1536), "1.50 KiB")
        self.assertEqual(format_size(1048576), "1.00 MiB")

    def test_gui_close_waits_for_worker_final_record(self):
        from PySide6 import QtWidgets
        from gui import gui_qt as gui
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        win = gui.App(selftest=True)
        win._store = self.store
        class WaitingDevice:
            def __init__(self, **kwargs):
                pass
            def is_running(self):
                self.stop_event.wait(1)
                return False
        with patch.object(gui, "Device", WaitingDevice):
            win._spawn(100, False)
            win.close()
            deadline = time.monotonic() + 2
            while win._is_running and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.01)
            self.assertFalse(win._is_running)
            self.assertIsNone(win._store)
        with sqlite3.connect(str(self.store.root / "history.sqlite")) as connection:
            status, ended = connection.execute("SELECT status,ended_at FROM runs").fetchone()
            self.assertEqual(status, "stopped")
            self.assertIsNotNone(ended)
