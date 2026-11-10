# -*- coding: utf-8 -*-
"""
vision.py —— 感知层: 多点比色 / 多点找色 / 区域搜索

对应原版懒人精灵的三类识别:
    cmp_  多点比色  → 判断"当前在哪个界面"
    mul_  多点找色  → 在区域内找目标物 (书签/奖牌/红装)
    模板匹配        → 商品颜色失配时补充识别，以及大厅、断线提示

所有识别都要求先截图, 再在内存里比对 —— 与原版"录屏→判断"的模型一致。
"""

import re
from pathlib import Path
from .timing import measured

# 解析 point_2026.lua
RE_MUL = re.compile(r'^\s*(mul_[^\s=]+)\s*=\s*\{\s*"([0-9A-Fa-f]{6})"\s*,\s*"([^"]*)"\s*\}')
RE_CMP = re.compile(r'^\s*(cmp_[^\s=]+)\s*=\s*"([0-9A-Fa-f|,\s]+)"')
RE_OCR = re.compile(r'^\s*(ocr_[^\s=]+)\s*=\s*\{\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\}')
RE_XY = re.compile(r'^\s*([^\s={"][^\s=]*)\s*=\s*\{\s*(-?\d+)\s*,\s*(-?\d+)\s*\}')
RE_REGION = re.compile(r'^\s*([^\s={"][^\s=]*)\s*=\s*\{\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(-?\d+)\s*\}')
RE_INT = re.compile(r'^\s*([^\s={"][^\s=]*)\s*=\s*(-?\d+)\s*,?\s*$')


def rgb(hexstr):
    return int(hexstr[0:2], 16), int(hexstr[2:4], 16), int(hexstr[4:6], 16)


def load_points(path):
    """解析坐标字典, 返回 dict: cmp/mul/ocr/xy/region/int 五类。"""
    out = {"cmp": {}, "mul": {}, "ocr": {}, "xy": {}, "region": {}, "int": {}}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.rstrip()
        if not line or line.lstrip().startswith("--"):
            continue
        if "--" in line:
            line = line.split("--", 1)[0].rstrip()
        if not line:
            continue
        m = RE_MUL.match(line)
        if m:
            out["mul"][m.group(1)] = _parse_mul(m.group(2), m.group(3))
            continue
        m = RE_CMP.match(line)
        if m:
            pts = []
            for seg in m.group(2).split(","):
                seg = seg.strip()
                if not seg:
                    continue
                a = seg.split("|")
                if len(a) == 3:
                    try:
                        pts.append((int(a[0]), int(a[1]), a[2].upper()))
                    except ValueError:
                        pts = []
                        break
            if pts:
                out["cmp"][m.group(1)] = pts
            continue
        m = RE_OCR.match(line)
        if m:
            out["ocr"][m.group(1)] = tuple(int(m.group(i)) for i in range(2, 6))
            continue
        m = RE_REGION.match(line)
        if m:
            out["region"][m.group(1)] = tuple(int(m.group(i)) for i in range(2, 6))
            continue
        m = RE_XY.match(line)
        if m:
            out["xy"][m.group(1)] = (int(m.group(2)), int(m.group(3)))
            continue
        m = RE_INT.match(line)
        if m:
            out["int"][m.group(1)] = int(m.group(2))
    return out


def _parse_mul(first, rest):
    """mul_ 偏移串: 每 3 段一组 (dx, dy, RRGGBB), 首色为 (0,0) 锚点。"""
    toks = rest.split("|")
    pts = [(0, 0, first.upper())]
    for i in range(0, len(toks) - 2, 3):
        try:
            dx, dy, c = int(toks[i]), int(toks[i + 1]), toks[i + 2]
        except ValueError:
            break
        if not re.fullmatch(r"[0-9A-Fa-f]{6}", c):
            break
        pts.append((dx, dy, c.upper()))
    return pts


