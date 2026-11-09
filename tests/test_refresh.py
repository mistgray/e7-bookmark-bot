"""刷新消费统计回归测试；用模拟画面，不连接游戏。"""

import threading
import unittest
from types import SimpleNamespace

import numpy as np

from bot.bot import BookmarkBot, Stats


class RefreshTests(unittest.TestCase):
    def test_free_and_paid_refresh_count_separately(self):
        for paid in (False, True):
            with self.subTest(paid=paid):
                bot = BookmarkBot.__new__(BookmarkBot)
                bot._fast = None
                bot._pending_refresh = None
                bot._stop = threading.Event()
                bot.cfg = {}
                bot.stats = Stats()
                bot.log = lambda line: None
                bot._last_region = np.zeros((2, 2), dtype=np.int16)
                bot.in_shop = lambda: True
                bot._digest_settled = lambda prev: True
                taps = []
                bot.tap = lambda key: taps.append(key) or True
                frames = [0]

                def snap():
                    frames[0] += 1
                    if not paid or frames[0] > 1:
                        bot._last_region = np.full((2, 2), 10, dtype=np.int16)
                    return True

                bot.snap = snap
                bot.v = SimpleNamespace(cmp=lambda name: paid and frames[0] == 1)

                self.assertTrue(bot.refresh())
                self.assertEqual(bot.stats.refreshes, 1)
                self.assertEqual(bot.stats.spent_diamond, 3 if paid else 0)
                self.assertEqual(taps.count("商店_刷新弹窗_确认"), 1 if paid else 0)


if __name__ == "__main__":
    unittest.main()
