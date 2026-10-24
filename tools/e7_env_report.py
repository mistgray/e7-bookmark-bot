#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
e7_env_report.py —— MuMu 模拟器环境探测 + 第七史诗/Helper 状态报告

用途:
    一次性把"能不能在 PC 侧读到模拟器内部数据"这件事验证清楚, 并输出结构化报告。
    复刻脚本开工前先跑这个, 确认设备层可用、分辨率/DPI 正确、游戏已安装。

覆盖:
    - MuMu 版本 / 安装路径 / 实例状态 / 关键设置(分辨率 DPI root 保活)
    - adb 连通性 (含 adb server 端口隔离, 避免与 MuMu 自带 adb 抢端口)
    - 屏幕尺寸与密度 / 设备属性 / ABI / root
    - 已安装的第七史诗与 Helper 类应用及版本
    - 前台应用
    - 实时截图 (落盘)

用法:
    python e7_env_report.py                 # 只探测, 不启动模拟器
    python e7_env_report.py --launch        # 未启动则先启动
    python e7_env_report.py --mumu-dir "E:\\Program Files\\Netease\\MuMu\\nx_main"
    python e7_env_report.py --no-shot       # 跳过截图
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# 关键: 用独立端口起 adb server, 否则会和 MuMu 自带的 adb 抢 5037 端口,
# 表现为"连上了但下一条命令就 device not found"。
ADB_SERVER_PORT = "5039"

MUMU_GUESS = [
    r"E:\Program Files\Netease\MuMu\nx_main",
    r"C:\Program Files\Netease\MuMu\nx_main",
    r"D:\Program Files\Netease\MuMu\nx_main",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\nx_main",
    r"D:\Program Files\Netease\MuMuPlayer-12.0\nx_main",
    r"C:\Program Files\Netease\MuMu Player 12\nx_main",
    r"D:\Program Files\Netease\MuMu Player 12\nx_main",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\shell",
    r"D:\Program Files\Netease\MuMuPlayer-12.0\shell",
]

# 第七史诗各渠道包名 + Helper 类应用关键字
GAME_PKGS = {
    "com.zlongame.cn.epicseven": "国服(紫龙)",
    "com.zlongame.cn.epicseven.bilibili": "B服",
    "com.zlongame.cn.epicseven.huawei": "国服-华为渠道",
    "com.tencent.tmgp.zlongame.cn.epicseven": "国服-腾讯渠道",
    "com.stove.epic7.google": "国际服",
}
HELPER_HINTS = ("helper", "epic7", "epicseven", "bluo", "boluo", "e7")


def find_mumu(explicit=None):
    cands = ([explicit] if explicit else []) + list(MUMU_GUESS)
    for env in ("MUMU_HOME", "MUMU_PATH"):
        if os.environ.get(env):
            cands.insert(0, os.environ[env])
    for d in cands:
        if not d:
            continue
        mgr = Path(d) / "MuMuManager.exe"
        if mgr.exists():
            adb = Path(d) / "adb.exe"
            return mgr, (adb if adb.exists() else None)
    return None, None


def run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return -1, "[timeout]"


