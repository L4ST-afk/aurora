#!/bin/sh
# install-cli.sh —— 把 `aurora` 装进 PATH（2026-11-24 加，Mac/Linux 体验批）。
#
# 用法：
#   sh scripts/install-cli.sh            # 装到 ~/.local/bin（推荐，不需要 sudo）
#   sh scripts/install-cli.sh --uninstall
#
# 为什么默认 ~/.local/bin 而不是 /usr/local/bin：
#   /usr/local/bin 在 macOS 上常要 sudo，在 Linux 上也可能不属于当前用户。
#   ~/.local/bin 不需要提权，且是 XDG 标准位置。⛔ 不擅自改你的 shell 配置——
#   装完会告诉你该往哪里加一行，加不加你自己决定。

set -e

SKILL_DIR=$(cd "$(dirname "$0")/.." && pwd)
BIN_DIR="${AURORA_BIN_DIR:-$HOME/.local/bin}"
LINK="$BIN_DIR/aurora"

if [ "$1" = "--uninstall" ]; then
    if [ -L "$LINK" ] || [ -f "$LINK" ]; then
        rm -f "$LINK"
        echo "已移除 $LINK"
    else
        echo "$LINK 不存在，无需移除"
    fi
    exit 0
fi

mkdir -p "$BIN_DIR"
chmod +x "$SKILL_DIR/scripts/aurora"

# 用符号链接而不是复制：这样改了 scripts/aurora.py 立刻生效，⛔ 不会出现两份不同步的副本。
ln -sf "$SKILL_DIR/scripts/aurora" "$LINK"
echo "已装：$LINK -> $SKILL_DIR/scripts/aurora"

case ":$PATH:" in
    *":$BIN_DIR:"*)
        echo "PATH 里已经有 $BIN_DIR，直接敲： aurora --version"
        ;;
    *)
        echo ""
        echo "$BIN_DIR 不在 PATH 里。挑一个加进你的 shell 配置："
        echo ""
        echo "  # zsh（macOS 默认）"
        echo "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.zshrc && source ~/.zshrc"
        echo ""
        echo "  # bash"
        echo "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc && source ~/.bashrc"
        echo ""
        echo "加完敲： aurora --version"
        ;;
esac
