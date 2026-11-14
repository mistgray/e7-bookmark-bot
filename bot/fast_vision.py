"""快刷使用的固定行位置、字形与连续快照判断。"""
import json
from functools import lru_cache

import cv2
import numpy as np
from PIL import Image

from . import paths
from .timing import measured

TOP_REGIONS = ((540, 80, 670, 220), (540, 225, 670, 365),
               (540, 370, 670, 510), (540, 515, 670, 655))
BOTTOM_REGIONS = ((540, 152, 670, 278), (540, 297, 670, 423),
                  (540, 442, 670, 568), (540, 587, 670, 713))
TOP_CENTERS = (179, 324, 469, 614)
BOTTOM_CENTERS = (251, 396, 541, 686)
# 1280×720 快速模式专用下滑；普通模式与恢复归顶继续使用共享点位。
BOTTOM_SWIPE = (470, 620, 470, 360, 180)
ICON_Y = (95, 240, 385, 530)
SKY_ICON_SEARCH = (720, 7, 980, 57)
# 默认顶栏金额右对齐；挂机控件存在时按其位置确定另一组边界。
SKY_TEXT_RIGHT = (946, 954)
SKY_AUTO_BATTLE_SEARCH = (918, 7, 980, 57)


class FastAssets:
    def __init__(self, directory):
        self.layout = json.loads((directory / "layout.json").read_text(encoding="utf-8"))
        if self.layout["resolution"] != [1280, 720]:
            raise ValueError("快速刷取行位置资源尺寸不符")
        for name in ("button", "count_zero", "count_one", "refresh_cost"):
            with Image.open(directory / (name + ".png")) as image:
                setattr(self, name, np.asarray(image.convert("L")).copy())
        with Image.open(directory / "sky_icon.png") as image:
            self.sky_icon = np.asarray(image.convert("RGB")).copy()
        with Image.open(directory / "sky_auto_battle.png") as image:
            self.sky_auto_battle = np.asarray(image.convert("L")).copy()
        with np.load(str(directory / "sky_digits.npz"), allow_pickle=False) as archive:
            self.digits = {str(i): archive[str(i)].copy() for i in range(10)}
        for digit, examples in self.digits.items():
            if examples.ndim != 3 or examples.shape[1:] != (24, 14) or not len(examples):
                raise ValueError("天空石字形资源不完整: " + digit)


@lru_cache(maxsize=1)
def load_assets():
    return FastAssets(paths.templates_dir() / "fast")


@measured("operations", "recognition.correlation")
def ncc(search, template):
    if float(np.std(search)) < 2 or float(np.std(template)) < 2:
        return 0.0
    return float(cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED).max())


def _icon_edges(rgb):
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    # 图标边缘存在细微渲染差异；仅平滑定位图像，不处理金额数字。
    gray = cv2.GaussianBlur(gray, (3, 3), .8)
    return cv2.magnitude(cv2.Sobel(gray, cv2.CV_32F, 1, 0),
                         cv2.Sobel(gray, cv2.CV_32F, 0, 1))


def _white_ink(rgb):
    pixels = rgb.astype(np.int16)
    return ((pixels.min(axis=2) > 200) &
            (pixels.max(axis=2) - pixels.min(axis=2) < 50)).astype("uint8") * 255


