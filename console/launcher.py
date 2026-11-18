#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launcher.py —— 双击 run_bot.bat 后的交互菜单

操作:
    z    刷 20 次
    x    刷 100 次
    c    刷 500 次
    数字 直接指定次数 (如 37)
    d    dry-run 识别自检 (不花钱)
    q    退出

运行中随时 Ctrl+C 中断。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent   # 项目根 (bot 包 / point_2026.lua 所在)
sys.path.insert(0, str(ROOT))

PY = sys.executable

PRESETS = {"z": 20, "x": 100, "c": 500}


def hr(char="─", n=58):
    print(char * n)


def precheck():
    from bot.records import open_store
    store = open_store()
    def log(line):
        if not store.log(line):
            print("[!] 日志写入失败: " + store.last_error)
        print(line)
    try:
        return _precheck(log)
    finally:
        store.close()


def _precheck(log):
    """环境自检, 返回 (ok, Device 或 None)。"""
    hr("═")
    log("环境自检")
    hr("═")

    try:
        import PIL  # noqa: F401
        import numpy  # noqa: F401
        import cv2  # noqa: F401
        log("[ok] 依赖库 PIL / numpy / cv2 就绪")
    except ImportError as e:
        log("[X] 缺少依赖库: %s" % e)
        log("    修复: %s -m pip install pillow numpy opencv-python-headless" % PY)
        return False, None

    pts = ROOT / "point_2026.lua"
    if pts.exists():
        log("[ok] 坐标字典 point_2026.lua 存在")
    else:
        log("[X] 找不到 point_2026.lua")
        return False, None

    from bot.device import Device
    from console.run_bot import load_preferences
    cfg = load_preferences()
    try:
        dev = Device(index=cfg.get("mumu_index"), mumu_dir=cfg.get("mumu_dir") or None, log=log)
    except RuntimeError as e:
        log("[X] %s" % e)
        return False, None

    if not dev.is_running():
        ans = input("    模拟器未启动, 现在启动? (Y/n): ").strip().lower()
        if ans in ("", "y", "yes"):
            log("    启动中 (首次约 20~60 秒) ...")
            if not dev.launch():
                log("[X] 启动失败")
                return False, None
        else:
            log("[!] 未启动, 退出。可先手动打开模拟器再运行。")
            return False, None
    else:
        log("[ok] 实例 %d 运行中" % dev.index)

    if not dev.connect():
        log("[X] ADB 连接失败，请检查 MuMu 路径和模拟器连接，重启模拟器后重试。")
        return False, None
    log("[ok] adb 已连接: %s" % dev.serial)

    try:
        focus = dev.foreground_package() or ""
        if "epicseven" in focus:
            log("[ok] 游戏已在前台")
        else:
            log("[!] 游戏不在前台 (当前: %s)" % (focus or "未知"))
            log("    助手会尝试自动处理, 但建议先手动登录游戏")
    except Exception:
        pass

    log("[!] 提醒: 大厅壁纸需为默认咖啡馆主题, 否则大厅识别会失败 (可在游戏中更换)")

    return True, dev


def run_bot(argv):
    """转调 run_bot.main, 复用全部命令行逻辑。"""
    sys.argv = ["run_bot.py"] + argv
    import run_bot
    try:
        return run_bot.main()
    except KeyboardInterrupt:
        print("\n[!] 已中断")
        return 130


def confirm_and_run(count, ref_debug=False, buy_friend=False):
    print("将刷 %d 次 (最多消耗天空石 %d + 书签/奖牌的金币)%s" %
          (count, count * 3, " [调试:计数友情点数]" if ref_debug and not buy_friend else ""))
    if buy_friend:
        print("同时购买友情点数：每份 50 点，额外消耗 18,000 金币")
    if input("确认开始? (Y/n): ").strip().lower() in ("", "y", "yes"):
        if buy_friend:
            print("友情点数通常不需要专门刷取，购买会额外消耗大量金币。")
            if input("仍要购买友情点数? (y/N): ").strip().lower() not in ("y", "yes"):
                return
        hr()
        run_bot(["--launch", "--max-refresh", str(count),
                 "--buy-friend" if buy_friend else "--no-buy-friend"] +
                (["--ref"] if ref_debug else []))


def main():
    ref_debug = False   # 调试-计数友情点数 (默认关)
    buy_friend = False  # 每次任务都要明确开启，不沿用 GUI 或上次任务。
    while True:
        print()
        hr("═")
        print("  e7 刷书签机器人  —  主菜单")
        hr("═")
        print("  说明: 自动刷新秘密商店并购买 誓约书签(184,000金) / 神秘奖牌(280,000金)")
        print("        每次刷新消耗 3 天空石; 刷取次数到上限自动停止并结算")
        print("        运行中按 Ctrl+C 随时中断")
        print("        前提: 游戏已登录, 已关闭「大厅观赏模式」, 模拟器分辨率 1280x720")
        print("        前提: 大厅壁纸保持默认咖啡馆主题 (大厅识别依赖背景)")
        hr("─")
        print("  z    刷 20 次")
        print("  x    刷 100 次")
        print("  c    刷 500 次")
        print("  数字 直接指定次数 (如 37)")
        print("  d    dry-run 识别自检 (不花钱)")
        print("  f    购买友情点数  [当前: %s]" % ("开" if buy_friend else "关"))
        print("  g    调试-计数友情点数  [当前: %s]" % ("开" if ref_debug else "关"))
        print("  q    退出")
        choice = input("选择: ").strip().lower()

        if choice == "q":
            return 0
        elif choice == "f":
            buy_friend = not buy_friend
            print("购买友情点数: %s" % ("开，每份 50 点、18,000 金币；跳过计数验证" if buy_friend else "关"))
            continue
        elif choice == "g":
            ref_debug = not ref_debug
            print("调试-计数友情点数: %s" %
                  ("开 (运行时对友情点数点击购买→取消, 不花金币)" if ref_debug else "关"))
            continue
        elif choice == "d":
            ok, _ = precheck()
            if ok:
                hr()
                run_bot(["--dry-run", "--launch", "--buy-friend" if buy_friend else "--no-buy-friend"] +
                        (["--ref"] if ref_debug else []))
                buy_friend = False
        elif choice in PRESETS:
            ok, _ = precheck()
            if ok:
                hr()
                confirm_and_run(PRESETS[choice], ref_debug, buy_friend)
                buy_friend = False
        elif choice.isdigit() and int(choice) > 0:
            ok, _ = precheck()
            if ok:
                hr()
                confirm_and_run(int(choice), ref_debug, buy_friend)
                buy_friend = False
        else:
            print("无效选择")

        print()
        input("──── 按回车返回菜单 ────")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[!] 已退出")
        sys.exit(130)
