#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
e7_probe.py —— 第七史诗(e7Helper)"刷书签"点位兼容性校验工具

用途:
    把 e7Helper 里 point.lua 的图色点位(多点比色 cmp_ / 多点找色 mul_ / OCR 区域)
    直接叠加到当前 MuMu 模拟器的实时截图上, 逐点采样真实像素并判定是否仍然命中。
    这是评估"原有实现是否还能复用"的最快手段 —— 不用改一行 Lua 就能知道
    哪些点位已失效、失效了多少。

依赖:
    Python 3.8+;  Pillow(可选, 仅用于输出叠加标注图)

用法:
    python e7_probe.py                     # 自动找 MuMu + 用仓库自带 point.lua
    python e7_probe.py --index 0           # 指定模拟器索引
    python e7_probe.py --point path.lua    # 指定 point.lua 路径
    python e7_probe.py --launch            # 若模拟器未启动则先启动
    python e7_probe.py --focus bookmark    # 只校验"刷书签"流程用到的点位
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------- 常量

# 原脚本的参考分辨率。point.lua 里所有坐标都是基于这个尺寸的。
REF_W, REF_H = 1280, 720

# 懒人精灵 cmpColorEx / findMultiColor 的默认相似度是 0.95。
# 换算成单通道最大允许偏差: (1 - 0.95) * 255 ≈ 12
DEFAULT_TOL = 12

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


# ---------------------------------------------------------------- 定位模拟器

def find_mumu():
    """返回 (MuMuManager.exe, adb.exe) 路径。"""
    cands = list(MUMU_GUESS)
    # 环境变量兜底
    for env in ("MUMU_HOME", "MUMU_PATH"):
        if os.environ.get(env):
            cands.insert(0, os.environ[env])
    for d in cands:
        mgr = Path(d) / "MuMuManager.exe"
        adb = Path(d) / "adb.exe"
        if mgr.exists():
            return mgr, (adb if adb.exists() else None)
    return None, None


def run(cmd, timeout=60):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=timeout)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def mumu_json(mgr, args):
    rc, out = run([str(mgr)] + args)
    out = out.strip()
    start = out.find("{")
    if start < 0:
        return None
    try:
        return json.loads(out[start:])
    except Exception:
        return None


def get_instances(mgr):
    d = mumu_json(mgr, ["info", "-v", "all"])
    return d or {}


def get_adb_port(mgr, index):
    """MuMuManager 的 adb -v <n> 不带子命令时输出端口信息。"""
    rc, out = run([str(mgr), "adb", "-v", str(index)])
    m = re.search(r"(\d{4,5})", out)
    if m:
        return int(m.group(1))
    # 官方规则: 0 号 16384, 之后 +32
    return 16384 + 32 * int(index)


def adb_connect(adb, port):
    run([str(adb), "connect", "127.0.0.1:%d" % port], timeout=30)
    rc, out = run([str(adb), "devices"])
    return ("127.0.0.1:%d" % port) in out