class SkyReader:
    def __init__(self, assets):
        self.digits = assets.digits
        self.icon = assets.sky_icon
        self.icon_edges = _icon_edges(self.icon)
        self.auto_battle = assets.sky_auto_battle

    def _text_bounds(self, image):
        """通过不随挂机状态改变的时钟指针定位金额右端，保留截断检查。"""
        left, top = SKY_AUTO_BATTLE_SEARCH[:2]
        mask = _white_ink(np.asarray(image.crop(SKY_AUTO_BATTLE_SEARCH).convert("RGB")))
        scores = cv2.matchTemplate(mask, self.auto_battle, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < .94:
            return SKY_TEXT_RIGHT, SKY_ICON_SEARCH[2]
        scores[max(0, y - 4):y + 5, max(0, x - 4):x + 5] = -1
        if float(scores.max()) > score - .05 or not 18 <= top + y <= 22:
            return None
        clock_left = left + x
        # 金额末端在指针左侧约 45 像素；取框保留空隙，但不纳入外圈箭头。
        return (clock_left - 49, clock_left - 41), clock_left - 16

    @measured("operations", "recognition.wallet")
    def read(self, image):
        if image.size != (1280, 720):
            return None
        left, top = SKY_ICON_SEARCH[:2]
        rgb = np.asarray(image.crop(SKY_ICON_SEARCH).convert("RGB"))
        # 轮廓减小购买光效、背景底色变化对图标定位的影响。
        scores = cv2.matchTemplate(_icon_edges(rgb), self.icon_edges,
                                   cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < .92:
            return None
        # 排除另一个同样可信的图标；相邻像素属于同一匹配峰。
        scores[max(0, y - 4):y + 5, max(0, x - 8):x + 9] = -1
        if float(scores.max()) > score - .05:
            return None
        if not 11 <= top + y <= 15:
            return None
        bounds = self._text_bounds(image)
        if bounds is None:
            return None
        text_right, end = bounds
        start = x + self.icon.shape[1] - 1
        if start >= end - left:
            return None
        mask = _white_ink(rgb[y + 7:y + 35, start:end - left])
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
        parts, punctuation = [], []
        for ident, (x, y, width, height, area) in enumerate(stats[1:], 1):
            if area < 3:
                continue
            if 14 <= height <= 16 and 3 <= width <= 12 and 5 <= y <= 7:
                glyph = (labels[y:y + height, x:x + width] == ident).astype("float32")
                parts.append((x, y, width, height,
                              cv2.resize(glyph, (14, 24), interpolation=cv2.INTER_LINEAR)))
            elif 2 <= width <= 4 and 4 <= height <= 7 and 16 <= y <= 21:
                punctuation.append((x, y, width, height))
            else:
                # 大小不符或碰到取框边缘的笔画不能静默丢弃。
                return None
        if not 1 <= len(parts) <= 6:
            return None
        parts.sort(key=lambda item: item[0])
        if (not 2 <= parts[0][0] - 1 <= 9
                or not text_right[0] <= left + start + parts[-1][0] + parts[-1][2] <= text_right[1]
                or max(p[1] for p in parts) - min(p[1] for p in parts) > 1
                or max(p[3] for p in parts) - min(p[3] for p in parts) > 1):
            return None
        tokens = []
        for x, y, width, height, part in parts:
            scores = sorted((float(np.mean((examples - part) ** 2, axis=(1, 2)).min()), digit)
                            for digit, examples in self.digits.items())
            if scores[0][0] > .17 or scores[1][0] - scores[0][0] < .015:
                return None
            tokens.append((x, width, scores[0][1]))
        for x, y, width, height in punctuation:
            if not 2 <= y + height - max(p[1] + p[3] for p in parts) <= 5:
                return None
            tokens.append((x, width, ","))
        tokens.sort()
        if any(not 1 <= b[0] - (a[0] + a[1]) <= 8 for a, b in zip(tokens, tokens[1:])):
            return None
        text = "".join(token[2] for token in tokens)
        value = int("".join(token[2] for token in tokens if token[2] != ","))
        # 逗号和首尾间距同时核对，避免只读到被裁切金额的一部分。
        return value if text == format(value, ",") else None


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
        self.max_gap = .20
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

    @measured("operations", "recognition.rows")
    def update(self, image, clear, now):
        eligible = clear and all(self.features(image))
        if not eligible:
            self.reset()
            return False
        if self.previous is None or not 0 < now - self.previous_at < self.max_gap:
            self.since = now
        elif not compare_rows(self.previous, image, self.regions):
            self.since = now
        self.previous = image.copy()
        self.previous_at = now
        return now - self.since >= .08


class TopGate:
    def __init__(self, assets):
        self.assets = assets
        self.max_gap = .20
        self.reset()

    def reset(self):
        self.previous = None
        self.previous_at = None
        self.since = None

    @measured("operations", "recognition.rows")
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
        if self.previous is None or not 0 < now - self.previous_at < self.max_gap:
            self.since = now
        elif not compare_rows(self.previous, image, TOP_REGIONS[:2], inset=30):
            self.since = now
        self.previous = image.copy()
        self.previous_at = now
        return now - self.since >= .06
