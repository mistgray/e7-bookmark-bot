# -*- coding: utf-8 -*-
"""
device.py —— 设备层: MuMu 模拟器控制 + adb 自愈

职责:
    - 启动/关闭/重启模拟器 (MuMuManager)
    - adb 连接管理 (带自愈: 掉线自动重建)
    - 截图 (screencap)
    - 点击(带随机抖动) / 滑动 / 按键
    - 所有 sleep 均随机化 (防行为特征)

设计要点 (来自实测教训):
    1. adb 会频繁掉线 → 每次操作前检查, 失败自动重建连接
    2. 使用独立 adb server 端口, 避免与 MuMu 自带 adb 抢 5037
    3. 点击坐标加 ±3~8px 抖动, 消除像素级重合特征
    4. 固定 sleep 一律换成随机区间
"""

import os
import io
import json
import random
import re
import os
import subprocess
import time
from pathlib import Path

ADB_SERVER_PORT = "5039"

# windowed exe 里子进程会各弹一个临时控制台 (2026-09-15 用户反馈) → 统一压制
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

MUMU_GUESS = [
    r"E:\Program Files\Netease\MuMu\nx_main",
    r"C:\Program Files\Netease\MuMu\nx_main",
    r"D:\Program Files\Netease\MuMu\nx_main",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\nx_main",
    r"D:\Program Files\Netease\MuMuPlayer-12.0\nx_main",
]

GAME_PKG = "com.zlongame.cn.epicseven"


def rand_sleep(lo, hi):
    """随机睡眠 (秒)。所有等待都用这个, 不要用 time.sleep 的固定值。"""
    time.sleep(random.uniform(lo, hi))


class Device:
    """MuMu 模拟器设备封装。"""

    def __init__(self, index=0, mumu_dir=None, jitter=6, log=print):
        self.index = index
        self.jitter = jitter
        self.log = log
        self.stop_event = None           # threading.Event, 由 BookmarkBot 注入;
                                         # 等待循环据此可被打断 (2026-09-28 停止失效修复)
        self.mgr, self.adb_path = self._find(mumu_dir)
        if not self.mgr:
            raise RuntimeError("未找到 MuMuManager.exe, 请用 --mumu-dir 指定 nx_main 目录")
        self.serial = None
        self._adb_env = dict(os.environ)
        self._adb_env["ANDROID_ADB_SERVER_PORT"] = ADB_SERVER_PORT

    # -------------------------------------------------- 定位与实例管理

    @staticmethod
    def _find(mumu_dir):
        cands = ([mumu_dir] if mumu_dir else []) + MUMU_GUESS
        for d in cands:
            if not d:
                continue
            mgr = Path(d) / "MuMuManager.exe"
            if mgr.exists():
                adb = Path(d) / "adb.exe"
                return mgr, (adb if adb.exists() else None)
        return None, None

    def _run_mgr(self, args, timeout=90):
        try:
            p = subprocess.run([str(self.mgr)] + args, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=timeout,
                               creationflags=_NO_WINDOW)
            return p.stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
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
        self.log("[device] 启动模拟器 ...")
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

    def _adb(self, args, timeout=40, binary=False):
        if not self.adb_path:
            raise RuntimeError("adb.exe 不存在")
        try:
            p = subprocess.run([str(self.adb_path)] + args, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=timeout, env=self._adb_env,
                               creationflags=_NO_WINDOW)
            return (p.stdout if binary else p.stdout.decode("utf-8", "replace"))
        except subprocess.TimeoutExpired:
            return b"" if binary else ""

    def connect(self):
        """建立 adb 连接。返回 True/False。"""
        self._adb(["start-server"], timeout=30)
        self.serial = "127.0.0.1:%d" % self.port()
        self._adb(["connect", self.serial], timeout=30)
        out = self._adb(["devices"])
        ok = self.serial in out and "device" in out.split(self.serial)[1][:20]
        return ok

    def heal(self):
        """自愈: 重建 adb 连接。实测 adb 会频繁掉线, 这是必须的。"""
        self.log("[device] 正在重新连接模拟器 ...")
        for _ in range(3):
            self._adb(["disconnect"], timeout=20)
            self._adb(["kill-server"], timeout=20)
            time.sleep(1)
            self._adb(["start-server"], timeout=30)
            time.sleep(1)
            self._adb(["connect", self.serial], timeout=30)
            time.sleep(3)
            if self._alive():
                self.log("[device] 模拟器连接已恢复")
                return True
        return False

    def _alive(self):
        out = self._adb(["-s", self.serial, "shell", "echo ok"], timeout=25)
        return "ok" in out

    def _ensure(self):
        """确保连接可用, 不可用则自愈。"""
        if self.serial and self._alive():
            return True
        if not self.serial and not self.connect():
            return self.heal()
        return self.heal()

    # -------------------------------------------------- 基础操作

    def screenshot(self):
        """截图, 返回 PIL Image (RGB) 或 None。
        主路径: raw RGBA 直传 (免设备端 PNG 编码, 实测 620ms -> ~250ms);
        回退: PNG 路径 (raw 解析失败时自动降级)。"""
        if not self._ensure():
            return None
        for _ in range(3):
            raw = self._adb(["-s", self.serial, "exec-out", "screencap"],
                            timeout=90, binary=True)
            img = self._parse_raw_screencap(raw)
            if img is not None:
                return img
            self.heal()
        # 回退: 原 PNG 路径
        from PIL import Image
        for _ in range(3):
            data = self._adb(["-s", self.serial, "exec-out", "screencap", "-p"],
                             timeout=90, binary=True)
            if data[:8] == b"\x89PNG\r\n\x1a\n":
                return Image.open(io.BytesIO(data)).convert("RGB")
            if data and data[:8] != b"\x89PNG\r\n\x1a\n":
                fixed = data.replace(b"\r\n", b"\n")
                if fixed[:8] == b"\x89PNG\r\n\x1a\n":
                    return Image.open(io.BytesIO(fixed)).convert("RGB")
            self.heal()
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

    def tap(self, x, y, jitter=None):
        """点击 (带随机抖动)。"""
        if not self._ensure():
            return False
        j = self.jitter if jitter is None else jitter
        dx = random.randint(-j, j) if j else 0
        dy = random.randint(-j, j) if j else 0
        self._adb(["-s", self.serial, "shell",
                   "input tap %d %d" % (x + dx, y + dy)], timeout=30)
        return True

    def swipe(self, x1, y1, x2, y2, ms=350):
        if not self._ensure():
            return False
        self._adb(["-s", self.serial, "shell",
                   "input swipe %d %d %d %d %d" % (x1, y1, x2, y2, ms)], timeout=30)
        return True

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
