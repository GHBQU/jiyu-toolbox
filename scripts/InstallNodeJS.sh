#!/usr/bin/env bash
# 极域工具箱：Node.js 安装/修复脚本（在 InstallNodeJS.sh 基础上适配本机）
# 原脚本在 /usr/local/node 已存在时会把新目录嵌套进去、ln 也会失败；
# 这里改为幂等安装：已安装则校验并修复链接，未安装才下载。
set -u -o pipefail

NODE_VERSION="v26.13.0"
NODE_DIR="/usr/local/node"
BASE_URL="https://nodejs.org/dist/${NODE_VERSION}"

info() { printf '\033[1;34m[信息]\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m[完成]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[注意]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[错误]\033[0m %s\n' "$*" >&2; exit 1; }

need_cmd() {
    command -v "$1" >/dev/null 2>&1 || die "缺少命令：$1"
}

pause_exit() {
    local code="${1:-0}"
    echo
    if [ "$code" -eq 0 ]; then
        ok "全部完成。"
    else
        warn "操作未完全成功，请查看上方输出。"
    fi
    printf '按 Enter 关闭窗口…'
    read -r _ || true
    exit "$code"
}

# 当前用户是否可以直接写 /usr/local（少数机器上目录属于用户）
need_sudo=1
if [ -w /usr/local ]; then
    need_sudo=0
fi

as_root() {
    if [ "$need_sudo" -eq 0 ]; then
        "$@"
    else
        sudo "$@"
    fi
}

links_ok() {
    local name
    for name in node npm npx; do
        [ -e "/usr/bin/$name" ] || [ -L "/usr/bin/$name" ] || return 1
        [ "$(readlink -f "/usr/bin/$name" 2>/dev/null)" = "$(readlink -f "$NODE_DIR/bin/$name" 2>/dev/null)" ] || return 1
    done
    return 0
}

ensure_links() {
    local name
    for name in node npm npx; do
        if [ -e "/usr/bin/$name" ] || [ -L "/usr/bin/$name" ]; then
            if [ "$(readlink -f "/usr/bin/$name" 2>/dev/null)" = \
                 "$(readlink -f "$NODE_DIR/bin/$name" 2>/dev/null)" ]; then
                continue
            fi
            warn "/usr/bin/$name 已存在且不是本工具箱创建的链接，先备份"
            as_root mv -f "/usr/bin/$name" "/usr/bin/$name.bak.$(date +%Y%m%d%H%M%S)" \
                || die "无法备份 /usr/bin/$name"
        fi
        as_root ln -s "$NODE_DIR/bin/$name" "/usr/bin/$name" || die "创建 /usr/bin/$name 链接失败"
        info "已创建链接 /usr/bin/$name"
    done
}

ensure_path() {
    local rc="$HOME/.bashrc"
    touch "$rc" 2>/dev/null || true
    if ! grep -Fq 'export PATH=/usr/local/node/bin:' "$rc" 2>/dev/null; then
        printf '\n# Node.js（极域工具箱添加）\nexport PATH=/usr/local/node/bin:$PATH\n' >>"$rc" \
            || warn "无法写入 $rc，可手动把 /usr/local/node/bin 加入 PATH"
        info "已把 /usr/local/node/bin 写入 ~/.bashrc"
    fi
    export PATH="$NODE_DIR/bin:$PATH"
}

# ---------- 1. 已安装：只做检查与修复 ----------
if [ -x "$NODE_DIR/bin/node" ]; then
    current="$("$NODE_DIR/bin/node" --version 2>/dev/null || true)"
    if [ "$current" = "$NODE_VERSION" ]; then
        info "检测到 Node.js $current 已安装，开始检查链接与 PATH"
        ensure_path
        if links_ok; then
            info "node / npm / npx 链接正常，无需修复"
        else
            if [ "$need_sudo" -eq 1 ]; then
                info "修复 /usr/bin 链接需要输入 sudo 密码"
                sudo -v || die "sudo 认证失败"
            fi
            ensure_links
        fi
        printf '\nNode.js: %s\nnpm: %s\n' \
            "$("$NODE_DIR/bin/node" --version)" "$("$NODE_DIR/bin/npm" --version 2>/dev/null || echo '?')"
        pause_exit 0
    else
        warn "已存在 $NODE_DIR，但版本是 ${current:-未知}，将先备份旧目录再安装 $NODE_VERSION"
        backup="$NODE_DIR.bak.$(date +%Y%m%d-%H%M%S)"
        [ "$need_sudo" -eq 1 ] && { sudo -v || die "sudo 认证失败"; }
        as_root mv "$NODE_DIR" "$backup" || die "无法备份旧目录到 $backup"
        info "旧目录已备份到 $backup"
    fi
fi

# ---------- 2. 下载并安装 ----------
for c in wget tar xz sha256sum; do
    need_cmd "$c"
done

[ "$need_sudo" -eq 1 ] && { info "安装需要管理员权限，请输入 sudo 密码"; sudo -v || die "sudo 认证失败"; }

case "$(uname -m)" in
    aarch64|arm64) node_arch="linux-arm64" ;;
    x86_64|amd64)  node_arch="linux-x64" ;;
    armv7l|armv7)  node_arch="linux-armv7l" ;;
    *) die "暂不支持的 CPU 架构：$(uname -m)" ;;
esac

pkg="node-${NODE_VERSION}-${node_arch}"
tmp="$(mktemp -d "${TMPDIR:-/tmp}/jiyu-node.XXXXXX")" || die "无法创建临时目录"
cleanup() { rm -rf "$tmp"; }
trap cleanup EXIT

info "下载 Node.js ${NODE_VERSION}（${node_arch}）"
cd "$tmp" || die "无法进入临时目录"
wget -O "$pkg.tar.xz" "${BASE_URL}/${pkg}.tar.xz" || die "下载失败，请检查网络"
wget -O SHASUMS256.txt "${BASE_URL}/SHASUMS256.txt" || die "校验文件下载失败"
grep "  ${pkg}.tar.xz$" SHASUMS256.txt >"$pkg.sha256" || die "校验文件中找不到 $pkg"
sha256sum -c "$pkg.sha256" || die "安装包校验失败"
tar -xJf "$pkg.tar.xz" || die "解压失败"
[ -x "$pkg/bin/node" ] || die "解压后找不到 node 可执行文件"

info "安装到 $NODE_DIR"
if [ -e "$NODE_DIR" ]; then
    backup="$NODE_DIR.bak.$(date +%Y%m%d-%H%M%S)"
    as_root mv "$NODE_DIR" "$backup" || die "无法备份旧目录"
    info "旧目录已备份到 $backup"
fi
as_root mv "$pkg" "$NODE_DIR" || die "移动到 $NODE_DIR 失败"
ensure_links
ensure_path

printf '\nNode.js: %s\nnpm: %s\n' \
    "$("$NODE_DIR/bin/node" --version)" "$("$NODE_DIR/bin/npm" --version 2>/dev/null || echo '?')"
pause_exit 0
