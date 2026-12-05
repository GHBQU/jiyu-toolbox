#!/usr/bin/env bash
# 极域工具箱启动器
set -u
DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR" || exit 1

if ! command -v python3 >/dev/null 2>&1; then
    echo "错误：找不到 python3。" >&2
    exit 1
fi

if ! python3 -c 'import PyQt5' >/dev/null 2>&1; then
    echo "错误：缺少 PyQt5。请先安装 python3-pyqt5。" >&2
    exit 1
fi

exec python3 "$DIR/jiyu_toolbox.py" "$@"