class Vision:
    """在一帧画面上做识别。每帧只截一次, 可复用多次查询。"""

    def __init__(self, points, tol=14, log=print):
        self.p = points
        self.tol = tol
        self.log = log
        self.clear_frame()

    # -------------------------------------------------- 帧管理

    def clear_frame(self):
        """作废当前帧和由它计算的区域缓存。"""
        self.img = None
        self.w = 0
        self.h = 0
        self._rgb_regions = {}

    def set_frame(self, pil_image):
        self.clear_frame()
        self.img = pil_image
        self.w, self.h = pil_image.size
        return self

    def _rgb_region(self, region):
        """先裁剪再转换，同一帧的同一区域只转换一次。"""
        import numpy as np
        key = tuple(region)
        if key not in self._rgb_regions:
            x1, y1, x2, y2 = key
            if 0 <= x1 <= x2 <= self.w and 0 <= y1 <= y2 <= self.h:
                image = self.img.crop(key)
                pixels = np.asarray(image, dtype=np.int16)
            else:
                # 越界、负索引仍沿用原来的 NumPy 切片含义。
                pixels = np.asarray(self.img, dtype=np.int16)[y1:y2, x1:x2]
            self._rgb_regions[key] = pixels
        return self._rgb_regions[key]

    def _px(self, x, y):
        if 0 <= x < self.w and 0 <= y < self.h:
            return self.img.getpixel((x, y))
        return None

    # -------------------------------------------------- 多点比色 cmp_

    @measured("operations", "recognition.anchors")
    def cmp(self, name, tol=None):
        """多点比色。全部点在容差内返回第一个点的坐标, 否则 None。"""
        plist = self.p["cmp"].get(name)
        if not plist or self.img is None:
            return None
        t = self.tol if tol is None else tol
        for (x, y, hexc) in plist:
            got = self._px(x, y)
            if got is None:
                return None
            exp = rgb(hexc)
            if max(abs(got[i] - exp[i]) for i in range(3)) > t:
                return None
        return (plist[0][0], plist[0][1])

    def any_cmp(self, names, tol=None):
        """依次尝试多个 cmp_, 返回第一个命中的名字。"""
        for n in names:
            if self.cmp(n, tol):
                return n
        return None

    # -------------------------------------------------- 多点找色 mul_

    @measured("operations", "recognition.color")
    def find(self, name, region=None, tol=None):
        """
        多点找色。返回 (x, y) 或 None。
        region = (x1,y1,x2,y2), 缺省全屏。
        实现与懒人精灵 findMultiColor 等价:
          1) 在区域内找与首色匹配的锚点
          2) 锚点命中后校验所有偏移点
        """
        spec = self.p["mul"].get(name)
        if not spec or self.img is None:
            return None
        t = self.tol if tol is None else tol
        x1, y1, x2, y2 = region or (0, 0, self.w, self.h)
        anchor = rgb(spec[0][2])
        offsets = spec[1:]

        import numpy as np
        sub = self._rgb_region((x1, y1, x2, y2))
        diff = (abs(sub[:, :, 0] - anchor[0]) +
                abs(sub[:, :, 1] - anchor[1]) +
                abs(sub[:, :, 2] - anchor[2]))
        # 先粗筛: 三通道总和阈值, 再逐点精校 (大幅提速)
        cand = np.argwhere(diff <= t * 3)
        for (cy, cx) in cand[::2]:                      # 每2像素采样, 足够
            ax, ay = x1 + int(cx), y1 + int(cy)
            ok = True
            for (dx, dy, hexc) in offsets:
                got = self._px(ax + dx, ay + dy)
                if got is None:
                    ok = False
                    break
                e = rgb(hexc)
                if max(abs(got[i] - e[i]) for i in range(3)) > t:
                    ok = False
                    break
            if ok:
                return (ax, ay)
        return None

    def find_any(self, names, region=None, tol=None):
        """按优先级找多个目标物, 返回 (名字, (x,y)) 或 None。"""
        for n in names:
            pos = self.find(n, region, tol)
            if pos:
                return (n, pos)
        return None

    @measured("operations", "recognition.color")
    def find_all(self, name, region=None, tol=None, gap=40):
        """
        找出区域内该目标物的**所有**实例。
        返回 [(x,y), ...], 按 y 排序。用于一屏内出现多个目标物的情形。
        """
        spec = self.p["mul"].get(name)
        if not spec or self.img is None:
            return []
        t = self.tol if tol is None else tol
        x1, y1, x2, y2 = region or (0, 0, self.w, self.h)
        anchor = rgb(spec[0][2])
        offsets = spec[1:]

        import numpy as np
        sub = self._rgb_region((x1, y1, x2, y2))
        diff = (abs(sub[:, :, 0] - anchor[0]) +
                abs(sub[:, :, 1] - anchor[1]) +
                abs(sub[:, :, 2] - anchor[2]))
        cand = np.argwhere(diff <= t * 3)
        hits = []
        for (cy, cx) in cand:
            ax, ay = x1 + int(cx), y1 + int(cy)
            if any(abs(ax - hx) < gap and abs(ay - hy) < gap for hx, hy in hits):
                continue                      # 已有邻近命中, 去重
            ok = True
            for (dx, dy, hexc) in offsets:
                got = self._px(ax + dx, ay + dy)
                if got is None:
                    ok = False
                    break
                e = rgb(hexc)
                if max(abs(got[i] - e[i]) for i in range(3)) > t:
                    ok = False
                    break
            if ok:
                hits.append((ax, ay))
        hits.sort(key=lambda p: p[1])
        return hits

    # -------------------------------------------------- 模板匹配 img_

    # 模板阈值: 由全帧得分分布实测得出 (正例最低分与负例最高分的中点偏保守)
    TEMPLATE_THR = {"bookmark": 0.80, "medal": 0.70, "friend": 0.90, "lobby": 0.75,
                    "disconnect": 0.75}
    _tpl_cache = {}

    @measured("operations", "recognition.template")
    def find_template(self, name, region=None, thresh=None, exclude=(), exclude_gap=45):
        """
        cv2 灰度模板匹配 (TM_CCOEFF_NORMED)，用于补充颜色失配。
        返回模板中心 (x,y) 或 None。cv2 未安装时返回 None (调用方须有 color 兜底)。
        模板文件: bot/templates/<name>.png
        exclude 中的位置按中心坐标排除；横纵差均小于 exclude_gap 时跳过。
        """
        try:
            import cv2
        except ImportError:
            return None
        if self.img is None:
            return None
        import numpy as np
        from .paths import templates_dir
        tpath = templates_dir() / (name + ".png")
        if not tpath.exists():
            return None
        if name not in self._tpl_cache:
            # cv2.imread 不支持中文路径, 用 fromfile+imdecode 代替
            data = np.fromfile(str(tpath), dtype=np.uint8)
            tpl = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
            if tpl is None:
                return None
            self._tpl_cache[name] = tpl
        tpl = self._tpl_cache[name]
        th, tw = tpl.shape[:2]
        x1, y1, x2, y2 = region or (0, 0, self.w, self.h)
        sub = np.asarray(self.img.crop((x1, y1, x2, y2)).convert("L"))
        res = cv2.matchTemplate(sub, tpl, cv2.TM_CCOEFF_NORMED)
        for px, py in exclude:
            # 得分图记录模板左上角，已尝试位置记录屏幕中的图标中心。
            cx, cy = px - x1 - tw // 2, py - y1 - th // 2
            left, right = max(0, cx - exclude_gap + 1), min(res.shape[1], cx + exclude_gap)
            top, bottom = max(0, cy - exclude_gap + 1), min(res.shape[0], cy + exclude_gap)
            if left < right and top < bottom:
                res[top:bottom, left:right] = -np.inf
        _, mv, _, ml = cv2.minMaxLoc(res)
        t = self.TEMPLATE_THR.get(name, 0.85) if thresh is None else thresh
        if np.isfinite(mv) and mv >= t:
            return (x1 + int(ml[0]) + tw // 2, y1 + int(ml[1]) + th // 2)
        return None

    # -------------------------------------------------- 单点取色 (售罄检测等)

    def color_at(self, x, y):
        got = self._px(x, y)
        return None if got is None else (got[0], got[1], got[2])

    def near(self, x, y, hexstr, tol=None):
        got = self._px(x, y)
        if got is None:
            return False
        e = rgb(hexstr)
        t = self.tol if tol is None else tol
        return max(abs(got[i] - e[i]) for i in range(3)) <= t
