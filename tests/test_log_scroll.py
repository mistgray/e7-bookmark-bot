"""真实 Qt 日志控件的阅读位置与自动跟随；不启动设备或刷取任务。"""
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6 import QtWidgets
from gui.gui_qt import App, C_TEXT, C_GOLD, C_WARN


class LogScrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qtapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.win = App(selftest=True)
        self.win._env_timer.stop()
        self.win._stat_timer.stop()
        self.win._hint_timer.stop()
        self.win.show()
        for index in range(180):
            self.win._append_log('History entry %03d' % index, persist=False)
        self.qtapp.processEvents()

    def tearDown(self):
        self.win._is_running = False
        self.win.close()
        self.win.deleteLater()
        self.qtapp.processEvents()

    def append_batch(self):
        for index in range(4):
            self.win._receive_log('New entry %d' % index)
        self.qtapp.processEvents()

    def scroll_up(self, widget):
        bar = widget.verticalScrollBar()
        self.assertGreater(bar.maximum(), 10)
        bar.setValue(bar.maximum() // 3)
        return bar, bar.value()

    def show_compact(self):
        self.win._is_running = True
        self.win.c_run.show()
        self.win._toggle_compact()
        self.qtapp.processEvents()

    def test_normal_history_reading_position_survives_new_logs(self):
        bar, previous = self.scroll_up(self.win.txt_log)
        self.append_batch()
        self.assertEqual(bar.value(), previous)
        self.assertLess(bar.value(), bar.maximum())

    def test_at_bottom_continues_following_new_logs(self):
        bar = self.win.txt_log.verticalScrollBar()
        bar.setValue(bar.maximum())
        previous_maximum = bar.maximum()
        self.append_batch()
        self.assertGreater(bar.maximum(), previous_maximum)
        self.assertEqual(bar.value(), bar.maximum())

    def test_returning_to_bottom_reenables_following(self):
        bar, previous = self.scroll_up(self.win.txt_log)
        self.append_batch()
        self.assertEqual(bar.value(), previous)
        bar.setValue(bar.maximum())
        self.append_batch()
        self.assertEqual(bar.value(), bar.maximum())

    def test_compact_history_reading_position_survives_new_logs(self):
        self.show_compact()
        bar, previous = self.scroll_up(self.win.txt_log_c)
        self.append_batch()
        self.assertEqual(bar.value(), previous)

    def test_hidden_normal_view_and_compact_view_follow_independently(self):
        self.show_compact()
        normal, previous = self.scroll_up(self.win.txt_log)
        compact = self.win.txt_log_c.verticalScrollBar()
        compact.setValue(compact.maximum())
        self.append_batch()
        self.assertEqual(normal.value(), previous)
        self.assertEqual(compact.value(), compact.maximum())

    def test_scrolling_after_append_is_not_undone_by_queued_following(self):
        self.win._receive_log('Latest entry')
        bar, previous = self.scroll_up(self.win.txt_log)
        self.qtapp.processEvents()
        self.assertEqual(bar.value(), previous)

    def test_friend_purchase_logs_use_text_color_while_other_rewards_and_warnings_keep_their_colors(self):
        cases = [('★ mul_友情点数 第2排', C_TEXT), ('    已购买 友情点数 (本局累计 50 点)', C_TEXT),
                 ('★ mul_誓约书签 第2排', C_GOLD), ('    已购买 神秘奖牌', C_GOLD),
                 ('[!] 友情点数购买失败', C_WARN)]
        for line, expected in cases:
            with self.subTest(line=line):
                self.win._append_log(line, persist=False)
                for widget in (self.win.txt_log, self.win.txt_log_c):
                    block = widget.document().lastBlock()
                    pieces = []
                    iterator = block.begin()
                    while not iterator.atEnd():
                        fragment = iterator.fragment()
                        if fragment.isValid():
                            pieces.append((fragment.text(), fragment.charFormat().foreground().color().name()))
                        iterator += 1
                    self.assertEqual(pieces[-1][1], expected.lower())


if __name__ == '__main__':
    unittest.main()
