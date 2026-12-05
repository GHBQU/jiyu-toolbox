#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
极域电子教室（Linux / 统信 UOS）屏幕广播窗口化工具

作用：
  找到正在显示的“屏幕广播”窗口，把它从全屏/大窗口调整为屏幕 50% 大小的
  普通窗口，并居中显示；可选持续守护，防止极域重新把它变回全屏。

说明：
  极域的广播画面由 xfreerdp 渲染在 XWayland 窗口里，所以这里通过 X11
  （xdotool + EWMH）调整窗口，不需要 root，也不需要改极域安装文件。

常用命令：
  python3 mythware-halfscreen.py                 # 立即变成半屏
  python3 mythware-halfscreen.py --watch         # 持续保持半屏
  python3 mythware-halfscreen.py --status        # 查看当前状态
  python3 mythware-halfscreen.py --list          # 列出候选窗口
  python3 mythware-halfscreen.py --size 800x450  # 自定义大小
  python3 mythware-halfscreen.py --fullscreen    # 恢复全屏
"""

import argparse
import ctypes
import ctypes.util
import os
import re
import shutil
import subprocess
import sys
import time

TITLE_MARKERS = ("屏幕广播", "Screen Broadcast")
MIN_WIDTH = 600
MIN_HEIGHT = 500

FULLSCREEN = "_NET_WM_STATE_FULLSCREEN"
MAX_H = "_NET_WM_STATE_MAXIMIZED_HORZ"
MAX_V = "_NET_WM_STATE_MAXIMIZED_VERT"
HIDDEN = "_NET_WM_STATE_HIDDEN"


def run(cmd, timeout=6):
    """执行命令，返回 (returncode, stdout, stderr)。"""
    try:
        p = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout,
        )
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except FileNotFoundError:
        return 127, "", "找不到命令: %s" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "命令超时: %s" % " ".join(cmd)
    except Exception as exc:  # noqa: BLE001
        return 1, "", str(exc)


def xdo(*args, **kwargs):
    return run(["xdotool"] + [str(a) for a in args], **kwargs)


def xprop(wid, prop):
    return run(["xprop", "-id", hex(wid), prop])


def xprop_root(prop):
    return run(["xprop", "-root", prop])


def get_name(wid):
    rc, out, _ = xdo("getwindowname", hex(wid))
    if rc == 0 and out:
        return out
    rc, out, _ = xprop(wid, "_NET_WM_NAME")
    if rc == 0 and "=" in out:
        return out.split("=", 1)[1].strip().strip('"')
    rc, out, _ = xprop(wid, "WM_NAME")
    if rc == 0 and "=" in out:
        return out.split("=", 1)[1].strip().strip('"')
    return ""


def get_geometry(wid):
    rc, out, _ = xdo("getwindowgeometry", "--shell", hex(wid))
    if rc != 0:
        return None
    data = {}
    for line in out.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            data[key.strip()] = value.strip()
    try:
        return {
            "x": int(data["X"]),
            "y": int(data["Y"]),
            "w": int(data["WIDTH"]),
            "h": int(data["HEIGHT"]),
        }
    except (KeyError, ValueError):
        return None


def get_states(wid):
    rc, out, _ = xprop(wid, "_NET_WM_STATE")
    if rc != 0 or "not found" in out:
        return set()
    return set(re.findall(r"_NET_WM_STATE_[A-Z0-9_]+", out))


def get_frame_extents(wid):
    rc, out, _ = xprop(wid, "_NET_FRAME_EXTENTS")
    if rc != 0 or "not found" in out:
        return (0, 0, 0, 0)
    match = re.search(r"=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", out)
    if not match:
        return (0, 0, 0, 0)
    return tuple(int(x) for x in match.groups())


def get_workarea():
    """返回当前桌面的可用区域 (x, y, w, h)，自动避开任务栏。"""
    rc, out, _ = xprop_root("_NET_WORKAREA")
    if rc == 0 and "=" in out:
        values = [int(x) for x in re.findall(r"-?\d+", out.split("=", 1)[1])]
        if len(values) >= 4:
            desktop = 0
            rc2, out2, _ = xprop_root("_NET_CURRENT_DESKTOP")
            if rc2 == 0 and "=" in out2:
                match = re.search(r"=\s*(\d+)", out2)
                if match:
                    desktop = int(match.group(1))
            start = desktop * 4
            if len(values) >= start + 4:
                return tuple(values[start:start + 4])
            return tuple(values[:4])

    rc, out, _ = xdo("getdisplaygeometry")
    if rc == 0:
        parts = out.split()
        if len(parts) == 2:
            return (0, 0, int(parts[0]), int(parts[1]))
    return (0, 0, 1920, 1080)


def get_screen_size():
    rc, out, _ = xdo("getdisplaygeometry")
    if rc == 0:
        parts = out.split()
        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
    _, _, w, h = get_workarea()
    return w, h


class XClientMessageEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", ctypes.c_long * 5),
    ]


class XEvent(ctypes.Union):
    _fields_ = [
        ("type", ctypes.c_int),
        ("xclient", XClientMessageEvent),
        ("pad", ctypes.c_long * 24),
    ]


class X11:
    """最小化的 Xlib 封装，只用于发送 EWMH _NET_WM_STATE 消息。"""

    _lib = None

    @classmethod
    def lib(cls):
        if cls._lib is not None:
            return cls._lib
        name = ctypes.util.find_library("X11")
        if not name:
            return None
        try:
            lib = ctypes.CDLL(name)
        except OSError:
            return None

        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.XInternAtom.restype = ctypes.c_ulong
        lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        lib.XDefaultRootWindow.restype = ctypes.c_ulong
        lib.XSendEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_long,
            ctypes.c_void_p,
        ]
        lib.XSendEvent.restype = ctypes.c_int
        lib.XFlush.argtypes = [ctypes.c_void_p]
        lib.XFlush.restype = ctypes.c_int
        lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        lib.XCloseDisplay.restype = ctypes.c_int
        cls._lib = lib
        return lib

    @classmethod
    def set_wm_state(cls, wid, atom_name, add):
        lib = cls.lib()
        if lib is None:
            return False
        display = lib.XOpenDisplay(None)
        if not display:
            return False
        try:
            root = lib.XDefaultRootWindow(display)
            wm_state = lib.XInternAtom(display, b"_NET_WM_STATE", 0)
            atom = lib.XInternAtom(display, atom_name.encode("ascii"), 0)
            event = XEvent()
            event.xclient.type = 33  # ClientMessage
            event.xclient.serial = 0
            event.xclient.send_event = 1
            event.xclient.display = display
            event.xclient.window = wid
            event.xclient.message_type = wm_state
            event.xclient.format = 32
            event.xclient.data[0] = 1 if add else 0
            event.xclient.data[1] = atom
            event.xclient.data[2] = 0
            event.xclient.data[3] = 1  # source indication: normal application
            mask = (1 << 20) | (1 << 19)  # SubstructureRedirect | SubstructureNotify
            lib.XSendEvent(display, root, 0, mask, ctypes.byref(event))
            lib.XFlush(display)
            return True
        finally:
            lib.XCloseDisplay(display)


def find_all_student_windows():
    """列出所有 WM_CLASS 为 Student 或标题包含广播关键字的窗口。"""
    ids = []

    for args in (
        ("search", "--class", "^Student$"),
        ("search", "--name", "屏幕广播"),
        ("search", "--name", "Screen Broadcast"),
    ):
        rc, out, _ = xdo(*args)
        if rc == 0 and out:
            for line in out.splitlines():
                line = line.strip()
                if re.match(r"^\d+$", line):
                    wid = int(line)
                    if wid not in ids:
                        ids.append(wid)

    windows = []
    for wid in ids:
        geo = get_geometry(wid)
        if not geo:
            continue
        name = get_name(wid)
        states = get_states(wid)
        windows.append(
            {
                "id": wid,
                "name": name,
                "geom": geo,
                "states": states,
            }
        )
    return windows


def find_broadcast_window():
    """优先按标题找“屏幕广播”，找不到时用较大的 Student 窗口兜底。"""
    windows = find_all_student_windows()
    marked = [w for w in windows if any(m in w["name"] for m in TITLE_MARKERS)]
    if marked:
        marked.sort(key=lambda w: w["geom"]["w"] * w["geom"]["h"], reverse=True)
        return marked[0]

    large = [
        w
        for w in windows
        if w["geom"]["w"] >= MIN_WIDTH and w["geom"]["h"] >= MIN_HEIGHT
    ]
    if len(large) == 1:
        return large[0]
    if large:
        large.sort(key=lambda w: w["geom"]["w"] * w["geom"]["h"], reverse=True)
        return large[0]
    return None


def remove_state(wid, atom, retries=3):
    for _ in range(retries):
        if atom not in get_states(wid):
            return True
        X11.set_wm_state(wid, atom, False)
        time.sleep(0.12)
    return atom not in get_states(wid)


def clamp_size(width, height):
    width = max(MIN_WIDTH, int(width))
    height = max(MIN_HEIGHT, int(height))
    width -= width % 2
    height -= height % 2
    return width, height


def compute_target(args):
    screen_w, screen_h = get_screen_size()
    if args.size:
        match = re.match(r"^\s*(\d+)\s*[xX,]\s*(\d+)\s*$", args.size)
        if not match:
            raise ValueError("--size 格式应为 宽x高，例如 960x540")
        width, height = int(match.group(1)), int(match.group(2))
    else:
        width = int(round(screen_w * args.scale))
        height = int(round(screen_h * args.scale))
    return clamp_size(width, height)


def move_window_to_client(wid, target_x, target_y, left, top):
    """把窗口外框移动到目标位置，使客户区左上角落在 target_x/target_y。"""
    outer_x = target_x - left
    outer_y = target_y - top

    for _ in range(4):
        xdo("windowmove", hex(wid), outer_x, outer_y)
        time.sleep(0.06)
        geo = get_geometry(wid)
        if not geo:
            return None
        dx = target_x - geo["x"]
        dy = target_y - geo["y"]
        if abs(dx) <= 2 and abs(dy) <= 2:
            return geo
        outer_x += dx
        outer_y += dy
    return get_geometry(wid)


def apply_window(win, args, announce=True):
    wid = win["id"]
    width, height = compute_target(args)

    states = get_states(wid)
    if HIDDEN in states and not args.allow_hidden:
        if announce:
            print("“屏幕广播”窗口当前是最小化状态，未自动弹出。")
            print("请先从任务栏点开它，再运行本脚本。")
        return False

    # 极域可能通过 showFullScreen()/showMaximized() 设置窗口状态。
    # 先撤销这些状态，再改大小，否则部分窗口管理器会忽略尺寸修改。
    changed_state = False
    for atom in (FULLSCREEN, MAX_H, MAX_V):
        if atom in states:
            remove_state(wid, atom)
            changed_state = True
    if changed_state:
        time.sleep(0.18)

    rc, _, err = xdo("windowsize", hex(wid), width, height)
    if rc != 0:
        print("调整窗口大小失败: %s" % (err or "xdotool 返回错误"))
        return False
    time.sleep(0.1)

    geo = get_geometry(wid)
    if not geo:
        print("窗口已消失，可能广播结束了。")
        return False

    # 某些窗口管理器会在改大小后重新应用约束，重试一次。
    if geo["w"] != width or geo["h"] != height:
        xdo("windowsize", hex(wid), width, height)
        time.sleep(0.12)
        geo = get_geometry(wid) or geo

    left, right, top, bottom = get_frame_extents(wid)
    work_x, work_y, work_w, work_h = get_workarea()
    outer_w = width + left + right
    outer_h = height + top + bottom
    outer_x = work_x + max(0, (work_w - outer_w) // 2)
    outer_y = work_y + max(0, (work_h - outer_h) // 2)
    client_x = outer_x + left
    client_y = outer_y + top

    geo = move_window_to_client(wid, client_x, client_y, left, top)
    if not geo:
        print("窗口已消失，可能广播结束了。")
        return False

    # 极域有可能在 resize 之后又把窗口拉回全屏，做一次最终检查。
    states = get_states(wid)
    if FULLSCREEN in states or MAX_H in states or MAX_V in states:
        for atom in (FULLSCREEN, MAX_H, MAX_V):
            if atom in states:
                remove_state(wid, atom)
        xdo("windowsize", hex(wid), width, height)
        time.sleep(0.12)
        geo = move_window_to_client(wid, client_x, client_y, left, top) or geo

    if announce:
        print(
            "屏幕广播已窗口化：%dx%d，位置 (%d, %d)"
            % (geo["w"], geo["h"], geo["x"], geo["y"])
        )
        if geo["w"] != width or geo["h"] != height:
            print(
                "注意：窗口实际大小为 %dx%d（极域可能限制了最小尺寸）。"
                % (geo["w"], geo["h"])
            )

    final_states = get_states(wid)
    if FULLSCREEN in final_states:
        time.sleep(0.15)
        final_states = get_states(wid)
    if FULLSCREEN in final_states:
        if announce:
            print("警告：极域又把窗口设回了全屏，可尝试 --watch 持续守护。")
        return False
    return True


def describe_window(win):
    geo = win["geom"]
    states = ",".join(sorted(win["states"])) or "-"
    return "#%d  %s  %dx%d+%d+%d  [%s]" % (
        win["id"],
        win["name"] or "(无标题)",
        geo["w"],
        geo["h"],
        geo["x"],
        geo["y"],
        states,
    )


def cmd_list():
    windows = find_all_student_windows()
    if not windows:
        print("没有找到 WM_CLASS=Student 或标题为“屏幕广播”的窗口。")
        print("请确认极域学生端已经启动，并且老师正在广播。")
        return 1

    windows.sort(key=lambda w: (w["geom"]["w"] * w["geom"]["h"]), reverse=True)
    print("候选窗口：")
    for win in windows:
        print("  " + describe_window(win))
    print("")
    print("如果“屏幕广播”在列表中，直接运行：python3 %s" % os.path.basename(sys.argv[0]))
    return 0


def cmd_status(args):
    win = find_broadcast_window()
    if not win:
        print("没有找到“屏幕广播”窗口。")
        print("老师发起广播后，再运行一次；也可以用 --list 查看候选窗口。")
        return 1

    width, height = compute_target(args)
    print("窗口：%s" % describe_window(win))
    if args.size:
        print("目标：%dx%d（自定义大小）" % (width, height))
    else:
        print("目标：%dx%d（屏幕的 %.0f%%）" % (width, height, args.scale * 100))
    states = get_states(win["id"])
    if FULLSCREEN in states:
        print("状态：当前是全屏，可用默认命令改为半屏。")
    elif MAX_H in states or MAX_V in states:
        print("状态：当前是最大化，可用默认命令改为半屏。")
    elif HIDDEN in states:
        print("状态：当前最小化，请先从任务栏点开。")
    else:
        print("状态：普通窗口。")
    return 0


def cmd_fullscreen(args):
    win = find_broadcast_window()
    if not win:
        print("没有找到“屏幕广播”窗口。")
        return 1
    wid = win["id"]
    states = get_states(wid)
    for atom in (MAX_H, MAX_V):
        if atom in states:
            remove_state(wid, atom)
    if FULLSCREEN in states:
        print("屏幕广播已经是全屏。")
        return 0
    if not X11.set_wm_state(wid, FULLSCREEN, True):
        print("无法发送全屏请求（X11 不可用）。")
        return 1
    time.sleep(0.3)
    print("已恢复全屏。要变回半屏，运行：python3 %s" % os.path.basename(sys.argv[0]))
    return 0


def cmd_watch(args):
    width, height = compute_target(args)
    print(
        "正在守护屏幕广播窗口：目标 %dx%d，每 %.1f 秒检查一次。Ctrl+C 退出。"
        % (width, height, args.interval)
    )
    missing_reported = False
    while True:
        win = find_broadcast_window()
        if not win:
            if not missing_reported:
                print("等待“屏幕广播”窗口出现……")
                missing_reported = True
            time.sleep(args.interval)
            continue
        missing_reported = False

        wid = win["id"]
        states = get_states(wid)
        if HIDDEN in states and not args.allow_hidden:
            # 学生主动最小化时不要强行弹出，尊重窗口状态。
            time.sleep(args.interval)
            continue

        geo = win["geom"]
        need_resize = (
            FULLSCREEN in states
            or MAX_H in states
            or MAX_V in states
            or abs(geo["w"] - width) > 6
            or abs(geo["h"] - height) > 6
        )

        if need_resize:
            try:
                ok = apply_window(win, args, announce=False)
            except Exception as exc:  # noqa: BLE001
                print("调整失败: %s" % exc)
                ok = False
            if ok:
                new_geo = get_geometry(wid)
                if new_geo:
                    print(
                        "已保持半屏：%dx%d @ (%d, %d)"
                        % (new_geo["w"], new_geo["h"], new_geo["x"], new_geo["y"])
                    )
                time.sleep(max(0.7, args.interval))
                continue
        time.sleep(args.interval)


def check_environment():
    if not os.environ.get("DISPLAY"):
        print("没有设置 DISPLAY，无法访问桌面窗口。")
        print("请在 UOS 桌面终端里运行，或先执行：export DISPLAY=:1")
        return False
    for command in ("xdotool", "xprop"):
        if not shutil.which(command):
            print("缺少命令：%s。请先安装：sudo apt install xdotool x11-utils" % command)
            return False
    if X11.lib() is None:
        print("警告：无法加载 libX11；如果广播窗口处于全屏，可能无法取消全屏。")
    return True


def build_parser():
    parser = argparse.ArgumentParser(
        description="把极域电子教室的“屏幕广播”窗口从全屏调整为半屏/窗口式。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  python3 mythware-halfscreen.py
  python3 mythware-halfscreen.py --watch
  python3 mythware-halfscreen.py --size 800x450
  python3 mythware-halfscreen.py --scale 0.6
  python3 mythware-halfscreen.py --fullscreen
""",
    )
    parser.add_argument("--watch", action="store_true", help="持续守护，发现窗口被拉回全屏就再次调整")
    parser.add_argument("--status", action="store_true", help="只显示当前窗口状态")
    parser.add_argument("--list", action="store_true", help="列出所有候选的 Student/屏幕广播窗口")
    parser.add_argument("--fullscreen", action="store_true", help="把广播窗口恢复为全屏（撤销本脚本的效果）")
    parser.add_argument("--size", help="自定义窗口客户区大小，格式：宽x高，例如 960x540")
    parser.add_argument("--scale", type=float, default=0.5, help="默认按屏幕尺寸缩放，默认 0.5")
    parser.add_argument("--interval", type=float, default=1.0, help="--watch 的检查间隔秒数，默认 1.0")
    parser.add_argument("--allow-hidden", action="store_true", help="允许调整已最小化的窗口（不会自动弹出）")
    return parser


def main():
    args = build_parser().parse_args()
    if args.scale <= 0 or args.scale > 1:
        print("--scale 必须在 0 到 1 之间。")
        return 2
    if args.interval < 0.2:
        print("--interval 不能小于 0.2 秒。")
        return 2
    if not check_environment():
        return 1

    if args.list:
        return cmd_list()
    if args.status:
        return cmd_status(args)
    if args.fullscreen:
        return cmd_fullscreen(args)
    if args.watch:
        try:
            return cmd_watch(args)
        except KeyboardInterrupt:
            print("\n已停止守护。")
            return 0

    win = find_broadcast_window()
    if not win:
        print("没有找到“屏幕广播”窗口。")
        print("请确认老师已经开始屏幕广播；如果窗口标题不是“屏幕广播”，")
        print("可运行 --list 查看候选窗口。")
        return 1
    return 0 if apply_window(win, args) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已取消。")
        sys.exit(0)
