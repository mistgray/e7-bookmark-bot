"""金额位数、完整性和刷新记账；离线合成输入，无设备操作。"""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from PIL import Image

from bot.fast_shop import FastShop
from bot.fast_vision import SkyReader, load_assets
from wallet_samples import make_wallet

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class SkyReaderTests(unittest.TestCase):
    def setUp(self):
        self.reader = SkyReader(load_assets())

    def test_two_native_account_headers(self):
        for filename, expected in (("sky_header_five.png", 13226), ("sky_header_four.png", 2929)):
            with self.subTest(filename=filename), Image.open(FIXTURES / filename) as header:
                image = Image.new("RGB", (1280, 720))
                image.paste(header, (845, 7))
                self.assertEqual(self.reader.read(image), expected)

    def test_purchase_glow_can_change_icon_color_while_amount_remains_complete(self):
        with Image.open(FIXTURES / "sky_header_flash.png") as header:
            image = Image.new("RGB", (1280, 720))
            image.paste(header, (845, 7))
            self.assertEqual(self.reader.read(image), 13229)

    def test_minor_icon_rendering_variation_does_not_block_complete_digits(self):
        with Image.open(FIXTURES / "sky_header_render_variation.png") as header:
            image = Image.new("RGB", (1280, 720))
            image.paste(header, (845, 7))
            self.assertEqual(self.reader.read(image), 13224)

    def test_native_headers_with_running_and_completed_expedition(self):
        # 原图只保留 (790,7)-(980,57)；覆盖挂机中与结束未结算两种状态。
        for state in ("running", "completed"):
            with self.subTest(state=state), Image.open(
                    FIXTURES / ("sky_header_expedition_" + state + ".png")) as header:
                image = Image.new("RGB", (1280, 720))
                image.paste(header, (790, 7))
                self.assertEqual(self.reader.read(image), 12755)

    def test_one_through_six_digits_with_expedition_control(self):
        for state in ("running", "completed"):
            for amount in (0, 1, 8, 11, 99, 100, 101, 111, 739, 999, 1000,
                           1002, 1111, 9999, 10000, 10002, 11111, 99999,
                           100000, 100002, 111111, 999999, 5, 55, 555555,
                           56, 65, 35, 53, 85, 58, 95, 59, 654321, 987654):
                with self.subTest(state=state, amount=amount):
                    self.assertEqual(self.reader.read(make_wallet(amount, expedition=state)), amount)

    def test_expedition_does_not_make_missing_digits_or_invalid_grouping_valid(self):
        for state in ("running", "completed"):
            for amount, box in ((999, (916, 25, 928, 46)),
                                (999, (940, 25, 953, 46)),
                                (99999, (886, 25, 899, 46)),
                                (99999, (940, 25, 953, 46))):
                image = make_wallet(amount, expedition=state)
                image.paste((42, 32, 26), tuple(x - 54 if i % 2 == 0 else x
                                             for i, x in enumerate(box)))
                with self.subTest(state=state, amount=amount, box=box):
                    self.assertIsNone(self.reader.read(image))
            for text in ("13047", "13,04", "1,30,047", "01", "000", "1,000,000"):
                with self.subTest(state=state, text=text):
                    self.assertIsNone(self.reader.read(make_wallet(text=text, expedition=state)))

    def test_expedition_amount_and_control_can_move_together(self):
        for state in ("running", "completed"):
            for offset in (-8, 8):
                source = make_wallet(12755, expedition=state)
                image = Image.new("RGB", (1280, 720), (42, 32, 26))
                image.paste(source.crop((720, 7, 980, 57)), (720 + offset, 7))
                with self.subTest(state=state, offset=offset):
                    self.assertEqual(self.reader.read(image), 12755)

    def test_expedition_partial_strokes_and_comma_remain_rejected(self):
        for state in ("running", "completed"):
            for box in ((920, 25, 924, 45), (911, 38, 916, 45),
                        (880, 25, 955, 31), (880, 26, 955, 28), (880, 39, 955, 41)):
                image = make_wallet(13047, expedition=state)
                image.paste((42, 32, 26), tuple(x - 54 if i % 2 == 0 else x
                                             for i, x in enumerate(box)))
                with self.subTest(state=state, box=box):
                    self.assertIsNone(self.reader.read(image))

    def test_shifted_amount_requires_matching_control_and_alignment(self):
        image = make_wallet(12755, expedition="running")
        image.paste((42, 32, 26), (918, 7, 980, 57))
        self.assertIsNone(self.reader.read(image))
        image = make_wallet(12755, expedition="completed")
        image.paste((42, 32, 26), (940, 20, 963, 48))
        self.assertIsNone(self.reader.read(image))
        # 控件存在但金额没有随布局移动，也不能只接受读出的数字。
        image = make_wallet(12755)
        with Image.open(FIXTURES / "sky_header_expedition_running.png") as header:
            image.paste(header.crop((918 - 790, 0, 980 - 790, 50)), (918, 7))
        self.assertIsNone(self.reader.read(image))

    def test_one_through_six_digits_with_icon_reflow_and_commas(self):
        # 六位为合成样本，暂无六位实图；1 的窄笔画也须通过。
        for amount in (0, 1, 8, 11, 99, 100, 101, 111, 739, 999, 1000, 1002,
                       1111, 9999, 10000, 10002, 11111, 99999, 100000, 100002, 111111, 999999,
                       5, 55, 555555, 56, 65, 35, 53, 85, 58, 95, 59, 654321, 987654):
            with self.subTest(amount=amount):
                self.assertEqual(self.reader.read(make_wallet(amount)), amount)

    def test_old_fixed_box_truncation_cases_do_not_return_partial_amounts(self):
        with Image.open(FIXTURES / "fast_shop_top.png") as source:
            for offset in (-20, 20):
                image = source.convert("RGB")
                image.paste((42, 32, 26), (880, 19, 980, 48))
                image.paste(source.crop((883, 20, 955, 48)), (883 + offset, 20))
                with self.subTest(offset=offset):
                    self.assertIsNone(self.reader.read(image))

    def test_missing_leading_or_trailing_ink_is_not_a_smaller_amount(self):
        for amount, box in ((999, (916, 25, 928, 46)),
                            (999, (940, 25, 953, 46)),
                            (99999, (886, 25, 899, 46)),
                            (99999, (940, 25, 953, 46))):
            with self.subTest(amount=amount, box=box):
                image = make_wallet(amount)
                image.paste((42, 32, 26), box)
                self.assertIsNone(self.reader.read(image))

    def test_missing_comma_wrong_grouping_and_leading_zero_are_rejected(self):
        for text in ("13047", "13,04", "1,30,047", "01", "000", "1234,000", "1,000,000"):
            with self.subTest(text=text):
                self.assertIsNone(self.reader.read(make_wallet(text=text)))

    def test_partial_glyph_or_separator_occlusion_is_rejected(self):
        for box in ((920, 25, 924, 45), (911, 38, 916, 45), (880, 25, 955, 31),
                    (880, 26, 955, 28), (880, 39, 955, 41)):
            image = make_wallet(13047)
            image.paste((42, 32, 26), box)
            with self.subTest(box=box):
                self.assertIsNone(self.reader.read(image))

    def test_missing_or_duplicate_currency_icon_is_rejected(self):
        image = make_wallet(13047)
        image.paste((42, 32, 26), (840, 7, 884, 55))
        self.assertIsNone(self.reader.read(image))

    def test_gold_icon_cannot_substitute_for_sky_icon(self):
        with Image.open(FIXTURES / "fast_shop_top.png") as source:
            image = source.convert("RGB")
            image.paste((42, 32, 26), (800, 7, 980, 57))
            image.paste(source.crop((690, 13, 718, 52)), (856, 13))
            image.paste(source.crop((883, 20, 955, 48)), (883, 20))
            self.assertIsNone(self.reader.read(image))
        image = make_wallet(13047)
        with Image.open(FIXTURES / "fast_shop_top.png") as source:
            image.paste(source.crop((856, 13, 884, 52)), (805, 13))
        self.assertIsNone(self.reader.read(image))

    def test_blank_wrong_resolution_and_obscured_header_are_rejected(self):
        image = make_wallet(13047)
        self.assertIsNone(self.reader.read(image.resize((1920, 1080))))
        self.assertIsNone(self.reader.read(Image.new("RGB", (1280, 720))))
        image.paste((0, 0, 0), (800, 0, 980, 60))
        self.assertIsNone(self.reader.read(image))


