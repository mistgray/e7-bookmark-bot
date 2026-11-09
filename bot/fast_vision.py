"""快刷使用的固定行位置、字形与连续快照判断。"""
import json
from functools import lru_cache

import cv2
import numpy as np
from PIL import Image

from . import paths

TOP_REGIONS = ((540, 80, 670, 220), (540, 225, 670, 365),
               (540, 370, 670, 510), (540, 515, 670, 655))
BOTTOM_REGIONS = ((540, 152, 670, 278), (540, 297, 670, 423),
                  (540, 442, 670, 568), (540, 587, 670, 713))
TOP_CENTERS = (179, 324, 469, 614)
BOTTOM_CENTERS = (251, 396, 541, 686)
ICON_Y = (95, 240, 385, 530)
SKY_BOX = (880, 19, 958, 48)


class FastAssets:
    def __init__(self, directory):
        self.layout = json.loads((directory / "layout.json").read_text(encoding="utf-8"))
        if self.layout["resolution"] != [1280, 720]:
            raise ValueError("快速刷取行位置资源尺寸不符")
        for name in ("button", "count_zero", "count_one", "refresh_cost"):
            with Image.open(directory / (name + ".png")) as image:
                setattr(self, name, np.asarray(image.convert("L")).copy())
        with np.load(str(directory / "sky_digits.npz"), allow_pickle=False) as archive:
            self.digits = {str(i): archive[str(i)].copy() for i in range(10)}
        for digit, examples in self.digits.items():
            if examples.ndim != 3 or examples.shape[1:] != (24, 14) or not len(examples):
                raise ValueError("天空石字形资源不完整: " + digit)


@lru_cache(maxsize=1)
def load_assets():
    return FastAssets(paths.templates_dir() / "fast")


def ncc(search, template):
    if float(np.std(search)) < 2 or float(np.std(template)) < 2:
        return 0.0
    return float(cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED).max())


class SkyReader:
    def __init__(self, assets):
        self.digits = assets.digits

    def read(self, image):
        pixels = np.asarray(image.crop(SKY_BOX).convert("RGB")).astype(np.int16)
        mask = ((pixels.min(axis=2) > 200) &
                (pixels.max(axis=2) - pixels.min(axis=2) < 50)).astype("uint8") * 255
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
        parts = []
        for ident, (x, y, width, height, area) in enumerate(stats[1:], 1):
            if height >= 10 and width >= 3:
                glyph = (labels[y:y + height, x:x + width] == ident).astype("float32")
                parts.append((x, cv2.resize(glyph, (14, 24), interpolation=cv2.INTER_LINEAR)))
        # 单个数字使用相同字形；当前裁切区域最多容纳五位。
        if not 1 <= len(parts) <= 5:
            return None
        result = []
        for _, part in sorted(parts, key=lambda item: item[0]):
            scores = sorted((float(np.mean((examples - part) ** 2, axis=(1, 2)).min()), digit)
                            for digit, examples in self.digits.items())
            if scores[0][0] > .17 or scores[1][0] - scores[0][0] < .015:
                return None
            result.append(scores[0][1])
        return int("".join(result))


def compare_rows(before, after, regions, threshold=.98, tolerance=1, inset=25):
    a = np.asarray(before.convert("L"))
    b = np.asarray(after.convert("L"))
    results = []
    for _, y1, _, _ in regions:
        y = y1 + inset
        template = b[y:y + 60, 563:637]
        search = a[y - 6:y + 66, 557:643]
        _, score, _, pos = cv2.minMaxLoc(cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED))
        results.append(score >= threshold and abs(pos[0] - 6) <= tolerance
                       and abs(pos[1] - 6) <= tolerance)
    return all(results)


