# e7 书签助手

> **适用范围：Windows 64 位电脑＋MuMu 模拟器＋《第七史诗》国服。**

自动刷新秘密商店，购买誓约书签、神秘奖牌，并记录刷取结果与运势。

当前版本：**v3.13.10**，小范围试用中。

## 使用前准备

- 模拟器分辨率设置为 **1280 × 720，DPI 240**。
- 游戏关闭“大厅观赏模式”，大厅使用咖啡馆主题。
- 手动完成游戏账号登录。

其他服务器、分辨率、主题和模拟器的兼容性尚待验证。一次只让一个刷取任务控制同一模拟器。

## 开始使用

1. 保留完整的 `E7BookmarkBot` 文件夹，运行其中的 `E7BookmarkBot.exe`。
2. 首次启动按引导选择 MuMu 路径并完成设置。
3. 选择刷取次数，确认资源消耗后开始。

模拟器或游戏尚未启动时，也可以开始任务，助手会尝试启动并进入商店；账号登录需要手动完成。点击“停止”后，助手会收尾并保留已确认的刷取统计。

快速刷取默认开启，可在“设置 → 运行”中调整。结算、运行日志和顶部“历史”入口可查看结果。

- **识别自检**：连接模拟器并检查商店画面，不购买、不刷新。
- **测试运势**：生成模拟刷取结果，不操作游戏。
- **刷取历史**：查看每局详情、累计与近期运势，以及书签、奖牌和资源消耗。模拟记录默认隐藏，开启显示后参与汇总。

## 数据与历史

日志和刷取历史默认保存在 `%LOCALAPPDATA%/E7Helper`，可通过助手中的“打开日志文件夹”定位。清理日志不会删除刷取历史。

设置保存在 exe 旁的 `config.json`；从源码运行时，保存在项目根目录。移动程序时保留配置文件，日志和历史仍在上面的独立目录。

刷取、恢复、运势和统计的详细规则见 [机制说明](docs/behavior.md)。

<details>
<summary>从源码运行（可选）</summary>

先安装 Git 和 Python 3.9，在 PowerShell 中执行：

```powershell
git clone https://github.com/mistgray/e7-bookmark-bot.git
cd e7-bookmark-bot
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\setup.ps1
.\.venv\Scripts\python.exe gui\gui_qt.py
```

安装完成后，也可双击 `console/run_bot.bat` 使用命令行菜单；运行中按 Ctrl+C 请求停止。

</details>

本项目自行编写的代码采用 [MIT 许可证](LICENSE)。功能设计参考及第三方素材说明见 [NOTICE](NOTICE.md)。
