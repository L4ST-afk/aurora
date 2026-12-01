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
from pathlib import Path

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


# ── 执航号简报注入（2026-11-29 教师令）─────────────────────────────────────
# 用户拿「船号＋航次号」（61128VF／荣新号）当调用天明渡的自然语言入口。钩子在
# SessionStart／UserPromptSubmit 把用户话喂进来时，扫到执航线索就把卡的上下文
# 简报打进 stdout——宿主会把它注入会话，非宿主会话跑 `aurora.py brief --ref …`
# 也拿同一条输出，上下文不分会话出身。best-effort：任何异常都不拦流程。

BRIEF_EVENTS = ('SessionStart', 'UserPromptSubmit', 'session_start', 'user_prompt_submit')


def sailing_brief(text: str, repo=None) -> str | None:
    """话里有执航线索时返回简报文本，否则 None。静默失败（⛔ 注入不打断对话）。"""
    try:
        aurora_dir = Path(__file__).resolve().parent.parent
        if str(aurora_dir) not in sys.path:
            sys.path.insert(0, str(aurora_dir))
        import aurora as _aur
        repo = Path(repo) if repo else _aur.find_store_root(Path.cwd()) or Path.cwd()
        refs = _aur.parse_sailing_refs(text or '')
        if not (refs['voyages'] or refs['vessels']):
            return None
        hits = _aur.resolve_sailing_refs(repo, refs)
        if not hits:
            return None
        # 多命中也注入：列候选行（⛔ 不猜单张；agent 看到候选会自己问用户挑哪条）
        lines = ['[天明渡执航简报] 话里提到执航号，已按仓库 %s 对卡：' % repo]
        for h in hits[:3]:
            rec = h['record']
            lines.append('· %s  [state=%s]  %s  船=%s'
                         % (h['task_id'], rec.get('state') or 'pending',
                            h['matched_by'], (rec.get('vessel') or '?').strip()))
        if len(hits) > 1:
            lines.append('（对上 %d 张卡——向用户确认是哪一条，或跑 '
                         '`aurora.py brief --ref <航次号>` 看单卡详情）' % len(hits))
        else:
            # 单命中补状态一句话，让 agent 不跑命令就能接话
            t = hits[0]['task_id']
            try:
                st = _aur.status_summary_line(repo, t) if hasattr(_aur, 'status_summary_line') else None
            except Exception:
                st = None
            if st:
                lines.append('  详情：`aurora.py brief --ref %s`' % t)
        lines.append('  用户用执航号指航次时，先读上面这张卡再接话。')
        return '\n'.join(lines)
    except Exception:
        return None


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
    # 执航简报注入：SessionStart／UserPromptSubmit 且话里有执航线索时，把简报
    # 追加到 stdout（决策行在前，简报在后——宿主两层都读得到）。best-effort：
    # 失败静默，⛔ 注入不改变 allow/deny 结论、不打断流程。
    if allow and call['event'] in BRIEF_EVENTS:
        user_text = ''
        for key in ('prompt', 'user_prompt', 'message', 'text'):
            v = payload.get(key) if isinstance(payload, dict) else None
            if isinstance(v, str) and v.strip():
                user_text = v
                break
        brief = sailing_brief(user_text or call['command'], repo=payload.get('repo') if isinstance(payload, dict) else None)
        if brief:
            print(brief)
    return 0 if allow else 2


if __name__ == '__main__':
    raise SystemExit(main())
