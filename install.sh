#!/usr/bin/env bash
# 把极域工具箱安装到当前用户的应用菜单和桌面（不需要 root）
set -euo pipefail

SRC="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
DEST="$DATA_HOME/jiyu-toolbox"
APPS="$DATA_HOME/applications"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
[ -n "$DESKTOP_DIR" ] || DESKTOP_DIR="$HOME/Desktop"

echo "安装目录：$DEST"
mkdir -p "$DEST" "$DEST/scripts" "$DEST/assets" "$APPS" "$DESKTOP_DIR"
if [ "$(realpath "$SRC")" != "$(realpath "$DEST" 2>/dev/null || echo)" ]; then
    cp -a "$SRC/jiyu_toolbox.py" "$SRC/run.sh" "$SRC/README.md" "$DEST/"
    cp -a "$SRC/scripts/." "$DEST/scripts/"
    cp -a "$SRC/assets/." "$DEST/assets/"
fi
mkdir -p "$DEST/runtime"
chmod +x "$DEST/run.sh" "$DEST/scripts/"*.sh

cat >"$APPS/jiyu-toolbox.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=极域工具箱
Name[zh_CN]=极域工具箱
GenericName=极域课堂维护工具
Comment=一键解除断网/键盘限制、广播半屏、结束 Student 进程
Exec=$DEST/run.sh
Icon=$DEST/assets/jiyu-toolbox.svg
Terminal=false
Categories=Utility;
Keywords=jiyu;mythware;classroom;toolbox;极域;
StartupNotify=true
StartupWMClass=jiyu-toolbox
EOF

cp -f "$APPS/jiyu-toolbox.desktop" "$DESKTOP_DIR/极域工具箱.desktop"
chmod +x "$APPS/jiyu-toolbox.desktop" "$DESKTOP_DIR/极域工具箱.desktop"
gio set "$DESKTOP_DIR/极域工具箱.desktop" metadata::trusted true >/dev/null 2>&1 || true

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS" >/dev/null 2>&1 || true
fi

echo
echo "完成。"
echo "  应用菜单：极域工具箱"
echo "  桌面快捷方式：$DESKTOP_DIR/极域工具箱.desktop"
echo "  直接启动：$DEST/run.sh"