def screencap(adb, port):
    """用 exec-out 直取 PNG 字节流, 比 push/pull 快。"""
    serial = "127.0.0.1:%d" % port
    env = dict(os.environ)
    p = subprocess.run([str(adb), "-s", serial, "exec-out", "screencap", "-p"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=60, env=env)
    data = p.stdout
    # 部分 adb 版本会把 CRLF 混进二进制流
    data = data.replace(b"\r\n", b"\n") if data[:8] != b"\x89PNG\r\n\x1a\n" else data
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise RuntimeError("截图失败, 返回的不是 PNG(前 32 字节: %r)" % data[:32])
    return data


# ---------------------------------------------------------------- 解析 point.lua

RE_CMP = re.compile(r'^\s*(cmp_[^\s=]+)\s*=\s*"([0-9A-Fa-f|,\s]+)"\s*,?\s*$')
RE_MUL = re.compile(r'^\s*(mul_[^\s=]+)\s*=\s*\{\s*"([0-9A-Fa-f]{6})"\s*,\s*"([^"]*)"\s*\}\s*,?\s*$')
RE_OCR = re.compile(r'^\s*(ocr_[^\s=]+)\s*=\s*\{\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\}\s*,?\s*$')
RE_XY = re.compile(r'^\s*(?:img_)?([^\s=]+)\s*=\s*\{\s*(\d+)\s*,\s*(\d+)\s*\}\s*,?\s*$')


def parse_points(text):
    """解析 point.lua, 返回 {'cmp': {name:[(x,y,'RRGGBB'),...]}, 'mul': {...}, 'ocr': ..., 'xy': ...}"""
    out = {"cmp": {}, "mul": {}, "ocr": {}, "xy": {}}
    for line in text.splitlines():
        line = line.rstrip()
        if not line or line.lstrip().startswith("--"):
            continue
        # 去掉行尾 Lua 注释: -- xxx  (注意别误伤字符串里的 "--", 但点位行不含)
        if "--" in line:
            line = line.split("--", 1)[0].rstrip()
        if not line:
            continue
        m = RE_MUL.match(line)
        if m:
            name, first, rest = m.group(1), m.group(2), m.group(3)
            out["mul"][name] = _parse_mul(first, rest)
            continue
        m = RE_CMP.match(line)
        if m:
            name, val = m.group(1), m.group(2)
            pts = []
            ok = True
            for seg in val.split(","):
                seg = seg.strip()
                if not seg:
                    continue
                parts = seg.split("|")
                if len(parts) != 3:
                    ok = False
                    break
                try:
                    pts.append((int(parts[0]), int(parts[1]), parts[2].upper()))
                except ValueError:
                    ok = False
                    break
            if ok and pts:
                out["cmp"][name] = pts
            continue
        m = RE_OCR.match(line)
        if m:
            out["ocr"][m.group(1)] = [int(m.group(i)) for i in range(2, 6)]
            continue
        m = RE_XY.match(line)
        if m:
            out["xy"][m.group(1)] = (int(m.group(2)), int(m.group(3)))
    return out


def _parse_mul(first, rest):
    """mul_ 的偏移串: 每 3 个以 | 分隔的段组成一组 (dx, dy, RRGGBB)。"""
    toks = rest.split("|")
    pts = [(0, 0, first.upper())]
    for i in range(0, len(toks) - 2, 3):
        try:
            dx = int(toks[i]); dy = int(toks[i + 1]); c = toks[i + 2]
        except ValueError:
            break
        if not re.fullmatch(r"[0-9A-Fa-f]{6}", c):
            break
        pts.append((dx, dy, c.upper()))
    return pts


def extract_bookmark_targets(path_lua_text):
    """从 path.lua 的 path.刷书签 函数体里抽出引用到的 point 名字。

    只取"单个 token"字符串字面量(不含空白/换行), 避免中文注释里的引号造成错配。
    """
    m = re.search(r'path\.刷书签\s*=\s*function(.*?)\npath\.[^\s=]+\s*=\s*function',
                  path_lua_text, re.S)
    if not m:
        return set()
    body = m.group(1)
    names = set(re.findall(r"'([^'\s]{1,32})'", body))
    names |= set(re.findall(r'"([^"\s]{1,32})"', body))
    # 去掉明显不是点位名的
    return {n for n in names if not n.startswith(".") and n not in ("", "|")}


# ---------------------------------------------------------------- 颜色采样

def rgb_from_hex(h):
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def sample(px, sx, sy):
    """px: (r,g,b) 或 PIL Image。sx,sy 为参考坐标系(1280x720)下的点。"""
    return None


def load_image(png_bytes):
    try:
        from PIL import Image
    except ImportError:
        return None
    import io
    return Image.open(io.BytesIO(png_bytes)).convert("RGB")


def to_real(x, y, img):
    w, h = img.size
    return int(round(x * w / REF_W)), int(round(y * h / REF_H))


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", type=int, default=0, help="模拟器索引, 默认 0")
    ap.add_argument("--point", default=None, help="point.lua 路径")
    ap.add_argument("--path-lua", default=None, help="path.lua 路径(用于筛出刷书签点位)")
    ap.add_argument("--tol", type=int, default=DEFAULT_TOL, help="单通道容差, 默认 12")
    ap.add_argument("--launch", action="store_true", help="未启动则先启动模拟器")
    ap.add_argument("--focus", choices=["all", "bookmark"], default="all")
    ap.add_argument("--out", default="out", help="输出目录")
    ap.add_argument("--image", default=None,
                    help="离线模式: 直接分析本地截图/GIF(不连模拟器), 用于验证工具本身")
    ap.add_argument("--mumu-dir", default=None, help="手动指定 MuMu 的 nx_main 目录")
    args = ap.parse_args()

    here = Path(__file__).resolve().parent
    root = here.parent

    point_lua = Path(args.point) if args.point else (root / "_ref" / "src" / "point.lua")
    path_lua = Path(args.path_lua) if args.path_lua else (root / "_ref" / "src" / "path.lua")

    print("=" * 68)
    print("e7Helper 刷书签点位兼容性校验")
    print("=" * 68)

    inst = {}
    shot = None
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = root / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.image:
        # ---- 离线模式: 直接用本地图片
        src = Path(args.image)
        if not src.is_absolute():
            src = root / src
        print("[0] 离线模式, 图像: %s" % src)
        img = load_image(src.read_bytes())
        if img is None:
            print("[X] 读取图片失败(需要 Pillow 且为 PNG/GIF/BMP)")
            return 2
        print("    尺寸: %dx%d" % img.size)
        if img.size != (REF_W, REF_H):
            print("    [!] 非参考分辨率 %dx%d, 坐标按比例换算(仅结构校验用)" % (REF_W, REF_H))
        shot = src
    else:
        img = None

    # 1. 定位模拟器
    if args.mumu_dir:
        mgr = Path(args.mumu_dir) / "MuMuManager.exe"
        adb = Path(args.mumu_dir) / "adb.exe"
        mgr = mgr if mgr.exists() else None
        adb = adb if adb and adb.exists() else None
    else:
        mgr, adb = (None, None) if args.image else find_mumu()

    if not args.image:
        if not mgr:
            print("[X] 没找到 MuMuManager.exe。用 --mumu-dir 指定, 或设 MUMU_HOME 环境变量。")
            print("    常见位置: <盘>:\\Program Files\\Netease\\MuMu\\nx_main\\")
            return 2
        print("[1] MuMuManager : %s" % mgr)
        print("    adb         : %s" % adb)

        # 2. 实例状态
        info = get_instances(mgr)
        inst = info.get(str(args.index)) or {}
        if not inst:
            print("[X] 索引 %d 不存在, 现有: %s" % (args.index, list(info.keys())))
            return 2
        print("[2] 实例 %s: %s  android=%s  已启动=%s" % (
            args.index, inst.get("name"), inst.get("android_version"),
            inst.get("is_android_started")))

        if not inst.get("is_android_started"):
            if args.launch:
                print("    -> 未启动, 正在启动 ...")
                run([str(mgr), "control", "-v", str(args.index), "launch"], timeout=240)
                import time
                for _ in range(60):
                    time.sleep(5)
                    if (get_instances(mgr).get(str(args.index)) or {}).get("is_android_started"):
                        break
                print("    -> 启动完成")
            else:
                print("[X] 模拟器未启动。加 --launch 自动启动, 或先手动打开。")
                return 2

        if not adb:
            print("[X] 同目录下没找到 adb.exe")
            return 2

        # 3. 连接 adb + 截图
        port = get_adb_port(mgr, args.index)
        print("[3] adb 端口 %d, 连接中 ..." % port)
        if not adb_connect(adb, port):
            print("[X] adb 连接失败。确认 设置中心-其他-ROOT权限 已开启。")
            return 2
        png = screencap(adb, port)
        shot = out_dir / "screen.png"
        shot.write_bytes(png)
        print("[4] 截图已保存: %s  (%d 字节)" % (shot, len(png)))
        img = load_image(png)
        if img is None:
            print("[!] 未安装 Pillow, 只做颜色采样, 不输出标注图。 pip install pillow")
        else:
            print("    图像尺寸: %dx%d" % img.size)
            if img.size != (REF_W, REF_H):
                print("    [!] 与参考分辨率不一致, 坐标已按比例换算。")

    # 4. 解析点位
    if not point_lua.exists():
        print("[X] 找不到 point.lua: %s" % point_lua)
        return 2
    pts = parse_points(point_lua.read_text(encoding="utf-8", errors="replace"))
    print("[5] point.lua 解析: cmp=%d  mul=%d  ocr=%d  xy=%d" % (
        len(pts["cmp"]), len(pts["mul"]), len(pts["ocr"]), len(pts["xy"])))

    focus = set()
    if args.focus == "bookmark" and path_lua.exists():
        focus = extract_bookmark_targets(path_lua.read_text(encoding="utf-8", errors="replace"))
        print("    刷书签流程引用到的名字: %d 个" % len(focus))

    # 5. 逐点校验
    results = []   # (name, kind, detail, passed, worst_diff)

    def focused(name):
        if args.focus != "bookmark":
            return True
        if name in focus:
            return True
        # 允许前缀匹配(cmp_国服神秘商店立即更新 等)
        return any(name.endswith(f) or f.endswith(name) for f in focus if f)

    for name, plist in sorted(pts["cmp"].items()):
        if not focused(name):
            continue
        bad, worst, detail = [], 0, []
        for (x, y, hexc) in plist:
            if img is None:
                break
            rx, ry = to_real(x, y, img)
            if not (0 <= rx < img.size[0] and 0 <= ry < img.size[1]):
                bad.append((x, y, hexc, "out-of-screen"))
                continue
            got = img.getpixel((rx, ry))
            exp = rgb_from_hex(hexc)
            d = max(abs(got[i] - exp[i]) for i in range(3))
            worst = max(worst, d)
            detail.append("(%d,%d) exp#%s got#%02X%02X%02X d=%d" %
                          (x, y, hexc, got[0], got[1], got[2], d))
            if d > args.tol:
                bad.append((x, y, hexc, d))
        results.append((name, "cmp", len(plist), len(bad), worst, detail))

    for name, plist in sorted(pts["mul"].items()):
        if not focused(name):
            continue
        if img is None:
            continue
        # 多点找色: 以屏幕内所有候选锚点做粗匹配很贵, 这里只报"锚点色是否存在"的近似结论
        ox, oy, hexc = plist[0]
        exp = rgb_from_hex(hexc)
        found = False
        step = 4
        for ry in range(0, img.size[1], step):
            for rx in range(0, img.size[0], step):
                got = img.getpixel((rx, ry))
                if max(abs(got[i] - exp[i]) for i in range(3)) <= args.tol:
                    found = True
                    break
            if found:
                break
        results.append((name, "mul", len(plist), 0 if found else 1,
                        -1, ["锚点色 #%s %s" % (hexc, "在画面中出现" if found else "未出现")]))

    for name, box in sorted(pts["ocr"].items()):
        if not focused(name):
            continue
        x1, y1, x2, y2 = box
        note = "OCR 区域 %d,%d-%d,%d —— 需在游戏内确认文案是否仍存在" % (x1, y1, x2, y2)
        if img is not None:
            r1 = to_real(x1, y1, img); r2 = to_real(x2, y2, img)
            crop = img.crop((r1[0], r1[1], r2[0], r2[1]))
            crop.save(out_dir / ("ocr_%s.png" % re.sub(r"[^\w]", "_", name)))
        results.append((name, "ocr", 0, 0, -1, [note]))

    # 6. 出报告
    total_cmp = sum(1 for r in results if r[1] == "cmp")
    ok_cmp = sum(1 for r in results if r[1] == "cmp" and r[3] == 0)

    lines = []
    lines.append("# e7Helper 点位兼容性报告")
    lines.append("")
    lines.append("- 模拟器: 索引 %s, %s, Android %s" % (args.index, inst.get("name"), inst.get("android_version")))
    lines.append("- 截图: `%s` 尺寸 %s" % (shot.name, img.size if img else "n/a"))
    lines.append("- 参考分辨率: %dx%d, 单通道容差: %d" % (REF_W, REF_H, args.tol))
    lines.append("- 多点比色(cmp_)通过率: **%d/%d**" % (ok_cmp, total_cmp))
    lines.append("")
    lines.append("## 结果")
    lines.append("")
    lines.append("| 名字 | 类型 | 点数 | 失配点 | 最大偏差 | 结论 |")
    lines.append("|---|---|---|---|---|---|")
    for name, kind, n, bad, worst, detail in results:
        if kind == "cmp":
            verdict = "✅ 命中" if bad == 0 else ("⚠️ 部分失配" if bad < n else "❌ 全失配")
            lines.append("| `%s` | %s | %d | %d | %s | %s |" %
                         (name, kind, n, bad, worst, verdict))
        elif kind == "mul":
            lines.append("| `%s` | %s | %d | - | - | %s |" %
                         (name, kind, n, "✅ 锚点色存在" if bad == 0 else "❓ 锚点色未见"))
        else:
            lines.append("| `%s` | %s | - | - | - | 📄 需人工确认 |" % (name, kind))

    lines.append("")
    lines.append("## 明细")
    lines.append("")
    for name, kind, n, bad, worst, detail in results:
        lines.append("### `%s`" % name)
        for d in detail:
            lines.append("- %s" % d)
        lines.append("")

    report = out_dir / "probe_report.md"
    report.write_text("\n".join(lines), encoding="utf-8")
    print("[6] 报告: %s" % report)

    # 7. 标注图
    if img is not None:
        try:
            from PIL import ImageDraw
            ann = img.copy()
            dr = ImageDraw.Draw(ann)
            for name, kind, n, bad, worst, detail in results:
                if kind != "cmp":
                    continue
                for (x, y, hexc) in pts["cmp"][name]:
                    rx, ry = to_real(x, y, ann)
                    exp = rgb_from_hex(hexc)
                    got = ann.getpixel((rx, ry))
                    d = max(abs(got[i] - exp[i]) for i in range(3))
                    col = (0, 200, 0) if d <= args.tol else (255, 0, 0)
                    dr.ellipse([rx - 4, ry - 4, rx + 4, ry + 4], outline=col, width=2)
            for name, box in pts["ocr"].items():
                if not focused(name):
                    continue
                x1, y1, x2, y2 = box
                r1 = to_real(x1, y1, ann); r2 = to_real(x2, y2, ann)
                dr.rectangle([r1[0], r1[1], r2[0], r2[1]], outline=(0, 128, 255), width=2)
            ann_path = out_dir / "probe_overlay.png"
            ann.save(ann_path)
            print("[7] 标注图: %s  (绿=命中 红=失配 蓝框=OCR区域)" % ann_path)
        except Exception as e:
            print("[!] 标注图生成失败: %s" % e)

    print("=" * 68)
    print("结论: %d/%d 个多点比色点位在当前画面上仍然命中。" % (ok_cmp, total_cmp))
    print("注意: 截图必须停留在对应界面(此处应为'秘密商店')结论才有效。")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    sys.exit(main())
