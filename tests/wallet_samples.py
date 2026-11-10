"""以真实笔画拼接金额，用于跨位与裁切回归；合成画面不作实机证据。"""
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@lru_cache(maxsize=1)
def wallet_glyphs():
    glyphs = {}
    sources = (("fast_shop_top.png", (883, 20, 980, 48), "13047"),
               ("fast_shop_bottom.png", (883, 20, 980, 48), "13308"),
               ("sky_header_five.png", (37, 13, 135, 41), "13226"),
               ("sky_header_four.png", (50, 13, 135, 41), "2929"),
               ("sky_header_expedition_running.png", (39, 13, 116, 41), "12755"))
    for filename, box, text in sources:
        with Image.open(FIXTURES / filename) as image:
            rgb = np.asarray(image.convert("RGB").crop(box))
        pixels = rgb.astype(np.int16)
        mask = ((pixels.min(2) > 200) & (pixels.max(2) - pixels.min(2) < 50)).astype("uint8")
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
        parts = sorted((x, y, w, h, ident) for ident, (x, y, w, h, _) in enumerate(stats[1:], 1)
                       if h >= 10 and w >= 3)
        if len(parts) != len(text):
            raise AssertionError("Fixture glyph count changed: " + filename)
        for char, (x, y, w, h, ident) in zip(text, parts):
            rgba = np.dstack((rgb[y:y + h, x:x + w],
                              (labels[y:y + h, x:x + w] == ident).astype("uint8") * 255))
            glyphs.setdefault(char, Image.fromarray(rgba))
        if "," not in glyphs:
            x, y, w, h, _ = next(p for p in stats[1:] if p[3] == 6 and p[2] == 3)
            rgba = np.dstack((rgb[y:y + h, x:x + w], mask[y:y + h, x:x + w] * 255))
            glyphs[","] = Image.fromarray(rgba)
    return glyphs


def make_wallet(value=None, text=None, expedition=None):
    """金额和图标一起按右对齐排布，保留原图字形、逗号和正常字号。"""
    text = format(value, ",") if text is None else text
    glyphs = wallet_glyphs()
    positions, cursor = [], 0
    for char in text:
        positions.append((char, cursor))
        cursor += 6 if char == "," else 12
    ink_right = positions[-1][1] + glyphs[positions[-1][0]].width
    text_left = (896 if expedition else 950) - ink_right
    icon_left = text_left - 32
    image = Image.new("RGB", (1280, 720), (42, 32, 26))
    with Image.open(FIXTURES / "fast_shop_top.png") as original:
        image.paste(original.crop((856, 13, 884, 52)), (icon_left, 13))
    for char, offset in positions:
        glyph = glyphs[char]
        image.paste(glyph, (text_left + offset, 38 if char == "," else 26), glyph)
    if expedition:
        with Image.open(FIXTURES / ("sky_header_expedition_" + expedition + ".png")) as header:
            # 只粘贴真实挂机控件，金额仍由合成字形生成。
            image.paste(header.crop((918 - 790, 0, 980 - 790, 50)), (918, 7))
    return image
