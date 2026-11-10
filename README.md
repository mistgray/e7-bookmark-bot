# e7 书签助手

Windows＋MuMu 上的《第七史诗》国服秘密商店助手，使用图色识别和 ADB 操作，自动刷新商店并购买誓约书签、神秘奖牌。

当前功能基线为 **v3.13.7**，GUI 使用 PySide6。项目先面向小范围试用，以刷取稳定性为主，可逐步完善历史运势、统计和界面体验。Python＋模拟器是持续发展的主线；APK 没有确定开发计划或实现承诺。

## 使用前准备

- 使用 Windows 64 位系统与 MuMu 模拟器，能够定位 MuMu 的 `nx_main` 目录及 `MuMuManager.exe`。
- 模拟器分辨率设置为 **1280 × 720，DPI 240**。
- 游戏关闭“大厅观赏模式”，大厅使用咖啡馆主题。
- 手动完成游戏账号登录。

当前资源针对国服界面。其他服务器、分辨率、主题和模拟器版本的兼容范围需要分别验证。建议一次只让一个刷取任务控制同一模拟器。

## 运行已有程序

拿到打包程序后，保留整个 `E7BookmarkBot` 文件夹，运行其中的 `E7BookmarkBot.exe`；仅复制 exe 会缺少依赖与资源。本机已安装的版本位于 `release/E7BookmarkBot/`，打包程序不随源码仓库提交。

首次启动按引导选择 MuMu 路径并完成前置设置。模拟器未启动、游戏不在前台时，也可以开始任务，助手会尝试启动和恢复；需要登录时仍由使用者手动处理。

选择预设次数或输入自定义次数，确认资源消耗后开始。点击“停止”会发出停止请求，在检查点收尾并显示已有统计。结算、运行日志和顶部“历史”入口可查看结果。

默认开启快速刷取，优先使用 MuMu 原生截图、提前识别和下滑到位判断。发现购买目标后会等待 1 秒，再用新图确认并补查同屏商品。暂时中断时先恢复游戏并核对刷新结果，再尝试重新开启；接口不可用或恢复后再次失败时，本局使用普通模式。正常免费刷新保持快速刷取。设置 → 运行中可关闭快速刷取。

“识别自检”会连接模拟器，可能启动或导航到秘密商店并检查当前画面，不购买、不刷新。“测试运势”则只生成模拟样本，不控制游戏。详细区别见 [行为说明](docs/behavior.md)。

## 从源码运行

当前维护基线为 Windows x64、Python 3.9 系列。Git 与匹配的 Python 需要先安装；依赖版本由 [requirements.txt](requirements.txt) 固定。

在 PowerShell 中执行：

```powershell
git clone https://github.com/mistgray/e7-bookmark-bot.git
cd e7-bookmark-bot
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup.ps1
.\.venv\Scripts\python.exe gui\gui_qt.py
```

若 Python 不在 PATH 或下载受网络影响，可指定解释器、使用离线安装包，具体见 [开发说明](docs/development.md#维护环境)。该安装入口建立项目专用 `.venv`。

## 命令行入口

在完成项目环境安装后，双击 `console/run_bot.bat` 进入菜单。它优先使用项目 `.venv`，其次使用系统 Python。

也可以在项目根目录执行以下命令。帮助命令不连接模拟器；其余示例会连接并可能启动模拟器或游戏：

```powershell
.\.venv\Scripts\python.exe console\run_bot.py --help
.\.venv\Scripts\python.exe console\run_bot.py --launch --dry-run
.\.venv\Scripts\python.exe console\run_bot.py --launch --max-refresh 100
.\.venv\Scripts\python.exe console\run_bot.py --launch --max-refresh 100 --no-fast
```

运行中使用 Ctrl+C 请求停止。GUI 和命令行共用核心，但预检、启动参数及呈现方式分别处理。

## 数据与历史

源码配置位于项目根目录 `config.json`；打包程序配置位于 exe 旁边的 `config.json`。两份配置分别保存。

日志、历史和故障资料默认共用 `%LOCALAPPDATA%/E7Helper`。从助手的“打开日志文件夹”入口可定位；重新打包或移动程序不会因此自动搬动历史目录。

真实刷取结束时保存一份阶段耗时汇总，与本局日志同目录，文件名以 `.performance.json` 结尾；界面仅追加一行速度摘要。计时范围与轮次分组见 [行为说明](docs/behavior.md#阶段耗时统计)。

“刷取历史”提供每局详情、累计与近期运势，以及书签、奖牌和资源消耗汇总。模拟记录默认隐藏，开启后会参与汇总并注明模拟数据。日志清理与历史删除是不同操作，计数口径、近期窗口、模拟和清理范围见 [行为说明](docs/behavior.md)。

## 验证与打包

在项目根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\test.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\build.ps1
```

测试使用独立源码及数据目录，不连接真实模拟器。打包先执行回归，再构建和运行程序自检，结果写入 `builds/`；默认要求源码已提交，不自动替换 `release/`。完整说明见 [开发维护说明](docs/development.md)。

## 验证与兼容范围

- 识图依赖游戏界面和前置设置，更新或主题变化后需要重新验证。
- 签到、购买及刷新弹窗、断线提示、公告和页面偏离的处理步骤见 [恢复流程](docs/behavior.md#恢复总流程)。
- 长时间真实刷取、自然掉线及具体环境兼容范围，通过后续试用逐项记录；识图和速度数据应附助手版本、环境和样本，便于比较。

v2.x CustomTkinter 是未正式投入使用的内部原型；v3.0 起切换为当前 PySide6 路线。版本变化见 [CHANGELOG](CHANGELOG.md)。

## 文档与许可

- [开发维护说明](docs/development.md)：模块、环境、测试、构建和工作区规范。
- [短期待办](docs/todo.md)：近期任务与优先顺序，中长期事项由开发说明维护。
- [行为与统计口径](docs/behavior.md)：刷取、购买、刷新确认、恢复分支，以及统计、运势、历史和日志清理。
- [项目接手约定](AGENTS.md)：后续 AI 和开发者的简短入口。
- [本次整理计划与记录](docs/workspace-cleanup-plan.md)：整理范围、备份和执行结果。

本项目自行编写的代码采用 [MIT 许可证](LICENSE)。功能设计参考及第三方素材说明见 [NOTICE](NOTICE.md)。
