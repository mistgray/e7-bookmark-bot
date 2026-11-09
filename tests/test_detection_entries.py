"""GUI、命令行自检复用正式商品检测，且不发出购买或刷新动作。"""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image, ImageEnhance

from bot.bot import BookmarkBot
from bot.records import DataStore
from console import run_bot
from gui import gui_qt


ROOT = Path(__file__).resolve().parents[1]


class DetectionEntryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.logs = []
        self.store = DataStore(Path(directory.name) / "data")
        self.addCleanup(self.store.close)
        frame = Image.new("RGB", (1280, 720), (25, 25, 25))
        with Image.open(ROOT / "bot/templates/bookmark.png") as raw:
            frame.paste(ImageEnhance.Brightness(raw.convert("RGB")).enhance(0.5), (570, 110))
        self.dev = SimpleNamespace(
            stop_event=None, serial="offline-fake", screenshot=Mock(return_value=frame),
            is_running=Mock(return_value=True), connect=Mock(return_value=True),
            tap=Mock(), swipe=Mock(), back=Mock(), launch_game=Mock(),
            close=Mock(),
        )

    def _make_bot(self, dev, points, cfg, log, **kwargs):
        cfg = dict(cfg, save_dir=self.directory)
        bot = BookmarkBot(dev, points, cfg=cfg, log=log, **kwargs)
        bot.ensure_ready = Mock(return_value=True)
        return bot

    def _assert_detection_without_actions(self):
        self.assertTrue(any("发现" in line and "mul_誓约书签" in line and "606" in line
                            for line in self.logs), self.logs)
        self.dev.tap.assert_not_called()
        self.dev.swipe.assert_not_called()
        self.dev.back.assert_not_called()
        self.dev.launch_game.assert_not_called()

    def test_gui_dry_run_reports_template_hit(self):
        done = []
        session = self.store.start_run("dry_run", 0, "gui", self.logs.append)
        app = SimpleNamespace(
            _cfg={}, _active_session=session, _log=session.log, bot=None,
            var_ref=SimpleNamespace(isChecked=lambda: False),
            bridge=SimpleNamespace(done_sig=SimpleNamespace(emit=done.append),
                                   env_sig=SimpleNamespace(emit=lambda *args: None)),
        )
        with patch.object(gui_qt, "Device", return_value=self.dev), \
                patch.object(gui_qt, "BookmarkBot", side_effect=self._make_bot):
            gui_qt.App._worker(app, 0, True, threading.Event())
        self._assert_detection_without_actions()
        self.assertEqual(done, [None])
        row = self.store.connection.execute("SELECT status FROM runs WHERE id=?", (session.id,)).fetchone()
        self.assertEqual(row[0], "completed")

    def test_console_dry_run_reports_template_hit(self):
        start_run = self.store.start_run

        def session_with_logs(mode, target, source, sink):
            return start_run(mode, target, source, self.logs.append)

        with patch.object(run_bot, "Device", return_value=self.dev), \
                patch.object(run_bot, "BookmarkBot", side_effect=self._make_bot), \
                patch.object(run_bot, "open_store", return_value=self.store), \
                patch.object(self.store, "start_run", side_effect=session_with_logs), \
                patch("sys.argv", ["run_bot.py", "--dry-run", "--mumu-dir", "offline-fake"]):
            result = run_bot.main()
        self.assertEqual(result, 0)
        self._assert_detection_without_actions()


if __name__ == "__main__":
    unittest.main()
