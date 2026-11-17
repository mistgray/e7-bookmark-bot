"""沿用 PyInstaller 官方 QtGui 收集，仅排除本助手未使用的两个插件。"""
from pathlib import Path

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
# 从插件入口排除，避免依赖分析再带入虚拟键盘、QML/Quick 和 PDF 引擎。
binaries = [(source, destination) for source, destination in binaries
            if Path(source).name.lower() not in {'qtvirtualkeyboardplugin.dll', 'qpdf.dll'}]