class WalletRefreshTests(unittest.TestCase):
    def test_control_appearance_disappearance_and_completion_do_not_change_refresh_count(self):
        for old, new in ((None, "running"), ("completed", None), ("running", "completed")):
            with self.subTest(old=old, new=new):
                bot = SimpleNamespace(v=SimpleNamespace(img=make_wallet(13050, expedition=old)),
                    stats=SimpleNamespace(refreshes=0, spent_diamond=0, spent_gold=0, found={}),
                    _persist_stats=Mock(), log=Mock())
                fast = FastShop(bot)
                fast.balance = fast.reader.read(bot.v.img)
                self.assertEqual(fast.balance, 13050)
                fast.pending = {"paid": True, "before": fast.balance}
                bot.v.img = make_wallet(13050, expedition=new)
                fast.observe_refresh()
                self.assertEqual(bot.stats.refreshes, 0)
                self.assertEqual(bot.stats.spent_diamond, 0)
                self.assertIsNotNone(fast.pending)
                bot._persist_stats.assert_not_called()
                bot.v.img = make_wallet(13047, expedition=new)
                fast.observe_refresh()
                fast.observe_refresh()
                self.assertEqual(bot.stats.refreshes, 1)
                self.assertEqual(bot.stats.spent_diamond, 3)
                self.assertEqual(fast.balance, 13047)
                self.assertIsNone(fast.pending)
                bot._persist_stats.assert_called_once_with()

    def test_cross_digit_debit_counts_once_and_ignores_incomplete_frame(self):
        for before, after in ((12, 9), (102, 99), (1002, 999),
                              (10002, 9999), (100002, 99999)):
            with self.subTest(before=before, after=after):
                bot = SimpleNamespace(v=SimpleNamespace(img=None),
                    stats=SimpleNamespace(refreshes=0, spent_diamond=0, spent_gold=0, found={}),
                    _persist_stats=Mock(), log=Mock())
                fast = FastShop(bot)
                fast.balance = before
                fast.pending = {"paid": True, "before": before}
                broken = make_wallet(after)
                broken.paste((42, 32, 26), (940, 25, 953, 46))
                bot.v.img = broken
                fast.observe_refresh()
                self.assertEqual(bot.stats.refreshes, 0)
                self.assertIsNotNone(fast.pending)
                bot.v.img = make_wallet(after)
                fast.observe_refresh()
                fast.observe_refresh()
                self.assertEqual(bot.stats.refreshes, 1)
                self.assertEqual(bot.stats.spent_diamond, 3)
                self.assertEqual(fast.balance, after)
                self.assertIsNone(fast.pending)
                bot._persist_stats.assert_called_once_with()
