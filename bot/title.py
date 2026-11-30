"""启动页与游戏内资源补丁的局部文字特征。"""
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional, Tuple

import cv2
import numpy as np
from PIL import Image

from .paths import templates_dir


_STROKE_KERNEL = np.ones((5, 5), dtype=np.uint8)


class ResourcePatchUnavailable(Exception):
    """资源补丁流程需要人工确认，结束本局并保留已确认结果。"""


@dataclass(frozen=True)
class ResourcePatch:
    page: str
    action: Optional[Tuple[int, int]] = None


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


@lru_cache(maxsize=None)
def _text_strokes(name):
    with Image.open(templates_dir() / (name + '.png')) as template:
        return _bright_strokes(template)


def _visible_prompt_over_artwork(image):
    # 局部去掉宽于文字笔画的亮区，保留闪烁提示的形状。
    strokes = _bright_strokes(image.crop((570, 570, 710, 623)))
    return _text_position(strokes, 'title_prompt', .82) is not None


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


def _text_position(strokes, name, threshold):
    template = _text_strokes(name)
    scores = cv2.matchTemplate(strokes, template, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    if score >= threshold:
        return (x + template.shape[1] // 2, y + template.shape[0] // 2)
    return None


def detect_resource_patch(image):
    if image is None or image.size != (1280, 720):
        return None
    header = _bright_strokes(image.crop((500, 105, 780, 197)))
    if _text_position(header, 'patch_title', .86) is not None:
        cancel = _bright_strokes(image.crop((425, 500, 587, 588)))
        proceed = _bright_strokes(image.crop((691, 500, 855, 588)))
        action = _text_position(proceed, 'patch_proceed', .86)
        if action is not None and _text_position(cancel, 'patch_cancel', .86) is not None:
            return ResourcePatch('patch_confirm', (691 + action[0], 500 + action[1]))
        return ResourcePatch('patch_wait')

    # 进度条在开始提示出现后还会残留，识别下载和安装文字即可。
    status = _bright_strokes(image.crop((505, 589, 775, 640)))
    if _text_position(status, 'patch_downloading', .82) is not None:
        return ResourcePatch('patch_download')
    if _text_position(status, 'patch_applying', .82) is not None:
        return ResourcePatch('patch_install')
    return None
