# 对应源码与库替换说明

本助手使用 Qt／PySide6 6.10.3 的开源动态库。LGPLv3 和其纳入的 GPLv3 原文随许可资料保存，适用权利与条件以原文为准。

## 获取对应源码

维护者分发使用包时，须在同一下载位置同时提供 **E7BookmarkBot-third-party-sources.zip**。该包由构建流程生成，内含本版 Qt Base、SVG、Image Formats、Translations 与 PySide／Shiboken 的官方原始源码归档，以及来源和 SHA256 清单。

普通使用者运行助手不需要下载源码包。需要研究、修改或重新构建库时，可下载源码包；文件校验值见构建记录中的 `third_party.source_sha256`。获取遇到问题可通过设置中的联系方式反馈。

每份源码归档的上游地址、官方校验地址及 SHA256 同时保存在本目录 `manifest.json`。上游链接用于核对来源，正式分发时仍应由维护者一并提供已核对的源码包。

## 替换兼容的库

1. 先结束刷取并关闭助手，备份整个程序文件夹和其中的设置、数据。
2. 解开上述源码包。各项目的构建说明位于 Qt 模块的 `README`、`CMakeLists.txt`，以及 PySide 的 `README.md`、`build_scripts/` 和文档中。Qt 官方 Windows 构建说明见 <https://doc.qt.io/qt-6.10/windows-building.html>，PySide 构建说明见 <https://doc.qt.io/qtforpython-6.10/building_from_source/index.html>。
3. 为 Windows x64 构建与本包 Qt 6.10.3、PySide6 6.10.3、CPython 3.9 相兼容的库，保留相容的编译器运行库和插件接口；同时更新受影响的库及插件。
4. 用新库替换 `_internal/PySide6/`、`_internal/shiboken6/` 中对应的 DLL／Python 扩展及相关插件；保持原有相对目录和文件名。助手不以库文件哈希阻止运行兼容的修改版本。
5. 先启动界面、检查设置及历史，再按需要运行程序自检。涉及识别自检或实际刷取时，仍应先确认账号与模拟器状态。

这些说明支持库修改、重新链接及运行修改版本的权利，不限制 LGPL 允许的相关调试或逆向操作。跨版本、跨接口的任意 DLL 替换可能无法加载；兼容性需要按实际构建验证。
