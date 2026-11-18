# -*- coding: utf-8 -*-
"""
device.py —— 设备层: MuMu 模拟器控制 + adb 自愈

职责:
    - 启动/关闭/重启模拟器 (MuMuManager)
    - adb 连接管理 (带自愈: 掉线自动重建)
    - 截图 (screencap)
    - 点击(带随机抖动) / 滑动 / 按键
    - 设备等待与停止请求协调

设计要点 (来自实测教训):
    1. 截图成功直接使用；失败后检查连接，按需重连
    2. 使用独立 adb server 端口, 避免与 MuMu 自带 adb 抢 5037
    3. 点击坐标加 ±3~8px 抖动, 消除像素级重合特征
    4. 重连等待可被停止请求打断；游戏动作等待由核心管理
"""

import os
import io
import json
import random
import re
import subprocess
import time
from pathlib import Path
from .mumu import MuMuError, find_mumu
from .timing import measured

ADB_SERVER_PORT = "5039"

# windowed exe 里子进程会各弹一个临时控制台 (2026-09-15 用户反馈) → 统一压制
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

GAME_PKG = "com.zlongame.cn.epicseven"


def rand_sleep(lo, hi):
    """随机睡眠 (秒)。所有等待都用这个, 不要用 time.sleep 的固定值。"""
    time.sleep(random.uniform(lo, hi))


