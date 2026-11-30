# -*- coding: utf-8 -*-
"""
bot.py —— 「刷书签」主循环 (状态机)

流程:
    回大厅 → 进秘密商店 → [扫描当前屏找目标物 → 购买 → 下滑 → 再扫描]
    → 回顶部 → 刷新(-3天空石) → 循环

稳定性机制 (§3.8 清单 P0 全部实现 + 2026-09-14 用户实测反馈修复):
    - 点击后状态确认 (绝不盲点)
    - 售罄识别 (按钮绿/暗)
    - 界面指纹判定 (cmp_ 锚点)
    - 弹窗清扫层 (幂等, 与业务流程解耦)
    - 大厅入场动画稳定等待 (实测: 回大厅后立即点商店会无效)
    - 滑动走左侧死区通道 + 快滑 (慢滑会被识别为点击, 误触商品)
    - 滑动生效校验 (前后指纹对比, 未生效自动重试)
    - 列表稳定检测 (刷新动画结束后才开始扫描, 防扫到中间态漏检)
    - 全局看门狗 (常规恢复超时 → 强制重启游戏兜底)
    - 未知界面保护 (截图存档, 不乱点)
    - 坐标抖动 + 间隔随机化 (device 层)
"""

import json
import random
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import numpy as np

from .device import Device, rand_sleep, GAME_PKG
from .vision import Vision, load_points, rgb
from . import paths
from .records import APP_VERSION, now, save_incident
from .fast_shop import FastShop, FastFlowError
from .purchase import PurchaseEvidence
from .timing import RunTiming, measured, stage as timing_stage
from .waiting import ResponseWait
from .network import detect_network_prompt, NetworkRestart, NetworkUnavailable
from .title import detect_resource_patch, detect_title, ResourcePatchUnavailable
from .diagnostics import Diagnostics, IncidentSnapshot
from .items import FRIEND_TARGET, FRIEND_AMOUNT, FRIEND_PRICE


class BotStopped(BaseException):
    """用户请求停止 (UI 停止按钮 / Ctrl+C 统一走协作式停止标志)。
    继承 BaseException: run() 内层的 except Exception 不会拦截它
    (与 KeyboardInterrupt 同机制), 保证能穿透到 run() 顶层正常结算。"""


class SkystoneShortage(BotStopped):
    """游戏显示购买天空石弹窗，结束刷取而不进入页面恢复。"""


SKYSTONE_SHORTAGE_MESSAGE = "天空石不足，已停止刷取。"


class ScanIncomplete(Exception):
    """当前列表扫描未完成，须恢复位置后重扫。"""

# 默认目标；友情点数在明确开启购买选项后加入。
TARGETS_ALL = ["mul_神秘奖牌", "mul_誓约书签"]
# 模板匹配名映射 (img_ 模板在 bot/templates/, 对亮度变化免疫, 作为 color 的兜底)
TARGET_TEMPLATE = {"mul_誓约书签": "bookmark", "mul_神秘奖牌": "medal", FRIEND_TARGET: "friend"}
# 友情点数参照物: 高频出现, 只用于验证流程 (点击购买→取消), 不真买
REF_TEMPLATE = "friend"

SHOP_MARKS = ["cmp_国服一般商店", "cmp_国服神秘商店立即更新"]
BUY_POPUP = "cmp_国服神秘商店购买1"
BUY_CANCEL = "cmp_国服神秘商店取消"
REFRESH_POPUP = "cmp_国服神秘商店购买确认"
ANNOUNCE = "cmp_公告界面"
HEALTH = "cmp_健康忠告"
DAILY_SIGNIN = "cmp_每日签到"
COLLAB_SIGNIN = "cmp_联动签到"
NETWORK_PAGES = ('disconnect', 'network_retry', 'network_wait', 'network_loading')
PATCH_PAGES = ('patch_confirm', 'patch_wait', 'patch_download', 'patch_install')
PAGE_LABELS = {
    'signin': '每日签到', 'announce': '公告', 'shop': '秘密商店', 'lobby': '大厅',
    'health': '健康游戏忠告', 'startup': '游戏启动画面', 'white': '白屏或白色过渡画面',
    'title': '点击开始界面',
    'title_wait': '开始界面特征尚未完整，等待轻触提示',
    'patch_confirm': '更新补丁确认窗口', 'patch_wait': '等待补丁窗口按钮显示完整',
    'patch_download': '正在下载游戏资源', 'patch_install': '正在安装游戏补丁',
    'black': '黑色空画面，等待有效画面',
    'disconnect': '服务器连接中断提示', 'network_retry': '可点击的网络重试提示',
    'network_wait': '网络重连倒计时或等待提示', 'network_loading': '网络加载画面',
    'unknown': '尚未识别的界面', 'capture_failed': '尚未取得有效画面',
}
# 断线提示不用 cmp: 半透明混色导致文字色随背景变化 (用户指出), 改用模板 disconnect

# 已知弹窗 → 关闭方式 (弹窗清扫层用, 幂等)
KNOWN_POPUPS = [
    (BUY_POPUP, "商店_购买弹窗_取消"),
    (REFRESH_POPUP, "商店_刷新弹窗_取消"),
]


class PurchaseUnconfirmed(Exception):
    """已经尝试付款但结果不明确；结束本局，不能进入普通重扫后重新付款。"""


class Stats:
    def __init__(self):
        self.refreshes = 0
        self.found = {"mul_神秘奖牌": 0, "mul_誓约书签": 0}
        self.buy_friend = False
        self.spent_gold = 0
        self.spent_diamond = 0
        self.stop_cause = ""
        self.ref_count = 0          # 友情点数参照验证次数 (购买→取消)
        self.ref_rows = []          # 每次出现的排位记录
        self.t0 = time.time()

    def as_dict(self):
        return {"refreshes": self.refreshes,
                "found": self.found,
                "buy_friend": self.buy_friend,
                "spent_gold": self.spent_gold,
                "spent_diamond": self.spent_diamond,
                "stop_cause": self.stop_cause,
                "ref_count": self.ref_count,
                "ref_rows": self.ref_rows,
                "minutes": round((time.time() - self.t0) / 60, 1)}


