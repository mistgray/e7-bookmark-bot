"""历史展示口径：单局保留当时评价，近期曲线按各局结束时的最近 N 刷计算。"""
import json

from .luck import luck, luck_single, P_BK, P_MD
from .items import FRIEND_TARGET, FRIEND_AMOUNT


def _stored_stats(record):
    try:
        raw = json.loads(record.get("stats_json") or "{}")
        return raw if isinstance(raw, dict) else {}
    except (ValueError, TypeError):
        return {}


def friendship_points(record):
    """旧记录没有该项时视为零；调试参照次数不属于实际购买。"""
    found = _stored_stats(record).get("found", {})
    count = found.get(FRIEND_TARGET, 0) if isinstance(found, dict) else 0
    return count * FRIEND_AMOUNT if type(count) is int and count >= 0 else 0


def summarize(records, target=500, partial_counts=None):
    """总统计覆盖全部筛选记录；曲线最多取 300 个按时间排序的局。"""
    summary = dict(runs=len(records), refreshes=0, bookmarks=0, medals=0,
                   gold=0, diamonds=0, minutes=0.0, friendship=0)
    ordered = list(reversed(records))
    count = len(ordered)
    selected = {round(i * (count - 1) / 299) for i in range(300)} if count > 300 else set(range(count))
    trend = []
    for index, record in enumerate(ordered):
        for key in ("refreshes", "bookmarks", "medals", "gold", "diamonds", "minutes"):
            summary[key] += record[key]
        summary["friendship"] += friendship_points(record)
        if index in selected:
            single, _ = record_evaluation(record)
            recent = recent_result((ordered[i] for i in range(index, -1, -1)),
                                   target, partial_counts)
            trend.append({"id": record["id"], "started_at": record["started_at"], "mode": record["mode"],
                          "refreshes": record["refreshes"], "single": single["total"],
                          "recent": recent["evaluation"]["total"], "recent_sample": recent})
    summary["evaluation"] = evaluate(summary["refreshes"], summary["bookmarks"], summary["medals"])
    return summary, trend


def recent_result(records, target, partial_counts):
    """从新到旧跨局取最近 N 刷；无法精确拆分的边界局保留整局。"""
    n = bk = md = 0
    expanded = False
    for record in records:
        size = record["refreshes"]
        if size <= 0:
            continue
        take = min(size, target - n)
        if take < size:
            partial = partial_counts(record, size - take) if partial_counts is not None else None
            if partial is None:
                take, b, m = size, record["bookmarks"], record["medals"]
                expanded = True
            else:
                b, m = partial
        else:
            b, m = record["bookmarks"], record["medals"]
        n, bk, md = n + take, bk + b, md + m
        if n >= target:
            break
    return {"target": target, "refreshes": n, "bookmarks": bk, "medals": md,
            "expanded": expanded, "evaluation": evaluate(n, bk, md)}


def evaluate(refreshes, bookmarks, medals):
    return {"total": luck(refreshes, bookmarks, medals),
            "bookmarks": luck_single(refreshes, bookmarks, P_BK),
            "medals": luck_single(refreshes, medals, P_MD)}


def record_evaluation(record):
    """返回 (评价, 是否原始保存)，缺少评价的中断记录明确采用当前算法。"""
    try:
        saved = json.loads(record.get("evaluation_json") or "null")
        if isinstance(saved, dict) and all(
                isinstance(saved.get(key), dict) and
                all(field in saved[key] for field in ("rated", "tier", "pct", "color"))
                for key in ("total", "bookmarks", "medals")):
            return saved, True
    except (ValueError, TypeError):
        pass
    return evaluate(record["refreshes"], record["bookmarks"], record["medals"]), False


def record_stats(record):
    stats = _stored_stats(record)
    return {"refreshes": record["refreshes"],
            "found": {"mul_誓约书签": record["bookmarks"], "mul_神秘奖牌": record["medals"],
                      FRIEND_TARGET: friendship_points(record) // FRIEND_AMOUNT},
            "buy_friend": bool(stats.get("buy_friend", False)),
            "stop_cause": stats.get("stop_cause", ""),
            "spent_gold": record["gold"], "spent_diamond": record["diamonds"],
            "minutes": record["minutes"], "end_status": record["status"]}


def record_status(record):
    if record["status"] in ("completed", "stopped") and record.get("error"):
        return "待核实" if record["status"] == "stopped" else "数据保存异常"
    return {"completed": "完成", "stopped": "已停止", "failed": "失败",
            "interrupted": "异常中断"}.get(record["status"], record["status"])
