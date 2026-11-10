"""刷取阶段与操作耗时：内存聚合，结束时写一次，不控制设备。"""
from collections import Counter
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
import json
import time

_current = ContextVar("e7_run_timing", default=None)


class Metric:
    def __init__(self):
        self.count = self.errors = 0
        self.total = self.own = self.maximum = 0.0
        self.minimum = None

    def add(self, elapsed, own=None, failed=False):
        self.count += 1
        self.errors += int(failed)
        self.total += elapsed
        self.own += elapsed if own is None else own
        self.minimum = elapsed if self.minimum is None else min(self.minimum, elapsed)
        self.maximum = max(self.maximum, elapsed)

    def as_dict(self):
        return {"calls": self.count, "interrupted_calls": self.errors,
                "total_seconds": round(self.total, 6), "self_seconds": round(self.own, 6),
                "mean_seconds": round(self.total / self.count, 6) if self.count else 0,
                "min_seconds": round(self.minimum or 0, 6), "max_seconds": round(self.maximum, 6)}


def _add(table, name, elapsed, own, failed):
    table.setdefault(name, Metric()).add(elapsed, own, failed)


def _values(table):
    return {key: value.as_dict() for key, value in sorted(table.items())}


def _stats(stats):
    return {"refreshes": stats.refreshes, "purchases": sum(stats.found.values()),
            "diamonds": stats.spent_diamond, "gold": stats.spent_gold}


