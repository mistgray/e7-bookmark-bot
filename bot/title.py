"""点击开始界面的局部特征；不使用角色背景或中央标题。"""
from dataclasses import dataclass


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


def detect_title(vision):
    if vision.img is None or vision.img.size != (1280, 720):
        return TitleFeatures()
    return TitleFeatures(
        age=vision.find_template('title_age', region=(0,0,180,190), thresh=.90) is not None,
        control=vision.find_template('title_control', region=(1090,630,1165,705), thresh=.88) is not None,
        prompt=vision.find_template('title_prompt', region=(510,540,770,640), thresh=.88) is not None,
    )
