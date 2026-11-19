#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_bot.py —— 刷书签机器人入口

用法:
    python run_bot.py --dry-run        # 只扫描识别, 不真买不刷新 (测试用)
    python run_bot.py                  # 正式运行 (默认 200 轮)
    python run_bot.py --max-refresh 50
    运行中按 Ctrl+C 随时中断。
"""

import argparse
import json
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent   # 项目根 (bot 包 / point_2026.lua 所在)
sys.path.insert(0, str(ROOT))

from bot.device import Device
from bot.mumu import MuMuError
from bot.bot import BookmarkBot, BotStopped
from bot import paths
from bot.records import open_store


def load_preferences():
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", type=int, help="MuMu 实例编号，省略时使用已保存的设置或唯一实例")
    ap.add_argument("--mumu-dir", help="MuMu 安装目录")
    ap.add_argument("--points", default=str(paths.points_file()))
    ap.add_argument("--max-refresh", type=int, default=200)
    ap.add_argument("--rest-every", type=int, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--dry-run", action="store_true",
                    help="只扫描识别, 不真买不刷新")
    ap.add_argument("--ref", action="store_true",
                    help="调试-计数友情点数 (购买→取消验证, 默认关)")
    friend = ap.add_mutually_exclusive_group()
    friend.add_argument("--buy-friend", dest="buy_friend", action="store_true",
                        help="购买友情点数，每份 50 点、18,000 金币")
    friend.add_argument("--no-buy-friend", dest="buy_friend", action="store_false",
                        help="不购买友情点数")
    ap.add_argument("--launch", action="store_true", help="模拟器未启动则先启动")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--fast", dest="fast_mode", action="store_true", help="开启快速刷取")
    mode.add_argument("--no-fast", dest="fast_mode", action="store_false", help="使用普通刷取模式")
    ap.set_defaults(fast_mode=None, buy_friend=False)
    args = ap.parse_args()

    preferences = load_preferences()
    mumu_dir = args.mumu_dir or preferences.get("mumu_dir") or None
    index = args.index
    if index is None and not args.mumu_dir:
        index = preferences.get("mumu_index")

    store = session = None
    log = print
    bot = None
    dev = None
    status, reason = "failed", ""
    try:
        dev = Device(index=index, mumu_dir=mumu_dir, log=log)
        store = open_store()
        session = store.start_run("dry_run" if args.dry_run else "real",
                                  args.max_refresh, "console", print)
        log = dev.log = session.log
        if args.rest_every is not None:
            log("[!] 参数 --rest-every 已停用，已忽略本次设置。")

        if not dev.is_running():
            if args.launch:
                if not dev.launch():
                    reason = "模拟器启动失败"
                    log("[X] " + reason)
                    return 2
            else:
                reason = "模拟器未启动, 加 --launch 或先手动打开"
                log("[X] " + reason)
                return 2
        if not dev.connect():
            reason = "adb 连接失败"
            log("[X] " + reason)
            return 2
        log("[ok] 模拟器已连接: %s" % dev.serial)

        cfg = {"max_refresh": args.max_refresh,
               "dry_run": args.dry_run,
               "ref_enabled": args.ref, "session": session}
        cfg["fast_mode"] = (bool(preferences.get("fast_mode", True))
                            if args.fast_mode is None else args.fast_mode)
        cfg["buy_friend"] = args.buy_friend

        bot = BookmarkBot(dev, args.points, cfg=cfg, log=log)

        if args.dry_run:
            log("=" * 60)
            log("DRY-RUN 模式: 只验证识别链路, 不真买不刷新")
            log("=" * 60)
            if not bot.ensure_ready():
                reason = "无法进入秘密商店"
                log("[X] " + reason)
                return 2
            log("[ok] 已停在秘密商店")
            if not bot.snap("dryrun_shop"):
                reason = "识别自检截图失败"
                log("[X] " + reason)
                bot.save_anomaly("dryrun_capture_fail")
                return 2
            log("     界面指纹: 商店=%s" % bot.in_shop())
            region = bot.p["region"]["商店_找色搜索区"]
            detected = list(bot.iter_targets(region))
            for t in bot.cfg["targets"]:
                hits = [position for name, position in detected if name == t]
                if hits:
                    for h in hits:
                        btn = bot._locate_button(h[1])
                        log("     发现 %-14s @%s  按钮%s 可买=%s" %
                              (t, h, btn, bot._button_available(*btn) if btn else False))
                else:
                    log("     %-14s 未检出" % t)
            log("[ok] dry-run 完成, 未发生任何购买/刷新")
            status = "completed"
            return 0

        bot.run()
        status, reason = bot.end_status, bot.end_reason
        return 0 if status == "completed" else 130 if status == "stopped" else 2
    except (KeyboardInterrupt, BotStopped):
        status = "stopped"
        log("[stop] 用户停止")
        return 130
    except MuMuError as error:
        reason = str(error)
        log("[X] " + reason)
        log("    可用 --mumu-dir 指定安装目录，用 --index 指定实例编号。")
        return 2
    except Exception as error:
        reason = repr(error)
        log("[X] 运行异常: %s\n%s" % (reason, traceback.format_exc()))
        if bot is not None:
            bot.save_anomaly("console_error")
        return 2
    finally:
        try:
            if dev is not None:
                dev.close()
        finally:
            try:
                finalize = getattr(bot, 'finish_diagnostics', None)
                if callable(finalize):
                    finalize(status, reason)
                if session is not None:
                    session.finish(bot.stats.as_dict() if bot is not None else None, status, reason)
            finally:
                if store is not None:
                    store.close()


if __name__ == "__main__":
    sys.exit(main())
