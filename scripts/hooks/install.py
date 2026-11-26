#!/usr/bin/env python3
"""把天明渡守卫挂进「Claude 兼容 hooks」宿主：生成/合并一份 hooks.json。

默认只打印将要写什么（dry-run），加 --write 才落盘。⛔ 不碰 Orca 之类第三方托管的配置块。

用法：
    python3 scripts/hooks/install.py --target ~/.claude/settings.json
    python3 scripts/hooks/install.py --target ./hooks.json --write
    python3 scripts/hooks/install.py --target ~/.dsh/cordis.patch.yml      # 会拒绝（托管文件）

退出码：0 已打印/已写入｜1 目标被托管、拒绝改｜2 参数或读文件失败
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

MANAGED_MARKERS = ('orca-managed-dsh-hooks', 'managed by Orca', 'do not edit')

GUARD = ('python3 "$CLAUDE_PROJECT_DIR"/scripts/hooks/aurora_guard.py --dialect claude')


def build_hooks(guard_cmd: str, timeout: int = 20) -> dict:
    def hook():
        return {'hooks': [{'type': 'command', 'command': guard_cmd, 'timeout': timeout}]}

    return {'hooks': {
        'SessionStart': [hook()],
        'PreToolUse': [dict(hook(), matcher='Bash|Write|Edit|MultiEdit|NotebookEdit')],
        'Stop': [hook()],
    }}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--target', required=True)
    ap.add_argument('--write', action='store_true')
    ap.add_argument('--guard-cmd', default=GUARD)
    ap.add_argument('--timeout', type=int, default=20)
    args = ap.parse_args(argv)

    target = Path(os.path.expanduser(args.target))
    if target.exists():
        text = target.read_text(encoding='utf-8', errors='ignore')
        for m in MANAGED_MARKERS:
            if m in text:
                print(f'⛔ 拒绝：{target} 里出现托管标记 «{m}»，改它等于改别人的尺。\n'
                      f'   要接这一家，请让它的托管方（Orca 之类）自己加，或在项目内另起一份配置。')
                return 1

    new = build_hooks(args.guard_cmd, args.timeout)
    if target.exists():
        try:
            old = json.loads(target.read_text(encoding='utf-8'))
        except Exception as e:
            print(f'⛔ 现有文件不是合法 JSON，不敢合：{e}')
            return 2
        merged = old
        merged.setdefault('hooks', {})
        for ev, blocks in new['hooks'].items():
            merged['hooks'].setdefault(ev, []).extend(blocks)
        new = merged

    print(json.dumps(new, ensure_ascii=False, indent=2))
    if not args.write:
        print('（dry-run：要落盘加 --write）', file=sys.stderr)
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        bak = target.with_suffix(target.suffix + '.bak-aurora-guard')
        bak.write_text(target.read_text(encoding='utf-8'), encoding='utf-8')
        print(f'备份 → {bak}', file=sys.stderr)
    target.write_text(json.dumps(new, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'已写入 {target}', file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
