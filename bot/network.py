"""半透明网络提示的灰度特征；只识别，不发送输入。"""
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional, Tuple

import cv2
import numpy as np
from PIL import Image

from .paths import templates_dir


class NetworkRestart(Exception):
    """明确断线后须恢复游戏页面，并保留原操作结果。"""


class NetworkUnavailable(Exception):
    """已知网络提示持续无法处理，结束本局而不重复业务确认。"""


@dataclass(frozen=True)
class NetworkPrompt:
    kind: str
    action: Optional[Tuple[int, int]] = None


@lru_cache(maxsize=1)
def _coarse_templates():
    templates = {}
    for name in ('disconnect','network_retry_message','network_loading'):
        with Image.open(templates_dir() / (name+'.png')) as image:
            gray = np.asarray(image.convert('L'))
        templates[name] = cv2.resize(gray,(gray.shape[1]//2,gray.shape[0]//2),interpolation=cv2.INTER_AREA)
    return templates


def _possible_network_prompt(vision):
    # 缩小图仅用于低门槛排除普通帧；有候选后仍作原尺寸完整匹配。
    templates = _coarse_templates()
    region = np.asarray(vision.img.crop((100,200,1180,420)).convert('L'))
    small = cv2.resize(region,(540,110),interpolation=cv2.INTER_AREA)
    for name in ('disconnect','network_retry_message'):
        if float(cv2.matchTemplate(small,templates[name],cv2.TM_CCOEFF_NORMED).max()) >= .45:
            return True
    region = np.asarray(vision.img.crop((450,230,830,490)).convert('L'))
    small = cv2.resize(region,(190,130),interpolation=cv2.INTER_AREA)
    return float(cv2.matchTemplate(small,templates['network_loading'],cv2.TM_CCOEFF_NORMED).max()) >= .45


def detect_network_prompt(vision):
    if vision.img is None or vision.img.size != (1280, 720):
        return None
    if not _possible_network_prompt(vision):
        return None
    region = (100, 200, 1180, 420)
    server = vision.find_template('disconnect', region=region)
    message = server or vision.find_template('network_retry_message', region=region, thresh=.88)
    if message is not None:
        x, y = message
        action = vision.find_template('network_retry_action',
            region=(max(0, x - 200), y + 50, min(1280, x + 200), min(720, y + 230)), thresh=.88)
        if server is not None:
            # 保留旧提示兼容：明确的服务器断线提示可点击正文，不依赖新版底部文案。
            return NetworkPrompt('disconnect', action or server)
        return NetworkPrompt('retry_ready' if action is not None else 'retry_wait', action)
    if vision.find_template('network_loading', region=(450, 230, 830, 490), thresh=.88) is not None:
        return NetworkPrompt('loading')
    return None
