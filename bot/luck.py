# -*- coding: utf-8 -*-
"""运势百分位：同刷数的独立二项分布，低于实际结果的概率＋同分概率的一半。

综合指标 T = (B-.04n)/sqrt(.0384n+1) + (M-.01n)/sqrt(.0099n+1)。
等价排序指标 B+w(n)M，w(n)=sqrt((.0384n+1)/(.0099n+1))。
＋1 缓冲短局的稀有产出；按同刷数的理论分布重新排名，保留百分位含义。
单项也使用二项分布。数值从众数向两侧递推，忽略的尾部质量低于 2e-14；
缓存分布与百分位，避免界面每 120ms 重算。仅使用标准库。
九档称号/边界保持不变；25 刷前不评级，25~49 刷提示样本较少。
"""
import math
from functools import lru_cache

P_BK, P_MD = 0.04, 0.01
_TAIL_EPS = 1e-14

# (百分位下限, 档位名, 颜色) —— 从欧到非降序
TIERS = [
    (98, "超级大欧皇", "#D97706"),
    (85, "！？欧欧？！", "#F59E0B"),
    (72, "欧", "#C8901A"),
    (60, "小欧", "#9AA23A"),
    (40, "平", "#7C8494"),
    (28, "小非", "#7FA3C4"),
    (15, "非", "#5B8DC9"),
    (2, "！？非非？！", "#3B6FD4"),
    (0, "超级大非酋", "#6D28D9"),
]

GATE_LOW = "25刷启用评价"   # n < 25
GATE_MID = "样本较少"       # 25 <= n < 50


def _tier(pct):
    for lo, name, color in TIERS:
        if pct >= lo:
            return name, color
    return TIERS[-1][1], TIERS[-1][2]


def _gate(n, pct):
    """返回 (门槛小字, 是否允许显示评级)。n<25 一律不评价 (2026-09-21 用户定稿:
    取消早期提前解锁, 25 抽前不显示任何评价)。"""
    if n < 25:
        return GATE_LOW, False
    if n < 50:
        return GATE_MID, True
    return "", True


@lru_cache(maxsize=8)
def _binomial_distribution(n, p):
    """返回 (支持集起点, PMF, CDF)，从众数递推以避免 exp(-np) 下溢。

    众数处的相对质量取 1，归一化后即为二项 PMF。向外递推的比例递减，
    用几何级数上界限制每侧未计算尾部，而非遍历全部 n+1 个结果。
    """
    if n < 0 or not 0 <= p <= 1:
        raise ValueError("n must be nonnegative and p must be between 0 and 1")
    if n == 0 or p == 0:
        return 0, (1.0,), (1.0,)
    if p == 1:
        return n, (1.0,), (1.0,)
    mode = min(n, int((n + 1) * p))
    left, right = [1.0], []
    k, term = mode, 1.0
    while k > 0:
        term *= k * (1 - p) / ((n - k + 1) * p)
        k -= 1
        left.append(term)
        ratio = k * (1 - p) / ((n - k + 1) * p)
        if ratio < 1 and term * ratio / (1 - ratio) <= _TAIL_EPS:
            break
    start = k
    k, term = mode, 1.0
    while k < n:
        term *= (n - k) * p / ((k + 1) * (1 - p))
        k += 1
        right.append(term)
        ratio = (n - k) * p / ((k + 1) * (1 - p))
        if ratio < 1 and term * ratio / (1 - ratio) <= _TAIL_EPS:
            break
    weights = left[::-1] + right
    total = math.fsum(weights)
    pmf = tuple(weight / total for weight in weights)
    cdf, running = [], 0.0
    for probability in pmf:
        running += probability
        cdf.append(min(1.0, running))
    cdf[-1] = 1.0
    return start, pmf, tuple(cdf)


def _cdf(start, cdf, k):
    index = k - start
    if index < 0:
        return 0.0
    if index >= len(cdf):
        return 1.0
    return cdf[index]


@lru_cache(maxsize=128)
def _mid_pct_single(n, hits, p):
    """单项二项分布的中点百分位 (0~100)。"""
    start, _, cdf = _binomial_distribution(n, p)
    s = int(round(hits))
    return (_cdf(start, cdf, s - 1) + _cdf(start, cdf, s)) * 50.0


def _medal_weight(n):
    return math.sqrt((n * P_BK * (1 - P_BK) + 1) /
                     (n * P_MD * (1 - P_MD) + 1))


@lru_cache(maxsize=256)
def _mid_pct_weighted(n, hits_bk, hits_md):
    """B+w(n)M 的真实中点百分位；同分仅加一半质量。"""
    start_b, _, cdf_b = _binomial_distribution(n, P_BK)
    start_m, pmf_m, _ = _binomial_distribution(n, P_MD)
    weight = _medal_weight(n)
    lo, hi = [], []
    for index, pm in enumerate(pmf_m):
        m = start_m + index
        # 先作奖牌整数差，避免两个大加权总数相减损失精度。
        boundary = hits_bk + weight * (hits_md - m)
        nearest = round(boundary)
        if abs(boundary - nearest) <= max(1e-12, 8 * math.ulp(boundary)):
            lower, upper = nearest - 1, nearest
        else:
            lower = upper = math.floor(boundary)
        lo.append(pm * _cdf(start_b, cdf_b, lower))
        hi.append(pm * _cdf(start_b, cdf_b, upper))
    return max(0.0, min(100.0, (math.fsum(lo) + math.fsum(hi)) * 50.0))


def _pack(n, pct, pts, expect, z):
    gate, show = _gate(n, pct)
    tier, color = _tier(pct)
    return {"gate": gate, "rated": show, "pct": pct, "tier": tier,
            "color": color, "points": pts, "expect": expect, "z": z}


def luck(n, hits_bk, hits_md):
    """综合百分位。hits_* 单位 = 抽 (bot found 字典的组数)。"""
    bk, md = int(round(hits_bk)), int(round(hits_md))
    weight = _medal_weight(n)
    pts = bk + weight * md
    expect = n * (P_BK + weight * P_MD)
    z = (pts - expect) / math.sqrt(n * P_BK * (1 - P_BK) + 1)
    return _pack(n, _mid_pct_weighted(n, bk, md), pts, expect, z)


def luck_single(n, hits, p):
    """单项评级 —— 结算面板分开算用。p=0.04 书签 / 0.01 奖牌。"""
    var = n * p * (1 - p)
    z = (hits - n * p) / math.sqrt(var) if var > 0 else 0.0
    return _pack(n, _mid_pct_single(n, hits, p), float(hits), n * p, z)


def fmt_pct(pct):
    """显示用百分位: 夹在 1~99, 整数。"""
    return "%d%%" % max(1, min(99, int(round(pct))))
