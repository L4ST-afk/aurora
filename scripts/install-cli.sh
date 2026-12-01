#!/bin/sh
# install-cli.sh —— 把 `aurora` 装进 PATH（2026-11-24 加，Mac/Linux 体验批）。
#
# 用法：
#   sh scripts/install-cli.sh            # 装到 ~/.local/bin（推荐，不需要 sudo）
#   sh scripts/install-cli.sh --uninstall
#
# ⛔ 不能 curl|sh：本脚本用 `dirname "$0"` 定位同目录的 scripts/aurora 并建符号链接，
# 单独拿这份脚本去网上 curl 下来跑会找不到目标。要从仓库里 `sh scripts/install-cli.sh`。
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

# 判「PATH 里有没有」要查**你的 shell 配置**，不能只查当前进程的 PATH。
# 2026-11-24 修：之前只看 $PATH，而安装脚本常在不加载 .zshrc 的环境里跑（快照型执行器、CI、cron），
# 于是明明配好了也报「不在 PATH 里」——把人吓得去改一份本来就对的配置。
in_path_now=0
case ":$PATH:" in
    *":$BIN_DIR:"*) in_path_now=1 ;;
esac

in_rc=0
for rc in "$HOME/.zshrc" "$HOME/.bashrc" "$HOME/.bash_profile" "$HOME/.profile"; do
    [ -f "$rc" ] || continue
    # 只认「把 $BIN_DIR 加进 PATH」的行，⛔ 不把别处提到同名的注释当成已配置
    if grep -Eq "^[[:space:]]*export[[:space:]]+PATH=.*\\.local/bin" "$rc" 2>/dev/null; then
        in_rc=1
        echo "PATH 已配好（$rc 里已有 .local/bin）。新开终端直接敲： aurora --version"
        break
    fi
done

if [ "$in_rc" -eq 0 ]; then
    if [ "$in_path_now" -eq 1 ]; then
        echo "当前 PATH 里已有 $BIN_DIR，直接敲： aurora --version"
        echo "（若新开终端找不到，再把这行加进 shell 配置）"
    fi
    echo ""
    echo "还没把 $BIN_DIR 加进 shell 配置。挑一个加："
    echo ""
    echo "  # zsh（macOS 默认）"
    echo "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.zshrc && source ~/.zshrc"
    echo ""
    echo "  # bash"
    echo "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc && source ~/.bashrc"
    echo ""
    echo "加完敲： aurora --version"
fi
