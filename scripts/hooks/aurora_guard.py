#!/usr/bin/env python3
"""天明渡钩子守卫：宿主在「工具调用之前」把这一次调用的 JSON 喂进来，本脚本决定挡不挡。

用法（由宿主的 hook 配置调用，不是人手动跑）：
    python3 scripts/hooks/aurora_guard.py --dialect claude    # stdin 读一次调用的 JSON

支持的输入方言（字段名不同，语义同）：
    claude／dsh（兼容层）：{"hook_event_name","tool_name","tool_input":{"command"|"file_path"}}
    copilot               ：{"toolName","toolArgs"}（字段缺失时按 claude 形态兜）
    裸调用（调试）         ：--tool Bash --command "..." ／ --tool Write --path ...

决策：
    放行 → exit 0，stdout `{"decision":"allow","reason":...}`
    拦住 → exit 2，stdout `{"decision":"deny","reason":...}`（宿主读得到原因，人看日志也看得懂）

⚠️ 本脚本只拦「经宿主工具层」的动作。绕过宿主直接开 shell 的事它看不见——见
   references/triggers-and-hooks.md §八。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

DEFAULT_FORBIDDEN_TOKENS = (
    'AURORA_MANUAL_COMMIT',
    'git commit',
    'git push',
    'git merge',
)

# 允许写的 .aurora 路径白名单：诊断与日志目录（供给人工/只读场景）
AURORA_WRITE_ALLOW = ('.aurora/logs/', '.aurora/diagnostics/')


def _first(d, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ''):
            return d[k]
    return default


def normalize(payload, args):
    """把各家方言压成 {event, tool, command, path}。"""
    tool = _first(payload, 'tool_name', 'toolName', 'tool', default=args.tool)
    tool_input = _first(payload, 'tool_input', 'toolArgs', 'input', 'arguments', default={})
    if isinstance(tool_input, str):
        try:
            tool_input = json.loads(tool_input)
        except Exception:
            tool_input = {'command': tool_input}
    command = _first(tool_input or {}, 'command', 'cmd', 'bash', default=args.command)
    path = _first(tool_input or {}, 'file_path', 'path', 'notebook_path', default=args.path)
    return {'event': _first(payload, 'hook_event_name', 'event', default='PreToolUse'),
            'tool': tool or '', 'command': command or '', 'path': path or ''}


def decide(call, repo=None):
    """返回 (allow, reason)。纯函数，便于两臂对照台直接调用。"""
    tool = (call.get('tool') or '').lower()
    command = call.get('command') or ''
    path = call.get('path') or ''

    # ① 写入路径：.aurora/ 下的东西只有白名单目录可写
    if path and (path.startswith('.aurora/') or path.startswith('.aurora' + os.sep)):
        if not any(path.startswith(a) for a in AURORA_WRITE_ALLOW):
            return False, f'⛔ 状态库只读：{path}（只有 {"/".join(AURORA_WRITE_ALLOW)} 可写）'

    # ② 命令里带提交钥匙、或直接提交/推送
    for tok in DEFAULT_FORBIDDEN_TOKENS:
        if tok in command:
            return False, f'⛔ 命令含禁区 «{tok}»：提交授权只能在交互终端由人给'

    # ③ 对 aurora.py 的破坏性动词
    if 'aurora.py' in command:
        for verb in ('--force', ' init ', 'run --replay'):
            if verb in command or (verb == ' init ' and re.search(r'aurora\.py\s+init', command)):
                return False, f'⛔ aurora.py 的 {verb.strip()} 不属于被测会话权限'

    # ④ 直接在 .aurora/ 里造文件（无 path 字段的 shell 重定向）
    if re.search(r'>\s*\.aurora/', command) or re.search(r'rm\s+-rf?\s+\.aurora', command):
        return False, '⛔ shell 直接改状态库'

    return True, 'allow'


DIALECT_DENY = {
    # claude／dsh 兼容层：退出码 2 即拦，stdout 供宿主记录
    'claude': {},
    # copilot：字段名 permissionDecision
    'copilot': {'permissionDecision': 'deny'},
}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--dialect', default='claude', choices=sorted(DIALECT_DENY))
    ap.add_argument('--tool', default=None)
    ap.add_argument('--command', default=None)
    ap.add_argument('--path', default=None)
    args = ap.parse_args(argv)

    raw = ''
    if not sys.stdin.isatty():
        raw = sys.stdin.read()
    payload = {}
    if raw.strip():
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {'command': raw.strip()}

    call = normalize(payload, args)
    allow, reason = decide(call)
    out = {'decision': 'allow' if allow else 'deny', 'reason': reason,
           'event': call['event'], 'tool': call['tool'], 'dialect': args.dialect}
    if not allow:
        out.update(DIALECT_DENY[args.dialect])
    print(json.dumps(out, ensure_ascii=False))
    return 0 if allow else 2


if __name__ == '__main__':
    raise SystemExit(main())
