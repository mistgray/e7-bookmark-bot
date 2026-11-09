"""区域预处理、坐标及换帧作废，全部使用离线像素。"""
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageEnhance

from bot.vision import Vision


class VisionRegionTests(unittest.TestCase):
    def setUp(self):
        self.vision = Vision({"mul": {"item": [(0, 0, "FA0A14"), (1, 1, "14DC1E")]}})
        self.image = Image.new("RGB", (40, 30), (0, 0, 0))
        self.image.putpixel((12, 13), (250, 10, 20))
        self.image.putpixel((13, 14), (20, 220, 30))
        self.vision.set_frame(self.image)

    def test_region_pixels_match_original_slice_including_edge_cases(self):
        pixels = np.asarray(self.image, dtype=np.int16)
        for region in ((0, 0, 40, 30), (10, 10, 20, 20), (0, 0, 0, 0),
                       (30, 20, 10, 5), (-10, -5, 40, 30), (0, 0, 70, 50)):
            with self.subTest(region=region):
                x1, y1, x2, y2 = region
                np.testing.assert_array_equal(self.vision._rgb_region(region), pixels[y1:y2, x1:x2])

    def test_cropped_search_returns_global_coordinates(self):
        region = (10, 10, 20, 20)
        self.assertEqual(self.vision.find("item", region), (12, 13))
        self.assertEqual(self.vision.find_all("item", region), [(12, 13)])

    def test_offset_validation_can_read_outside_anchor_region(self):
        region = (12, 13, 13, 14)
        self.assertEqual(self.vision.find_all("item", region), [(12, 13)])

    def test_region_is_reused_within_a_frame(self):
        region = (10, 10, 20, 20)
        first = self.vision._rgb_region(region)
        self.vision.find_all("item", region)
        self.assertIs(self.vision._rgb_region(region), first)

    def test_setting_a_new_frame_drops_cached_pixels(self):
        region = (10, 10, 20, 20)
        first = self.vision._rgb_region(region)
        self.vision.set_frame(Image.new("RGB", (40, 30), (0, 0, 0)))
        self.assertEqual(self.vision.find_all("item", region), [])
        self.assertIsNot(self.vision._rgb_region(region), first)

    def test_resubmitting_same_image_also_drops_cached_pixels(self):
        region = (10, 10, 20, 20)
        self.vision._rgb_region(region)
        self.image.putpixel((12, 13), (0, 0, 0))
        self.vision.set_frame(self.image)
        self.assertEqual(self.vision.find_all("item", region), [])

    def test_invalidating_frame_clears_regions_and_detection(self):
        self.vision.find_all("item", (10, 10, 20, 20))
        self.vision.clear_frame()
        self.assertIsNone(self.vision.img)
        self.assertEqual((self.vision.w, self.vision.h), (0, 0))
        self.assertEqual(self.vision._rgb_regions, {})
        self.assertEqual(self.vision.find_all("item"), [])


class TemplateExclusionTests(unittest.TestCase):
    def setUp(self):
        self.vision = Vision({})
        root = Path(__file__).resolve().parents[1]
        with Image.open(root / "bot/templates/bookmark.png") as raw:
            icon = raw.convert("RGB")
        image = Image.new("RGB", (1280, 720), (25, 25, 25))
        image.paste(icon, (570, 110))
        image.paste(ImageEnhance.Brightness(icon).enhance(0.5), (570, 255))
        self.vision.set_frame(image)
        self.region = (540, 80, 670, 715)
        self.first, self.second = (606, 146), (606, 291)

    def test_excluding_strongest_candidate_finds_other_above_threshold(self):
        self.assertEqual(self.vision.find_template("bookmark", self.region), self.first)
        self.assertEqual(self.vision.find_template("bookmark", self.region, exclude={self.first}),
                         self.second)

    def test_excluding_all_candidates_returns_none(self):
        self.assertIsNone(self.vision.find_template("bookmark", self.region,
                                                  exclude={self.first, self.second}))

    def test_exclusion_does_not_persist_into_next_call(self):
        self.vision.find_template("bookmark", self.region, exclude={self.first})
        self.assertEqual(self.vision.find_template("bookmark", self.region), self.first)

    def test_points_far_outside_region_do_not_remove_valid_candidates(self):
        self.assertEqual(self.vision.find_template("bookmark", self.region,
                                                  exclude={(-1000, -1000), (5000, 5000)}),
                         self.first)

    def test_existing_strict_45_pixel_boundary_is_preserved(self):
        # 全局中心 = 区域起点 + 得分图坐标 + 模板半宽，验证严格小于 45 的去重边界。
        self.vision.set_frame(Image.new("RGB", (200, 200), (25, 25, 25)))
        scores = np.zeros((98, 98), dtype=np.float32)
        scores[40, 40], scores[40, 84], scores[40, 85] = 0.99, 0.95, 0.90
        with patch.dict(Vision._tpl_cache, {"bookmark": np.ones((3, 3), dtype=np.uint8)}), \
                patch("cv2.matchTemplate", return_value=scores):
            hit = self.vision.find_template("bookmark", (20, 30, 120, 130), exclude={(61, 71)})
        self.assertEqual(hit, (106, 71))

    def test_remaining_candidate_still_needs_original_threshold(self):
        self.vision.set_frame(Image.new("RGB", (200, 200), (25, 25, 25)))
        scores = np.zeros((98, 98), dtype=np.float32)
        scores[10, 10], scores[80, 80] = 0.99, 0.79
        with patch.dict(Vision._tpl_cache, {"bookmark": np.ones((3, 3), dtype=np.uint8)}), \
                patch("cv2.matchTemplate", return_value=scores):
            hit = self.vision.find_template("bookmark", (20, 30, 120, 130), exclude={(31, 41)})
        self.assertIsNone(hit)

    def test_full_exclusion_or_invalid_frame_returns_none(self):
        self.assertIsNone(self.vision.find_template("bookmark", self.region,
                                                  exclude={self.first}, exclude_gap=2000))
        self.vision.clear_frame()
        self.assertIsNone(self.vision.find_template("bookmark", self.region, exclude={self.first}))


if __name__ == "__main__":
    unittest.main()
