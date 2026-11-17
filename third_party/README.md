# 第三方组件与许可

本助手自行编写的代码采用根目录的 MIT 许可。下列运行库保留各自的版权和许可；原始文本位于本目录的 `licenses/`，完整文件清单及 SHA256 见 `manifest.json`。

| 组件 | 版本 | 许可与资料 |
|---|---|---|
| CPython 及 Windows 运行组件 | 3.9.2 | Python Software Foundation、Windows 发行物附加条款及官方组件声明，见 `licenses/python/` |
| NumPy、OpenBLAS、LAPACK、GCC 运行库 | 2.0.2 | BSD 等许可；GCC 运行库适用其运行库例外，见 `licenses/numpy/LICENSE.txt` |
| Pillow 及图像编解码组件 | 11.3.0 | MIT-CMU 及其随附组件许可，见 `licenses/pillow/LICENSE.txt` |
| OpenCV Python 绑定及 OpenCV | 5.0.0.93 | Python 绑定 MIT、OpenCV Apache-2.0 及随附组件条款，见 `licenses/opencv/` |
| Qt：Base、SVG、Image Formats、Translations | 6.10.3 | 采用适用的 LGPLv3 开源许可，另有各模块内第三方条款，见 `licenses/qt/` |
| PySide6、Shiboken6 | 6.10.3 | 采用 LGPLv3 开源许可及随附条款，见 `licenses/pyside/` |
| PyInstaller 引导程序 | 6.22.3 | GPL 附引导程序分发例外，见 `licenses/pyinstaller/COPYING.txt` |

Qt 与 PySide6 使用独立动态库，保留使用兼容修改版本替换库的权利；对应源码、来源和替换说明见 [源码与库替换说明](SOURCES.md)。本程序未修改这些第三方库的源码。Qt Virtual Keyboard 和 PDF 插件不在本助手的收集范围内。

Qt 的许可资料按上述模块保留上游许可文本、版权及第三方组件声明；其中的可选组件是否构建由上游二进制配置决定。实际分发的 Qt 动态库在每次构建记录的 `third_party.qt_libraries` 中列出。

本产品包含 OpenSSL Project 开发的软件、Eric Young 编写的加密软件及 Tim Hudson 编写的软件，并使用 FreeType Project 开发的软件。相关版权与条件保留在上述 Python、Pillow 和 Qt 原始资料中。

文档、图标和游戏识别素材另见根目录 [来源与声明](../NOTICE.md)。
