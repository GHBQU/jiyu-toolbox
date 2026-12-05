#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
极域工具箱（Mythware Toolbox）
适配：UOS Desktop 20 E / aarch64 / Deepin + KWin (Wayland)

四个操作：
  1. 卸载 cms_nf 内核模块，解除断网限制
  2. 启动极域广播键盘恢复守护（jcjpjy.sh）
  3. 将屏幕广播调整为半屏窗口（mythware-halfscreen.py）
  4. 强制结束极域 Student 进程（killer.sh）
"""

import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    from PyQt5.QtCore import (
        QPointF,
        QProcess,
        QRectF,
        Qt,
        QThread,
        QTimer,
        QUrl,
        pyqtSignal,
    )
    from PyQt5.QtGui import (
        QColor,
        QDesktopServices,
        QFont,
        QFontDatabase,
        QIcon,
        QPainter,
        QPen,
        QPixmap,
        QTextCharFormat,
        QTextCursor,
    )
    from PyQt5.QtWidgets import (
        QApplication,
        QFrame,
        QGridLayout,
        QHBoxLayout,
        QLabel,
        QMainWindow,
        QMessageBox,
        QPushButton,
        QSizePolicy,
        QTextEdit,
        QVBoxLayout,
        QWidget,
    )
except ImportError as exc:  # pragma: no cover - 仅在缺少 PyQt5 时触发
    sys.stderr.write("缺少 PyQt5，无法启动极域工具箱：%s\n" % exc)
    sys.exit(1)


APP_NAME = "极域工具箱"
APP_VERSION = "1.1"
APP_DIR = Path(__file__).resolve().parent
SCRIPT_DIR = APP_DIR / "scripts"
ASSET_DIR = APP_DIR / "assets"
KEYBOARD_SCRIPT = SCRIPT_DIR / "jcjpjy.sh"
KILLER_SCRIPT = SCRIPT_DIR / "killer.sh"
HALFSCREEN_SCRIPT = SCRIPT_DIR / "mythware-halfscreen.py"
ICON_PATH = ASSET_DIR / "jiyu-toolbox.svg"
RMMOD = shutil.which("rmmod") or "/usr/sbin/rmmod"


# --------------------------------------------------------------------------- #
# 运行时目录与日志
# --------------------------------------------------------------------------- #


def _prepare_runtime_dir():
    """优先使用程序目录下的 runtime；不可写时退回用户状态目录。"""
    candidates = [APP_DIR / "runtime"]
    state_home = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    candidates.append(Path(state_home) / "jiyu-toolbox")

    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return candidate
        except OSError:
            continue
    fallback = Path("/tmp") / ("jiyu-toolbox-%d" % os.getuid())
    try:
        fallback.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return fallback


RUNTIME_DIR = _prepare_runtime_dir()
LOG_FILE = RUNTIME_DIR / "toolbox.log"
GUARD_LOG = RUNTIME_DIR / "keyboard-guard.log"


def _rotate_log(path, limit=1024 * 1024):
    try:
        if path.exists() and path.stat().st_size > limit:
            backup = path.with_suffix(path.suffix + ".1")
            if backup.exists():
                backup.unlink()
            path.rename(backup)
    except OSError:
        pass


def write_file_log(text):
    try:
        _rotate_log(LOG_FILE)
        with LOG_FILE.open("a", encoding="utf-8") as handle:
            handle.write("%s %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), text))
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# 本机状态采集
# --------------------------------------------------------------------------- #


def _read_os_name():
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "Linux"


def _proc_argv(pid):
    """读取 /proc/<pid>/cmdline，返回以 NUL 分隔的参数列表。"""
    try:
        raw = Path("/proc/%d/cmdline" % int(pid)).read_bytes()
    except (OSError, ValueError):
        return []
    return [os.fsdecode(item) for item in raw.split(b"\0") if item]


def _proc_ppid(pid):
    try:
        stat = Path("/proc/%d/stat" % int(pid)).read_text(encoding="utf-8", errors="replace")
        # comm 字段可能包含空格和括号，取最后一个 ')' 之后的部分
        fields = stat[stat.rfind(")") + 2:].split()
        return int(fields[1])
    except (OSError, ValueError, IndexError):
        return -1


def _proc_session(pid):
    try:
        stat = Path("/proc/%d/stat" % int(pid)).read_text(encoding="utf-8", errors="replace")
        fields = stat[stat.rfind(")") + 2:].split()
        return int(fields[3])
    except (OSError, ValueError, IndexError):
        return -1


def _ps_rows():
    try:
        output = subprocess.check_output(
            ["ps", "-eo", "pid=,user=,comm=,args="],
            stderr=subprocess.DEVNULL,
            timeout=3,
            universal_newlines=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    rows = []
    for line in output.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        rows.append((pid, parts[1], parts[2], parts[3] if len(parts) > 3 else ""))
    return rows


def collect_status():
    """采集四项状态，供 UI 和按钮逻辑使用。"""
    status = {
        "module_loaded": False,
        "guard_pids": [],
        "student": [],
        "halfscreen_issues": halfscreen_environment_issues(),
        "os_name": _read_os_name(),
        "arch": os.uname().machine,
        "user": os.environ.get("USER") or str(Path.home().name),
    }

    try:
        modules = Path("/proc/modules").read_text(encoding="utf-8", errors="replace")
        status["module_loaded"] = any(line.startswith("cms_nf ") for line in modules.splitlines())
    except OSError:
        pass

    rows = _ps_rows()
    guard_candidates = []
    for pid, user, comm, args in rows:
        # 用 /proc/<pid>/cmdline 的独立 argv 匹配，避免把 shell 命令文本里的
        # “jcjpjy.sh”误判成守护进程（沙箱/终端包装器常见）。
        argv = _proc_argv(pid)
        if not argv:
            argv = args.split()
        if any(os.path.basename(token) == "jcjpjy.sh" for token in argv):
            # --force/--once 是一次性进程，不作为“守护运行中”
            if not any(flag in argv for flag in ("--force", "--once", "--help")):
                guard_candidates.append(pid)
        if comm == "Student":
            status["student"].append((pid, user))

    # jcjpjy.sh 执行 $(...) 时会产生 argv 相同的短命子 shell；
    # 只保留父进程不在候选集合里的“主进程”，避免 PID 列表闪烁。
    candidate_set = set(guard_candidates)
    masters = []
    for pid in candidate_set:
        # 由工具箱启动的守护是 session leader（start_new_session=True）。
        # 与主进程同一 session 的子 shell 一律排除，避免 PID 列表闪烁。
        session = _proc_session(pid)
        if session in candidate_set and session != pid:
            continue
        if _proc_ppid(pid) in candidate_set:
            continue
        masters.append(pid)
    status["guard_pids"] = sorted(masters)

    return status


def halfscreen_environment_issues():
    issues = []
    if not HALFSCREEN_SCRIPT.is_file():
        issues.append("找不到脚本：%s" % HALFSCREEN_SCRIPT)
    for command in ("xdotool", "xprop"):
        if not shutil.which(command):
            issues.append("缺少命令：%s（可运行 sudo apt install xdotool x11-utils 安装）" % command)
    if not os.environ.get("DISPLAY"):
        issues.append("未设置 DISPLAY，请从 UOS / Deepin 桌面会话启动工具箱。")
    return issues


class StatusMonitor(QThread):
    updated = pyqtSignal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = True

    def stop(self):
        self._running = False

    def run(self):
        while self._running:
            try:
                self.updated.emit(collect_status())
            except Exception:
                pass
            for _ in range(25):
                if not self._running:
                    return
                self.msleep(100)


# --------------------------------------------------------------------------- #
# 绘图小部件
# --------------------------------------------------------------------------- #


class CardIcon(QWidget):
    """用 QPainter 画卡片图标，避免依赖系统图标主题。"""

    def __init__(self, kind, color, background, size=42, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.color = QColor(color)
        self.background = QColor(background)
        self.setFixedSize(size, size)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        side = min(self.width(), self.height())
        painter.setPen(Qt.NoPen)
        painter.setBrush(self.background)
        painter.drawRoundedRect(QRectF(0, 0, side, side), side * 0.3, side * 0.3)
        painter.translate(side / 2.0, side / 2.0)
        painter.scale(side / 42.0, side / 42.0)

        pen = QPen(self.color, 2.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)

        if self.kind == "network":
            painter.drawEllipse(QRectF(-10, -10, 20, 20))
            painter.drawLine(QPointF(-10, 0), QPointF(10, 0))
            painter.drawEllipse(QRectF(-4.5, -10, 9, 20))
            painter.drawLine(QPointF(-8, -5.5), QPointF(8, -5.5))
            painter.drawLine(QPointF(-8, 5.5), QPointF(8, 5.5))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#22A06B"))
            painter.drawEllipse(QRectF(4.5, 4.5, 10, 10))
            check_pen = QPen(QColor("#FFFFFF"), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            painter.setPen(check_pen)
            painter.drawLine(QPointF(7.1, 9.5), QPointF(8.8, 11.2))
            painter.drawLine(QPointF(8.8, 11.2), QPointF(11.8, 7.6))

        elif self.kind == "keyboard":
            painter.drawRoundedRect(QRectF(-13, -9, 26, 18), 3.5, 3.5)
            for row, y in enumerate((-4.5, 0.0)):
                start = -9.5 + row * 2.0
                for index in range(4):
                    x = start + index * 4.5
                    painter.drawPoint(QPointF(x, y))
            painter.setPen(QPen(self.color, 2.0, Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(QPointF(-5.5, 5.0), QPointF(5.5, 5.0))

        elif self.kind == "halfscreen":
            painter.drawRoundedRect(QRectF(-13, -10, 26, 18), 2.5, 2.5)
            painter.drawLine(QPointF(-5, 12), QPointF(5, 12))
            painter.drawLine(QPointF(0, 8), QPointF(0, 12))
            painter.setBrush(self.color)
            painter.drawRoundedRect(QRectF(-7, -6, 14, 10), 1.5, 1.5)

        elif self.kind == "kill":
            painter.drawEllipse(QRectF(-11, -11, 22, 22))
            painter.drawLine(QPointF(-5, -5), QPointF(5, 5))
            painter.drawLine(QPointF(5, -5), QPointF(-5, 5))

        elif self.kind == "info":
            painter.drawEllipse(QRectF(-10, -10, 20, 20))
            painter.drawLine(QPointF(0, -4), QPointF(0, 6))
            painter.setBrush(self.color)
            painter.drawEllipse(QRectF(-1.2, -7.5, 2.4, 2.4))


class ActionCard(QFrame):
    clicked = pyqtSignal()

    def __init__(
        self,
        kind,
        title,
        description,
        accent,
        icon_background,
        button_text,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("actionCard")
        self.setAttribute(Qt.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(176)
        self.accent = QColor(accent)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 17, 18, 16)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.icon = CardIcon(kind, accent, icon_background, 40, self)
        top.addWidget(self.icon, 0, Qt.AlignTop)
        top.addStretch(1)
        self.status_label = QLabel("检测中…")
        self.status_label.setObjectName("statusPill")
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        top.addWidget(self.status_label, 0, Qt.AlignTop)
        layout.addLayout(top)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("cardTitle")
        layout.addWidget(self.title_label)

        self.desc_label = QLabel(description)
        self.desc_label.setObjectName("cardDesc")
        self.desc_label.setWordWrap(True)
        self.desc_label.setMinimumHeight(32)
        layout.addWidget(self.desc_label)
        layout.addStretch(1)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.secondary_button = QPushButton("")
        self.secondary_button.setObjectName("ghostButton")
        self.secondary_button.setCursor(Qt.PointingHandCursor)
        self.secondary_button.setFixedHeight(32)
        self.secondary_button.hide()
        bottom.addWidget(self.secondary_button)
        bottom.addStretch(1)

        self.button = QPushButton(button_text)
        self.button.setObjectName("cardButton")
        self.button.setCursor(Qt.PointingHandCursor)
        self.button.setFixedHeight(32)
        self.button.setMinimumWidth(92)
        self.button.setStyleSheet(self._button_style(self.accent))
        self.button.clicked.connect(self.clicked.emit)
        bottom.addWidget(self.button)
        layout.addLayout(bottom)
        self.set_status("检测中…", "gray")

    @staticmethod
    def _button_style(color):
        hover = color.darker(112).name()
        pressed = color.darker(125).name()
        return """
            QPushButton {
                background: %s;
                color: white;
                border: none;
                border-radius: 8px;
                padding: 0 16px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover { background: %s; }
            QPushButton:pressed { background: %s; }
            QPushButton:disabled { background: #C9D2E2; color: #F7F9FC; }
        """ % (color.name(), hover, pressed)

    def set_status(self, text, tone="gray"):
        palettes = {
            "green": ("#E7F8EE", "#157A43"),
            "red": ("#FDECEC", "#B42318"),
            "orange": ("#FFF3DF", "#965A00"),
            "blue": ("#EAF2FF", "#2457C5"),
            "gray": ("#F0F3F8", "#5D6675"),
        }
        background, foreground = palettes.get(tone, palettes["gray"])
        self.status_label.setText(text)
        self.status_label.setStyleSheet(
            "QLabel { background: %s; color: %s; border-radius: 9px; "
            "padding: 3px 9px; font-size: 11px; font-weight: 600; }"
            % (background, foreground)
        )

    def set_busy(self, busy, text=None):
        self.button.setEnabled(not busy)
        if text:
            self.button.setText(text)
        elif not busy:
            # 文字由主窗口按当前状态恢复
            pass

    def set_secondary(self, text, visible=True):
        self.secondary_button.setText(text)
        self.secondary_button.setVisible(visible)


# --------------------------------------------------------------------------- #
# 主窗口
# --------------------------------------------------------------------------- #


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.setMinimumSize(900, 760)
        self.resize(970, 820)

        self._status = {}
        self._status_seen = False
        self._procs = []
        self._guard_proc = None
        self._halfscreen_busy = False

        self._cleanup_old_action_scripts()
        self._build_ui()
        self._apply_styles()
        self._write_startup_log()

        self.monitor = StatusMonitor(self)
        self.monitor.updated.connect(self._on_status)
        self.monitor.start()

    # ------------------------------------------------------------------ UI --

    def _build_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)

        outer = QVBoxLayout(root)
        outer.setContentsMargins(26, 22, 26, 18)
        outer.setSpacing(14)

        outer.addLayout(self._build_header())

        info_bar = QFrame()
        info_bar.setObjectName("infoBar")
        info_layout = QHBoxLayout(info_bar)
        info_layout.setContentsMargins(14, 9, 14, 9)
        info_layout.setSpacing(8)
        info_icon = CardIcon("info", "#2F6BFF", "#DCE9FF", 22, info_bar)
        info_layout.addWidget(info_icon)
        self.machine_label = QLabel("正在读取本机信息…")
        self.machine_label.setObjectName("infoText")
        info_layout.addWidget(self.machine_label)
        info_layout.addStretch(1)
        self.sudo_hint = QLabel("需要管理员权限的操作会在终端中请求密码")
        self.sudo_hint.setObjectName("infoMuted")
        info_layout.addWidget(self.sudo_hint)
        outer.addWidget(info_bar)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        grid.setContentsMargins(0, 0, 0, 0)

        self.card_network = ActionCard(
            "network",
            "解除断网限制",
            "卸载 cms_nf 内核模块，恢复被极域拦截的网络访问。",
            "#2563EB",
            "#E8F0FF",
            "解除限制",
        )
        self.card_keyboard = ActionCard(
            "keyboard",
            "解除键盘限制",
            "立即恢复被禁用的键盘，并常驻守护；广播开始时自动解锁。",
            "#0F9384",
            "#E3F7F3",
            "启动守护",
        )
        self.card_halfscreen = ActionCard(
            "halfscreen",
            "广播半屏",
            "将屏幕广播改为居中的普通窗口，默认宽、高各为屏幕的 50%；无需 root。",
            "#4D9A3A",
            "#EBF7E6",
            "运行半屏",
        )
        self.card_halfscreen.set_secondary("使用说明", True)
        self.card_kill = ActionCard(
            "kill",
            "强制杀进程",
            "强制结束极域 Student 学生端进程，用于卡死或残留。",
            "#D64545",
            "#FDECEC",
            "结束进程",
        )

        cards = (
            (self.card_network, 0, 0),
            (self.card_keyboard, 0, 1),
            (self.card_halfscreen, 1, 0),
            (self.card_kill, 1, 1),
        )
        for card, row, column in cards:
            grid.addWidget(card, row, column)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        outer.addLayout(grid, 1)

        outer.addWidget(self._build_log_panel())

        footer = QHBoxLayout()
        footer.setContentsMargins(2, 0, 2, 0)
        left = QLabel("%s v%s · 针对 UOS 20 E / ARM64 适配" % (APP_NAME, APP_VERSION))
        left.setObjectName("footerText")
        right = QLabel("状态每 2.5 秒自动刷新")
        right.setObjectName("footerText")
        footer.addWidget(left)
        footer.addStretch(1)
        footer.addWidget(right)
        outer.addLayout(footer)

        self.card_network.clicked.connect(self.action_network)
        self.card_keyboard.clicked.connect(self.action_keyboard)
        self.card_keyboard.secondary_button.clicked.connect(self.stop_guard)
        self.card_halfscreen.clicked.connect(self.action_halfscreen)
        self.card_halfscreen.secondary_button.clicked.connect(self.show_halfscreen_help)
        self.card_kill.clicked.connect(self.action_kill)

    def _build_header(self):
        header = QHBoxLayout()
        header.setSpacing(13)

        logo = QLabel()
        logo.setObjectName("logo")
        logo.setFixedSize(54, 54)
        pixmap = QPixmap(str(ICON_PATH))
        if not pixmap.isNull():
            logo.setPixmap(
                pixmap.scaled(54, 54, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            )
        logo.setAlignment(Qt.AlignCenter)
        header.addWidget(logo)

        titles = QVBoxLayout()
        titles.setSpacing(1)
        title = QLabel(APP_NAME)
        title.setObjectName("appTitle")
        subtitle = QLabel("极域课堂环境 · 一键解锁与本机维护")
        subtitle.setObjectName("appSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles)
        header.addStretch(1)

        self.system_chip = QLabel("UOS 20 E · ARM64")
        self.system_chip.setObjectName("systemChip")
        self.system_chip.setAlignment(Qt.AlignCenter)
        self.system_chip.setFixedHeight(31)
        header.addWidget(self.system_chip, 0, Qt.AlignVCenter)

        return header

    def _build_log_panel(self):
        panel = QFrame()
        panel.setObjectName("logCard")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(15, 12, 15, 13)
        panel_layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("运行日志")
        title.setObjectName("logTitle")
        head.addWidget(title)
        note = QLabel("操作详情会同步写入 runtime/toolbox.log")
        note.setObjectName("logNote")
        head.addWidget(note)
        head.addStretch(1)

        open_log = QPushButton("打开日志目录")
        open_log.setObjectName("linkButton")
        open_log.setCursor(Qt.PointingHandCursor)
        open_log.clicked.connect(self.open_log_dir)
        head.addWidget(open_log)

        clear = QPushButton("清空显示")
        clear.setObjectName("linkButton")
        clear.setCursor(Qt.PointingHandCursor)
        clear.clicked.connect(lambda: self.log_view.clear())
        head.addWidget(clear)
        panel_layout.addLayout(head)

        self.log_view = QTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setAcceptRichText(True)
        self.log_view.setMinimumHeight(96)
        self.log_view.setMaximumHeight(112)
        self.log_view.setFont(QFont("Noto Sans Mono CJK SC", 9))
        self.log_view.document().setMaximumBlockCount(600)
        panel_layout.addWidget(self.log_view)
        return panel

    def _apply_styles(self):
        self.setStyleSheet(
            """
            QWidget#root { background: #F3F6FB; }
            QLabel#appTitle { color: #172033; font-size: 24px; font-weight: 700; }
            QLabel#appSubtitle { color: #778196; font-size: 12px; }
            QLabel#logo { background: transparent; }
            QLabel#systemChip {
                background: #FFFFFF;
                color: #4A5568;
                border: 1px solid #E1E7F0;
                border-radius: 10px;
                padding: 6px 11px;
                font-size: 11px;
                font-weight: 600;
            }
            QFrame#infoBar {
                background: #EAF2FF;
                border: 1px solid #D8E5FB;
                border-radius: 11px;
            }
            QLabel#infoText { color: #31527F; font-size: 11px; font-weight: 600; }
            QLabel#infoMuted { color: #6481A8; font-size: 11px; }
            QFrame#actionCard {
                background: #FFFFFF;
                border: 1px solid #E2E8F2;
                border-radius: 15px;
            }
            QFrame#actionCard:hover { border-color: #BDD0F3; }
            QLabel#cardTitle { color: #1D2738; font-size: 16px; font-weight: 700; }
            QLabel#cardDesc { color: #6E788A; font-size: 11.5px; }
            QPushButton#ghostButton {
                background: transparent;
                color: #7A8496;
                border: none;
                padding: 0 7px;
                font-size: 11px;
            }
            QPushButton#ghostButton:hover { color: #C03A3A; background: #FDEFEF; border-radius: 7px; }
            QFrame#logCard {
                background: #FFFFFF;
                border: 1px solid #E2E8F2;
                border-radius: 15px;
            }
            QLabel#logTitle { color: #263244; font-size: 13px; font-weight: 700; }
            QLabel#logNote { color: #9AA3B2; font-size: 10.5px; }
            QPushButton#linkButton {
                background: transparent;
                color: #6F7B8E;
                border: none;
                padding: 2px 6px;
                font-size: 10.5px;
            }
            QPushButton#linkButton:hover { color: #2563EB; }
            QLabel#footerText { color: #96A0B0; font-size: 10px; }
            QTextEdit#logView {
                background: #10192A;
                color: #D5DEEB;
                border: none;
                border-radius: 9px;
                padding: 7px 9px;
                selection-background-color: #2B4C7E;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 8px;
                margin: 1px;
            }
            QScrollBar::handle:vertical {
                background: #C8D2E0;
                border-radius: 4px;
                min-height: 22px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
            """
        )

    # --------------------------------------------------------------- 日志 --

    def _log_colors(self):
        return {
            "info": QColor("#CBD5E1"),
            "success": QColor("#86EFAC"),
            "warn": QColor("#FCD34D"),
            "error": QColor("#FCA5A5"),
            "command": QColor("#93C5FD"),
            "muted": QColor("#7F8EA3"),
        }

    def log(self, text, level="info", mirror=True):
        colors = self._log_colors()
        color = colors.get(level, colors["info"])
        stamp_format = QTextCharFormat()
        stamp_format.setForeground(colors["muted"])
        text_format = QTextCharFormat()
        text_format.setForeground(color)

        cursor = self.log_view.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(datetime.now().strftime("[%H:%M:%S] "), stamp_format)
        cursor.insertText(str(text) + "\n", text_format)
        self.log_view.setTextCursor(cursor)
        self.log_view.ensureCursorVisible()
        if mirror:
            write_file_log(text)

    def _write_startup_log(self):
        sysinfo = collect_status()
        self.machine_label.setText(
            "本机：%s · %s · 用户 %s"
            % (sysinfo["os_name"], sysinfo["arch"], sysinfo["user"])
        )
        arch_label = "ARM64" if sysinfo["arch"] in ("aarch64", "arm64") else sysinfo["arch"].upper()
        self.system_chip.setText("UOS 20 E · %s" % arch_label)
        self.log("极域工具箱已启动", "success")
        self.log("脚本目录：%s" % SCRIPT_DIR, "muted")
        self.log(
            "提示：卸载模块、结束其他用户的进程会打开终端请求 sudo 密码；广播半屏无需 root。",
            "warn",
        )

    def open_log_dir(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(RUNTIME_DIR)))

    # --------------------------------------------------------------- 状态 --

    def refresh_now(self):
        try:
            self._on_status(collect_status())
            self.log("已刷新本机状态", "muted")
        except Exception as exc:
            self.log("刷新状态失败：%s" % exc, "error")

    def _on_status(self, status):
        self._status = status
        has_guard = bool(status["guard_pids"])
        student_count = len(status["student"])

        if status["module_loaded"]:
            self.card_network.set_status("已加载 · 网络受限", "red")
        else:
            self.card_network.set_status("未加载 · 网络正常", "green")

        if has_guard:
            pids = status["guard_pids"]
            pid_text = str(pids[0]) if len(pids) == 1 else ",".join(str(pid) for pid in pids[:2])
            self.card_keyboard.set_status("守护中 · PID %s" % pid_text, "green")
            self.card_keyboard.button.setText("立即恢复")
            self.card_keyboard.set_secondary("停止", True)
        else:
            self.card_keyboard.set_status("未运行", "gray")
            self.card_keyboard.button.setText("启动守护")
            self.card_keyboard.set_secondary("停止", False)

        if not self._halfscreen_busy:
            if status["halfscreen_issues"]:
                self.card_halfscreen.set_status("环境未就绪 · 查看说明", "orange")
            else:
                self.card_halfscreen.set_status("就绪 · 单次调整", "green")
            self.card_halfscreen.button.setText("运行半屏")

        if student_count:
            self.card_kill.set_status("运行中 · %d 个进程" % student_count, "red")
        else:
            self.card_kill.set_status("未发现 Student", "green")

        if not self._status_seen:
            self._status_seen = True
            parts = [
                "cms_nf %s" % ("已加载" if status["module_loaded"] else "未加载"),
                "键盘守护 %s" % ("运行中" if has_guard else "未运行"),
                "广播半屏 %s" % ("环境未就绪" if status["halfscreen_issues"] else "就绪"),
                "Student %s" % ("运行中" if student_count else "未运行"),
            ]
            self.log("初始检查：" + "；".join(parts), "muted")

    # --------------------------------------------------------- 通用子进程 --

    def _env(self):
        env = os.environ.copy()
        # 保证通过桌面启动时也能找到系统命令
        path_parts = env.get("PATH", "").split(":")
        for item in ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"):
            if item not in path_parts:
                path_parts.append(item)
        env["PATH"] = ":".join(path_parts)
        return env

    def _run_capture(self, argv, on_done, on_output=None):
        process = QProcess(self)
        process.setProgram(argv[0])
        process.setArguments(argv[1:])
        process.setWorkingDirectory(str(APP_DIR))
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.setProcessEnvironment(self._process_environment())
        self._procs.append(process)
        completed = False

        if on_output:
            process.readyReadStandardOutput.connect(
                lambda: on_output(bytes(process.readAllStandardOutput()).decode("utf-8", "replace"))
            )

        def finished(code, _exit_status):
            nonlocal completed
            if completed:
                return
            completed = True
            if on_output:
                remaining = bytes(process.readAllStandardOutput()).decode("utf-8", "replace")
                if remaining:
                    on_output(remaining)
            if process in self._procs:
                self._procs.remove(process)
            try:
                on_done(code, process)
            finally:
                process.deleteLater()

        def failed(error):
            self.log(
                "命令出错：%s（%s）"
                % (" ".join(shlex.quote(x) for x in argv), process.errorString()),
                "error",
            )
            # FailedToStart 不会发出 finished，仍需恢复按钮并清理 QProcess。
            if error == QProcess.FailedToStart:
                finished(-1, QProcess.NormalExit)

        process.finished.connect(finished)
        process.errorOccurred.connect(failed)
        process.start()

    def _process_environment(self):
        from PyQt5.QtCore import QProcessEnvironment

        env = QProcessEnvironment.systemEnvironment()
        current = env.value("PATH", "")
        for item in ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"):
            if item not in current.split(":"):
                current = current + ":" + item
        env.insert("PATH", current)
        return env

    # ------------------------------------------------------------- 终端 --

    def _cleanup_old_action_scripts(self):
        try:
            cutoff = time.time() - 24 * 3600
            for path in RUNTIME_DIR.glob("action-*.sh"):
                try:
                    if path.stat().st_mtime < cutoff:
                        path.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def _new_action_script(self, title, body):
        safe_title = title.replace("'", "")
        path = RUNTIME_DIR / ("action-%d-%d.sh" % (time.time_ns(), os.getpid()))
        content = """#!/usr/bin/env bash
printf '\\033]0;%s\\007'
clear
echo '=============================================='
echo '  %s'
echo '=============================================='
echo
%s
rc=$?
echo
if [ "$rc" -eq 0 ]; then
    printf '\\033[1;32m操作完成。\\033[0m\\n'
else
    printf '\\033[1;31m命令返回 %%s，请查看上方信息。\\033[0m\\n' "$rc"
fi
echo
printf '按 Enter 关闭窗口…'
read -r _ || true
exit "$rc"
""" % (safe_title, safe_title, body)
        path.write_text(content, encoding="utf-8")
        path.chmod(0o700)
        return path

    def _launch_terminal(self, title, body=None, script_path=None):
        deepin_terminal = shutil.which("deepin-terminal")
        xterm = shutil.which("xterm")
        if not deepin_terminal and not xterm:
            self.log("未找到 deepin-terminal 或 xterm，无法打开终端。", "error")
            QMessageBox.critical(
                self,
                "无法打开终端",
                "未找到 deepin-terminal 或 xterm，无法执行需要密码的操作。",
            )
            return False

        if script_path is None:
            try:
                script_path = self._new_action_script(title, body)
            except OSError as exc:
                self.log("创建终端脚本失败：%s" % exc, "error")
                QMessageBox.critical(self, "无法创建脚本", "无法写入运行目录：\n%s" % exc)
                return False

        if deepin_terminal:
            exec_string = "bash %s" % (shlex.quote(str(script_path)))
            argv = [
                deepin_terminal,
                "--keep-open",
                "-w",
                str(APP_DIR),
                "-e",
                exec_string,
            ]
        else:
            argv = [
                xterm,
                "-title",
                title,
                "-fa",
                "Noto Sans Mono CJK SC",
                "-fs",
                "11",
                "-geometry",
                "100x27",
                "-e",
                "bash",
                str(script_path),
            ]

        try:
            subprocess.Popen(
                argv,
                cwd=str(APP_DIR),
                env=self._env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except OSError as exc:
            self.log("打开终端失败：%s" % exc, "error")
            QMessageBox.critical(self, "无法打开终端", "启动终端失败：\n%s" % exc)
            return False

        self.log("已打开终端：%s" % title, "command")
        return True

    # ------------------------------------------------------- 操作 1：网络 --

    def action_network(self):
        status = collect_status()
        if not status.get("module_loaded"):
            self.log("cms_nf 当前未加载，网络未受该模块限制，无需卸载。", "success")
            QMessageBox.information(
                self,
                "无需操作",
                "当前没有加载 cms_nf 模块，网络不受它限制。",
            )
            return

        box = QMessageBox(self)
        box.setWindowTitle("解除断网限制")
        box.setIcon(QMessageBox.Question)
        box.setText("cms_nf 模块当前已加载")
        box.setInformativeText(
            "将执行：\n    sudo rmmod cms_nf\n\n"
            "卸载后网络限制会立即解除；如果模块正在被使用，命令可能失败。"
            "\n\n是否继续？"
        )
        yes = box.addButton("解除限制", QMessageBox.YesRole)
        box.addButton("取消", QMessageBox.NoRole)
        box.exec_()
        if box.clickedButton() is not yes:
            return

        body = """%s
if [ "$(id -u)" -eq 0 ]; then
    %s cms_nf
else
    sudo %s cms_nf
fi
""" % (
            "echo '目标：卸载内核模块 cms_nf'",
            shlex.quote(RMMOD),
            shlex.quote(RMMOD),
        )
        self.log("准备卸载 cms_nf，等待终端中的 sudo 认证…", "command")
        self._launch_terminal("解除断网限制", body)

    # ----------------------------------------------------- 操作 2：键盘 --

    def action_keyboard(self):
        if not KEYBOARD_SCRIPT.is_file():
            QMessageBox.critical(self, "脚本缺失", "找不到脚本：\n%s" % KEYBOARD_SCRIPT)
            return

        status = collect_status()
        self.card_keyboard.set_busy(True, "恢复中…")
        if status.get("guard_pids"):
            self.log("键盘守护已在运行，立即执行一次完整恢复。", "info")
            self._run_guard_once(start_daemon=False)
        else:
            self.log("正在执行一次键盘恢复检查…", "info")
            self._run_guard_once(start_daemon=True)

    def _run_guard_once(self, start_daemon):
        self._guard_start_wanted = start_daemon

        def output(text):
            for line in text.splitlines():
                if line.strip():
                    self.log(line.rstrip(), "info", mirror=False)

        def done(code, _process):
            self.card_keyboard.set_busy(False)
            if code == 0:
                if self._guard_start_wanted:
                    self._start_guard_daemon()
                else:
                    self.log("已立即恢复键盘状态。", "success")
                    self.refresh_now()
            else:
                self.log("键盘恢复失败（退出码 %s），未启动守护。" % code, "error")
                QMessageBox.warning(
                    self,
                    "键盘恢复失败",
                    "jcjpjy.sh 无法读取 KWin 输入设备。\n\n"
                    "请确认当前是 KWin / Deepin 桌面会话，然后查看日志。",
                )

        self._run_capture(
            ["bash", str(KEYBOARD_SCRIPT), "--force"],
            done,
            output,
        )

    def _start_guard_daemon(self):
        if collect_status().get("guard_pids"):
            self.log("已有键盘守护在运行，跳过重复启动。", "info")
            self.refresh_now()
            return
        try:
            _rotate_log(GUARD_LOG, 512 * 1024)
            with GUARD_LOG.open("a", encoding="utf-8") as handle:
                handle.write(
                    "\n===== %s 由极域工具箱启动 =====\n"
                    % datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                )
                handle.flush()
                process = subprocess.Popen(
                    ["bash", str(KEYBOARD_SCRIPT)],
                    cwd=str(APP_DIR),
                    env=self._env(),
                    stdin=subprocess.DEVNULL,
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    close_fds=True,
                )
            self._guard_proc = process
            self.log("键盘守护已启动（PID %d），日志：%s" % (process.pid, GUARD_LOG), "success")
            QTimer.singleShot(1100, self._verify_guard_start)
        except OSError as exc:
            self.log("启动键盘守护失败：%s" % exc, "error")
            QMessageBox.critical(self, "启动失败", "无法启动键盘守护：\n%s" % exc)

    def _verify_guard_start(self):
        process = self._guard_proc
        if process is None:
            return
        if process.poll() is None:
            self.log("键盘守护运行中，广播期间会自动恢复键盘。", "success")
            self.refresh_now()
            return

        pids = collect_status().get("guard_pids", [])
        if pids:
            self.log("检测到已有守护实例（PID %s），无需重复启动。" % pids[0], "info")
            self.refresh_now()
            return

        self.log("键盘守护启动后立即退出（退出码 %s）。" % process.returncode, "error")
        tail = ""
        try:
            lines = GUARD_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = "\n".join(lines[-8:])
        except OSError:
            pass
        self.log(tail or "（没有更多日志）", "muted")
        QMessageBox.warning(
            self,
            "键盘守护未启动",
            "守护进程启动后立即退出。\n\n最近日志：\n%s" % (tail or "无"),
        )

    def stop_guard(self):
        pids = list(collect_status().get("guard_pids", []))
        if not pids:
            self.log("键盘守护未运行。", "info")
            self.refresh_now()
            return
        stopped = []
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
                stopped.append(pid)
            except OSError as exc:
                self.log("停止守护进程 %s 失败：%s" % (pid, exc), "error")
        if stopped:
            self.log("已停止键盘守护：%s" % ", ".join(str(pid) for pid in stopped), "success")
        QTimer.singleShot(500, self.refresh_now)

    # ------------------------------------------------------ 操作 3：半屏 --

    def show_halfscreen_help(self):
        text = (
            "老师开始广播后，点击“运行半屏”，可将广播改为居中的普通窗口。"
            "默认宽、高各为屏幕的 50%（最小 600×500）。按钮只调整一次，没有广播时会提示。\n\n"
            "适用于 UOS / Deepin 的 X11 / XWayland 广播窗口，"
            "需要 xdotool、xprop 和可用的 DISPLAY；无需 sudo。\n\n"
            "高级用法：在工具箱目录打开终端，运行以下命令并追加选项：\n"
            "python3 scripts/mythware-halfscreen.py\n\n"
            "  --watch：持续保持半屏\n"
            "  --size 960x540：自定义大小\n"
            "  --status：查看状态\n"
            "  --list：列出候选窗口\n"
            "  --fullscreen：恢复全屏\n\n"
            "持续守护时按 Ctrl+C 停止；停止守护后再恢复全屏。"
        )
        issues = halfscreen_environment_issues()
        if issues:
            text += "\n\n当前环境问题：\n" + "\n".join(issues)
        QMessageBox.information(self, "广播半屏 · 使用说明", text)

    def action_halfscreen(self):
        if self._halfscreen_busy:
            return
        issues = halfscreen_environment_issues()
        if issues:
            text = "\n".join(issues)
            self.log("广播半屏无法运行：" + text, "error")
            QMessageBox.warning(self, "广播半屏 · 环境未就绪", text)
            return

        self._halfscreen_busy = True
        self.card_halfscreen.set_busy(True, "调整中…")
        self.card_halfscreen.set_status("正在调整…", "blue")
        captured = []

        def output(text):
            captured.append(text)
            for line in text.splitlines():
                if line.strip():
                    self.log(line.rstrip())

        def done(code, process):
            self._halfscreen_busy = False
            self.card_halfscreen.set_busy(False, "运行半屏")
            self.refresh_now()
            if code == 0:
                self.log("广播半屏执行完成。", "success")
            else:
                self.log("广播半屏未完成（退出码 %s）。" % code, "warn")
                detail = "".join(captured).strip() or process.errorString()
                QMessageBox.warning(
                    self,
                    "广播半屏未完成",
                    "%s\n\n请确认屏幕广播已开始；更多用法见卡片上的“使用说明”。" % detail[-1500:],
                )

        self.log("正在运行 mythware-halfscreen.py（单次半屏，无需 sudo）…", "command")
        self._run_capture([sys.executable, "-u", str(HALFSCREEN_SCRIPT)], done, output)

    # ------------------------------------------------------ 操作 4：杀进程 --

    def action_kill(self):
        status = collect_status()
        students = status.get("student", [])
        if not students:
            self.log("没有发现 Student 进程，无需结束。", "success")
            QMessageBox.information(
                self,
                "无需操作",
                "当前没有发现极域 Student 进程。",
            )
            return

        current_user = os.environ.get("USER") or str(Path.home().name)
        foreign = [pid for pid, user in students if user != current_user]
        details = "、".join("PID %s（%s）" % (pid, user) for pid, user in students[:5])
        if len(students) > 5:
            details += " 等"
        extra = ""
        if foreign:
            extra = (
                "\n\n其中 %d 个进程属于其他用户（需要更高权限），"
                "会打开终端请求 sudo 密码。" % len(foreign)
            )

        box = QMessageBox(self)
        box.setWindowTitle("强制杀进程")
        box.setIcon(QMessageBox.Warning)
        box.setText("发现 %d 个 Student 进程" % len(students))
        box.setInformativeText(
            "将执行 killer.sh（pkill -9 Student）：\n%s%s\n\n"
            "强制结束可能导致未保存内容丢失，是否继续？" % (details, extra)
        )
        cancel = box.addButton("取消", QMessageBox.RejectRole)
        yes = box.addButton("强制结束", QMessageBox.DestructiveRole)
        box.setDefaultButton(cancel)
        box.exec_()
        if box.clickedButton() is not yes:
            return

        running_as_root = os.geteuid() == 0
        if foreign and not running_as_root:
            body = """echo '正在强制结束 Student 进程（需要 root 权限）'
sudo bash %s
echo
echo '剩余 Student 进程：'
pgrep -a -x Student || echo '  无'
""" % shlex.quote(str(KILLER_SCRIPT))
            self.log("Student 需要更高权限，正在打开终端执行 sudo killer.sh…", "command")
            self._launch_terminal("强制杀进程", body)
            return

        self.card_kill.set_busy(True, "结束中…")

        def output(text):
            for line in text.splitlines():
                if line.strip():
                    self.log(line.rstrip(), "info", mirror=False)

        def done(code, _process):
            self.card_kill.set_busy(False)
            if code == 0:
                self.log("killer.sh 执行完成。", "success")
            else:
                self.log("killer.sh 退出码 %s，可能没有权限结束进程。" % code, "warn")
            QTimer.singleShot(400, self.refresh_now)

        self.log("正在执行 killer.sh…", "command")
        self._run_capture(["bash", str(KILLER_SCRIPT)], done, output)

    # -------------------------------------------------------------- 退出 --

    def closeEvent(self, event):
        try:
            self.monitor.stop()
            if not self.monitor.wait(4000):
                self.monitor.terminate()
                self.monitor.wait(500)
        except Exception:
            pass
        for process in list(self._procs):
            try:
                process.kill()
            except Exception:
                pass
        self.log("工具箱已退出；键盘守护（如果已启动）会继续在后台运行。", "muted")
        event.accept()


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv)
    app.setApplicationName("jiyu-toolbox")
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName("JiyuToolbox")
    app.setDesktopFileName("jiyu-toolbox")

    fonts = QFontDatabase()
    for family in ("Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei"):
        if family in fonts.families():
            app.setFont(QFont(family, 10))
            break

    window = MainWindow()
    window.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
