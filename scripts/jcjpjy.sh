#!/usr/bin/env bash
# mythware-broadcast-guard.sh
#
# 极域电子教室（国产 OS 版 / Mythware Classroom Management）屏幕广播期间，
# 自动循环恢复被禁用的 KWin 键盘设备。
#
# 原理（本机 极域 2.7.3715 已验证）：
#   极域学生端的 libGetAppsInfo.so.2 里带有
#   enableInputDeviceForWaylandKWin()，它会通过 KWin 的 DBus 接口
#   org.kde.KWin /org/kde/KWin/InputDevice/<eventX>
#   把 keyboard=true 的设备的 enabled 属性设为 false。
#   屏幕广播时极域还会创建一个全屏的 Student 窗口。
#
#   因此本脚本同时监测：
#     A. 是否存在覆盖屏幕的极域窗口（WM_CLASS 默认 Student）；
#     B. 是否有 keyboard=true 的设备 enabled=false。
#   任一条件成立就立即把这些设备改回 enabled=true；广播结束且连续
#   --hold 秒没有触发后，自动停止循环。
#
# 依赖：
#   bash、busctl（systemd）、xdotool（可选；缺失时只靠键盘锁定检测）
#
# 用法示例：
#   ./mythware-broadcast-guard.sh                 # 前台守护
#   ./mythware-broadcast-guard.sh -v              # 带每周期状态
#   ./mythware-broadcast-guard.sh --once          # 只检测/恢复一次
#   ./mythware-broadcast-guard.sh --once -n       # 只检查，不修改
#   ./mythware-broadcast-guard.sh --force         # 立刻完整恢复一次后退出
#   ./mythware-broadcast-guard.sh -m              # 同时恢复鼠标
#
# 说明：
#   * 只有检测到“广播窗口”或“设备被禁用”时才动手；不会主动修改
#     正常状态下的输入设备。
#   * 恢复时只对 enabled=false 的设备写入，避免每秒无谓地写 DBus。
#   * 极域退出/广播结束后脚本继续待机，下次广播再触发。

set -u -o pipefail

SERVICE="org.kde.KWin"
MGR_PATH="/org/kde/KWin/InputDevice"
MGR_IFACE="org.kde.KWin.InputDeviceManager"
DEV_IFACE="org.kde.KWin.InputDevice"

INTERVAL=1          # 检测/恢复周期（秒）
HOLD=5              # 无触发后继续保持恢复的秒数
THRESHOLD=90        # 全屏窗口判定：宽、高均 >= 屏幕的百分比
WINDOW_CLASS="Student"
REFRESH_INTERVAL=30 # 重新枚举设备的间隔（秒）

MOUSE=0
DRY_RUN=0
ONCE=0
FORCE=0
VERBOSE=0
NO_X11=0
LOG_FILE=""

KB_IDS=()
PTR_IDS=()
LOCKED_KB=()
LOCKED_PTR=()
LAST_REFRESH=0
NEED_REFRESH=0
HAVE_X11=0

# ---------------------------------------------------------------- 输出

log() {
    local line
    line="$(date '+%F %T') $*"
    printf '%s\n' "$line"
    if [ -n "$LOG_FILE" ]; then
        printf '%s\n' "$line" >>"$LOG_FILE" 2>/dev/null || true
    fi
}

warn() {
    log "警告: $*" >&2
}

die() {
    log "错误: $*" >&2
    exit 1
}

usage() {
    cat <<'EOF'
极域屏幕广播键盘恢复守护

用法:
  mythware-broadcast-guard.sh [选项]

选项:
  -i, --interval SEC   检测/恢复周期，默认 1 秒
      --hold SEC       无触发后保持恢复的秒数，默认 5
      --threshold PCT  判定全屏窗口的宽高百分比，默认 90
      --class REGEX    极域窗口 WM_CLASS 正则，默认 Student
      --refresh SEC    重新枚举输入设备的间隔，默认 30 秒
  -m, --mouse          同时恢复被禁用的鼠标/指针设备
  -n, --dry-run        只打印将要做什么，不实际修改
  -o, --once           只检测并恢复一次，然后退出
  -f, --force          强制执行一次完整恢复（所有键盘）后退出
      --no-x11         不检测 X11 全屏窗口，只靠“键盘被禁用”触发
  -l, --log FILE       追加日志到文件
  -v, --verbose        每个周期打印一次状态
  -h, --help           显示本帮助

示例:
  ./mythware-broadcast-guard.sh -v
  ./mythware-broadcast-guard.sh --once -n
  ./mythware-broadcast-guard.sh --force
EOF
}