class ViewportGate:
    def __init__(self, assets, upper=False):
        self.assets = assets
        self.regions = TOP_REGIONS if upper else BOTTOM_REGIONS
        self.centers = TOP_CENTERS if upper else BOTTOM_CENTERS
        key = "top_button_offsets" if upper else "bottom_button_offsets"
        self.expected = assets.layout[key]
        self.reset()

    def reset(self):
        self.previous = None
        self.previous_at = None
        self.since = None

    def features(self, image):
        gray = np.asarray(image.convert("L"))
        ready = []
        for center, expected in zip(self.centers, self.expected):
            matrix = cv2.matchTemplate(gray[center - 45:center + 5, 1068:1232],
                                       self.assets.button, cv2.TM_CCOEFF_NORMED)
            _, score, _, pos = cv2.minMaxLoc(matrix)
            icon = gray[center - 75:center - 1, 560:642]
            hist = np.bincount(icon.ravel(), minlength=256).astype(float)
            hist = hist[hist > 0] / icon.size
            entropy = float(-(hist * np.log2(hist)).sum())
            edges = float(np.mean(np.abs(cv2.Sobel(icon, cv2.CV_32F, 1, 0)) +
                                  np.abs(cv2.Sobel(icon, cv2.CV_32F, 0, 1))))
            loaded = entropy > 4 and float(icon.std()) > 22 and edges > 55
            badge = gray[center - 32:center + 1, 1088:1112]
            zero = ncc(badge, self.assets.count_zero)
            one = ncc(badge, self.assets.count_one)
            sold = zero > .95 and zero - one > .15
            ready.append(bool(score > .86 and abs(pos[0] - expected[0]) <= 1
                              and abs(pos[1] - expected[1]) <= 1 and (loaded or sold)))
        return ready

    def update(self, image, clear, now):
        eligible = clear and all(self.features(image))
        if not eligible:
            self.reset()
            return False
        if self.previous is None or not 0 < now - self.previous_at < .20:
            self.since = now
        elif not compare_rows(self.previous, image, self.regions):
            self.since = now
        self.previous = image.copy()
        self.previous_at = now
        return now - self.since >= .08


class TopGate:
    def __init__(self, assets):
        self.assets = assets
        self.reset()

    def reset(self):
        self.previous = None
        self.previous_at = None
        self.since = None

    def ready(self, image, old, clear, debit_seen, now):
        if not clear:
            self.reset()
            return False
        rgb = np.asarray(image)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        previous = np.asarray(old.convert("L"))
        scores = [ncc(gray[y + 5:y + 85, 553:647], previous[y + 15:y + 75, 563:637])
                  for y in ICON_Y]
        loaded = []
        for y in ICON_Y[:2]:
            icon = gray[y + 9:y + 83, 560:642]
            hist = np.bincount(icon.ravel(), minlength=256).astype(float)
            hist = hist[hist > 0] / icon.size
            entropy = float(-(hist * np.log2(hist)).sum())
            edges = float(np.mean(np.abs(cv2.Sobel(icon, cv2.CV_32F, 1, 0)) +
                                  np.abs(cv2.Sobel(icon, cv2.CV_32F, 0, 1))))
            green = rgb[y + 45:y + 88, 1065:1240].astype(np.int16)
            green_ratio = float(np.mean((green[:, :, 1] > green[:, :, 0] + 15) &
                                        (green[:, :, 1] > green[:, :, 2] + 15) &
                                        (green[:, :, 1] > 55)))
            loaded.append(entropy > 4 and float(icon.std()) > 22 and edges > 55
                          and ncc(gray[y + 46:y + 85, 1068:1232], self.assets.button) > .86
                          and green_ratio > .12 and np.count_nonzero(gray[y + 15:y + 110, 690:990] > 160) > 120)
        if debit_seen and any(score < .88 for score in scores) and all(loaded):
            return True
        eligible = all(score < .70 for score in scores[:2]) and all(loaded)
        if not eligible:
            self.reset()
            return False
        if self.previous is None or not 0 < now - self.previous_at < .20:
            self.since = now
        elif not compare_rows(self.previous, image, TOP_REGIONS[:2], inset=30):
            self.since = now
        self.previous = image.copy()
        self.previous_at = now
        return now - self.since >= .06
