"""运行偏好：启动模式、保存与重新引导；不启动设备或刷取。"""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtWidgets
from gui import gui_qt as gui


class PreferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qtapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def _close(self, win):
        win._env_timer.stop()
        win._stat_timer.stop()
        win.close()

    def test_start_compact_opens_idle_window_without_starting_worker(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled), \
                 patch.object(gui, "load_config", return_value={"onboarded": True,
                                                               "start_compact": enabled}), \
                 patch.object(gui.App, "_check_env_bg", lambda self: None), \
                 patch.object(gui, "Device", side_effect=AssertionError("device access")):
                win = gui.App()
                try:
                    self.assertEqual(win._compact, enabled)
                    self.assertEqual(win.stack.currentIndex(), 1 if enabled else 0)
                    if enabled:
                        self.assertEqual((win.width(), win.height()), (250, 160))
                    self.assertFalse(win._is_running)
                    self.assertIsNone(win.worker)
                    self.assertIsNone(win.bot)
                finally:
                    self._close(win)

    def test_onboarding_takes_priority_over_compact_start(self):
        win = gui.App(selftest=True)
        try:
            win._cfg = {"onboarded": False, "start_compact": True}
            win._apply_startup_mode()
            self.assertFalse(win._compact)
            self.assertEqual(win.stack.currentIndex(), 0)
        finally:
            self._close(win)

    def test_settings_saves_two_independent_preferences(self):
        dialog = gui.SettingsDialog(None, {"auto_compact": True, "start_compact": False})
        try:
            self.assertTrue(dialog.var_auto_compact.isChecked())
            self.assertFalse(dialog.var_start_compact.isChecked())
            dialog.var_auto_compact.setChecked(False)
            dialog.var_start_compact.setChecked(True)
            dialog._save()
            self.assertFalse(dialog.auto_compact_result)
            self.assertTrue(dialog.start_compact_result)
            self.assertEqual(dialog.result(), QtWidgets.QDialog.Accepted)
        finally:
            dialog.close()

    def test_log_path_opens_the_displayed_directory(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(gui.paths, 'data_root', return_value=Path(directory) / '日志 & data'), \
             patch.object(gui.QtGui.QDesktopServices, 'openUrl', return_value=True) as opened:
            dialog = gui.SettingsDialog(None, {})
            try:
                self.assertIn('日志 &amp; data', dialog.log_path.text())
                dialog.log_path.linkActivated.emit('logs')
                self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), dialog.log_directory)
                self.assertTrue(dialog.log_directory.is_dir())
            finally:
                dialog.close()

    def test_saved_settings_preserve_other_config_and_apply_next_launch(self):
        class SavedSettings:
            mumu_dir_result = "selected-path"
            auto_compact_result = False
            start_compact_result = True

            def __init__(self, *args):
                pass

            def exec(self):
                return QtWidgets.QDialog.Accepted

        win = gui.App(selftest=True)
        saved = []
        try:
            win._cfg = {"onboarded": True, "custom_option": 7, "fast_mode": False}
            with patch.object(gui, "SettingsDialog", SavedSettings), \
                 patch.object(gui, "save_config", lambda cfg: saved.append(dict(cfg))):
                win._open_settings()
            self.assertEqual(saved[0]["custom_option"], 7)
            self.assertTrue(saved[0]["start_compact"])
            self.assertFalse(saved[0]["auto_compact"])
            self.assertFalse(saved[0]["fast_mode"])
            self.assertFalse(win._compact)
        finally:
            self._close(win)

    def test_finishing_onboarding_preserves_preferences_and_applies_start_mode(self):
        class FinishedGuide:
            mumu_dir_result = "guide-path"

            def __init__(self, *args):
                pass

            def exec(self):
                return QtWidgets.QDialog.Accepted

            def result(self):
                return QtWidgets.QDialog.Accepted

        win = gui.App(selftest=True)
        saved = []
        try:
            win._cfg = {"onboarded": False, "start_compact": True,
                        "auto_compact": True, "custom_option": 7}
            with patch.object(gui, "OnboardingDialog", FinishedGuide), \
                 patch.object(gui, "save_config", lambda cfg: saved.append(dict(cfg))):
                win._show_onboarding()
            self.assertTrue(saved[0]["onboarded"])
            self.assertTrue(saved[0]["start_compact"])
            self.assertTrue(saved[0]["auto_compact"])
            self.assertEqual(saved[0]["custom_option"], 7)
            self.assertEqual(saved[0]["mumu_dir"], "guide-path")
            self.assertTrue(win._compact)
        finally:
            self._close(win)

    def test_start_confirmation_applies_and_remembers_the_selected_mode(self):
        for initial in (True, False):
            with self.subTest(initial=initial):
                win = gui.App(selftest=True)
                win._cfg = {"onboarded": True, "custom_option": 7, "fast_mode": initial,
                            "buy_friend": not initial}
                win._env_ok = True
                win._spawn = Mock()
                saved = []

                def confirm(dialog):
                    self.assertEqual(dialog.fast_mode_result, initial)
                    self.assertEqual(dialog.buy_friend_result, not initial)
                    dialog.var_fast_mode.setChecked(not initial)
                    dialog.var_buy_friend.setChecked(initial)
                    return QtWidgets.QDialog.Accepted

                try:
                    with patch.object(gui.ConfirmDialog, 'exec', confirm), \
                         patch.object(gui, 'save_config', lambda cfg:saved.append(dict(cfg))):
                        win._start_run(100)
                    self.assertEqual(win._cfg['fast_mode'], not initial)
                    self.assertEqual(saved[0]['fast_mode'], not initial)
                    self.assertEqual(saved[0]['custom_option'], 7)
                    self.assertEqual(saved[0]['buy_friend'], initial)
                    win._spawn.assert_called_once_with(100, dry_run=False)
                finally:
                    self._close(win)

    def test_cancelled_start_does_not_save_mode_or_start_a_worker(self):
        win = gui.App(selftest=True)
        before = {"onboarded": True, "fast_mode": True, "custom_option": 7}
        win._cfg = dict(before)
        win._env_ok = True
        win._spawn = Mock()

        def cancel(dialog):
            self.assertFalse(dialog.buy_friend_result)
            dialog.var_fast_mode.setChecked(False)
            dialog.var_buy_friend.setChecked(True)
            return QtWidgets.QDialog.Rejected

        try:
            with patch.object(gui.ConfirmDialog, 'exec', cancel), \
                 patch.object(gui, 'save_config') as save:
                win._start_run(100)
            self.assertEqual(win._cfg, before)
            save.assert_not_called()
            win._spawn.assert_not_called()
        finally:
            self._close(win)


if __name__ == "__main__":
    unittest.main()