# ---------------------------------------------------------------- 参数

need_arg() {
    [ "$#" -ge 2 ] || die "选项 $1 需要参数"
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        -i|--interval)
            need_arg "$@"; INTERVAL="$2"; shift 2 ;;
        --hold)
            need_arg "$@"; HOLD="$2"; shift 2 ;;
        --threshold)
            need_arg "$@"; THRESHOLD="$2"; shift 2 ;;
        --class)
            need_arg "$@"; WINDOW_CLASS="$2"; shift 2 ;;
        --refresh)
            need_arg "$@"; REFRESH_INTERVAL="$2"; shift 2 ;;
        -m|--mouse)
            MOUSE=1; shift ;;
        -n|--dry-run)
            DRY_RUN=1; shift ;;
        -o|--once)
            ONCE=1; shift ;;
        -f|--force)
            FORCE=1; shift ;;
        --no-x11)
            NO_X11=1; shift ;;
        -l|--log)
            need_arg "$@"; LOG_FILE="$2"; shift 2 ;;
        -v|--verbose)
            VERBOSE=1; shift ;;
        -h|--help)
            usage; exit 0 ;;
        *)
            usage >&2
            die "未知参数: $1" ;;
    esac
done

[[ "$INTERVAL" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "--interval 必须是正数"
[ "$INTERVAL" = "0" ] && die "--interval 必须大于 0"
[[ "$HOLD" =~ ^[0-9]+$ ]] || die "--hold 必须是整数"
[[ "$THRESHOLD" =~ ^[0-9]+$ ]] || die "--threshold 必须是 1-100 的整数"
[ "$THRESHOLD" -ge 1 ] && [ "$THRESHOLD" -le 100 ] || die "--threshold 必须在 1-100 之间"
[[ "$REFRESH_INTERVAL" =~ ^[0-9]+$ ]] || die "--refresh 必须是正整数"
[ "$REFRESH_INTERVAL" -ge 1 ] || die "--refresh 必须大于 0"

if [ -n "$LOG_FILE" ]; then
    mkdir -p "$(dirname "$LOG_FILE")" 2>/dev/null || true
    : >>"$LOG_FILE" 2>/dev/null || die "无法写入日志文件: $LOG_FILE"
fi

# ---------------------------------------------------------------- 单实例

# --once / --force 是测试/一次性模式，不加锁，方便在守护进程运行时调试。
if [ "$ONCE" -eq 0 ] && [ "$FORCE" -eq 0 ]; then
    if command -v flock >/dev/null 2>&1; then
        LOCK_FILE="${XDG_RUNTIME_DIR:-/tmp}/mythware-broadcast-guard.lock"
        if { exec 9>"$LOCK_FILE"; } 2>/dev/null; then
            if ! flock -n 9 2>/dev/null; then
                log "已有另一个实例在运行（$LOCK_FILE），退出"
                exit 0
            fi
        fi
    fi
fi

# ---------------------------------------------------------------- DBus / 设备

command -v busctl >/dev/null 2>&1 || die "缺少 busctl（systemd 工具）"

device_ids() {
    busctl --user get-property "$SERVICE" "$MGR_PATH" "$MGR_IFACE" devicesSysNames 2>/dev/null \
        | grep -o 'event[0-9]*' | sort -u
}

# 读取属性，输出去掉 busctl 的 "b "/"s " 类型前缀
prop() {
    local v
    v=$(busctl --user get-property "$SERVICE" "$MGR_PATH/$1" "$DEV_IFACE" "$2" 2>/dev/null) || return 1
    [ -n "$v" ] || return 1
    printf '%s\n' "${v#* }"
}

# 重新枚举键盘（以及可选的鼠标），失败时保留旧列表
refresh_devices() {
    local ids d kb pt
    local new_kb=() new_ptr=()

    ids=$(device_ids) || return 1
    [ -n "$ids" ] || return 1

    for d in $ids; do
        kb=$(prop "$d" keyboard) || continue
        if [ "$kb" = "true" ]; then
            new_kb+=("$d")
            continue
        fi
        if [ "$MOUSE" -eq 1 ]; then
            pt=$(prop "$d" pointer) || pt="false"
            [ "$pt" = "true" ] && new_ptr+=("$d")
        fi
    done

    [ "${#new_kb[@]}" -gt 0 ] || return 1

    KB_IDS=("${new_kb[@]}")
    PTR_IDS=("${new_ptr[@]}")
    LAST_REFRESH=$(date +%s)
    return 0
}

# 扫描 enabled=false 的设备
scan_locks() {
    local d en
    LOCKED_KB=()
    LOCKED_PTR=()

    for d in "${KB_IDS[@]}"; do
        if ! en=$(prop "$d" enabled); then
            NEED_REFRESH=1
            continue
        fi
        [ "$en" = "true" ] || LOCKED_KB+=("$d")
    done

    if [ "$MOUSE" -eq 1 ] && [ "${#PTR_IDS[@]}" -gt 0 ]; then
        for d in "${PTR_IDS[@]}"; do
            if ! en=$(prop "$d" enabled); then
                NEED_REFRESH=1
                continue
            fi
            [ "$en" = "true" ] || LOCKED_PTR+=("$d")
        done
    fi
}

restore_one() {
    local d="$1"
    if [ "$DRY_RUN" -eq 1 ]; then
        log "[dry-run] 将恢复 $d"
        return 0
    fi
    if busctl --user set-property "$SERVICE" "$MGR_PATH/$d" "$DEV_IFACE" enabled b true 2>/dev/null; then
        log "已恢复 $d"
        return 0
    fi
    warn "恢复 $d 失败"
    return 1
}

restore_ids() {
    local d
    for d in "$@"; do
        restore_one "$d"
    done
}

# --force：和最初那条命令一样，把所有 keyboard=true 的设备直接设为 true
restore_all() {
    local d
    for d in "${KB_IDS[@]}"; do
        if [ "$DRY_RUN" -eq 1 ]; then
            log "[dry-run] 将设置 $d enabled=true"
        elif busctl --user set-property "$SERVICE" "$MGR_PATH/$d" "$DEV_IFACE" enabled b true 2>/dev/null; then
            log "已恢复 $d"
        else
            warn "恢复 $d 失败"
        fi
    done
    if [ "$MOUSE" -eq 1 ] && [ "${#PTR_IDS[@]}" -gt 0 ]; then
        for d in "${PTR_IDS[@]}"; do
            if [ "$DRY_RUN" -eq 1 ]; then
                log "[dry-run] 将设置 $d enabled=true"
            elif busctl --user set-property "$SERVICE" "$MGR_PATH/$d" "$DEV_IFACE" enabled b true 2>/dev/null; then
                log "已恢复 $d"
            else
                warn "恢复 $d 失败"
            fi
        done
    fi
}

# ---------------------------------------------------------------- X11 窗口

init_display() {
    [ "$NO_X11" -eq 1 ] && return 0
    if ! command -v xdotool >/dev/null 2>&1; then
        log "未找到 xdotool，将只检测“键盘被禁用”状态"
        return 0
    fi
    if [ -z "${XAUTHORITY:-}" ] && [ -f "$HOME/.Xauthority" ]; then
        export XAUTHORITY="$HOME/.Xauthority"
    fi
    if [ -n "${DISPLAY:-}" ] && xdotool getdisplaygeometry >/dev/null 2>&1; then
        HAVE_X11=1
        return 0
    fi
    local d
    for d in :0 :1 :2; do
        if DISPLAY="$d" xdotool getdisplaygeometry >/dev/null 2>&1; then
            export DISPLAY="$d"
            HAVE_X11=1
            return 0
        fi
    done
    log "无法连接 X11，将只检测“键盘被禁用”状态"
}

# 输出 "<window-id> <宽>x<高>"，找到覆盖屏幕的极域窗口时返回 0
broadcast_window() {
    [ "$HAVE_X11" -eq 1 ] || return 1

    local geo sw sh w g width height line
    geo=$(xdotool getdisplaygeometry 2>/dev/null) || return 1
    sw="${geo%% *}"
    sh="${geo##* }"
    [[ "$sw" =~ ^[0-9]+$ ]] && [[ "$sh" =~ ^[0-9]+$ ]] || return 1

    for w in $(xdotool search --onlyvisible --class "$WINDOW_CLASS" 2>/dev/null); do
        g=$(xdotool getwindowgeometry --shell "$w" 2>/dev/null) || continue
        width=""
        height=""
        while IFS='=' read -r line; do
            case "$line" in
                WIDTH=*)  width="${line#WIDTH=}" ;;
                HEIGHT=*) height="${line#HEIGHT=}" ;;
            esac
        done <<<"$g"

        [ -n "$width" ] && [ -n "$height" ] || continue
        [[ "$width" =~ ^[0-9]+$ ]] && [[ "$height" =~ ^[0-9]+$ ]] || continue

        if [ $((width * 100)) -ge $((sw * THRESHOLD)) ] &&
           [ $((height * 100)) -ge $((sh * THRESHOLD)) ]; then
            printf '%s %sx%s' "$w" "$width" "$height"
            return 0
        fi
    done
    return 1
}

