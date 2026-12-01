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
BIN_DIR=$(CDPATH= cd -- "$BIN_DIR" && pwd)
chmod +x "$SKILL_DIR/scripts/aurora"

# 用符号链接而不是复制：这样改了 scripts/aurora.py 立刻生效，⛔ 不会出现两份不同步的副本。
ln -sf "$SKILL_DIR/scripts/aurora" "$LINK"
echo "已装：$LINK -> $SKILL_DIR/scripts/aurora"

# 生成双引号内可直接使用的目录；家目录下的提示保留 $HOME 写法。
quote_path_entry() {
    printf '%s' "$1" | sed 's/[$`"\\]/\\&/g'
}
absolute_entry=$(quote_path_entry "$BIN_DIR")
config_entry=$absolute_entry
case "$BIN_DIR" in
    "$HOME"/*) config_entry="\$HOME/$(quote_path_entry "${BIN_DIR#"$HOME"/}")" ;;
esac

# 快照型执行器、CI 和 cron 可能不加载 shell 配置，因此也检查配置中已有的路径。
# 只认字面 PATH 列表：整串双引号、逐项双引号或裸路径。其他写法留作未知。
rc_path_entries() {
    awk '/^[[:space:]]*export[[:space:]]+PATH=/ {
        sub(/^[^=]*=/, "")
        sub(/[[:space:]]+#.*/, "")
        sub(/[[:space:]]+$/, "")
        if (index($0, "$(") || index($0, "`")) next
        quoted_list = /^"([^"\\]|\\.)*"$/
        if (quoted_list) $0 = substr($0, 2, length($0) - 2)
        n = split($0, entries, ":")
        for (i = 1; i <= n; i++) {
            entry = entries[i]
            if (!quoted_list) {
                if (entry ~ /^"([^"\\]|\\.)*"$/) entry = substr(entry, 2, length(entry) - 2)
                else if (entry ~ /^[[:alnum:]_.\/~${}+-]*$/) sub(/^~\//, "$HOME/", entry)
                else next
            }
            sub(/^\$\{HOME\}\//, "$HOME/", entry)
            entries[i] = entry
        }
        for (i = 1; i <= n; i++) print entries[i]
    }' "$1"
}
for rc in "$HOME/.zshrc" "$HOME/.bashrc" "$HOME/.bash_profile" "$HOME/.profile"; do
    [ -f "$rc" ] && [ -r "$rc" ] || continue
    if rc_path_entries "$rc" | grep -Fxq -e "$absolute_entry" -e "$config_entry"; then
        printf 'PATH 已配好（%s 里已列入 %s）。\n' "$rc" "$BIN_DIR"
        exit 0
    fi
done

case ":$PATH:" in
    *":$BIN_DIR:"*) printf '当前 PATH 里已有 %s，可直接运行 aurora --version。\n' "$BIN_DIR" ;;
esac
printf '若新终端找不到 aurora，可将下行加入 ~/.zshrc 或 ~/.bashrc；也可在当前终端直接运行：\n'
printf '  export PATH="%s:$PATH"\n' "$config_entry"
printf '然后运行 aurora --version。\n'
