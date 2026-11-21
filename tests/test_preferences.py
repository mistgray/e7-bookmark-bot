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

    def test_settings_saves_independent_running_and_display_preferences(self):
        dialog = gui.SettingsDialog(None, {"auto_compact": True, "start_compact": False})
        try:
            self.assertTrue(dialog.var_auto_compact.isChecked())
            self.assertFalse(dialog.var_start_compact.isChecked())
            self.assertFalse(dialog.var_luck_pct.isChecked())
            dialog.var_auto_compact.setChecked(False)
            dialog.var_start_compact.setChecked(True)
            dialog.var_luck_pct.setChecked(True)
            dialog._save()
            self.assertFalse(dialog.auto_compact_result)
            self.assertTrue(dialog.start_compact_result)
            self.assertTrue(dialog.show_luck_pct_result)
            self.assertEqual(dialog.result(), QtWidgets.QDialog.Accepted)
        finally:
            dialog.close()

    def test_onboarding_search_failure_opens_help_available_from_button(self):
        wizard = gui.OnboardingDialog(None)
        try:
            wizard._go_next()
            self.assertTrue(wizard.path_help.isHidden())
            wizard.btn_path_help.click()
            self.assertFalse(wizard.path_help.isHidden())
            wizard.btn_path_help.click()
            with patch.object(gui, "find_mumu", return_value=(None, None)):
                wizard._auto_find()
            self.assertFalse(wizard.path_help.isHidden())
            self.assertIn("自动搜索未找到", wizard.lbl_find.text())
            self.assertFalse(wizard.btn_next.isEnabled())
        finally:
            wizard.close()

    def test_onboarding_skip_advances_and_return_allows_automatic_device_selection(self):
        directory = Path("MuMu") / "nx_main"
        with patch.object(gui, "find_mumu", return_value=(directory / "MuMuManager.exe",
                                                         directory / "adb.exe")):
            wizard = gui.OnboardingDialog(None)
            try:
                self.assertTrue(wizard.btn_prev.isHidden())
                wizard._go_next()
                self.assertFalse(wizard.btn_prev.isHidden())
                wizard.ent_mumu.setText(str(directory))
                with patch.object(QtWidgets.QMessageBox, "question",
                                  side_effect=[QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.Yes]):
                    wizard.btn_skip.click()
                    self.assertEqual(wizard.stack.currentIndex(), 1)
                    self.assertEqual(wizard.ent_mumu.text(), str(directory))
                    wizard.btn_skip.click()
                self.assertEqual(wizard.stack.currentIndex(), 2)
                self.assertEqual(wizard.mumu_dir_result, "")

                wizard._go_prev()
                picker = wizard.device_picker
                picker._apply_devices(picker._revision, [(0, "MuMu安卓设备"), (1, "MuMu安卓设备-1")], "")
                self.assertTrue(picker.choice.isEnabled())
                picker.choice.setCurrentIndex(2)
                wizard._go_next()
                self.assertEqual(wizard.stack.currentIndex(), 2)
                self.assertEqual(wizard.mumu_dir_result, str(directory))
                self.assertEqual(wizard.mumu_index_result, 1)
            finally:
                wizard.close()

    def test_onboarding_and_settings_save_a_quoted_parent_as_the_resolved_path(self):
        with tempfile.TemporaryDirectory() as directory:
            install = Path(directory) / "MuMu" / "nx_main"
            install.mkdir(parents=True)
            for name in ("MuMuManager.exe", "adb.exe"):
                (install / name).touch()
            pasted = f'“{directory}”'
            wizard = gui.OnboardingDialog(None)
            settings = gui.SettingsDialog(None, {"mumu_dir": str(install), "mumu_index": 1})
            try:
                wizard._go_next()
                wizard.ent_mumu.setText(pasted)
                wizard.ent_mumu.editingFinished.emit()
                self.assertEqual(wizard.ent_mumu.text(), directory)
                self.assertFalse(wizard.btn_next.isEnabled())
                picker = wizard.device_picker
                picker._apply_devices(picker._revision, [(0, "MuMu安卓设备"), (1, "MuMu安卓设备-1")], "")
                self.assertFalse(wizard.btn_next.isEnabled())
                picker.choice.setCurrentIndex(2)
                self.assertTrue(wizard.btn_next.isEnabled())
                wizard._go_next()
                self.assertEqual(wizard.mumu_dir_result, str(install))
                self.assertEqual(wizard.mumu_index_result, 1)

                settings.ent_mumu.setText(pasted)
                settings._save()
                self.assertEqual(settings.mumu_dir_result, str(install))
                self.assertEqual(settings.mumu_index_result, 1)
            finally:
                wizard.close()
                settings.close()

    def test_only_device_is_selected_and_saves_automatic_selection(self):
        dialog = gui.SettingsDialog(None, {})
        try:
            picker = dialog.device_picker
            picker._apply_devices(picker._revision, [(1, "MuMu安卓设备-1")], "")
            self.assertTrue(picker.ready)
            self.assertEqual(picker.choice.currentData(), 1)
            self.assertFalse(picker.choice.isEnabled())
            self.assertIn("已自动选择", picker.status.text())
            self.assertIsNone(picker.saved_index)
            self.assertTrue(dialog.var_auto_compact.isChecked())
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
            mumu_index_result = 1
            auto_compact_result = False
            start_compact_result = True
            show_luck_pct_result = True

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
            self.assertEqual(saved[0]["mumu_index"], 1)
            self.assertTrue(saved[0]["start_compact"])
            self.assertFalse(saved[0]["auto_compact"])
            self.assertFalse(saved[0]["fast_mode"])
            self.assertTrue(saved[0]["show_luck_pct"])
            self.assertFalse(win._compact)
        finally:
            self._close(win)

    def test_saved_percentage_preference_updates_both_last_result_labels_immediately(self):
        class SavedSettings:
            mumu_dir_result = ''
            mumu_index_result = None
            auto_compact_result = False
            start_compact_result = False
            show_luck_pct_result = True

            def __init__(self, *args):
                pass

            def exec(self):
                return QtWidgets.QDialog.Accepted

        win = gui.App(selftest=True)
        win._cfg = {'show_luck_pct': False}
        try:
            win._update_stats({'refreshes': 100, 'found': {'mul_誓约书签': 4, 'mul_神秘奖牌': 1}})
            self.assertNotIn('%', win.lbl_luck.text())
            with patch.object(gui, 'SettingsDialog', SavedSettings), patch.object(gui, 'save_config') as saved:
                win._open_settings()
            self.assertTrue(saved.call_args.args[0]['show_luck_pct'])
            for label in (win.lbl_luck, win.lbl_c_luck):
                self.assertIn('%', label.text())
            logs = win.txt_log.toPlainText()
            self.assertIn('[ok] 设置已保存', logs)
            self.assertNotIn('mumu_dir=', logs)
            dialog = gui.SettingsDialog(None, win._cfg)
            self.assertTrue(dialog.var_luck_pct.isChecked())
            dialog.close()
        finally:
            self._close(win)

    def test_finishing_onboarding_preserves_preferences_and_applies_start_mode(self):
        class FinishedGuide:
            mumu_dir_result = "guide-path"
            mumu_index_result = 1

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
            self.assertEqual(saved[0]["mumu_index"], 1)
            self.assertTrue(win._compact)
        finally:
            self._close(win)

    def test_start_remembers_fast_mode_but_friend_purchase_requires_a_new_selection(self):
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
                    self.assertFalse(dialog.buy_friend_result)
                    dialog.var_fast_mode.setChecked(not initial)
                    dialog.var_buy_friend.setChecked(initial)
                    return QtWidgets.QDialog.Accepted

                try:
                    with patch.object(gui.ConfirmDialog, 'exec', confirm), \
                         patch.object(win, '_confirm_friend_purchase', return_value=True) as warning, \
                         patch.object(gui, 'save_config', lambda cfg:saved.append(dict(cfg))):
                        win._start_run(100)
                    self.assertEqual(win._cfg['fast_mode'], not initial)
                    self.assertEqual(saved[0]['fast_mode'], not initial)
                    self.assertEqual(saved[0]['custom_option'], 7)
                    self.assertNotIn('buy_friend', saved[0])
                    self.assertEqual(warning.call_count, int(initial))
                    win._spawn.assert_called_once_with(100, dry_run=False, buy_friend=initial)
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

    def test_rejecting_friend_warning_does_not_save_or_start(self):
        win = gui.App(selftest=True)
        win._cfg = {'fast_mode': True, 'buy_friend': True, 'custom_option': 7}
        before = dict(win._cfg)
        win._spawn = Mock()
        win._env_ok = True

        def choose(dialog):
            self.assertFalse(dialog.buy_friend_result)
            dialog.var_buy_friend.setChecked(True)
            dialog.var_fast_mode.setChecked(False)
            return QtWidgets.QDialog.Accepted

        try:
            with patch.object(gui.ConfirmDialog, 'exec', choose), \
                 patch.object(win, '_confirm_friend_purchase', return_value=False), \
                 patch.object(gui, 'save_config') as save:
                win._start_run(100)
            self.assertEqual(win._cfg, before)
            save.assert_not_called()
            win._spawn.assert_not_called()
        finally:
            self._close(win)

    def test_each_start_requires_rechecking_friend_purchase_in_the_same_window(self):
        win = gui.App(selftest=True)
        win._cfg = {'fast_mode': True, 'buy_friend': True}
        win._spawn = Mock()
        win._env_ok = True
        selections = iter((True, False))

        def choose(dialog):
            self.assertFalse(dialog.buy_friend_result)
            dialog.var_buy_friend.setChecked(next(selections))
            return QtWidgets.QDialog.Accepted

        try:
            with patch.object(gui.ConfirmDialog, 'exec', choose), \
                 patch.object(win, '_confirm_friend_purchase', return_value=True) as warning, \
                 patch.object(gui, 'save_config'):
                win._start_run(100)
                win._start_run(20)
            self.assertEqual(warning.call_count, 1)
            self.assertEqual(win._spawn.call_args_list,
                             [unittest.mock.call(100, dry_run=False, buy_friend=True),
                              unittest.mock.call(20, dry_run=False, buy_friend=False)])
        finally:
            self._close(win)

    def test_friend_warning_defaults_to_return_and_only_explicit_acceptance_proceeds(self):
        win = gui.App(selftest=True)
        try:
            for proceed in (False, True):
                def respond(dialog):
                    self.assertEqual(dialog.defaultButton().text(), '返回检查')
                    self.assertIn('大量金币', dialog.informativeText())
                    self.assertNotIn('不包含', dialog.informativeText())
                    chosen = next(button for button in dialog.buttons()
                                  if button.text() == ('仍然刷取' if proceed else '返回检查'))
                    chosen.click()
                    return 0
                with self.subTest(proceed=proceed), patch.object(gui.QtWidgets.QMessageBox, 'exec', respond):
                    self.assertEqual(win._confirm_friend_purchase(), proceed)
        finally:
            self._close(win)

    def test_friend_stats_are_hidden_in_both_views_when_the_run_did_not_enable_them(self):
        from bot.items import FRIEND_TARGET
        win = gui.App(selftest=True)
        try:
            for enabled in (True, False):
                win._update_stats({'refreshes': 5, 'found': {FRIEND_TARGET: 4}, 'buy_friend': enabled})
                for label in (win.lbl_friend, win.lbl_c_friend):
                    self.assertEqual(label.isHidden(), not enabled)
                    self.assertIn('200 点', label.text())
                    self.assertIn('friend.png', label.text())
        finally:
            self._close(win)

    def test_start_budget_adds_friendship_only_while_checked_and_restores_the_base_on_uncheck(self):
        for count, base, extra, points in ((1, 10160, 12960, 36),
                                           (100, 1016000, 1296000, 3600),
                                           (500, 5080000, 6480000, 18000)):
            with self.subTest(count=count):
                dialog = gui.ConfirmDialog(None, count)
                try:
                    self.assertEqual(dialog.lbl_expected_gold.text(), format(base, ','))
                    self.assertTrue(dialog.friend_estimate.isHidden())
                    dialog.var_buy_friend.setChecked(True)
                    self.assertEqual(dialog.lbl_expected_gold.text(), format(base + extra, ','))
                    self.assertFalse(dialog.friend_estimate.isHidden())
                    self.assertIn(format(extra, ','), dialog.friend_estimate.text())
                    self.assertIn(format(points, ',') + ' 点', dialog.friend_estimate.text())
                    self.assertIn('72%', dialog.lbl_expected_gold.toolTip())
                    dialog.var_buy_friend.setChecked(False)
                    self.assertEqual(dialog.lbl_expected_gold.text(), format(base, ','))
                    self.assertTrue(dialog.friend_estimate.isHidden())
                finally:
                    dialog.close()

    def test_start_budget_can_initialize_a_checked_preview_without_missing_friend_cost(self):
        dialog = gui.ConfirmDialog(None, 100, buy_friend=True)
        try:
            self.assertEqual(dialog.lbl_expected_gold.text(), '2,312,000')
            self.assertFalse(dialog.friend_estimate.isHidden())
        finally:
            dialog.close()


if __name__ == "__main__":
    unittest.main()
