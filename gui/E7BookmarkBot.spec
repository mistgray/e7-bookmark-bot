# -*- mode: python ; coding: utf-8 -*-
# E7BookmarkBot.spec —— onedir + windowed 打包配置
# 构建:  gui39 venv 的 pyinstaller gui/E7BookmarkBot.spec --noconfirm
# 注意: pathex 相对 CWD 解析而 datas 相对 spec 目录, 统一用 SPECPATH 锚定项目根。

import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))   # 项目根

datas = [
    (os.path.join(ROOT, "point_2026.lua"), "."),
    (os.path.join(ROOT, "bot/templates"), "bot/templates"),
    (os.path.join(SPECPATH, "icon.ico"), "."),   # 窗口图标
    (os.path.join(SPECPATH, "icons"), "gui/icons"),   # 统计区小图标
    (os.path.join(SPECPATH, "onboard"), "gui/onboard"),   # 引导页面截图
]

# Windows Qt 使用系统 ICU。隔离构建 PATH，避免收集 Poppler 等工具的同名 DLL。
build_path = os.environ.get("PATH", "")
if os.name == "nt":
    windows_root = os.environ.get("SystemRoot", r"C:\Windows")
    os.environ["PATH"] = os.pathsep.join([
        os.path.dirname(sys.executable),
        os.path.join(windows_root, "System32"),
        windows_root,
    ])
try:
    a = Analysis(
        [os.path.join(SPECPATH, "gui_qt.py")],
        pathex=[ROOT],
        binaries=[],
        datas=datas,
        hiddenimports=[],
        hookspath=[os.path.join(ROOT, "tools/pyinstaller_hooks")],
        hooksconfig={},
        runtime_hooks=[],
        excludes=[
            "tkinter.test", "unittest", "pydoc_data",
            "setuptools", "pkg_resources",        # 无用, 减体积
        ],
        noarchive=False,
    )
finally:
    os.environ["PATH"] = build_path
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="E7BookmarkBot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                       # upx 会显著增加杀软误报率, 不用
    console=False,                   # 隐藏 console, 日志全在 UI
    icon="icon.ico",
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="E7BookmarkBot",
)