class BookmarkBot:
    def __init__(self, device, points_path, cfg=None, log=print, on_game_up=None):
        self.dev = device
        self.log = log
        self.on_game_up = on_game_up or (lambda: None)   # 游戏确认到前台时回调 (GUI 点亮状态)
        self.on_run_ready = None
        self._game_up_notified = False
        self.p = load_points(points_path)
        # tol=16: 与 39 帧交叉验证矩阵一致 (tol=14 会漏检真实书签)
        self.v = Vision(self.p, tol=16, log=log)
        self.cfg = {
            "max_refresh": 200,          # 刷新次数上限 (也是用户的停止手段)
            "targets": TARGETS_ALL,
            "save_dir": None,
            "soft_recover_deadline": 120,
            "ref_enabled": False,        # 调试-计数友情点数 (购买→取消), 默认关
            "buy_friend": False,
            "fast_mode": True,
            "result_timeout": 30,       # 结果观察上限，不是固定等待时间
        }
        if cfg:
            self.cfg.update(cfg)
        self.cfg["targets"] = [t for t in self.cfg["targets"] if t != FRIEND_TARGET]
        if self.cfg["buy_friend"]:
            self.cfg["targets"].append(FRIEND_TARGET)
            # 真实购买优先，避免调试开窗取消干扰同一商品。
            self.cfg["ref_enabled"] = False
        self.stats = Stats()
        self.stats.buy_friend = bool(self.cfg["buy_friend"])
        self.session = self.cfg.get("session")
        self._save_dir = Path(self.cfg["save_dir"] or (
            self.session.diagnostic_dir if self.session else paths.data_dir() / "diagnostics" / "adhoc"))
        self.cfg["save_dir"] = str(self._save_dir)
        self._save_dir.mkdir(parents=True, exist_ok=True)
        self.end_status = "failed"
        self.end_reason = ""
        self._previous_frame = (None, None)
        self._frame_at = None
        self._frame_source = None
        self._capture_seconds = 0.
        self._last_action = None
        self._diagnostic_paths = {}
        self._diagnostics = Diagnostics(self._write_diagnostic)
        self._last_region = None          # 列表区域灰度图 (滑动/刷新检测用)
        self._scroll_offset = 0          # 当前列表滚动像素量 (排位推算用)
        self._refresh_fails = 0          # 连续刷新未生效计数
        self._stop = self.dev.stop_event if self.dev.stop_event is not None else threading.Event()
        # GUI 在设备启动前就建立停止标志; 构造 bot 时必须沿用, 不能丢掉已发出的停止请求。
        self.dev.stop_event = self._stop  # 注入设备层: 启动游戏等长等待也可被打断
        self._fast = None
        self._pending_refresh = None
        self._pending_purchase = None
        self._watch_skystone_prompt = False
        self._fast_resume_pending = False
        self._fast_blocked = False
        self._fast_failures = 0
        self._fast_resumed_at = None
        self._network_frame = None
        self._network_cached = None
        self._network_kind = None
        self._network_retry_latched = False
        self._network_latched_kind = None
        self._network_retries = 0
        self._network_restarts = 0
        self._network_elapsed = 0.
        self._nav_pages = {}
        self._title_frame = None
        self._title_cached = None
        self.timings = RunTiming()

    def _network_prompt(self):
        image = self.v.img
        if image is None:
            return None
        if image is not self._network_frame:
            self._network_frame = image
            self._network_cached = detect_network_prompt(self.v)
        if self._network_cached is None and self._network_retry_latched:
            if self.shop_ready() or self.in_lobby() or self._on_health_notice() or self._on_announcement():
                self._network_retry_latched = False
        return self._network_cached

    def _reset_network_recovery(self):
        self._network_retries = 0
        self._network_restarts = 0
        self._network_retry_latched = False

    def _network_step(self, wait=None, recovering=False):
        """只处理当前新图中的明确提示；倒计时、加载期间不点击。"""
        prompt = self._network_prompt()
        if prompt is None:
            self._network_kind = None
            return False
        if prompt.kind != self._network_kind:
            self._network_kind = prompt.kind
            if prompt.kind == 'loading':
                self.log("[network] 游戏正在加载或重连，等待响应")
            elif prompt.kind == 'retry_wait':
                self.log("[network] 尚未识别到可点击重试提示，继续等待网络重连")
        if prompt.kind in ('loading', 'retry_wait'):
            self._network_retry_latched = False
            if prompt.kind == 'retry_wait' and wait is not None:
                wait.network_countdown()
            return True
        if self._network_retry_latched and prompt.kind == self._network_latched_kind:
            return True
        if prompt.kind == 'retry_ready' and self._network_retries >= 3:
            raise NetworkUnavailable("连续三次网络重试仍未恢复，停止本局并保留已确认统计")
        if prompt.kind == 'disconnect' and not recovering and self._network_restarts >= 3:
            raise NetworkUnavailable("服务器连接反复中断，停止本局并保留已确认统计")
        self._check_stop()
        self._network_retry_latched = True
        self._network_latched_kind = prompt.kind
        self._last_action = {"point": "网络重试" if prompt.kind == 'retry_ready' else "服务器重连",
                             "position": prompt.action, "at": now()}
        sent = self.dev.tap(*prompt.action, jitter=0)
        self._previous_frame = (self.v.img, self._frame_at)
        self.v.clear_frame()
        self._last_region = None
        if not sent:
            self._check_stop()
            raise NetworkUnavailable("网络提示的点击未返回成功，停止本局并保留待核实操作")
        if prompt.kind == 'retry_ready':
            self._network_retries += 1
            self.log("[network] 已点击网络重试，继续核对原操作结果")
            if wait is not None:
                wait.network_retried()
            return True
        self.log("[network] 服务器连接已中断，重新连接游戏")
        if self._pending_purchase is not None:
            raise PurchaseUnconfirmed("购买后服务器连接中断，当前购买结果待核实；停止本局，不重复付款")
        if not recovering:
            self._network_restarts += 1
            raise NetworkRestart("服务器连接中断，转入游戏恢复流程")
        return True

    def _resolve_network(self, wait=None):
        """网络提示处理后重新截图；调用方只获得恢复后的画面。"""
        started = time.monotonic()
        handled = False
        try:
            while self._network_step(wait):
                handled = True
                if wait is None:
                    wait = ResponseWait(self.log, self.cfg['result_timeout'], "网络恢复结果")
                if not wait.waiting():
                    return False
                self._pause(.2)
                if not self.snap():
                    return False
            return self.v.img is not None
        finally:
            if handled:
                self._network_elapsed += time.monotonic() - started

    def _start_fast_mode(self, recovering=False):
        if (not self.cfg.get("fast_mode") or self._fast_blocked
                or not callable(getattr(self.dev, "start_fast_capture", None))):
            return False
        self._check_stop()
        try:
            fast = FastShop(self)
            if fast.activate(reconnect=recovering):
                self._fast = fast
                self.timings.set_mode("fast")
                if recovering:
                    self._fast_resumed_at = self.stats.refreshes
                    self.log("[ok] 商店与天空石数量已核对，快速刷取已重新开启")
                else:
                    self.log("[ok] 快速刷取已开启")
                return True
            self.log("[!] 快速刷取%s未成功，本局继续使用普通模式" % (
                "重新开启" if recovering else "开启"))
        except Exception as error:
            if isinstance(error, NetworkRestart):
                self._fast_resume_pending = True
                self._close_capture()
                raise
            if isinstance(error, NetworkUnavailable):
                raise
            self.log("[!] 快速刷取%s失败，本局使用普通模式: %s" % (
                "恢复" if recovering else "开启", error))
        self._close_capture()
        self._fast_blocked = True
        self._fast_resume_pending = False
        return False

    @measured("stages", "recovery", when=lambda self: self._fast_resume_pending
              and not self._fast_blocked and self._pending_refresh is None, flatten=True)
    def _resume_fast_mode(self):
        if not self._fast_resume_pending or self._fast_blocked or self._pending_refresh is not None:
            return
        self._check_stop()
        if self.v.img is None or not self.shop_ready():
            return
        self._fast_resume_pending = False
        self._start_fast_mode(recovering=True)

    def _close_capture(self):
        close = getattr(self.dev, "close", None)
        if callable(close):
            close()

    def _disable_fast_mode(self, reason):
        fast = self._fast
        # 流程失败与截图来源无关；先恢复界面，再以可用的新图重开快速流程。
        network_restart = isinstance(reason, NetworkRestart)
        retryable = network_restart or isinstance(reason, (FastFlowError, ScanIncomplete))
        if not network_restart:
            self._fast_failures += 1
        self._fast_resume_pending = retryable and not self._fast_blocked
        if not self._fast_resume_pending:
            self._fast_blocked = True
        self._close_capture()
        if fast is not None:
            # 界面可能正在重启，保留待核实结果，先交给完整恢复流程。
            fast.observe_refresh()
            if fast.pending is not None:
                self._pending_refresh = fast
        self._fast = None
        self.timings.set_mode("ordinary")
        self.timings.event("fast_fallbacks")
        # 失去快速到位判断后，当前帧可能还在下半屏或动画中。
        # 让 run() 先恢复并归顶，不能直接把它当作顶屏开始普通扫描。
        if self.v.img is not None:
            self._previous_frame = (self.v.img, self._frame_at)
        self.v.clear_frame()
        self._last_region = None
        if self._fast_resume_pending:
            self.log("[!] 快速刷取暂时中断，将先恢复游戏并重新扫描商品: %s" % reason)
        else:
            self.log("[!] 快速刷取已回退普通模式，本局不再自动开启: %s" % reason)
        if self._pending_refresh is not None:
            self.log("[refresh] 上一次刷新结果尚未确认，恢复游戏后将核对天空石数量")

    @measured("stages", "recovery", when=lambda self, *a, **kw: self._pending_refresh is not None, flatten=True)
    def _confirm_recovered_refresh(self, timeout=None):
        """回到商店后核实中断前的刷新，再恢复购买或发出新的刷新。"""
        tracker = self._pending_refresh
        if tracker is None:
            return True
        before = tracker.pending["before"] if tracker.pending is not None else None
        # 完整导航恢复完成后单独核对一次，不让启动耗时吃掉有效观察窗口。
        wait = ResponseWait(self.log, self.cfg["result_timeout"] if timeout is None else timeout,
                            "中断前的刷新结果")
        last_value = None
        capture_warning = False
        while wait.waiting():
            self._check_stop()
            if self.v.img is not None and not self._resolve_network(wait):
                continue
            if self.v.img is not None and self.shop_ready():
                tracker.observe_refresh()
                if tracker.pending is None:
                    self._pending_refresh = None
                    self.log("[refresh] 已确认中断前的刷新消耗 3 天空石，继续扫描本次商品")
                    return True
                last_value = tracker.reader.read(self.v.img)
            self._pause(.2)
            try:
                self.snap()
            except Exception as error:
                self.v.clear_frame()
                self._last_region = None
                if not capture_warning:
                    self.log("[!] 恢复后截图暂不可用，继续核对刷新结果: %s" % error)
                    capture_warning = True
        quantity = "未能读取" if last_value is None else str(last_value)
        self.end_reason = "游戏恢复后仍无法确认上一次刷新结果（天空石 %s → %s），停止本局并保留已确认统计" % (before, quantity)
        self.log("[!] " + self.end_reason)
        self.log("[!] 请检查游戏中的天空石余额和提示，确认是否因天空石不足而无法刷新。")
        return False

    def request_stop(self):
        """线程安全: 请求停止。各等待循环在检查点抛出 BotStopped,
        run() 捕获后正常结算 —— 不会在点击中途急停。"""
        self._stop.set()

    def _check_stop(self):
        if self._stop.is_set():
            raise BotStopped()

    def _pause(self, seconds):
        """导航等待期间也响应停止请求。"""
        if self._stop.wait(seconds):
            raise BotStopped()

    def _on_skystone_purchase_prompt(self):
        """半透明弹窗以标题和正文两处灰度文字匹配，排除普通刷新确认窗。"""
        return (self.v.img is not None and self.v.img.size == (1280, 720)
                and self.v.find_template("skystone_purchase_title",
                                         region=(546, 118, 734, 185), thresh=.90) is not None
                and self.v.find_template("skystone_purchase_prompt",
                                         region=(554, 204, 726, 281), thresh=.88) is not None)

    # ================================================================ 工具

    @measured("operations", "capture")
    def snap(self, name=None):
        if self.v.img is not None:
            self._previous_frame = (self.v.img, self._frame_at)
        # 先作废旧帧: 截图失败或抛出异常时, 后续不能沿用旧画面点击/判定。
        self.v.clear_frame()
        self._last_region = None
        self._frame_source = None
        started = time.monotonic()
        img = self.dev.screenshot()
        self._capture_seconds = time.monotonic() - started
        if img is None:
            self.timings.event("capture_failures")
            self._check_stop()
            self.log("[!] 截图失败, 已作废旧画面")
            return False
        self.timings.event("capture_native" if getattr(self.dev, "fast_capture_active", False)
                           else "capture_adb")
        self.v.set_frame(img)
        self._frame_source = ("native" if getattr(self.dev, "fast_capture_active", False) else "adb",
                              getattr(self.dev, "capture_generation", 0))
        self._frame_at = now()
        # 在刷新确认、记账或恢复操作读取新帧前识别此弹窗。
        if self._watch_skystone_prompt and self._on_skystone_purchase_prompt():
            raise SkystoneShortage()
        x1r, y1r, x2r, y2r = self.p["region"]["商店_找色搜索区"]
        self._last_region = np.asarray(
            img.crop((x1r, y1r, x2r, y2r)).convert("L"), dtype=np.int16)
        if name:
            img.save(self._save_dir / ("%s_%s.png" % (time.strftime("%H%M%S"), name)))
        return True

    def tap(self, key, jitter=None):
        pos = self.p["xy"].get(key)
        if not pos:
            self.log("[!] 未知点位: %s" % key)
            return False
        self._last_action = {"point": key, "position": pos, "at": now()}
        return self.dev.tap(pos[0], pos[1], jitter=jitter)

    def _diagnostic_snapshot(self, tag):
        # 暂存独立现场，不重新截图、连接或输入，也不沿用旧图作业务判断。
        frames = [("before", *self._previous_frame), ("observed", self.v.img, self._frame_at)]
        try:
            page = self.classify_page() if self.v.img is not None else "capture_failed"
        except Exception as error:
            page = "classification_failed"
            classification_error = str(error)
        else:
            classification_error = None
        context = {"page": page, "last_action": self._last_action,
                   "app_version": APP_VERSION, "end_reason": self.end_reason}
        if classification_error:
            context['classification_error'] = classification_error
        trace = traceback.format_exc()
        if not trace.startswith('NoneType: None'):
            context['traceback'] = trace
            error = sys.exc_info()[1]
            context['error_reason'] = str(getattr(error, 'reason', None) or error)
        if self.session:
            context['recent_logs'] = list(self.session.recent)
        tracker = self._pending_refresh or self._fast
        if tracker is not None and tracker.pending is not None:
            context["unconfirmed_refresh"] = dict(tracker.pending)
        purchase = self._pending_purchase
        if purchase is not None:
            context["unconfirmed_purchase"] = {key: purchase[key] for key in (
                "name", "button", "refresh_index", "confirmation_sent", "started_at") if key in purchase}
        return IncidentSnapshot(tag, now(), self.stats.as_dict(), frames, context)

    def _write_diagnostic(self, family, stats, frames, context, terminal):
        previous = self._diagnostic_paths.get(family)
        if self.session:
            destination = self.session.incident(family, stats, frames, context,
                                                update=True, terminal=terminal)
        else:
            if not terminal and previous is None and len(set(self._diagnostic_paths) - {'terminal'}) >= 3:
                return None
            destination = previous or self._save_dir / (
                datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-" + family)
            save_incident(destination, family, stats, frames, context)
        if destination:
            self._diagnostic_paths[family] = destination
            if previous is None:
                self.log("[!] %s: %s" % ("异常报告" if terminal else "重复异常报告", destination))
        return destination

    def save_anomaly(self, tag):
        try:
            self._diagnostics.note(self._diagnostic_snapshot(tag))
        except Exception as error:
            self.log("[!] 异常现场记录失败: %s" % error)
        self._persist_stats()

    def _diagnostic_recovered(self):
        try:
            self._diagnostics.recovered()
        except Exception as error:
            self.log("[!] 异常报告更新失败: %s" % error)
        return True

    def finish_diagnostics(self, status=None, reason=None):
        try:
            self._diagnostics.finish(self.end_status if status is None else status,
                self.end_reason if reason is None else reason,
                lambda:self._diagnostic_snapshot('run_failed'))
        except Exception as error:
            self.log("[!] 异常报告保存失败: %s" % error)

    @measured("operations", "recording")
    def _persist_stats(self, purchase=None):
        session = getattr(self, "session", None)
        if session:
            session.snapshot(self.stats.as_dict(), purchase)
        elif hasattr(self, "_save_dir"):
            destination = self._save_dir / "last_state.json"
            temporary = destination.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.stats.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(destination)

    def wait_for(self, check_fn, timeout=15, interval=(0.3, 0.5), desc=""):
        t0 = time.time()
        while time.time() - t0 < timeout:
            self._check_stop()
            if self.snap():
                if not self._resolve_network():
                    return False
                if check_fn(self.v):
                    return True
            rand_sleep(*interval)
        self.log("[!] 等待超时: %s" % desc)
        return False

    # ================================================================ 界面判定

    @measured("operations", "recognition.page")
    def _is_white_frame(self, img=None):
        """白屏判据: >55% 像素近白 (>200)。命中: 健康忠告页 / 白色加载页 / 白色闪屏。
        商店页大量深色背景, 远达不到该比例。"""
        im = img if img is not None else self.v.img
        if im is None:
            return False
        a = np.asarray(im.convert("L"), dtype=np.int16)
        return bool((a > 200).mean() > 0.55)

    def classify_page(self, img=None):
        """页面状态机 (2026-09-19): 把当前画面归入唯一页面类别。
        判定顺序即优先级 (前面的页面可能结构上像后面的):
          signin      每日签到 (遮挡大厅，优先按返回关闭)
          announce    公告窗 (含金tab+深窗体, 必须先于 white: 窗体四周可能偏亮)
          disconnect  服务器连接中断
          network_retry / network_wait / network_loading  可重试、倒计时及加载
          shop        无遮挡秘密商店 (标题与刷新锚点同时匹配，无购买/刷新候选弹窗)
          lobby       大厅
          patch_*     小更新确认及下载、安装状态 (优先于开始界面特征)
          health      健康忠告 (白屏黑字, 结构判定, 含淡入淡出中间态)
          white       其它白色画面 (白色加载页/白闪: 动作=等待)
          startup     Android 游戏启动图标 (等待启动引导)
          title       点击开始界面 (点击后观察，不发送返回)
          title_wait  只有部分开始特征 (等待提示完整，不点击)
          black       几乎纯黑的空画面 (等待新画面)
          unknown     未知 (动作=清扫/回大厅)
        每个页面的下一跳 (状态转移约定):
          health/white → announce → (点X) → lobby → shop
          disconnect   → health → announce → ...
          network_retry → 点击明确重试提示 → 原页面及原操作结果
          network_wait / network_loading → 不点击，继续观察
          signin       → (返回键) → lobby
        """
        if img is not None:
            self.v.set_frame(img)
        if self._on_daily_signin():
            return "signin"
        if self._on_announcement():
            return "announce"
        prompt = self._network_prompt()
        if prompt is not None:
            return {'disconnect':'disconnect', 'retry_ready':'network_retry',
                    'retry_wait':'network_wait', 'loading':'network_loading'}[prompt.kind]
        if self.shop_ready():
            return "shop"
        if self.in_lobby():
            return "lobby"
        patch = detect_resource_patch(self.v.img)
        if patch is not None:
            return patch.page
        if self._on_health_notice():
            return "health"
        if self._is_white_frame():
            return "white"
        if self._on_startup_screen():
            return "startup"
        features = self._title_features()
        if features.confirmed:
            return "title"
        if features.possible:
            return 'title_wait'
        if self._is_black_frame():
            return 'black'
        return "unknown"

    def _is_black_frame(self):
        if self.v.img is None:
            return False
        pixels = np.asarray(self.v.img.convert('L'))
        return bool((pixels <= 12).mean() > .995)

    def _title_features(self):
        image = self.v.img
        if image is None or image is not self._title_frame:
            self._title_frame = image
            self._title_cached = detect_title(self.v)
        return self._title_cached

    def _on_startup_screen(self):
        """当前国服启动图标及均匀暗底；不把普通未知页面当作启动。"""
        if self.v.img is None or self.v.img.size != (1280, 720):
            return False
        samples = [self.v.color_at(x, y) for x, y in
                   ((100,150), (1100,150), (100,600), (1100,600), (640,120))]
        values = [channel for color in samples for channel in color]
        if min(values) < 10 or max(values) > 110 or max(values) - min(values) > 12:
            return False
        return self.v.find_template('startup', region=(460,190,820,530), thresh=.90) is not None

    @measured("operations", "recognition.page")
    def in_shop(self):
        """商店场景候选 = 双判定点(tab+立即更新同时命中) 或 购买/刷新候选弹窗。
        - 弹窗会压暗背景遮蔽判定点 → 业务层保留候选匹配，导航完成由 shop_ready 确认
        - 双判定点防'未完全遮挡商店的界面'误判 (2026-09-14 装备列表教训)
        - 白屏防御 (2026-09-19): 锚点全是白色文字像素, 健康忠告/白色加载页会全部误命中;
          锚点已加暗色守卫点 (字典层), 此处再加整帧白屏比例防御双保险"""
        if self._on_daily_signin() or self._is_white_frame():
            return False
        if self.v.cmp("cmp_国服一般商店") is not None and \
           self.v.cmp("cmp_国服神秘商店立即更新") is not None:
            return True
        # 候选弹窗（通用按钮可能被其他窗口复用；导航完成另用 shop_ready）。
        return self.v.cmp(BUY_POPUP) is not None or \
               self.v.cmp(REFRESH_POPUP) is not None

    def shop_ready(self):
        """属于商店场景，且没有遮挡扫描的购买或刷新确认弹窗。"""
        return (self.in_shop() and self.v.cmp(BUY_POPUP) is None
                and self.v.cmp(REFRESH_POPUP) is None)

    def in_lobby(self):
        """大厅就绪: 菜单处于亮态且侧栏存在，排除半透明弹窗后的暗菜单。"""
        if self._on_daily_signin() or not self._menu_lit():
            return False
        return self.v.find_template("lobby", region=(0, 100, 110, 600)) is not None

    # ================================================================ 弹窗清扫层

    def _on_daily_signin(self):
        """普通、联动签到分别匹配标题和面板，共用返回键关闭流程。"""
        return (self.v.cmp(DAILY_SIGNIN) is not None or
                self.v.cmp(COLLAB_SIGNIN) is not None)

    def _close_daily_signin(self):
        """当前有效画面命中签到时按返回；返回 True 表示已处理本轮。
        关闭后等待动画并取新帧，不沿用签到背景判断大厅或继续补点。
        未命中或截图失败不发出返回键，导航循环会继续检测。"""
        self._check_stop()
        if not self._on_daily_signin():
            return False
        self._nav_input("检测到每日签到，尝试按返回关闭")
        self._pause(1.2)
        self.snap()
        return True

    def sweep_popups(self, max_rounds=3):
        """幂等清扫已知弹窗。与业务流程解耦, 任何恢复路径前都先跑一遍。
        注意: 弹窗有滑入动画 (半透明+偏移, 实测), 刚打开时 cmp 会失配,
        所以轮间要留 0.8s 让动画落定, 多轮重试。"""
        for _ in range(max_rounds):
            self._check_stop()
            if not self.snap():
                return
            if self._close_daily_signin():
                continue
            if self._close_support_notice():
                continue
            acted = False
            for mark, close_key in KNOWN_POPUPS:
                if self.v.cmp(mark):
                    self.log("[sweep] 关闭已知弹窗: %s" % mark)
                    self.tap(close_key)
                    rand_sleep(1.0, 1.8)
                    acted = True
            if acted:
                continue
            if _ < max_rounds - 1:
                time.sleep(0.8)     # 等可能的弹窗动画落定后再试下一轮
            else:
                return

    # ================================================================ 导航

    def _close_support_notice(self):
        """辅助英雄友情点数通知使用左下关闭，避免通用返回触发退出确认。"""
        self._check_stop()
        if self.v.cmp(BUY_POPUP) is not None or self.v.cmp(REFRESH_POPUP) is not None:
            return False  # 先由弹窗清扫取消前层确认窗口，不操作被遮挡的通知。
        if self.v.find_template('support_notice', region=(360,70,920,170), thresh=.88) is None:
            return False
        self._nav_input("检测到辅助英雄友情点数通知，尝试点击左下角关闭", '通用通知_关闭')
        self._pause(.6)
        self.snap()
        return True

    def _menu_lit(self):
        """菜单按钮'亮着'(可点开): 蓝方块亮度检测。
        亮态 #4487EB(B=235) / 暗态 #1D355A(B=90), 用 B>=180 + B-R>80 判定。
        采样点避开按钮左上角 (可能叠红点); 不用模板匹配 —— 按钮背景随界面变化。"""
        pts = [(1230, 35), (1235, 45), (1247, 35), (1240, 45)]
        lit = 0
        for x, y in pts:
            c = self.v.color_at(x, y)
            if c is not None and c[2] >= 180 and c[2] > c[0] + 80:
                lit += 1
        return lit >= 3

    def _frame_gray(self):
        """当前帧整幅灰度图 (用于界面变化检测)。"""
        return np.asarray(self.v.img.convert("L"), dtype=np.int16)

    def _nav_page(self, stage):
        """只在导航状态变化时记录；每张新图仍完整判定。"""
        page = self.classify_page() if self.v.img is not None else 'capture_failed'
        if self._nav_pages.get(stage) != page:
            self._nav_pages[stage] = page
            self.log("[nav] %s：%s" % (stage, PAGE_LABELS[page]))
        return page

    def _nav_input(self, message, key=None, *, position=None):
        """记录导航意图和最近动作，输入后作废旧帧；结果由后续新图确认。"""
        self._check_stop()
        if self.v.img is None:
            return False
        if position is None and key is not None:
            position = self.p['xy'][key]
        self.log("[nav] " + message)
        self._last_action = {'point': key or '系统返回', 'position': position,
                             'purpose': message, 'at': now()}
        sent = self.dev.back() if position is None else self.dev.tap(*position, jitter=0)
        self._previous_frame = (self.v.img, self._frame_at)
        self.v.clear_frame()
        self._last_region = None
        if not sent:
            self._check_stop()
            self.log("[nav] 操作指令未返回成功，重新截图核对页面")
        return sent

    def _return_state(self):
        """返回过程每次取图后的统一分流，None 才允许通用返回动作。"""
        page = self._nav_page('返回大厅')
        if page == 'unknown' and self._close_support_notice():
            return 'wait'
        if page == 'capture_failed':
            return 'wait'
        if page == 'signin':
            self._close_daily_signin()
            return 'wait'
        if page in NETWORK_PAGES:
            self._network_step(recovering=True)
            self._pause(.2)
            return 'wait'
        if page in ('white', 'black'):
            self._pause(1.0)
            return 'wait'
        if page in ('announce', 'health', 'startup', 'title', 'title_wait') + PATCH_PAGES:
            self.log("[nav] 转入游戏启动与公告恢复流程")
            return 'recover'
        if page == 'lobby':
            self.log("[nav] 已到达大厅，等待入场动画结束")
            self._pause(4.0)
            return True
        if page == 'shop':
            self.log("[nav] 已到达秘密商店，准备扫描商品")
            return True
        return None

    def return_to_lobby(self, timeout=90):
        """
        循环尝试返回大厅。返回值:
            True    = 已回到大厅或商店 (调用方循环头会正确处理商店)
            "recover" = 途中出现启动/公告/健康忠告 → 交还调用方走启动恢复
            False   = 界面静止且动作无效 (真正失败)
        核心原则 (用户定义):
        - 每次动作后**等界面过渡完成**再判定, 加载中绝不判失败
        - back 后若菜单亮起且仍不在大厅/商店 → **继续用菜单返回**, 不判失败
        - 失败仅当: 超时, 或连续两轮画面完全静止 (动作无效)
        """
        deadline = time.time() + timeout
        self._nav_pages.pop('返回大厅', None)
        self.log("[nav] 开始恢复大厅或秘密商店")
        stuck = 0
        fallback_clicks = 0
        while time.time() < deadline:
            self._check_stop()
            if not self.snap():
                self._pause(0.6)
                continue
            result = self._return_state()
            if result == 'wait':
                continue
            if result is not None:
                return result
            pre = self._frame_gray()
            if self._menu_lit():
                self._nav_input("菜单可用，尝试打开右上角菜单", '菜单按钮')
                self._pause(0.8)
                if not self.snap():
                    continue
                result = self._return_state()
                if result == 'wait':
                    continue
                if result is not None:
                    return result
                self._nav_input("尝试通过菜单中的酒馆按钮返回大厅", '菜单_回大厅')
                action = "菜单返回"
            else:
                self._nav_input("当前没有可用菜单，尝试按系统返回")
                action = "系统返回"
            # --- 等界面过渡完成: 出现变化后, 再等静止 (加载中不判失败) ---
            t0 = time.time()
            changed = False
            diverted = False
            while time.time() - t0 < 8:
                self._check_stop()
                self._pause(0.6)
                if not self.snap():
                    continue
                result = self._return_state()
                if result == 'wait':
                    diverted = True
                    break
                if result is not None:
                    return result
                if self._mad(pre, self._frame_gray()) > 5:
                    changed = True
                    break
            if diverted or self.v.img is None:
                continue
            # 界面未变化 → 静止确认 (再等 2s 复测一次)
            if not changed:
                self._pause(2.0)
                if not self.snap():
                    continue
                result = self._return_state()
                if result == 'wait':
                    continue
                if result is not None:
                    return result
                if self._mad(pre, self._frame_gray()) < 3:
                    # 明确状态已优先分流；未知静止窗口保留有限左下角后备。
                    if fallback_clicks < 3:
                        fallback_clicks += 1
                        stuck = 0
                        self._nav_input("画面仍未变化，尝试点击左下角关闭未知窗口，第 %d/3 次" %
                                        fallback_clicks, '商店_立即更新')
                        self._pause(4.0)
                        continue
                    stuck += 1
                    if stuck >= 2:
                        self.log("[nav] 界面静止且动作无效, 返回大厅失败 (%s×%d)" %
                                 (action, stuck))
                        self.save_anomaly("return_lobby_fail")
                        return False
                    continue
            stuck = 0
        self.log("[nav] 返回大厅超时 (%ds)" % timeout)
        self.save_anomaly("return_lobby_timeout")
        return False

    def enter_shop(self):
        """
        大厅 → 左侧栏 秘密商店。
        实测 (2026-09-14 用户反馈): 从其它页面回大厅后, 第一次点商店几乎必失败;
        用户验证有效的方法是"在大厅再回大厅一次, 第二次尝试才进得去"。
        所以: 每次失败后都走一遍 return_to_lobby (已在大厅时它只是快速重放入场)。
        进入点/唤出点都是小按钮 → 点击不带抖动, 防止随机偏移点空。
        """
        for attempt in range(4):
            self._check_stop()
            if not self.in_lobby():
                self.log("[nav] 当前不在大厅, 先回大厅 ...")
                if self.return_to_lobby() is not True:
                    return False
            self.log("[nav] 进入秘密商店 (第%d次)" % (attempt + 1))
            self.tap("大厅_唤出UI空白", jitter=0)    # 确保大厅 UI 可交互
            self._pause(0.8)
            self.tap("大厅_秘密商店", jitter=0)
            # 快速补点 v2 (2026-09-19 用户反馈: 小概率首次进店失败, 疑补点太密/太早):
            #   1) 1.2s 宽限期 —— 转场动画启动前画面确实纹丝不动, 太早对比必然误判被吞
            #   2) 仅当 classify_page 仍是 lobby 才补点 (页面已变 = 点击生效, 绝不再点,
            #      否则第二发会打进正在打开的商店/转场里)
            #   3) 最多补 2 次, 间隔 1.5s
            t_click = time.time()
            retaps = 0
            while time.time() - t_click < 6.0 and retaps < 2:
                self._pause(0.5)
                if not self.snap():
                    continue
                if self.in_shop():
                    break
                if (time.time() - t_click > 1.2 + retaps * 1.5
                        and self.classify_page() == "lobby"):
                    self.log("[nav] 进入商店未生效, 重新点击 (第%d次)" % (retaps + 1))
                    self.tap("大厅_秘密商店", jitter=0)
                    retaps += 1
            if self.wait_for(lambda v: self.in_shop(), timeout=12, desc="商店页"):
                self.log("[nav] 已进入秘密商店")
                return True
            if attempt >= 1:
                # 连续失败留证据 (原因未知的进店失败需要画面分析)
                self.save_anomaly("enter_shop_fail%d" % (attempt + 1))
            self.return_to_lobby()
        self.save_anomaly("enter_shop_fail")
        return False

    # ================================================================ 公告恢复

    def _on_announcement(self):
        """掉线/游戏重启后的全屏公告界面。"""
        return self.v.cmp(ANNOUNCE) is not None

    def _on_health_notice(self):
        """健康忠告 (白屏黑字, 以及淡入/淡出的全灰中间态)。
        特征: 整幅画面四角+上中均为亮色, 且标题区存在'深字浅底'强对比。
        纯 cmp 锚点在淡入淡出中间态会失配 (背景文字同步变灰, 2026-09-14 实测),
        故用结构判定。公告界面四角也是亮色, 但调用方保证公告分支先于本判定。"""
        if self.v.img is None:
            return False
        a = np.asarray(self.v.img.convert("L"), dtype=np.int16)
        h, w = a.shape
        corners = (a[50, 50], a[50, w - 50], a[h - 50, 50], a[h - 50, w - 50], a[40, w // 2])
        if min(corners) < 140:
            return False
        patch = a[175:245, 520:720]      # 标题『健康游戏忠告』
        return (int(patch.max()) - int(patch.min()) >= 40
                and patch.min() <= 110 and patch.max() >= 150)

    def _on_disconnect_hint(self):
        """
        连接失败提示: 半透明暗带上的『与服务器的连接已中断』。
        文字被半透明带与背景混色, 显示色随掉线时所在界面变化 (用户指出) ——
        固定色值 cmp 必然漏检, 必须用灰度模板匹配 (TM_CCOEFF_NORMED 对
        亮度线性调制免疫, 实测调暗/调亮/抬底后得分 0.993~1.000)。
        """
        prompt = self._network_prompt()
        return prompt is not None and prompt.kind == 'disconnect'

    def _click_through_disconnect(self):
        """明确的网络提示优先处理，导航阶段继续按后续页面推进。"""
        return self._network_step(recovering=True)

    def _wait_announcement(self, timeout=60):
        """健康忠告后等待公告界面出现 (掉线时序: 忠告 → 加载 → 公告)。
        已知启动、忠告、白屏只等待；未知静止页面保留有限期限内的左下补点。
        超时保存已观测现场。"""
        t0 = time.time()
        last_click = time.time()
        prev = None                       # 首帧后才有灰度图可比
        logged = False
        self._nav_pages.pop('等待公告', None)
        while time.time() - t0 < timeout:
            self._check_stop()
            if not self.snap():
                prev = None
                self._pause(1.0)
                continue
            page = self._nav_page('等待公告')
            if page in ('disconnect', 'network_retry', 'network_wait', 'network_loading'):
                self._network_step(recovering=True)
                self._pause(.2)
                continue
            if page in ('signin', 'title', 'title_wait') + PATCH_PAGES:
                return True             # 交给进入大厅阶段按页面处理，不执行未知补点
            if page == "announce":
                if not logged:
                    self.log("[announce] 公告界面已出现 (等待 %.1fs)" % (time.time() - t0))
                    logged = True
                return True
            if page in ("shop", "lobby"):
                # 盲等逃生 (2026-09-19): 画面已走到大厅/商店 (游戏自动续连/用户手点),
                # 继续等公告只会空转到超时 —— 交还调用方按实际页面处理
                self.log("[announce] 等待期间已到%s，按当前页面继续" % PAGE_LABELS[page])
                return True
            if page in ('health', 'startup', 'white', 'black'):
                prev = None
                self._pause(1.0)
                continue
            # 未知标题或推进页面: 画面静止超 5s → 补点 (左下位置与 _tap_until_lobby 同源,
            # 画面中心会误触礼包弹窗 —— 2026-09-14 用户实测)
            cur = self._frame_gray()
            if prev is not None and self._mad(prev, cur) < 2 and time.time() - last_click > 5:
                self._nav_input("等待公告时未知画面无变化，尝试点击左下角继续", '商店_立即更新')
                last_click = time.time()
            prev = cur
            self._pause(1.0)
        self.log("[announce] 等待公告界面超时 (%ds), 保存异常截图" % timeout)
        self.save_anomaly("wait_announcement_timeout")
        return False

    def _wait_resource_patch(self, page, timeout=300):
        """补丁期间只处理明确确认和网络提示，等新画面恢复后交回启动流程。"""
        deadline = time.monotonic() + timeout
        next_click = 0.
        attempts = 0
        ready_streak = 0
        self._nav_pages.pop('游戏补丁', None)
        while time.monotonic() < deadline:
            self._check_stop()
            if page == 'patch_confirm' and time.monotonic() >= next_click:
                if attempts >= 2:
                    raise ResourcePatchUnavailable("游戏补丁仍未开始，请在 MuMu 中检查更新窗口。")
                patch = detect_resource_patch(self.v.img)
                if patch is not None and patch.action is not None:
                    self._nav_input("检测到游戏补丁，点击「进行」", '补丁_进行', position=patch.action)
                    attempts += 1
                    next_click = time.monotonic() + 3
            elif page in NETWORK_PAGES:
                self._network_step(recovering=True)

            if page in ('title', 'announce', 'health', 'startup', 'signin', 'lobby', 'shop'):
                ready_streak += 1
                if ready_streak >= 2:
                    self.log("[boot] 已离开补丁界面，继续游戏启动流程")
                    return
            else:
                ready_streak = 0
            self._pause(.35)
            self.snap()
            page = self._nav_page('游戏补丁')
        raise ResourcePatchUnavailable("等待游戏补丁超时，请在 MuMu 中检查更新是否完成。")

    def _tap_until_lobby(self, timeout=150):
        """开始提示就绪后点击；未知窗口用左下角，返回仅用于公告和签到。"""
        deadline = time.time() + timeout
        clicks = 0
        signin_returns = 0
        prompt_wait_logged = False
        start_attempts = 0
        last_start = None
        next_corner = 0.
        unknown_since = None
        self._nav_pages.pop('公告后恢复', None)
        while time.time() < deadline:
            self._check_stop()
            if not self.snap():
                unknown_since = None
                self._pause(1.0)
                continue
            page = self._nav_page('公告后恢复')
            current_time = time.monotonic()
            if page != 'unknown':
                unknown_since = None
            if page in PATCH_PAGES:
                self._wait_resource_patch(page)
                deadline = time.time() + timeout
                prompt_wait_logged = False
                start_attempts = 0
                last_start = None
                continue
            if page == 'signin':
                if self._close_daily_signin():
                    signin_returns += 1
                continue
            if page in NETWORK_PAGES:
                if page == 'disconnect':
                    prompt_wait_logged = False
                    start_attempts = 0
                    last_start = None
                self._network_step(recovering=True)
                self._pause(.2)
                continue
            if page in ('health', 'startup', 'white', 'black'):
                if page in ('health', 'startup'):
                    prompt_wait_logged = False
                    start_attempts = 0
                    last_start = None
                self._pause(1.0)
                continue
            if page == 'lobby':
                self.log("[announce] 已回到大厅；未知窗口左下点击 %d 次，签到返回 %d 次" % (clicks, signin_returns))
                return True
            if page == 'shop':
                self.log("[announce] 已回到秘密商店")
                return True
            if page in ('title', 'title_wait'):
                if page == 'title_wait' or not self._title_features().prompt:
                    if start_attempts == 0 and not prompt_wait_logged:
                        self.log("[nav] 等待开始界面和轻触画面开始提示就绪")
                        prompt_wait_logged = True
                    self._pause(.2)
                    continue
                # 标记闪烁不代表离开开始页；仅在已确认页面上重试开始，最多三次。
                if start_attempts < 3 and (last_start is None or current_time - last_start >= 2):
                    start_attempts += 1
                    self._nav_input("识别到开始界面，尝试点击开始，第 %d/3 次" % start_attempts,
                                    '开始界面_轻触开始')
                    last_start = time.monotonic()
                    if start_attempts == 3:
                        self.log("[nav] 已尝试开始三次，继续观察页面变化")
                self._pause(.2)
                continue
            if page == 'announce':
                prompt_wait_logged = False
                start_attempts = 0
                last_start = None
                # 关闭公告: 优先系统返回键 (X 位置随官方版本漂移, back 是系统级稳定手段
                # —— 2026-09-19 用户实测 back 可关公告; 失败再补点 X 兜底)
                self._nav_input("尝试按返回关闭公告")
                self._pause(2.0)
                if not self.snap():
                    continue
                if self._nav_page('公告后恢复') == 'announce':
                    self._nav_input("公告仍在，尝试点击公告关闭按钮", '公告_关闭')
                    self._pause(2.5)
                continue
            # 未知窗口沿用左下角；间隔中继续取图，不能到大厅后还继续点击。
            if unknown_since is None:
                unknown_since = current_time
            if current_time - unknown_since < 1 or current_time < next_corner:
                self._pause(.2)
                continue
            # (复用商店"立即更新"坐标; 画面中心会误触礼包弹窗 — 2026-09-14 用户实测)
            clicks += 1
            if clicks > 20:
                self.log("[announce] 已尝试点击左下角 20 次，仍未回到大厅，结束本次恢复")
                return False
            self._nav_input("尝试点击左下角推进游戏，第 %d/20 次" % clicks, '商店_立即更新')
            next_corner = time.monotonic() + 5
            unknown_since = None
            self._pause(.2)
        self.log("[announce] 恢复超时")
        return False

    @measured("stages", "recovery", flatten=True)
    def _restart_game(self):
        """最后兜底: 强制重启游戏。冷启动要 2~3 分钟, 且必然经过 健康忠告→公告→标题屏,
        必须走引导流程 (2026-09-19: 原实现直等菜单按钮可见, 会被公告页卡死 240s)。"""
        self.save_anomaly("restart_game")
        self.log("[boot] 恢复失败, 正在重启游戏 ...")
        self.dev.shell("am force-stop %s" % GAME_PKG, timeout=30)
        self._pause(random.uniform(2.0, 4.0))
        self.dev.launch_game()
        if not self._wait_game_boot(timeout=60):
            return False
        self._pause(random.uniform(1.0, 2.0))
        return True

    def _notify_game_up(self):
        """游戏确认到前台 (幂等, 只触发一次)。GUI 用它点亮游戏在线状态。"""
        if not self._game_up_notified:
            self._game_up_notified = True
            self.on_game_up()

    def _wait_game_boot(self, timeout=60):
        """冷启动/后台恢复引导 (2026-09-19): 游戏刚拉起时是闪屏→健康忠告→加载→公告→点X→大厅,
        等待阶段限时 timeout；启动图标和白屏只等待，不执行通用返回。
        一旦公告/忠告出现, 恢复阶段 (_tap_until_lobby) 不再受此限制。"""
        self._notify_game_up()
        t0 = time.time()
        seen_notice = False
        self._nav_pages.pop('启动引导', None)
        while time.time() - t0 < timeout:
            self._check_stop()
            if not self.snap():
                self._pause(0.5)
                continue
            page = self._nav_page('启动引导')
            if page in ('disconnect', 'network_retry', 'network_wait', 'network_loading'):
                self._network_step(recovering=True)
                self._pause(.2)
                continue
            if page == "shop":
                self._pause(0.6)            # 二次确认: 亮色画面偶发瞬时误命中
                if self.snap() and self.classify_page() == "shop":
                    self.log("[boot] 游戏恢复到商店页")
                    return True
                continue
            if page == "lobby":
                self.log("[boot] 已回到大厅")
                return True
            if page == "health":
                if not seen_notice:
                    seen_notice = True
                    self.log("[boot] 检测到健康游戏提示, 等待公告界面 ...")
                if self._wait_announcement(timeout=60):
                    break                   # 公告已出现 (或画面已自行推进) → 恢复阶段
                continue
            if page in ("announce", "signin", "title", "title_wait") + PATCH_PAGES:
                seen_notice = True
                break                       # 公告或签到出现 → 进入恢复阶段
            self._pause(0.5)                # white/unknown: 闪屏/加载中, 暂无可识别界面
        if not seen_notice:
            self.log("[boot] 引导等待超时 (%ds), 继续尝试恢复" % timeout)
            return False
        # 恢复阶段: 公告→点X→加载期补点→大厅 (不受等待阶段时限约束)
        if self._tap_until_lobby():
            self.log("[boot] 游戏启动引导已完成")
            return True
        return False

    def _prepare_shop(self):
        """清理商店弹窗、归顶，再用新帧确认可开始扫描。"""
        self._check_stop()
        if not self.in_shop():
            return False
        if not self.shop_ready():
            self.sweep_popups()
            if not self.shop_ready():
                return False
        self.scroll_up()
        return self.snap() and self.shop_ready()

    @measured("stages", "recovery", flatten=True)
    def ensure_ready(self):
        """确保游戏在跑、且停在秘密商店。所有异常最终都收敛到这里。
        两级恢复: 常规恢复 (限时) → 重启游戏兜底。"""
        self._check_stop()               # 入口检查: 停止请求先于启动时立即生效
        # 0) 游戏进程 + 冷启动引导
        boot_needed = False
        if not self.dev.wait_foreground(GAME_PKG, timeout=5):
            self._check_stop()            # 停止导致等待返回 False 时, 不再启动游戏
            self.log("[boot] 游戏未在前台, 启动 ...")
            if not self.dev.is_running():
                self.dev.launch()
                self._check_stop()
            self.dev.launch_game()
            self._check_stop()
            boot_needed = True
        else:
            self._notify_game_up()          # 游戏已在前台 → 点亮 GUI 状态
        if boot_needed:
            # 冷启动必经引导: 闪屏→忠告→公告→大厅 (已在商店/大厅则立即返回)。
            # 启动画面的白色文字会瞬时误命中 in_shop 判定点, 不能跳过引导。
            self._wait_game_boot(timeout=60)
            self._check_stop()
        self.snap()

        deadline = time.time() + self.cfg["soft_recover_deadline"]
        self._nav_pages.pop('恢复商店', None)
        fail_streak = 0
        while time.time() < deadline:
            self._check_stop()
            if self.v.img is None and not self.snap():
                self._pause(0.5)
                continue
            # 每次取得新帧先完整分流；启动与加载优先于未知页面清扫。
            page = self._nav_page('恢复商店')
            if page == "signin":
                self._close_daily_signin()
                continue
            if page in ('disconnect', 'network_retry', 'network_wait', 'network_loading'):
                self._network_step(recovering=True)
                self._pause(.2)
                self.snap()
                continue
            if page == 'startup':
                self.log("[boot] 游戏仍在启动，进入启动引导等待")
                self._wait_game_boot(timeout=60)
                self.snap()
                continue
            if page in PATCH_PAGES:
                self._wait_resource_patch(page)
                deadline = time.time() + self.cfg["soft_recover_deadline"]
                continue
            if page in ('announce', 'title', 'title_wait'):
                self.log("[boot] 检测到%s，继续进入大厅" % PAGE_LABELS[page])
                if self._tap_until_lobby() and self.enter_shop() and self._prepare_shop():
                    return self._diagnostic_recovered()
                continue
            if page == "health":
                # 健康忠告是掉线最早期, 公告随后才出现 —— 此时什么都不点, 只等
                self.log("[boot] 检测到健康游戏提示, 等待公告界面 ...")
                self._wait_announcement(30)
                continue
            if page in ('white', 'black'):
                self._pause(1.0)            # 白色加载页: 等待, 不做任何点击
                self.snap()
                continue
            if page == 'shop':
                if self._prepare_shop():
                    return self._diagnostic_recovered()
                continue
            # 4) 大厅 → 进商店
            if page == "lobby":
                if self.enter_shop() and self._prepare_shop():
                    return self._diagnostic_recovered()
                continue
            # 未知页面保留弹窗清扫与通用返回；清扫的新帧先交回完整分类。
            self.sweep_popups()
            if self.v.img is None or self._nav_page('恢复商店') != 'unknown':
                continue
            res = self.return_to_lobby()
            if res is True:
                continue            # 已回大厅/商店, 下轮循环进商店
            if res == "recover":
                continue            # 途中出现公告/忠告, 下轮走掉线恢复 (不计失败)
            fail_streak += 1
            if fail_streak >= 2:
                self.log("[boot] 连续恢复失败, 尝试重启游戏")
                break
            self._pause(random.uniform(1.0, 2.0))

        self.save_anomaly("soft_recover_timeout")
        self.log("[boot] 常规恢复未成功, 尝试重启游戏 (恢复时限 %ds)" % self.cfg["soft_recover_deadline"])
        if (self._restart_game() and self.return_to_lobby() is True
                and self.enter_shop() and self._prepare_shop()):
            return self._diagnostic_recovered()
        self.save_anomaly("ensure_ready_fail")
        return False

    # ================================================================ 核心动作

    @measured("operations", "recognition.button")
    def _locate_button(self, icon_y):
        """
        在图标 y 附近搜索绿色购买按钮带的实际位置。
        实测: 不同物品的图标质心→按钮偏移不同 (奖牌+48, 书签+63),
        固定偏移不可靠 —— 必须现场搜绿色按钮带。
        返回 (x, y) 或 None (找不到 = 售罄或该行无按钮)。
        """
        import numpy as np
        x1, x2 = 1062, 1250
        ya, yb = max(0, icon_y - 20), min(720, icon_y + 105)
        arr = np.asarray(self.v.img.crop((x1, ya, x2, yb)), dtype=np.int16)
        r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        green = (g > r + 20) & (g > b + 20) & (g > 55) & (g < 210)
        col = green.sum(axis=1)
        best, best_n = None, 0
        s = None
        for i, c in enumerate(col):
            if c > 25 and s is None:
                s = i
            elif c <= 25 and s is not None:
                if i - s > 14 and (i - s) > best_n:
                    best, best_n = (ya + s, ya + i), i - s
                s = None
        if s is not None and (len(col) - s) > 14 and (len(col) - s) > best_n:
            best = (ya + s, ya + len(col))
        if not best:
            return None
        return (1180, (best[0] + best[1]) // 2)

    def _button_available(self, bx, by):
        c = self.v.color_at(bx, by)
        if not c:
            return False
        return c[1] > 70 and c[1] > c[0] + 15

    @staticmethod
    def _mad(a, b):
        """两帧列表区域的平均绝对差 (Mean Absolute Difference)。
        实测: 同列表(含动画噪声) MAD <= 1.41, 异列表 >= 10.13 → 阈值取 5,
        远优于旧 8 段亮度指纹 (异列表撞车率 7%, 是偶发'刷新失败'的根源)。"""
        return float(np.abs(a - b).mean())

    def iter_targets(self, region=None, tried=()):
        """自检和刷取共用的检测：按目标优先级找色，失配时补充模板匹配。"""
        region = region or self.p["region"]["商店_找色搜索区"]
        for t in self.cfg["targets"]:
            self._check_stop()
            positions = [pos for pos in self.v.find_all(t, region=region, tol=20)
                         if not any(abs(pos[0] - a) < 45 and abs(pos[1] - b) < 45
                                    for a, b in tried)]
            if positions:
                for pos in positions:
                    yield (t, pos)
                continue
            # color 未命中 -> 模板兜底
            tname = TARGET_TEMPLATE.get(t)
            if tname:
                pos = self.v.find_template(tname, region=region, exclude=tried)
                if pos:
                    yield (t, pos)

    def _find_target(self, region, tried):
        return next(self.iter_targets(region, tried), None)

    # 顶屏状态下 4 排图标的中心 y (行距 145)
    ROW_CENTERS = (140, 285, 430, 575)

    def _row_label(self, y, offset=None):
        """由图标 y 推算列表排位。offset 非 0 表示列表处于下滑状态:
        列表共 6 个道具可见 4 个, 最大滚动量 = 2 排 → 下滑状态排数直接 +2 (用户方案)。"""
        if offset is None:
            offset = self._scroll_offset
        base = int(round((y - 140) / 145.0)) + 1     # 屏内位置 -> 第1~4排
        base = max(1, min(4, base))
        est = min(6, base + (2 if offset else 0))
        return "第%d排%s" % (est, "(下滑)" if offset else "")

    def scan_and_buy(self, frames=1):
        """
        扫描整个图标列 (y 80~715, 覆盖滚动状态), 发现目标物就买。
        滚动无关 + 按钮位置现场搜索。
        frames: 同一屏采几帧再放弃。主循环上下两屏均使用默认的单帧采样。
        """
        region = self.p["region"]["商店_找色搜索区"]
        bought = False
        tried = set()
        guard = 0
        while guard < 8:
            guard += 1
            self._check_stop()
            hit = None
            for fi in range(frames):
                if not self.snap():
                    raise ScanIncomplete("扫描截图失败")
                if not self._resolve_network():
                    raise ScanIncomplete("网络等待后尚未取得可扫描的画面")
                if not self.shop_ready():
                    raise ScanIncomplete("扫描时商店页面未就绪")
                hit = self._find_target(region, tried)
                if hit:
                    break
                if fi < frames - 1:
                    time.sleep(0.25)
            if not hit:
                # 主目标没有 -> 友情点数参照验证 (高频出现, 购买→取消, 不真买)
                # 默认关闭; 调试开关 ref_enabled 打开后才执行
                if not self.cfg.get("ref_enabled"):
                    return bought
                ref_pos = self.v.find_template(REF_TEMPLATE, region=region, exclude=tried)
                if ref_pos:
                    tried.add(ref_pos)
                    self._ref_validate(ref_pos)
                    continue
                return bought

            name, pos = hit
            btn = self._locate_button(pos[1])
            tried.add(pos)

            if not btn:
                self.log("    %s @%s 未找到可用的购买按钮, 跳过" % (name, pos))
                continue
            if not self._button_available(*btn):
                self.log("    %s @%s 已售罄 (按钮已变暗), 跳过" % (name, pos))
                continue

            self.log("★ %s %s → 按钮%s" % (name, self._row_label(pos[1]), btn))
            with timing_stage("purchase"):
                if self._buy(name, pos, btn, region):
                    bought = True
                    # 计数在 _buy 内完成 (曾在此处重复 +1, 导致一次购买计 2 组)
                    rand_sleep(0.2, 0.4)
        return bought

    @measured("stages", "reference")
    def _ref_validate(self, pos):
        """友情点数参照验证: 点击购买 → 弹窗出现 → 点取消 → 计数并报排位。
        全程不花金币, 用高频出现的友情点数验证整条识别-点击-弹窗链路。"""
        row = self._row_label(pos[1])
        if self.cfg.get("dry_run"):
            self.log("[ref] 友情点数 %s (dry-run 跳过点击)" % row)
            return
        btn = self._locate_button(pos[1])
        if not btn or not self._button_available(*btn):
            return
        self.dev.tap(*btn)
        if not self.wait_for(lambda v: v.cmp(BUY_POPUP) is not None,
                             timeout=8, desc="参照购买弹窗"):
            self.log("[ref] 友情点数 %s: 弹窗未出现 ✗" % row)
            return
        time.sleep(0.4)
        if not self.dev.tap(*self.p["xy"]["商店_购买弹窗_取消"]):
            self._check_stop()
            self.log("[ref] 友情点数 %s: 取消指令未完成，交回页面恢复" % row)
            return
        rand_sleep(0.3, 0.6)
        if not self.snap() or not self.shop_ready():
            self.log("[ref] 友情点数 %s: 取消后商店画面尚未确认，交回页面恢复" % row)
            return
        self.stats.ref_count += 1
        self.stats.ref_rows.append(row)
        self._persist_stats()
        self.log("[ref] 友情点数 %s → 购买→取消 ✓ (累计 %d)" %
                 (row, self.stats.ref_count))

    @measured("stages", "purchase")
    def _buy(self, name, icon_pos, button_pos, region):
        """只付款一次；新截图确认原商品行售罄后统一记账。"""
        if self._pending_purchase is not None:
            raise PurchaseUnconfirmed("上一次购买结果尚未确认，停止本局")
        if self.cfg.get("dry_run"):
            self.log("    [dry-run] 本应购买 %s @%s —— 已跳过" % (name, icon_pos))
            return False
        evidence = PurchaseEvidence(self.v.img, button_pos)
        if self._fast is not None and self._fast.purchase_context is not None:
            opened = self._fast.open_purchase(name, icon_pos, button_pos)
        else:
            self.dev.tap(*button_pos)
            opened = self.wait_for(lambda v: v.cmp(BUY_POPUP) is not None,
                                   timeout=8, desc="购买确认弹窗")
        if not opened:
            self.log("[!] 未能确认购买弹窗，跳过本次；请检查金币余额及游戏提示。")
            return False
        self._pause(0.4)
        self._check_stop()
        attempt = {"name": name, "button": tuple(button_pos), "evidence": evidence,
                   "refresh_index": self.stats.refreshes, "confirmation_sent": False,
                   "started_at": now()}
        self._pending_purchase = attempt
        wait = ResponseWait(self.log, self.cfg["result_timeout"], "购买结果")
        try:
            attempt["confirmation_sent"] = bool(self.dev.tap(*self.p["xy"]["商店_购买弹窗_确认"]))
        except Exception as error:
            self.log("[!] 购买确认指令未返回成功: %s" % error)
        if not attempt["confirmation_sent"]:
            self._check_stop()
            self.log("[!] 购买确认指令未返回成功，将只核对结果，不重复付款")
        self._pause(0.5)
        capture_warning = False
        while wait.waiting():
            self._check_stop()
            try:
                captured = self.snap()
            except Exception as error:
                self.v.clear_frame()
                self._last_region = None
                captured = False
                if not capture_warning:
                    self.log("[!] 购买后截图暂不可用，继续核对结果: %s" % error)
                    capture_warning = True
            if not captured:
                evidence.observe(None, time.monotonic())
                self._pause(.12)
                continue
            if self._network_prompt() is not None:
                evidence.observe(None, time.monotonic())
                if not self._resolve_network(wait):
                    continue
            if self._observe_purchase():
                return True
            self._pause(.12)
        label = name.removeprefix("mul_")
        self.log("[!] 请检查游戏中的金币余额和提示，确认是否因金币不足而无法购买。")
        raise PurchaseUnconfirmed("%s购买结果未确认，停止本局；本次暂未计入产出和金币消耗" % label)

    def _observe_purchase(self):
        """只核对有效缓存帧，不额外截图或付款；同一购买最多提交一次。"""
        attempt = self._pending_purchase
        if attempt is None:
            return False
        image = self.v.img if self.v.img is not None and self.shop_ready() else None
        if not attempt["evidence"].observe(image, time.monotonic(),
                                          source=getattr(self, "_frame_source", None)):
            return False
        name = attempt["name"]
        # 先清除待核实状态，避免保存异常或停止收尾重复计数。
        self._pending_purchase = None
        self._reset_network_recovery()
        self.stats.spent_gold += self._unit_price(name)
        self.stats.found[name] = self.stats.found.get(name, 0) + 1
        self._persist_stats(purchase=name)
        label = name.removeprefix("mul_")
        quantity = ("%s 点" % format(self.stats.found[name] * FRIEND_AMOUNT, ",")
                    if name == FRIEND_TARGET else "%d 抽" % self.stats.found[name])
        self.log("    已购买 %s (本局累计 %s, 金币累计 -%d)" %
                 (label, quantity, self.stats.spent_gold))
        return True

    def _unit_price(self, name):
        return {"mul_誓约书签": 184000, "mul_神秘奖牌": 280000, FRIEND_TARGET: FRIEND_PRICE}.get(name, 0)

    @measured("stages", "refresh")
    def refresh(self):
        if getattr(self, "_pending_purchase", None) is not None:
            raise PurchaseUnconfirmed("购买结果尚未确认，不能继续刷新")
        if self._pending_refresh is not None:
            return False
        if self._fast is not None:
            try:
                return self._fast.refresh()
            except FastFlowError as error:
                self.save_anomaly('fast_refresh_error')
                self._disable_fast_mode(error)
                return False
        return self._refresh_ordinary()

    def _refresh_ordinary(self):
        """刷新商店 (3 天空石)。用列表指纹判定刷新是否生效。返回 True/False。
        False = 点击未生效/离店, 由 run() 静默处理; 点击偶发被吞会自动重试一次。"""
        if self.cfg.get("dry_run"):
            self.log("    [dry-run] 本应刷新商店 —— 已跳过")
            rand_sleep(0.3, 0.5)
            return True
        before = self._last_region          # 复用 run() 自检帧作 MAD 基线 (不重复截图)
        if before is None:
            return False
        changed = False
        paid_refresh = False                # 免费刷新直接换列表, 不消耗天空石
        popup_tap_t = 0.0                   # 确认按钮节流 (防弹窗淡出帧重复点击)
        for attempt in range(2):            # 点击偶发被吞, 自动重试一次
            self.tap("商店_立即更新")
            t0 = time.time()
            not_shop_streak = 0
            while time.time() - t0 < 8:
                self._check_stop()
                time.sleep(0.35)
                if not self.snap():
                    return False
                # 弹窗滑入动画的瞬间: 判定点被压暗且弹窗 cmp 未对上 → in_shop 短暂 False。
                # 连续 2 次(约0.7s)都不在商店才算真离店, 单次视为动画瞬间。
                if not self.in_shop():
                    not_shop_streak += 1
                    if not_shop_streak >= 2:
                        self.log("[refresh] 检测到离开商店页")
                        return False
                    continue
                not_shop_streak = 0
                # 免费刷新(计时器)不弹窗直接换血; 付费刷新弹确认窗
                if self.v.cmp(REFRESH_POPUP):
                    # 点确认后**不 break**: 弹窗关闭到列表换血之间存在
                    # "旧列表静止窗口", digest 会在旧列表上提前通过,
                    # 导致新列表整轮不被扫描 (2026-09-19 顶停过短排查)。
                    # 改为等换血真实落地 (下方 MAD 判定), 1.2s 节流防重复点击。
                    if time.time() - popup_tap_t >= 1.2:
                        if self.tap("商店_刷新弹窗_确认"):
                            paid_refresh = True
                        popup_tap_t = time.time()
                    continue
                if before is not None and self._mad(before, self._last_region) > 5:
                    changed = True          # 列表内容变了 = 刷新生效
                    break
            if changed or attempt == 1:
                break
            time.sleep(0.5)
        if not changed:
            # 点击被吞: 视图仍停在下滑状态。若不归顶, 下轮"顶屏扫描"扫的是下半屏,
            # 表现为"跳过顶端直接下滑" (2026-09-19 用户实测发现)。归顶后交还 run() 重扫。
            self.log("[refresh] 点击未生效, 上滑归顶后重试")
            self.save_anomaly("refresh_nochange")   # 留证据: 该场景的画面样本
            self.scroll_up()
            return False                    # 静默: run() 下轮自然重试
        # 刷新 = 列表一次性换血后静止; 若指纹持续变化, 说明画面在滚动/切换
        # (如误入装备列表), 不是刷新成功 —— 2026-09-14 实测教训
        # prev 传入轮询 break 帧, digest 不必自己重拍首帧
        if not self._digest_settled(prev=self._last_region):
            self.log("[refresh] 列表仍在变化, 本次刷新未计数")
            return False
        # 复用 digest 的末帧 (刚确认静止) 做 in_shop 判定, 不再重复截图
        if not self.in_shop():
            return False
        self.stats.refreshes += 1
        if paid_refresh:
            self.stats.spent_diamond += 3
        self._persist_stats()
        self.log("[refresh] 第 %d 次完成  [进度] 书签%d 奖牌%d 金币-%d 天空石-%d" %
                 (self.stats.refreshes,
                  self.stats.found.get("mul_誓约书签", 0),
                  self.stats.found.get("mul_神秘奖牌", 0),
                  self.stats.spent_gold, self.stats.spent_diamond))
        return True

    def _digest_settled(self, timeout=4, prev=None):
        """列表稳定判定: 连续两帧 MAD < 3。用于区分'刷新换血'与'持续滚动'。
        prev: 调用方已有的上一帧 (复用后省一次截图)。"""
        t0 = time.time()
        while time.time() - t0 < timeout:
            self._check_stop()
            if not self.snap():
                prev = None
                time.sleep(0.35)
                continue
            if prev is not None and self._mad(prev, self._last_region) < 3:
                return True
            prev = self._last_region
            time.sleep(0.35)
        return False

    # ================================================================ 滚动

    @measured("stages", "scroll")
    def scroll_down(self):
        """
        下滑看第 5/6 个道具。返回 False 表示已不在商店页 (调用方应走恢复)。
        通道: x=470 (图标列左侧死区), 快滑 (慢滑会被识别为点击, 误触商品)。
        带生效校验: 滑动前后列表指纹相同 → 再试一次更大位移。
        """
        if self.v.img is None:
            return False
        before = self._last_region
        sx, sy = self.p["xy"]["商店_下滑起点"]
        ex, ey = self.p["xy"]["商店_下滑终点"]
        ms = self.p["int"].get("商店_下滑时长ms", 280)
        self.dev.swipe(sx, sy, ex, ey, ms=ms)
        time.sleep(0.4)
        if not self.snap():
            return False
        if not self.in_shop():
            time.sleep(0.6)                 # 动画瞬间容错: 再确认一次
            if not self.snap():
                return False
            if not self.in_shop():
                self.log("[scroll] 滑动后已离开商店页")
                return False
        if before is not None and self._mad(before, self._last_region) < 5:
            self.log("[scroll] 下滑疑似未生效, 加大位移重试")
            self.dev.swipe(sx, sy + 60, ex, ey - 80, ms=max(200, ms - 60))
            time.sleep(0.4)
            if not self.snap():
                return False
            if not self.in_shop():
                time.sleep(0.6)
                if not self.snap():
                    return False
                if not self.in_shop():
                    self.log("[scroll] 滑动后已离开商店页")
                    return False
        return True

    @measured("stages", "scroll")
    def scroll_up(self):
        """上滑归顶。已在顶部时是无害空滑, 用于刷新后保证从第一排开始扫。"""
        sx, sy = self.p["xy"]["商店_下滑起点"]
        ex, ey = self.p["xy"]["商店_下滑终点"]
        self.dev.swipe(ex, ey, sx, sy, ms=self.p["int"].get("商店_下滑时长ms", 280))
        time.sleep(0.4)

    # ================================================================ 结算

    def settlement(self):
        """结算数据 (正常结束 / 用户停止 / Ctrl+C 都会输出)。返回结构化 dict 供 UI 用。"""
        s = self.stats.as_dict()
        n = s["refreshes"]
        self.log("-" * 60)
        self.log("结算:")
        self.log("  刷取次数   : %d" % n)
        self.log("  天空石消耗 : %d" % s["spent_diamond"])
        for label, key, exp, price in (("誓约书签", "mul_誓约书签", 4.0, 184000),
                                       ("神秘奖牌", "mul_神秘奖牌", 1.0, 280000)):
            c = self.stats.found.get(key, 0)
            if n > 0 and c > 0:
                prob = "实测 %.2f%% (期望 %.0f%%), 每 %.2f 刷一个" % (c * 100.0 / n, exp, n / c)
            elif n > 0:
                prob = "实测 0.00%% (期望 %.0f%%)" % exp
            else:
                prob = "-"
            self.log("  %-6s : %3d 抽   %s   金币 -%d" %
                     (label, c, prob, c * price))
        if self.cfg["buy_friend"] or self.stats.found.get(FRIEND_TARGET, 0):
            count = self.stats.found.get(FRIEND_TARGET, 0)
            self.log("  友情点数   : %s 点   金币 -%d" % (format(count * FRIEND_AMOUNT, ","), count * FRIEND_PRICE))
        if self.stats.ref_count:
            from collections import Counter
            dist = Counter(self.stats.ref_rows)
            dist_s = ", ".join("%s×%d" % (k, v) for k, v in
                               sorted(dist.items(), key=lambda t: t[0]))
            self.log("  友情点数验证成功: %d 次 (排位: %s)" %
                     (self.stats.ref_count, dist_s))
        self.log("  金币合计   : -%d" % s["spent_gold"])
        self.log("  运行时长   : %.1f 分钟" % s["minutes"])
        self.log("-" * 60)
        self._persist_stats()
        return s

    # ================================================================ 主循环

    def run(self):
        try:
            with self.timings.active():
                return self._run()
        finally:
            destination = (self.session.log_path.with_suffix(".performance.json") if self.session else
                           self._save_dir / "performance.json")
            try:
                self.timings.write(destination, app_version=APP_VERSION,
                    run_id=self.session.id if self.session else None, status=self.end_status,
                    reason=self.end_reason, stats=self.stats.as_dict(),
                    ref_enabled=bool(self.cfg.get("ref_enabled")))
                self.log(self.timings.summary())
            except Exception as error:
                self.log("[!] 耗时统计保存失败: %s" % error)
            self.finish_diagnostics()

    def _run(self):
        self.log("=" * 60)
        self.log("刷书签启动  目标 %d 次  (Ctrl+C 或停止按钮随时中断)" %
                 self.cfg["max_refresh"])
        if self.cfg["buy_friend"]:
            self.log("本局购买友情点数：每份 %d 点，消耗 %s 金币；不参与运势评价" %
                     (FRIEND_AMOUNT, format(FRIEND_PRICE, ",")))
        self.log("=" * 60)

        self._watch_skystone_prompt = not self.cfg.get("dry_run")
        try:
            with timing_stage("startup", flatten=True):
                self._check_stop()
                if not self.ensure_ready():
                    self.log("[X] 无法进入秘密商店, 退出")
                    self.end_reason = "无法进入秘密商店"
                    return self.stats
                try:
                    self._start_fast_mode()
                except NetworkRestart:
                    pass  # 下方循环先恢复页面，保留重新开启快速流程的请求。
            self.timings.begin_round(self.stats, initial=True)

            scan_retries = 0
            while True:
                self._check_stop()
                # 截图失败后重新确认页面并归顶, 再开始扫描, 不直接下滑/刷新。
                if self.v.img is None and not self.ensure_ready():
                    self.log("[X] 无法恢复商店页面, 退出")
                    self.end_reason = "无法恢复商店页面"
                    break
                try:
                    if not self._confirm_recovered_refresh():
                        self.save_anomaly("refresh_unconfirmed")
                        break
                    if self._fast_resume_pending and self._fast_failures > 3:
                        self.end_reason = "连续三次恢复后仍无法完成快速刷取，停止本局并保留已确认统计"
                        self.log("[X] " + self.end_reason)
                        self.save_anomaly("fast_recover_fail")
                        break
                    self._resume_fast_mode()
                except NetworkRestart as error:
                    if self._fast is not None:
                        self._disable_fast_mode(error)
                    continue
                # --- 扫描当前屏。单帧采样 (2026-09-19 合成发光压力测试验证:
                #     色锚点失效时模板兜底扛到 glow=0.5, 远超真实发光强度;
                #     frames=2 在无目标轮 (约95%) 白拍一帧+0.25s) ---
                self._scroll_offset = 0          # 顶屏/刷新后都在顶部
                stage, incident = "顶屏扫描", "scan_error"
                try:
                    if self._fast is not None:
                        stage = "快速扫描"
                        self._fast.scan_stock()
                    else:
                        with timing_stage("scan_upper"):
                            self.scan_and_buy()
                        # 下滑失败或异常时，先恢复位置，不继续按下半屏扫描。
                        stage, incident = "下滑", "scroll_error"
                        if not self.scroll_down():
                            raise ScanIncomplete("下滑后无法确认商店页面")
                        self._scroll_offset = 2 * 145
                        stage, incident = "下半屏扫描", "scan_error2"
                        with timing_stage("scan_lower"):
                            self.scan_and_buy()
                    if not self.shop_ready():
                        raise ScanIncomplete("扫描结束时商店页面未就绪")
                except (PurchaseUnconfirmed, NetworkUnavailable, ResourcePatchUnavailable):
                    raise
                except NetworkRestart as error:
                    if self._fast is not None:
                        self._disable_fast_mode(error)
                    continue
                except Exception as e:
                    self.log("[X] %s未完成: %s" % (stage, e))
                    self.save_anomaly(incident)
                    if self._fast is not None:
                        self._disable_fast_mode(e)
                        # 快速流程回退后，仍给恢复或普通扫描一次独立的完整重扫机会。
                        scan_retries = 0
                    scan_retries += 1
                    if scan_retries > 1:
                        self.end_reason = "恢复重扫后仍无法完成商品扫描"
                        self.log("[X] " + self.end_reason + ", 退出")
                        break
                    self.log("[!] 本轮扫描未完成, 恢复商店后重扫 ...")
                    if not self.ensure_ready():
                        self.end_reason = "商品扫描未完成且无法恢复商店"
                        self.log("[X] " + self.end_reason + ", 退出")
                        break
                    continue
                finally:
                    self._scroll_offset = 0
                scan_retries = 0
                self._diagnostic_recovered()
                self.timings.end_round(self.stats, scanned=True)
                self._reset_network_recovery()
                # 重新开启后，必须完成新的一刷及其全部商品扫描，才重置连续失败数。
                if (self._fast is not None and self._fast_resumed_at is not None
                        and self.stats.refreshes > self._fast_resumed_at):
                    self._fast_failures = 0
                    self._fast_resumed_at = None

                # --- 结束判定放在扫描之后: 最后一轮刷新出的列表也会被扫到 ---
                if self.stats.refreshes >= self.cfg["max_refresh"]:
                    self.end_status = "completed"
                    break
                if self.on_run_ready is not None:
                    self.on_run_ready()
                    self.on_run_ready = None

                # --- 界面自检: 不在商店(含滑动时离开) → 恢复后回循环头重新扫描 ---
                # 复用扫描的最后一帧 (中间仅隔内存运算, 画面不可能变化), 不再重复截图
                if not self.in_shop():
                    self.sweep_popups()      # 先清掉可能残留的弹窗再判一次
                    self.snap()
                if not self.in_shop():
                    self.log("[!] 不在商店页, 尝试恢复 ...")
                    if not self.ensure_ready():
                        # 兜底: 重启游戏后再试一轮 (掉线断电等极端情况的最后防线)
                        self.log("[!] 常规恢复失败, 重启游戏最后重试 ...")
                        if not self._restart_game() or not self.ensure_ready():
                            self.log("[X] 恢复失败, 退出")
                            self.end_reason = "重启游戏后仍无法恢复商店"
                            self.save_anomaly("recover_fail")
                            break
                    continue     # 恢复后先扫描新列表 (含下滑), 不直接刷新

                # --- 刷新: 失败静默重试 (下轮循环重新扫描+刷新);
                #     连续 3 次未生效才走恢复; 离店由上方自检处理 ---
                self.timings.begin_round(self.stats)
                try:
                    refreshed = self.refresh()
                except NetworkRestart as error:
                    if self._fast is not None:
                        self._disable_fast_mode(error)
                    continue
                if not refreshed:
                    self.timings.event("refresh_failures")
                    self._refresh_fails += 1
                    if self._refresh_fails >= 3:
                        self.log("[refresh] 连续 %d 次未生效, 尝试恢复 ..." %
                                 self._refresh_fails)
                        self.log("[!] 请检查游戏中的天空石余额和提示，确认是否因天空石不足而无法刷新。")
                        if not self.ensure_ready():
                            self.log("[X] 恢复失败, 退出")
                            self.end_reason = "刷新连续失败且无法恢复商店"
                            self.save_anomaly("refresh_fail")
                            break
                        self._refresh_fails = 0
                    continue
                self._refresh_fails = 0

                # --- 进度落盘 ---
                if self.stats.refreshes % 10 == 0 and not getattr(self, "session", None):
                    self._persist_stats()

        except NetworkUnavailable as error:
            self.end_reason = str(error)
            self.log("[X] " + self.end_reason)
            self.save_anomaly("network_unavailable")
        except ResourcePatchUnavailable as error:
            self.end_reason = str(error)
            self.log("[X] " + self.end_reason)
        except PurchaseUnconfirmed as error:
            self.end_reason = str(error)
            self.log("[X] " + self.end_reason)
            self.save_anomaly("purchase_unconfirmed")
        except SkystoneShortage:
            self.end_status = "stopped"
            self.stats.stop_cause = "insufficient_skystones"
            for tracker in (self._fast, self._pending_refresh):
                if tracker is not None:
                    tracker.pending = None
            self._pending_refresh = None
            self.log("[stop] " + SKYSTONE_SHORTAGE_MESSAGE)
        except KeyboardInterrupt:
            self.end_status = "stopped"
            self.log("[stop] 用户中断 (Ctrl+C)")
        except BotStopped:
            self.end_status = "stopped"
            self.log("[stop] 用户停止")
        finally:
            self._watch_skystone_prompt = False
            try:
                self.timings.end_round(self.stats)
                self._observe_purchase()
                if self._pending_purchase is not None:
                    if not self.end_reason:
                        self.end_reason = "结束前未确认本次购买，暂未计入产出和金币消耗"
                        self.log("[!] " + self.end_reason)
                    self.save_anomaly("purchase_unconfirmed")
                if self._fast is not None:
                    self._fast.observe_refresh()
                if self._pending_refresh is not None:
                    self._pending_refresh.observe_refresh()
                tracker = self._pending_refresh or self._fast
                if tracker is not None and tracker.pending is not None:
                    unconfirmed = ("结束前未确认本次刷新，暂未计入刷取次数和天空石消耗"
                                   if tracker.pending.get("paid") else
                                   "结束前未确认本次免费刷新，暂未计入刷取次数")
                    if not self.end_reason:
                        self.end_reason = unconfirmed
                    self.log("[!] " + unconfirmed)
                    self.save_anomaly('refresh_unconfirmed')
                self.settlement()
            finally:
                self._close_capture()
        return self.stats
