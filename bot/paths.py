# -*- coding: utf-8 -*-
"""
paths.py —— 资源路径解析 (开发环境 / PyInstaller 打包环境统一)

- 资源文件 (只读): point_2026.lua, bot/templates/  → 打包后解包到 sys._MEIPASS
- 运行记录: 日志/截图/历史 → 程序所在目录的 data/
"""

import os
import sys
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)


def app_root() -> Path:
    """项目根目录 (开发) / exe 所在目录 (打包后)。"""
    if FROZEN:
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_root() -> Path:
    """只读资源的根: 打包后是 _MEIPASS 解包目录, 开发时是项目根。"""
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS", app_root()))
    return app_root()


def points_file() -> Path:
    return resource_root() / "point_2026.lua"


def templates_dir() -> Path:
    return resource_root() / "bot" / "templates"


def data_root() -> Path:
    """以程序位置定位数据，不受命令行工作目录影响；保留隔离测试覆盖。"""
    override = os.environ.get("E7_HELPER_DATA_DIR")
    return Path(override).expanduser().resolve() if override else app_root() / "data"


def data_dir() -> Path:
    d = data_root()
    d.mkdir(parents=True, exist_ok=True)
    return d