class RunTiming:
    def __init__(self, clock=None):
        self.clock = clock or time.perf_counter
        self.started = self.ended = None
        self.started_at = self.ended_at = None
        self.stages, self.operations, self.groups = {}, {}, {}
        self.stacks = {"stages": [], "operations": []}
        self.events = Counter()
        self.mode = "ordinary"
        self.round = None

    @contextmanager
    def active(self):
        if self.started is not None:
            self.__init__(self.clock)
        self.started = self.clock()
        self.started_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
        token = _current.set(self)
        try:
            yield self
        finally:
            self.ended = self.clock()
            self.ended_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
            _current.reset(token)

    @contextmanager
    def span(self, category, name, flatten=False):
        stack = self.stacks[category]
        # 同名递归只记外层；启动/恢复保留完整导航耗时，不混入正常刷取阶段。
        if any(frame["flatten"] or frame["name"] == name for frame in stack):
            yield
            return
        frame = {"name": name, "flatten": flatten, "children": 0.0}
        target = self.round
        if category == "stages":
            if name == "recovery":
                self.events["recovery_segments"] += 1
                if target is not None:
                    target["recovered"] = True
            if target is not None and name in ("purchase", "reference"):
                target[name + "_attempts"] += 1
        stack.append(frame)
        started, failed = self.clock(), False
        try:
            yield
        except BaseException:
            failed = True
            raise
        finally:
            elapsed = max(0.0, self.clock() - started)
            own = max(0.0, elapsed - frame["children"])
            stack.pop()
            if stack:
                stack[-1]["children"] += elapsed
            _add(getattr(self, category), name, elapsed, own, failed)
            if target is not None:
                _add(target[category], name, elapsed, own, failed)

    def set_mode(self, mode):
        self.mode = mode
        if self.round is not None:
            self.round["modes"].add(mode)

    def event(self, name):
        if _current.get() is self:
            self.events[name] += 1

    def begin_round(self, stats, initial=False):
        if self.round is not None:
            raise RuntimeError("Previous timing round is still open")
        self.round = {"initial": initial, "started": self.clock(), "before": _stats(stats),
                      "modes": {self.mode}, "recovered": False, "purchase_attempts": 0,
                      "reference_attempts": 0, "stages": {}, "operations": {}}

    def end_round(self, stats, scanned=False):
        row = self.round
        if row is None:
            return
        self.round = None
        elapsed = max(0.0, self.clock() - row["started"])
        delta = {key: value - row["before"][key] for key, value in _stats(stats).items()}
        mode = next(iter(row["modes"])) if len(row["modes"]) == 1 else "mixed"
        valid = delta["refreshes"] == (0 if row["initial"] else 1)
        outcome = "incomplete" if not scanned else "completed" if valid else "unconfirmed"
        if outcome == "completed" and row["recovered"]:
            outcome = "recovered"
        activity = ("with_reference" if row["reference_attempts"] else
                    "with_purchase" if row["purchase_attempts"] else "without_purchase")
        kind = "initial" if row["initial"] else "refresh"
        key = "/".join((kind, mode, outcome, activity))
        group = self.groups.setdefault(key, {"duration": Metric(), "stages": {}, "operations": {},
            "refreshes": 0, "purchases": 0, "diamonds": 0, "gold": 0,
            "purchase_attempts": 0, "reference_attempts": 0})
        group["duration"].add(elapsed)
        for name, value in delta.items():
            group[name] += value
        for name in ("purchase_attempts", "reference_attempts"):
            group[name] += row[name]
        for category in ("stages", "operations"):
            for name, value in row[category].items():
                dest = group[category].setdefault(name, Metric())
                dest.count += value.count
                dest.errors += value.errors
                dest.total += value.total
                dest.own += value.own
                dest.maximum = max(dest.maximum, value.maximum)
                dest.minimum = value.minimum if dest.minimum is None else min(dest.minimum, value.minimum)

    def report(self):
        wall = max(0.0, (self.ended if self.ended is not None else self.clock()) - self.started)
        groups = {}
        for key, value in sorted(self.groups.items()):
            groups[key] = {name: (_values(item) if name in ("stages", "operations") else
                                  item.as_dict() if name == "duration" else item)
                           for name, item in value.items()}
            groups[key]["unclassified_seconds"] = round(max(0.0,
                value["duration"].total - sum(v.own for v in value["stages"].values())), 6)
            for category in ("stages", "operations"):
                for name, item in value[category].items():
                    groups[key][category][name]["per_round_self_seconds"] = round(
                        item.own / value["duration"].count, 6)
        return {"schema_version": 1, "wall_seconds": round(wall, 6),
                "started_at": self.started_at, "ended_at": self.ended_at,
                "unclassified_seconds": round(max(0.0, wall - sum(v.own for v in self.stages.values())), 6),
                "stages": _values(self.stages), "operations": _values(self.operations),
                "round_groups": groups, "events": dict(self.events),
                "definitions": {
                    "scope": "核心 run() 至设备收尾；不含 GUI/命令行在创建核心前的模拟器启动、连接及结算窗口停留。",
                    "round": "刷新入口调用前至该批商品完整扫描结束；初始列表单列，失败和未完成轮次单列。",
                    "views": "stages 与 operations 是两种观察角度，不能互相相加；各视图内部用 self_seconds 排除嵌套重复。",
                    "activity": "with_purchase 表示进入购买流程，含未成功尝试；确认产出另见 purchases。友情点数参照另列。",
                    "interrupted_calls": "调用因异常、停止或 Ctrl+C 被打断的次数。",
                    "recovery": "启动导航单列；含恢复或模式切换的轮次不进入单一模式的正常均值。恢复调用次数按导航、结果核对、重新开启等计时段计算。",
                    "capture": "capture 包含取图及核心帧准备；识别缓存命中也计入调用次数。"}}

    def summary(self):
        parts = []
        for mode, title in (("fast", "快速刷取"), ("ordinary", "普通刷取")):
            for activity, label in (("without_purchase", "无购买"), ("with_purchase", "有购买流程")):
                group = self.groups.get("refresh/%s/completed/%s" % (mode, activity))
                if group:
                    metric = group["duration"]
                    parts.append("%s%s %d 轮，平均 %.2f 秒" % (title, label, metric.count, metric.total / metric.count))
        if not parts:
            parts.append("本局无可用于正常速度对比的完整轮次")
        if self.events["recovery_segments"]:
            recovery = self.stages["recovery"]
            parts.append("恢复共 %.2f 秒" % recovery.total)
        return "[耗时] " + "；".join(parts)

    def write(self, destination, **metadata):
        report = dict(self.report(), **metadata)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(".tmp")
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(destination)


def stage(name, flatten=False):
    timing = _current.get()
    return timing.span("stages", name, flatten) if timing is not None else nullcontext()


def measured(category, name, when=None, flatten=False):
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            timing = _current.get()
            if timing is None or (when is not None and not when(*args, **kwargs)):
                return function(*args, **kwargs)
            with timing.span(category, name, flatten):
                return function(*args, **kwargs)
        return wrapped
    return decorate
