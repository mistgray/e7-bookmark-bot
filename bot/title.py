"""点击开始界面的局部特征；不使用角色背景或中央标题。"""
from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np
from PIL import Image

from .paths import templates_dir


_STROKE_KERNEL = np.ones((5, 5), dtype=np.uint8)


@dataclass(frozen=True)
class TitleFeatures:
    age: bool = False
    control: bool = False
    prompt: bool = False

    @property
    def confirmed(self):
        return sum((self.age, self.control, self.prompt)) >= 2

    @property
    def possible(self):
        # 单处特征只触发等待，不能单独证明页面已确认或可以点击。
        return self.age or self.control or self.prompt


def _bright_strokes(image):
    gray = np.asarray(image.convert('L'))
    return cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, _STROKE_KERNEL)


@lru_cache(maxsize=1)
def _prompt_strokes():
    with Image.open(templates_dir() / 'title_prompt.png') as template:
        return _bright_strokes(template)


def _visible_prompt_over_artwork(image):
    # 局部去掉宽于文字笔画的亮区，保留闪烁提示的形状。
    strokes = _bright_strokes(image.crop((570, 570, 710, 623)))
    scores = cv2.matchTemplate(strokes, _prompt_strokes(), cv2.TM_CCOEFF_NORMED)
    return bool(scores.max() >= .82)


def detect_title(vision):
    image = vision.img
    if image is None or image.size != (1280, 720):
        return TitleFeatures()
    age = vision.find_template('title_age', region=(0, 0, 180, 190), thresh=.90) is not None
    control = (
        vision.find_template('title_control', region=(1090, 630, 1165, 705), thresh=.88) is not None
        or vision.find_template('title_repair', region=(1030, 20, 1265, 82), thresh=.90) is not None
    )
    prompt = vision.find_template('title_prompt', region=(510, 540, 770, 640), thresh=.88) is not None
    if not prompt and age and control:
        # 已有两处固定特征定位页面，才允许用笔画特征确认可点击状态。
        prompt = _visible_prompt_over_artwork(image)
    return TitleFeatures(age=age, control=control, prompt=prompt)