class Adb:
    """独立 adb server 端口的 adb 封装, 保证连接稳定。"""

    def __init__(self, adb):
        self.adb = str(adb)
        self.env = dict(os.environ)
        self.env["ANDROID_ADB_SERVER_PORT"] = ADB_SERVER_PORT
        self.serial = None

    def _run(self, args, timeout=60):
        try:
            p = subprocess.run([self.adb] + args, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=timeout, env=self.env)
            return p.returncode, p.stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            return -1, "[timeout]"

    def start(self):
        self._run(["start-server"], timeout=30)

    def connect(self, host, port):
        self.serial = "%s:%d" % (host, port)
        self._run(["connect", self.serial], timeout=30)
        rc, out = self._run(["devices"])
        return self.serial in out

    def sh(self, cmd, timeout=60):
        return self._run(["-s", self.serial, "shell", cmd], timeout=timeout)[1].replace("\r", "").strip()

    def screencap(self, timeout=90):
        try:
            p = subprocess.run([self.adb, "-s", self.serial, "exec-out", "screencap", "-p"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=timeout, env=self.env)
        except subprocess.TimeoutExpired:
            return None
        d = p.stdout
        if d[:8] != b"\x89PNG\r\n\x1a\n":
            d2 = d.replace(b"\r\n", b"\n")
            if d2[:8] == b"\x89PNG\r\n\x1a\n":
                d = d2
            else:
                return None
        return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", type=int, default=0)
    ap.add_argument("--mumu-dir", default=None)
    ap.add_argument("--launch", action="store_true")
    ap.add_argument("--no-shot", action="store_true")
    ap.add_argument("--out", default="_ref/live")
    args = ap.parse_args()

    root = Path(__file__).resolve().parent.parent
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = root / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    L = []
    def say(s=""):
        print(s)
        L.append(s)

    say("=" * 70)
    say("MuMu 模拟器环境探测报告  " + __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    say("=" * 70)

    # ---------- 1. MuMu 本体 ----------
    mgr, adb_exe = find_mumu(args.mumu_dir)
    if not mgr:
        say("[X] 没找到 MuMuManager.exe。用 --mumu-dir 指定 nx_main 目录。")
        return 2
    nx = mgr.parent
    say("")
    say("【1】MuMu 本体")
    say("    安装目录 : %s" % nx)
    rc, ver = run([str(mgr), "version"])
    m = re.search(r'"version"\s*:\s*"([^"]+)"', ver)
    say("    版本     : %s" % (m.group(1) if m else "?"))
    say("    adb      : %s" % (adb_exe or "未找到"))

    # ---------- 2. 实例与关键设置 ----------
    say("")
    say("【2】实例与关键设置")
    rc, info_raw = run([str(mgr), "info", "-v", str(args.index)])
    s = info_raw.find("{")
    inst = {}
    if s >= 0:
        try:
            inst = json.loads(info_raw[s:])
        except Exception:
            pass
    if not inst:
        say("    [X] 索引 %d 不存在" % args.index)
        return 2
    say("    名称     : %s" % inst.get("name"))
    say("    Android  : %s" % inst.get("android_version"))
    say("    adb 端口 : %s" % inst.get("adb_port"))
    say("    已启动   : %s" % inst.get("is_android_started"))

    if not inst.get("is_android_started"):
        if args.launch:
            say("    -> 正在启动 ...")
            run([str(mgr), "control", "-v", str(args.index), "launch"], timeout=240)
            import time
            for _ in range(40):
                time.sleep(5)
                rc, r2 = run([str(mgr), "info", "-v", str(args.index)])
                if '"is_android_started": true' in r2:
                    inst = json.loads(r2[r2.find("{"):])
                    break
            say("    -> 已启动: %s" % inst.get("is_android_started"))
        else:
            say("    [X] 未启动。加 --launch 自动启动。")
            return 2

    rc, sett = run([str(mgr), "setting", "-v", str(args.index), "--all"], timeout=90)
    def gv(k):
        mm = re.search(r'"%s"\s*:\s*"([^"]*)"' % re.escape(k), sett)
        return mm.group(1) if mm else "?"

    check = [
        ("resolution_mode", "分辨率模式", None),
        ("resolution_width", "宽度", "1280"),
        ("resolution_height", "高度", "720"),
        ("resolution_dpi", "DPI", "320"),
        ("root_permission", "ROOT", "true"),
        ("app_keptlive", "后台保活(应关)", "false"),
        ("renderer_mode", "渲染模式", None),
        ("max_frame_rate", "最高帧率", None),
    ]
    say("    ---- 设置 ----")

    def norm(x):
        """MuMu 的数值项返回 "1280.000000", 归一化后再比较。"""
        try:
            f = float(x)
            return str(int(f)) if f == int(f) else x
        except (TypeError, ValueError):
            return x

    for k, label, want in check:
        v = gv(k)
        if want is None:
            say("    %-16s %-18s %s" % (k, v, label))
        else:
            flag = "  ✅" if norm(v) == norm(want) else ("  ❌ 期望 %s" % want)
            say("    %-16s %-18s %s%s" % (k, norm(v), label, flag))

    # ---------- 3. adb 连接 ----------
    say("")
    say("【3】adb 连接")
    if not adb_exe:
        say("    [X] 找不到 adb.exe")
        return 2
    a = Adb(adb_exe)
    a.start()
    port = int(inst.get("adb_port") or (16384 + 32 * args.index))
    if not a.connect(inst.get("adb_host_ip", "127.0.0.1"), port):
        say("    [X] 连接 %s:%d 失败" % (inst.get("adb_host_ip"), port))
        return 2
    say("    已连接   : %s  (独立 adb server 端口 %s)" % (a.serial, ADB_SERVER_PORT))

    # ---------- 4. 设备信息 ----------
    say("")
    say("【4】设备信息")
    size = a.sh("wm size")
    dens = a.sh("wm density")
    say("    wm size    : %s" % size.replace("\n", " | "))
    say("    wm density : %s" % dens.replace("\n", " | "))
    for p, label in [("ro.product.model", "型号"), ("ro.build.version.release", "Android"),
                     ("ro.build.version.sdk", "SDK"), ("ro.product.cpu.abilist", "ABI 列表")]:
        say("    %-10s : %s" % (label, a.sh("getprop " + p)))
    say("    shell 身份 : %s" % a.sh("id").split(" context=")[0][:90])
    if "uid=0" not in a.sh("id"):
        say("    [i] 当前非 root。需要 root 时执行: adb -s %s root" % a.serial)

    # ---------- 5. 目标应用 ----------
    say("")
    say("【5】目标应用")
    pkgs = a.sh("pm list packages")
    found_game = False
    for pkg, name in GAME_PKGS.items():
        if ("package:" + pkg) in pkgs:
            found_game = True
            ver = a.sh("dumpsys package %s | grep versionName" % pkg)
            vv = re.search(r"versionName=(\S+)", ver)
            path = a.sh("pm path " + pkg).replace("package:", "")
            say("    ✅ %-22s %-16s v%s" % (pkg, name, vv.group(1) if vv else "?"))
            if path:
                say("       apk: %s" % path)
    if not found_game:
        say("    [X] 未检测到第七史诗(任何渠道服)")

    say("    ---- Helper 类应用 ----")
    hits = [p for p in pkgs.splitlines()
            if p.startswith("package:") and any(h in p.lower() for h in HELPER_HINTS)
            and not any(g in p for g in GAME_PKGS)]
    if not hits:
        say("        (无)")
    for h in hits:
        pkg = h.replace("package:", "").strip()
        ver = a.sh("dumpsys package %s | grep -E 'versionName|lastUpdateTime'" % pkg)
        vv = re.search(r"versionName=(\S+)", ver)
        tt = re.search(r"lastUpdateTime=([^\n]+)", ver)
        path = a.sh("pm path " + pkg).replace("package:", "")
        say("        %s" % pkg)
        say("          version=%s  updated=%s" % (vv.group(1) if vv else "?", (tt.group(1).strip() if tt else "?")))
        if path:
            say("          apk: %s" % path)

    say("    ---- 前台应用 ----")
    foc = a.sh("dumpsys window | grep mCurrentFocus")
    say("        %s" % (foc.splitlines()[0] if foc else "(未知)"))

    # ---------- 6. 截图 ----------
    say("")
    say("【6】实时截图")
    if args.no_shot:
        say("    (已跳过)")
    else:
        png = a.screencap()
        if not png:
            say("    [X] 截图失败")
        else:
            f = out_dir / "screen.png"
            f.write_bytes(png)
            say("    已保存   : %s  (%.0f KB)" % (f, len(png) / 1024))
            try:
                from PIL import Image
                import io
                im = Image.open(io.BytesIO(png))
                say("    尺寸     : %dx%d" % im.size)
                REF = (1280, 720)
                if im.size == REF:
                    say("    ✅ 与 point.lua 参考分辨率 %dx%d 一致 —— 点位可直接使用, 无需缩放" % REF)
                elif im.size == (REF[1], REF[0]):
                    say("    ⚠️ 是 %dx%d(旋转 90°)。多数情况下 screencap 会跟随旋转; 若拿到的是竖屏帧, 需转置" % im.size)
                else:
                    say("    ⚠️ 与参考分辨率 %dx%d 不一致, 坐标需按比例换算(不推荐)" % REF)
            except ImportError:
                say("    [i] 未装 Pillow, 跳过尺寸解析")

    # ---------- 汇总 ----------
    say("")
    say("【结论】")
    say("    PC 侧读取模拟器内部数据: 可用 (MuMuManager + adb 双通道)")
    say("    可读取: 实例状态 / 系统属性 / 屏幕参数 / 应用清单与版本 / 前台应用 / 实时截图")
    say("    报告已输出到: %s" % out_dir)

    rep = out_dir / "env_report.txt"
    rep.write_text("\n".join(L), encoding="utf-8")
    print("\n--> 报告文件: %s" % rep)
    return 0


if __name__ == "__main__":
    sys.exit(main())
