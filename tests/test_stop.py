"""停止路径回归测试；不连接模拟器或游戏。"""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtWidgets

from bot.bot import BookmarkBot, BotStopped
from bot.device import Device
from bot.mumu import MuMuError
from gui import gui_qt


class StopTests(unittest.TestCase):
    def test_device_selection_failure_never_creates_run_record(self):
        done, logs = [], []
        app = self._fake_app(done, logs)
        app._store = Mock()
        with patch.object(gui_qt, "Device", side_effect=MuMuError(
                "请在助手的设置中选择刷取设备。", "请选择 MuMu 设备")):
            gui_qt.App._worker(app, 20, False, threading.Event())
        app._store.start_run.assert_not_called()
        self.assertTrue(any("在助手的设置中选择" in line for line in logs))
        self.assertEqual(done, [None])

    def test_auto_compact_waits_for_ready_and_restores_at_the_right_time(self):
        self.qtapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        for status in ("completed", "failed"):
            with self.subTest(status=status):
                win = gui_qt.App(selftest=True)
                try:
                    win._running_real = True
                    win._set_running(True)
                    win._stop_event = threading.Event()
                    self.assertFalse(win._compact)
                    win._on_shop_ready(win._stop_event)
                    self.assertTrue(win._compact)
                    states = []
                    with patch.object(gui_qt, "SettlementDialog", side_effect=lambda *a, **k: states.append(win._compact)):
                        win._on_done(dict(refreshes=1, end_status=status))
                    self.assertEqual(states, [status == "completed"])
                    self.assertFalse(win._compact)
                finally:
                    win.close()

    def test_stop_before_bot_is_created(self):
        event = threading.Event()
        status = []
        app = SimpleNamespace(
            _is_running=True, _stopped_by_user=False, _stop_event=event,
            bot=None, _set_run_chip=lambda *args: status.append(args),
            _append_log=lambda line: status.append(line),
        )

        gui_qt.App._stop(app)

        self.assertTrue(event.is_set())
        self.assertTrue(app._stopped_by_user)
        self.assertTrue(status)

    def test_worker_early_stop_never_opens_device(self):
        event = threading.Event()
        event.set()
        done, logs = [], []
        app = self._fake_app(done, logs)

        with patch.object(gui_qt, "Device", side_effect=AssertionError("device opened")):
            gui_qt.App._worker(app, 0, True, event)

        self.assertEqual(done, [None])
        self.assertIn("[stop] 用户停止", logs)

    def test_early_stop_restores_gui_buttons(self):
        qtapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

        class FakeDevice:
            def __init__(self, **kwargs):
                self.stop_event = None

            def is_running(self):
                self.stop_event.wait(1)
                return False

        with patch.object(gui_qt, "load_config", return_value={"onboarded": True}), \
             patch.object(gui_qt.App, "_check_env_bg", lambda self: None), \
             patch.object(gui_qt, "Device", FakeDevice):
            win = gui_qt.App()
            try:
                win._spawn(0, True)
                win._stop()
                deadline = time.monotonic() + 2
                while win._is_running and time.monotonic() < deadline:
                    qtapp.processEvents()
                    time.sleep(0.01)
                self.assertFalse(win._is_running)
                self.assertTrue(win.btn_dry.isEnabled())
            finally:
                win.close()

    def test_dry_run_stop_reports_completion(self):
        event = threading.Event()
        done, logs = [], []
        app = self._fake_app(done, logs)

        class FakeDevice:
            stop_event = None

            def __init__(self, **kwargs):
                pass

            def is_running(self):
                return True

            def connect(self):
                return True

        class FakeBot:
            def __init__(self, dev, points, cfg, log, on_game_up):
                self.dev = dev

            def ensure_ready(self):
                event.set()
                raise BotStopped()

        with patch.object(gui_qt, "Device", FakeDevice), \
             patch.object(gui_qt, "BookmarkBot", FakeBot):
            gui_qt.App._worker(app, 0, True, event)

        self.assertEqual(done, [None])
        self.assertIsNone(app.bot)
        self.assertIn("[stop] 用户停止", logs)

    def test_bot_reuses_preexisting_stop_event(self):
        event = threading.Event()
        event.set()
        dev = SimpleNamespace(stop_event=event)
        with tempfile.TemporaryDirectory() as directory:
            bot = BookmarkBot(dev, str(Path(__file__).resolve().parents[1] /
                                       "point_2026.lua"),
                              cfg={"save_dir": directory}, log=lambda line: None)
            self.assertIs(bot._stop, event)
            with self.assertRaises(BotStopped):
                bot._check_stop()

    def test_worker_preserves_unconfirmed_stop_in_history_and_settlement(self):
        reason = '结束前未确认本次刷新，暂未计入刷取次数和天空石消耗'
        stats = {'refreshes': 16, 'spent_diamond': 48, 'found': {}, 'spent_gold': 0}
        done, logs, saved = [], [], []
        app = self._fake_app(done, logs)
        app._active_session = SimpleNamespace(finish=lambda *args: saved.append(args))

        class FakeDevice:
            def __init__(self, **kwargs):
                pass

            def is_running(self):
                return True

            def connect(self):
                return True

            def close(self):
                pass

        class FakeBot:
            end_status = 'stopped'
            end_reason = reason
            stats = SimpleNamespace(as_dict=lambda: stats)

            def __init__(self, *args, **kwargs):
                pass

            def run(self):
                pass

        with patch.object(gui_qt, 'Device', FakeDevice), \
             patch.object(gui_qt, 'BookmarkBot', FakeBot):
            gui_qt.App._worker(app, 20, False, threading.Event())
        self.assertEqual(saved, [(stats, 'stopped', reason)])
        self.assertEqual(done, [dict(stats, end_status='stopped', end_reason=reason)])
        self.assertIsNone(app.bot)

    def test_stop_during_foreground_wait_does_not_launch_game(self):
        event = threading.Event()
        bot = BookmarkBot.__new__(BookmarkBot)
        bot._stop = event
        bot.log = lambda line: None

        def wait_foreground(pkg, timeout):
            event.set()
            return False

        bot.dev = SimpleNamespace(
            wait_foreground=wait_foreground,
            is_running=lambda: self.fail("stopped bot tried to launch game"),
        )
        with self.assertRaises(BotStopped):
            bot.ensure_ready()

    def test_stop_before_enter_shop_does_not_tap(self):
        bot = BookmarkBot.__new__(BookmarkBot)
        bot._stop = threading.Event()
        bot._stop.set()
        bot.in_lobby = lambda: self.fail("stopped bot checked lobby")
        with self.assertRaises(BotStopped):
            bot.enter_shop()

    def test_device_launch_wait_observes_stop(self):
        event = threading.Event()
        dev = Device.__new__(Device)
        dev.stop_event = event
        dev.index = 0
        dev.log = lambda line: None
        dev._run_mgr = lambda args, timeout: event.set()
        dev.is_running = lambda: self.fail("stop should precede status polling")

        self.assertFalse(dev.launch(timeout=12))

    @staticmethod
    def _fake_app(done, logs):
        return SimpleNamespace(
            _cfg={}, bot=None,
            bridge=SimpleNamespace(
                done_sig=SimpleNamespace(emit=done.append),
                log_sig=SimpleNamespace(emit=logs.append),
                env_sig=SimpleNamespace(emit=lambda value: None),
            ),
            var_ref=SimpleNamespace(isChecked=lambda: False),
            _log=logs.append,
        )


if __name__ == "__main__":
    unittest.main()
