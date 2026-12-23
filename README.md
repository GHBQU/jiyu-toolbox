# 极域工具箱 v1.1


[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)

面向 **UOS Desktop 20 E / aarch64 / Deepin + KWin（Wayland）** 的极域课堂环境维护工具。
基于 Python 3 + PyQt5，四个按钮对应四项操作，操作结果会写入运行日志。

![界面预览（状态仅作示意）](assets/preview.png)

## 四个按钮

| 按钮 | 实际动作 | 说明 |
| --- | --- | --- |
| **解除断网限制** | `sudo rmmod cms_nf` | 先检测模块；未加载时提示“无需操作”。已加载时打开终端，在终端里输入 sudo 密码。 |
| **解除键盘限制** | `scripts/jcjpjy.sh --force`，随后后台运行 `scripts/jcjpjy.sh` | 先立即恢复键盘，再常驻守护；广播期间键盘再被禁用会自动恢复。卡片上的“停止”可结束守护。 |
| **广播半屏** | `python3 scripts/mythware-halfscreen.py` | 将当前屏幕广播改为居中的普通窗口；无需 root，结果直接显示在工具箱日志中。点击“使用说明”查看高级用法和环境问题。 |
| **强制杀进程** | `scripts/killer.sh`（`pkill -9 Student`） | 执行前会二次确认；目标进程属于其他用户时会在终端请求 sudo 权限。 |

“解除键盘限制”的守护进程会在关闭工具箱后继续运行；需要停止时点击卡片上的“停止”。

## 广播半屏的使用说明

1. 从 UOS / Deepin 桌面会话启动工具箱。
2. 等老师开始屏幕广播后，点击 **广播半屏 → 运行半屏**。
3. 脚本会取消全屏/最大化，调整窗口大小并在桌面可用区域居中。结果见下方运行日志。

默认宽、高各为屏幕尺寸的 **50%**，不是屏幕面积的一半。例如 1920×1080 屏幕的目标窗口为
960×540。脚本最小尺寸为 600×500；窗口自身的尺寸限制也可能影响最终大小。

按钮只执行一次。没有找到广播窗口时会显示提示并结束，不会持续等待，也不会启动后台守护。
如果极域随后把窗口恢复为全屏，可以再次点击，或在终端使用 `--watch`。
脚本通过 `xdotool`、`xprop` 和 libX11 操作 X11 / XWayland 广播窗口，不修改极域安装文件。
原生 Wayland 窗口无法通过这些 X11 工具调整。

在工具箱目录打开终端，可以使用：

```bash
# 单次半屏，与界面按钮相同
python3 scripts/mythware-halfscreen.py

# 持续保持半屏；没有广播时等待，按 Ctrl+C 停止
python3 scripts/mythware-halfscreen.py --watch

# 自定义窗口大小
python3 scripts/mythware-halfscreen.py --size 960x540

# 查看状态、列出候选窗口
python3 scripts/mythware-halfscreen.py --status
python3 scripts/mythware-halfscreen.py --list

# 恢复全屏（请先停止 --watch 守护）
python3 scripts/mythware-halfscreen.py --fullscreen
```

运行半屏脚本不需要 sudo。若提示缺少命令，在终端安装依赖：

```bash
sudo apt install xdotool x11-utils
```

若提示缺少 `DISPLAY`，请从有桌面的会话启动，不要在纯控制台或未连接桌面的 SSH 会话中运行。

## 启动与安装

在本目录打开终端：

```bash
./run.sh
```

安装到应用菜单和桌面（不需要 root）：

```bash
./install.sh
```

安装后从“开始菜单 → 极域工具箱”或桌面快捷方式启动。
文件会复制到 `~/.local/share/jiyu-toolbox`（设置了 `XDG_DATA_HOME` 时使用该目录），包含半屏脚本和本说明。
如果此前安装过旧版，请在更新后的目录重新执行 `./install.sh`，再重启工具箱。
安装器会生成适配安装路径的快捷方式；如果文件管理器提示“不受信任”，右键选择“允许启动”。

## 本次更新

- 原“安装 Node.js”卡片替换为“广播半屏”，移除界面里的 Node.js 检测和安装逻辑。
- `mythware-halfscreen.py` 已随工具箱放入 `scripts/`，移动或安装工具箱后不依赖上级目录的文件。
- 增加界面使用说明、依赖检查、运行日志和失败提示；执行失败时恢复按钮，便于重试。
- 修复解除断网限制时的闪退：终端脚本里 Bash `printf` 的 `%s` 曾被 Python 字符串格式化误解析，
  导致 `TypeError: not enough arguments for format string`。现已正确转义。
- 无法写入终端脚本、找不到终端或无法启动终端时显示错误提示。

旧的 `InstallNodeJS.sh` 和 `InstallNodeJS.original.sh` 保留在 `scripts/` 中，界面不再调用。

## 日志与文件

- `runtime/toolbox.log`：工具箱操作日志，包含半屏脚本输出。
- `runtime/keyboard-guard.log`：键盘守护日志。
- 点击“打开日志目录”可查看当前日志目录；程序目录不可写时自动使用用户状态目录。

主要文件：

```text
jiyu-toolbox/
├── jiyu_toolbox.py             # PyQt5 主程序
├── run.sh                      # 启动脚本
├── install.sh                  # 安装应用菜单/桌面快捷方式
├── README.md                   # 使用说明
├── assets/                     # 图标和界面预览
├── scripts/
│   ├── mythware-halfscreen.py   # 屏幕广播窗口化工具
│   ├── jcjpjy.sh               # 极域广播键盘守护
│   ├── killer.sh               # 结束 Student
│   ├── InstallNodeJS.sh        # 旧安装器，界面不再调用
│   └── InstallNodeJS.original.sh
├── tests/test_toolbox.py       # 不执行真实卸载/杀进程的回归测试
└── runtime/                    # 运行时日志（自动创建）
```

## 依赖与验证

- Python 3 + PyQt5（UOS 可安装 `python3-pyqt5`）。
- `deepin-terminal`（优先）或 `xterm`：用于需要 sudo 认证的操作。
- `bash`、`busctl`：用于键盘恢复和守护。
- `xdotool`、`xprop`（来自 `x11-utils`）、libX11：用于广播半屏。

在源码目录运行自动化回归测试：

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
```

测试覆盖终端脚本生成和退出码、断网操作的启动与错误处理、半屏调用及失败后恢复。
测试不执行真实的 `rmmod`、sudo 认证或结束 Student；实际卸载和广播窗口调整仍需在目标 UOS 桌面确认。

## 注意

- **强制杀进程**使用 `kill -9`，未保存内容会丢失；只在 Student 卡死或残留时使用。
- `rmmod cms_nf` 在模块正被使用时可能失败，终端会显示具体错误。
- sudo 密码在系统终端中输入，工具箱本身不读取、不保存密码。

## 许可证

本项目采用 [MIT + NO CLAUDE License (MITNC-1.0)](./LICENSE) 许可协议（SPDX: `LicenseRef-MITNC-1.0`）。