# ---------------------------------------------------------------- 主流程

init_display

if ! refresh_devices; then
    die "无法读取 KWin 输入设备（KWin 未运行，或 DBus/XDG_RUNTIME_DIR 不可用）"
fi

log "极域广播键盘守护启动：周期=${INTERVAL}s 保持=${HOLD}s 检测窗口=${WINDOW_CLASS} 阈值=${THRESHOLD}%"
log "键盘设备: ${KB_IDS[*]}"
if [ "$MOUSE" -eq 1 ]; then
    if [ "${#PTR_IDS[@]}" -gt 0 ]; then
        log "鼠标设备: ${PTR_IDS[*]}"
    else
        log "鼠标设备: 无"
    fi
fi
if [ "$HAVE_X11" -eq 1 ]; then
    log "X11 窗口检测已启用（DISPLAY=${DISPLAY:-?}）"
else
    log "X11 窗口检测不可用，仅依赖键盘锁定状态"
fi

if [ "$FORCE" -eq 1 ]; then
    if [ "$MOUSE" -eq 1 ]; then
        log "强制执行一次完整恢复（键盘 + 鼠标）"
    else
        log "强制执行一次完整恢复（所有键盘）"
    fi
    restore_all
    exit 0
fi

active=0
last_trigger=0

while :; do
    now=$(date +%s)

    if [ $((now - LAST_REFRESH)) -ge "$REFRESH_INTERVAL" ] || [ "$NEED_REFRESH" -eq 1 ]; then
        if ! refresh_devices; then
            warn "刷新输入设备失败，继续使用旧列表"
            NEED_REFRESH=1
        else
            NEED_REFRESH=0
        fi
    fi

    scan_locks

    reason=""
    win=""
    if win=$(broadcast_window); then
        reason="全屏广播窗口 $win"
    fi
    if [ "${#LOCKED_KB[@]}" -gt 0 ]; then
        if [ -n "$reason" ]; then
            reason="$reason；键盘被禁用: ${LOCKED_KB[*]}"
        else
            reason="键盘被禁用: ${LOCKED_KB[*]}"
        fi
    fi
    if [ "${#LOCKED_PTR[@]}" -gt 0 ]; then
        reason="${reason:+$reason；}鼠标被禁用: ${LOCKED_PTR[*]}"
    fi

    if [ -n "$reason" ]; then
        if [ "$active" -eq 0 ]; then
            log "检测到 $reason —— 开始循环恢复（间隔 ${INTERVAL}s）"
            active=1
        fi
        last_trigger=$now

        if [ "${#LOCKED_KB[@]}" -gt 0 ]; then
            restore_ids "${LOCKED_KB[@]}"
        fi
        if [ "${#LOCKED_PTR[@]}" -gt 0 ]; then
            restore_ids "${LOCKED_PTR[@]}"
        fi
    elif [ "$active" -eq 1 ] && [ $((now - last_trigger)) -ge "$HOLD" ]; then
        log "已连续 ${HOLD}s 未检测到广播/锁定，停止恢复"
        active=0
    fi

    if [ "$VERBOSE" -eq 1 ]; then
        if [ -n "$win" ]; then
            log "状态: 广播窗口=$win 键盘=${#KB_IDS[@]} 本周期禁用键盘=${#LOCKED_KB[@]} 活动=$active"
        else
            log "状态: 广播窗口=无 键盘=${#KB_IDS[@]} 本周期禁用键盘=${#LOCKED_KB[@]} 活动=$active"
        fi
    fi

    [ "$ONCE" -eq 1 ] && break
    sleep "$INTERVAL"
done

if [ "$ONCE" -eq 1 ] && [ "$active" -eq 0 ]; then
    log "当前未检测到极域屏幕广播或键盘锁定"
fi
