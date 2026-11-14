"""购买结果的同排证据；不发送输入，不读取金币或天空石余额。"""
import cv2
import numpy as np

from .fast_vision import load_assets, ncc
from .timing import measured


class PurchaseEvidence:
    @measured("operations", "recognition.purchase")
    def __init__(self, image, button):
        self.center = int(button[1])
        if image is None or image.size != (1280, 720) or not 85 <= self.center <= 710:
            raise ValueError("购买前没有可核对的商品画面或行位置")
        self.assets = load_assets()
        initial_badge = np.asarray(image.crop((1084, self.center - 36, 1116,
                                               self.center + 5)).convert('L'))
        zero = ncc(initial_badge, self.assets.count_zero)
        one = ncc(initial_badge, self.assets.count_one)
        if zero > .95 and zero - one > .15:
            raise ValueError("购买前选中的商品已售罄")
        self.icon = np.asarray(image.crop((563, self.center - 69, 637,
                                         self.center - 9)).convert('L')).copy()
        self.icon_edges = cv2.Sobel(self.icon, cv2.CV_32F, 1, 0)
        self.last_frame = None
        self.since = None
        self.samples = 0
        self.source = None

    @measured("operations", "recognition.purchase")
    def observe(self, image, now, source=None):
        if source != self.source:
            self.last_frame = None
            self.since = None
            self.samples = 0
            self.source = source
        if image is None:
            self.last_frame = None
            self.since = None
            self.samples = 0
            return False
        if image is self.last_frame:
            return False
        self.last_frame = image
        if image.size != (1280, 720):
            self.since = None
            self.samples = 0
            return False
        center = self.center
        badge = np.asarray(image.crop((1084, center - 36, 1116, center + 5)).convert('L'))
        zero, one = ncc(badge, self.assets.count_zero), ncc(badge, self.assets.count_one)
        icon = np.asarray(image.crop((557, center - 75, 643, center - 3)).convert('L'))
        # 售罄会改变图标颜色；灰度相关不足时补查边缘结构，不放宽到其他商品。
        same_item = (ncc(icon, self.icon) >= .90 or
                     ncc(cv2.Sobel(icon, cv2.CV_32F, 1, 0), self.icon_edges) >= .85)
        sold = zero > .95 and zero - one > .15
        if not (same_item and sold):
            self.since = None
            self.samples = 0
            return False
        if self.since is None:
            self.since = now
        self.samples += 1
        return self.samples >= 2 and now - self.since >= .12