class Device:
    """MuMu 模拟器设备封装。"""

    def __init__(self, index=None, mumu_dir=None, jitter=6, log=print):
        self.jitter = jitter
        self.log = log
        self.stop_event = None           # threading.Event, 由 BookmarkBot 注入;
                                         # 等待循环据此可被打断 (2026-09-28 停止失效修复)
        self.mgr, self.adb_path = find_mumu(mumu_dir)
        if not self.mgr:
            message = ("所选目录没有找到 MuMu 管理程序，请重新选择安装目录。"
                       if mumu_dir else "未找到 MuMu 安装目录，请手动选择安装目录。")
            raise MuMuError(message, "未找到 MuMu")
        if not self.adb_path:
            raise MuMuError("MuMu 管理程序所在目录缺少 adb.exe，请核对安装目录。", "缺少 ADB")
        self.index = self._select_index(index)
        self.log("[device] 已选择 MuMu 实例 %d" % self.index)
        self.serial = None
        self._png_fallback_notified = False
        self._adb_env = dict(os.environ)
        self._adb_env["ANDROID_ADB_SERVER_PORT"] = ADB_SERVER_PORT
        self._native_capture = None
        self._fast_capture_attempted = False
        self._fast_capture_retry_at = 0.
        self._fast_capture_unavailable = False
        self.capture_generation = 0

    # -------------------------------------------------- 定位与实例管理

    def _select_index(self, requested):
        try:
            output = self._run_mgr(["info", "-v", "all"], timeout=8)
            listing, _ = json.JSONDecoder().raw_decode(output[output.index("{"):])
        except (OSError, ValueError) as error:
            raise MuMuError("无法读取 MuMu 实例列表，请确认模拟器可以正常打开。", "读取 MuMu 失败") from error
        if listing.get("error_code") not in (None, 0, "0"):
            raise MuMuError("MuMu 管理程序无法列出实例，错误码 %s。" % listing["error_code"], "读取 MuMu 失败")
        indices = []
        for key, item in listing.items():
            if not key.isascii() or not key.isdecimal():
                continue
            if not isinstance(item, dict) or str(item.get("index", key)) != key:
                raise MuMuError("MuMu 返回的实例列表格式异常。", "读取 MuMu 失败")
            indices.append(int(key))
        if not indices:
            raise MuMuError("MuMu 没有可用实例，请打开 MuMu 多开管理确认。", "缺少 MuMu 实例")
        if requested is None and len(indices) == 1:
            return indices[0]
        if type(requested) is int and requested in indices:
            return requested
        available = "、".join(map(str, sorted(indices)))
        if requested is None:
            message = "找到多个 MuMu 实例（%s），请选择要刷取的实例编号。" % available
        else:
            message = "所选 MuMu 实例不存在，可用编号：%s。请重新选择。" % available
        raise MuMuError(message, "请选择 MuMu 实例")

    def _run_mgr(self, args, timeout=90):
        try:
            p = subprocess.run([str(self.mgr)] + args, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=timeout,
                               cwd=str(self.mgr.parent), creationflags=_NO_WINDOW)
            if p.returncode:
                self.log("[device] MuMu 管理命令失败（退出代码 %d）" % p.returncode)
                return ""
            return p.stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            self.log("[device] MuMu 管理命令等待超时")
            return ""

    def instance_info(self):
        out = self._run_mgr(["info", "-v", str(self.index)])
        s = out.find("{")
        if s < 0:
            return {}
        try:
            return json.loads(out[s:])
        except Exception:
            return {}

    def is_running(self):
        return bool(self.instance_info().get("is_android_started"))

    def launch(self, timeout=240):
        if self.stop_event is not None and self.stop_event.is_set():
            return False
        self.log("[device] 启动 MuMu 实例 %d ..." % self.index)
        self._run_mgr(["control", "-v", str(self.index), "launch"], timeout=timeout)
        for _ in range(timeout // 6):
            if self._stop_sleep(6):
                return False
            if self.is_running():
                self.log("[device] 模拟器已启动")
                return True
        return False

    def restart(self):
        self.log("[device] 重启模拟器 ...")
        self._run_mgr(["control", -1 if False else "-v", str(self.index), "restart"], timeout=240)
        for _ in range(60):
            time.sleep(6)
            if self.is_running():
                return True
        return False

    def port(self):
        info = self.instance_info()
        return int(info.get("adb_port") or (16384 + 32 * self.index))

    # -------------------------------------------------- adb 连接 (自愈)

    def _adb_result(self, args, timeout=40):
        """保留命令成功状态与原始输出，供截图失败时判断后续动作。"""
        if not self.adb_path:
            raise RuntimeError("adb.exe 不存在")
        try:
            p = subprocess.run([str(self.adb_path)] + args, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=timeout, env=self._adb_env,
                               creationflags=_NO_WINDOW)
            return p.returncode == 0, p.stdout
        except subprocess.TimeoutExpired:
            return False, b""

    def _adb(self, args, timeout=40, binary=False):
        _, output = self._adb_result(args, timeout)
        return output if binary else output.decode("utf-8", "replace")

    @measured("operations", "connection")
    def connect(self):
        """建立 adb 连接。返回 True/False。"""
        self._adb(["start-server"], timeout=30)
        self.serial = "127.0.0.1:%d" % self.port()
        self._adb(["connect", self.serial], timeout=30)
        out = self._adb(["devices"])
        ok = self.serial in out and "device" in out.split(self.serial)[1][:20]
        return ok

    @measured("operations", "connection")
    def heal(self):
        """最多三轮重建 ADB 连接；等待期间响应停止。"""
        if self._stop_requested():
            return False
        self.log("[device] 正在重新连接模拟器 ...")
        for _ in range(3):
            if self._stop_requested():
                return False
            self._adb(["disconnect"], timeout=20)
            if self._stop_requested():
                return False
            self._adb(["kill-server"], timeout=20)
            if self._stop_sleep(1):
                return False
            self._adb(["start-server"], timeout=30)
            if self._stop_sleep(1):
                return False
            self._adb(["connect", self.serial], timeout=30)
            if self._stop_sleep(3):
                return False
            if self._alive():
                if not self._stop_requested():
                    self.log("[device] 模拟器连接已恢复")
                    return True
                return False
        if not self._stop_requested():
            self.log("[device] 重连 3 轮未成功")
        return False

    def _alive(self):
        success, output = self._adb_result(["-s", self.serial, "shell", "echo ok"], timeout=25)
        return success and any(line.strip() == b"ok" for line in output.splitlines())

    def _ensure(self):
        """确保连接可用, 不可用则自愈。"""
        if self.serial and self._alive():
            return True
        if not self.serial and self.connect():
            return True
        return self.heal()

    # -------------------------------------------------- 基础操作

    @property
    def fast_capture_active(self):
        return getattr(self, "_native_capture", None) is not None

    def start_fast_capture(self, retry=False):
        """在刷取线程启用；失败后由核心在安全边界显式重试。"""
        if self._stop_requested():
            return False
        if self.fast_capture_active:
            return True
        if getattr(self, "_fast_capture_unavailable", False):
            return False
        if time.monotonic() < getattr(self, "_fast_capture_retry_at", 0.):
            return False
        if getattr(self, "_fast_capture_attempted", False) and not retry:
            return False
        self._fast_capture_attempted = True
        capture = None
        try:
            from .capture import MuMuCapture
            capture = MuMuCapture(self.mgr.parent, self.index, GAME_PKG)
            image = capture.read()
            if image.size != (1280, 720):
                raise RuntimeError("快速刷取需要 1280×720 分辨率")
            if self._stop_requested():
                capture.close()
                return False
            self._native_capture = capture
            self.capture_generation = getattr(self, "capture_generation", 0) + 1
            self._fast_capture_retry_at = 0.
            self.log("[device] 已启用 MuMu 原生截图")
            return True
        except Exception as error:
            if capture is not None:
                capture.close()
            from .capture import CaptureUnavailable
            self._fast_capture_unavailable = isinstance(error, CaptureUnavailable)
            self._fast_capture_retry_at = time.monotonic() + 30
            self.log("[device] MuMu 原生截图不可用，使用 ADB 截图: %s" % error)
            return False

    def close(self):
        """由设备使用线程收尾；重复调用不会重复释放。"""
        capture = getattr(self, "_native_capture", None)
        self._native_capture = None
        if capture is not None:
            self.capture_generation = getattr(self, "capture_generation", 0) + 1
            capture.close()

    def screenshot(self):
        if self._stop_requested():
            return None
        if self.fast_capture_active:
            try:
                image = self._native_capture.read()
                if image.size != (1280, 720):
                    raise RuntimeError("快速截图分辨率改变")
                return None if self._stop_requested() else image
            except Exception as error:
                self.close()
                self._fast_capture_retry_at = time.monotonic() + 30
                self.log("[device] MuMu 原生截图中断，改用 ADB 截图: %s" % error)
        return None if self._stop_requested() else self._screenshot_adb()

    def _screenshot_adb(self):
        """截图, 返回 PIL Image (RGB) 或 None。
        已连接时直接读取 raw；失败后才检查连接，按需重连或尝试 PNG。
        同次截图最多一组重连；PNG 最多三次读取。"""
        if self._stop_requested():
            return None
        recovery_used = False

        def reconnect():
            nonlocal recovery_used
            if self._stop_requested() or recovery_used:
                return False
            recovery_used = True
            return self.heal() and not self._stop_requested()

        def read_raw():
            success, data = self._adb_result(["-s", self.serial, "exec-out", "screencap"], timeout=90)
            if self._stop_requested() or not success:
                return None
            return self._parse_raw_screencap(data)

        if not self.serial:
            connected = self.connect()
            if self._stop_requested() or (not connected and not reconnect()):
                return None

        img = read_raw()
        if img is not None:
            return img
        if self._stop_requested():
            return None
        if not self._alive():
            if not reconnect():
                return None
            # 重连成功后给直接取图一次机会，不再重复开启重连流程。
            img = read_raw()
            if img is not None:
                return img
            if self._stop_requested() or not self._alive():
                return None

        if self._stop_requested():
            return None
        if not getattr(self, "_png_fallback_notified", False):
            self.log("[device] 直接截图未成功, 尝试 PNG 截图")
            self._png_fallback_notified = True
        for attempt in range(3):
            if self._stop_requested():
                return None
            success, data = self._adb_result(
                ["-s", self.serial, "exec-out", "screencap", "-p"], timeout=90)
            if self._stop_requested():
                return None
            img = self._parse_png_screencap(data) if success else None
            if img is not None:
                return img
            if self._stop_requested():
                return None
            # 已无剩余读取机会时不再做没有后续用途的重连。
            if attempt == 2:
                break
            if not self._alive() and not reconnect():
                return None
        self.log("[device] PNG 截图未成功, 本次截图结束")
        return None

    @staticmethod
    def _parse_png_screencap(data):
        """校验、解码 PNG；格式错误视为本次取图失败。"""
        from PIL import Image
        signature = b"\x89PNG\r\n\x1a\n"
        if not data.startswith(signature):
            data = data.replace(b"\r\n", b"\n")
        if not data.startswith(signature):
            return None
        try:
            with Image.open(io.BytesIO(data)) as image:
                return image.convert("RGB")
        except (OSError, ValueError, EOFError):
            return None

    @staticmethod
    def _parse_raw_screencap(raw):
        """解析 exec-out screencap 的 raw 输出 (16 字节头 + RGBA 像素)。
        头部: [0:4]=w, [4:8]=h, [8:12]=format(RGBA_8888=1), [12:16]=colorspace。
        字节序: 内存 RGBA (R,G,B,A)。解析失败返回 None (调用方回退 PNG)。"""
        if not raw or len(raw) < 20:
            return None
        w = int.from_bytes(raw[0:4], "little")
        h = int.from_bytes(raw[4:8], "little")
        if not (200 <= w <= 4096 and 200 <= h <= 4096):
            return None
        need = 16 + w * h * 4
        if len(raw) < need:
            return None
        import numpy as np
        from PIL import Image
        px = np.frombuffer(raw[16:need], dtype=np.uint8).reshape(h, w, 4)
        rgb = px[:, :, :3].copy()          # RGBA 字节序即 R,G,B,A (已与 PNG 实测比对校准)
        return Image.fromarray(rgb, "RGB")

    @measured("operations", "input")
    def tap(self, x, y, jitter=None):
        """点击 (带随机抖动)。"""
        if self._stop_requested() or not self._ensure() or self._stop_requested():
            return False
        j = self.jitter if jitter is None else jitter
        dx = random.randint(-j, j) if j else 0
        dy = random.randint(-j, j) if j else 0
        success, _ = self._adb_result(["-s", self.serial, "shell",
                                      "input tap %d %d" % (x + dx, y + dy)], timeout=30)
        return success

    @measured("operations", "input")
    def swipe(self, x1, y1, x2, y2, ms=350):
        if not self._ensure():
            return False
        self._adb(["-s", self.serial, "shell",
                   "input swipe %d %d %d %d %d" % (x1, y1, x2, y2, ms)], timeout=30)
        return True

    @measured("operations", "input")
    def back(self):
        if not self._ensure():
            return False
        self._adb(["-s", self.serial, "shell", "input", "keyevent", "KEYCODE_BACK"], timeout=30)
        return True

    def shell(self, cmd, timeout=40):
        if not self._ensure():
            return ""
        return self._adb(["-s", self.serial, "shell", cmd], timeout=timeout)

    # -------------------------------------------------- 应用控制

    def launch_game(self, pkg=GAME_PKG, wait_load=True):
        self.shell("monkey -p %s -c android.intent.category.LAUNCHER 1" % pkg)
        if wait_load:
            self.wait_foreground(pkg, timeout=120)

    def foreground_package(self):
        """返回前台应用包名 (解析 mCurrentFocus), 失败返回 ''。"""
        out = self.shell("dumpsys window 2>/dev/null | grep mCurrentFocus")
        # 形如: mCurrentFocus: Window{8a3f012 u0 com.zlongame.cn.epicseven/org...}
        for tok in out.replace("\r", " ").replace("\n", " ").split():
            if "/" in tok and "." in tok.split("/")[0]:
                return tok.split("/")[0]
        return ""

    def _stop_requested(self):
        ev = getattr(self, "stop_event", None)
        return ev is not None and ev.is_set()

    def _stop_sleep(self, seconds):
        """可中断 sleep: stop_event 置位时立即返回 True (否则睡满 seconds)。"""
        ev = self.stop_event
        if ev is None:
            time.sleep(seconds)
            return False
        return ev.wait(seconds)

    def wait_foreground(self, pkg, timeout=120):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if pkg in self.foreground_package():
                return True
            if self._stop_sleep(random.uniform(2, 4)):
                return False             # 停止请求: 立即放弃等待
        return False
