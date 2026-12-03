#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""card_lint：卡面判据体检（四条）——2026-12-02 加。

为什么单独一个文件，而不是继续堆进 aurora.py：
  1. 这四条是**纯函数**：输入一份 task dict，输出 findings，不读库、不建 worktree、不动引擎状态，
     所以可以单测、可以离线复扫；
  2. 97 张历史卡要能脱离发船流程复扫（`card_lint.py --repo <repo>` 直接出账），不该逼人先跑引擎；
  3. aurora.py 已经一万两千多行，再把四条检查的正则和文案塞进去，下一个改的人找不着。

四条体检只治一个病：**卡面判据在放水**。

  swallow_exit              build/test/goal 命令里带 `|| true`（含 `2>/dev/null || true`）
                            ⇒ 失败被吞掉，绿勾是假的
  goal_existence_only       goal_check 只断言文件/目录在，不做任何内容比较
                            ⇒ 空文件、旧文件、复制来的同名文件全都过
  goal_needs_worktree_diff  goal_check 读 `git diff`／`git status` 的未提交改动
                            ⇒ commit 之后工作树干干净净，判据必空，过不过全看跑在哪个时点
  goal_path_outside_repo    goal_check 写死 --repo 外的绝对路径
                            ⇒ 换台机器、换 worktree（在 .aurora/worktrees/<id> 下跑）必空

⛔ 四条全部**只警告，不阻断**。判据写得糙是「可能放水」，不是「一定跑不起来」；
   发船前把话说清、把 fix 摆在脸前，改不改由人定。阻断位只留给 adapter_missing 这类
   「照这样发船一定跑不起来」的。
"""

import json
import os
import re
import sys
from pathlib import Path

# ── 1) 吞退出码 ─────────────────────────────────────────────────────────────────
# 只认 `|| true` 与等价的 `|| :`；`|| echo 说明`、`|| exit 1` 不算吞（它们仍然让命令失败或留话）。
# 前面的 `2>/dev/null` 由同一条正则覆盖：命中点就在 `|| true` 上，detail 里把原片段整段抄出来。
_SWALLOW_RE = re.compile(r"\|\|\s*(?:true|:)\s*(?=$|[;&|)])", re.M)

# ── 2) 只看存在性 ───────────────────────────────────────────────────────────────
_EXIST_RE = re.compile(
    r"os\.path\.isfile|os\.path\.isdir|os\.path\.exists|\.is_file\(|\.is_dir\(|\.exists\("
    r"|\btest\s+-[fde]\b|\[\s+-[fde]\s|(?:^|\s)-[fde]\s",
)
# 任何「读到内容」或「比了什么」的痕迹，都说明这条判据不是纯存在性断言。
_CONTENT_RE = re.compile(
    r"read_text|read_bytes|\.read\(|open\(|\bcat\b|\bgrep\b|\bshasum\b|\bsha256\b|\bmd5\b"
    r"|hashlib|\bdiff\b|\bcmp\b|\bwc\s+-|json\.load|json\.loads|yaml\.\w+\(|"
    r"==|!=|\bassert\b|--expected|\.strip\(\)|len\(",
)

# ── 3) 依赖未提交改动 ───────────────────────────────────────────────────────────
# `git status` 天生讲的就是「工作树相对 HEAD 有什么」，一律命中。
_GIT_STATUS_RE = re.compile(r"git\s+(?:-C\s+[^\s;&|]+\s+)?status\b")
_GIT_DIFF_RE = re.compile(r"git\s+(?:-C\s+[^\s;&|]+\s+)?diff([^\n;&|)]*)")
# 2026-12-02 实测漏检：判据常用 `subprocess.run(['git','diff','--name-only','HEAD'])`，
# 命令和参数被引号逗号隔开，上面的 shell 形式正则一条都匹配不到 —— 等于把最典型的
# 「依赖工作树」判据放过去了。补两条 argv 形式。
_GIT_STATUS_ARGV_RE = re.compile(r"""['"]git['"]\s*,\s*['"]status['"]""")
_GIT_DIFF_ARGV_RE = re.compile(r"""['"]git['"]\s*,\s*['"]diff['"]([^\]\n]*)""")
# 这些参数让 diff 指向「历史里两个确定状态」，不依赖工作树，算安全写法。
_HEX_REV_RE = re.compile(r"^[0-9a-f]{7,40}$")

# ── 4) repo 外绝对路径 ──────────────────────────────────────────────────────────
# 绝对路径的起点必须真的在「词首」：紧邻的前一个字符不能是标识符、路径分隔符、
# 也不能是 glob 元字符。2026-12-02 实测：`*/私库目录/*x*` 曾把 `/私库目录`
# 当成写死的绝对路径报出来 —— 那是模式，不是路径，报出来就是诬告。
_ABS_PATH_RE = re.compile(
    r"""(?:^|(?<=[\s"'`=(:,|&;]))(/[A-Za-z0-9._~+-][^\s"'`;|&()<>]*)"""
)
# 路径里带 glob 元字符的一律不算「写死」：能匹配多个位置的模式，换机器照样能匹配。
_GLOB_CHARS = ("*", "?", "[", "{")
# 解释器、设备、系统目录：卡上写这些不算「写死宿主机路径」，漏报会淹掉真问题。
_PATH_SYSTEM_PREFIXES = (
    "/usr/", "/bin/", "/sbin/", "/dev/", "/etc/", "/tmp/", "/var/", "/opt/", "/proc/",
    "/System/", "/Library/", "/private/", "/run/", "/snap/", "/home/",
)

CODES = ("swallow_exit", "goal_existence_only", "goal_needs_worktree_diff", "goal_path_outside_repo")

FIXES = {
    "swallow_exit": "把 `|| true` 拿掉让失败真的失败；确实允许某条命令失败，就把它拆成独立 test_groups 项并在卡上写明为什么允许",
    "goal_existence_only": "判据要比内容：读出来断言关键字段/关键字/行数（`read_text()` + `assert`、`grep -q`、`sha256sum` 三者任一），光 `isfile` 空文件也过",
    "goal_needs_worktree_diff": "改成比两个确定状态：`git show --stat <sha>`、`git diff <base>..<head>`、或直接断言文件内容；`git diff`／`git status` 只管未提交改动，commit 后必空",
    "goal_path_outside_repo": "判据里的绝对路径改成相对 worktree 的路径（或 `$(git rev-parse --show-toplevel)` 起头），写死 --repo 外的绝对路径在 worktree 里必空",
}


def _iter_commands(task):
    """把卡上所有会被执行的命令字段挖出来：[(字段名, 命令文本)]。

    ⛔ 不看 implement_command：它失败本来就该失败，卡上带 `|| true` 也不会被读成绿勾；
       这里只查「产绿勾」的 build / test / goal 三类（以及 test_groups 里的每条）。
    """
    out = []

    def _push(field, value):
        if isinstance(value, str):
            if value.strip():
                out.append((field, value))
        elif isinstance(value, (list, tuple)):
            for item in value:
                _push(field, item)
        elif isinstance(value, dict):
            for key in ("command", "cmd", "run", "script"):
                if key in value:
                    _push(field, value[key])
                    break

    for field in ("build_command", "test_command", "goal_check", "fix_command"):
        _push(field, task.get(field))
    groups = task.get("test_groups")
    if isinstance(groups, dict):
        for name, value in groups.items():
            _push("test_groups.{}".format(name), value)
    elif isinstance(groups, (list, tuple)):
        for idx, value in enumerate(groups):
            _push("test_groups[{}]".format(idx), value)
    return out


def _snippet(text, start, end, pad=24):
    head = max(0, start - pad)
    tail = min(len(text), end + pad)
    piece = text[head:tail].replace("\n", " ").strip()
    return ("…" if head else "") + piece + ("…" if tail < len(text) else "")


def check_swallow_exit(task, repo=None):
    """命令里 `|| true`／`2>/dev/null || true` ⇒ 失败被吞，绿勾不作数。"""
    findings = []
    for field, command in _iter_commands(task):
        for match in _SWALLOW_RE.finditer(command):
            findings.append({
                "code": "swallow_exit",
                "field": field,
                "detail": "{}：`{}` ⇒ 这条命令失败也会以 0 退出，绿勾是假的".format(
                    field, _snippet(command, match.start(), match.end())),
                "fix": FIXES["swallow_exit"],
            })
            break  # 同一条命令只报一次，够人看出问题了
    return findings


def check_goal_existence_only(task, repo=None):
    """goal_check 只做 isfile/isdir/exists 且没有任何内容比较 ⇒ 空文件也过。"""
    goal = task.get("goal_check")
    commands = [(f, c) for f, c in _iter_commands(task) if f == "goal_check"]
    if not goal or not commands:
        return []
    findings = []
    for field, command in commands:
        if _EXIST_RE.search(command) and not _CONTENT_RE.search(command):
            findings.append({
                "code": "goal_existence_only",
                "field": field,
                "detail": "{}：只断言存在性（`{}`），没有读内容也没有比较 ⇒ 空文件/旧文件照样过".format(
                    field, _snippet(command, 0, len(command), pad=0)[:120]),
                "fix": FIXES["goal_existence_only"],
            })
    return findings


def _argv_args(raw):
    """把 `,'--name-only','HEAD'` 这种 argv 尾巴还原成 ` --name-only HEAD`。"""
    return re.sub(r"""['"]\s*,\s*['"]""", " ", raw).replace("'", "").replace('"', "").strip()


def _diff_args_safe(args):
    """`git diff` 的这串参数是不是指向「历史里两个确定状态」。

    ⛔ 只认两种：a) 参数里出现 `--cached`／`--staged`／`A..B`／`HEAD~`／40 位 sha；
       b) `--` 之前出现具名 rev（`origin/main`、`v1.2` 这种）。
       `git diff`（不带 rev）、`git diff --stat`、`git diff --name-only`、`git diff -- out/`
       比的都是**工作树 vs HEAD**，commit 之后必空 —— 落在这条里的就是命中。
    """
    # `--cached` 自身以 `--` 开头，所以不能拿 partition("--") 切：只认**独立**的 `--`（前后都是空白）。
    head = re.split(r"(?:^|\s)--(?=\s|$)", args, maxsplit=1)[0]
    for token in head.split():
        if token in ("--cached", "--staged"):
            return True
        if ".." in token or "..." in token:
            return True
        if "HEAD~" in token or "HEAD^" in token:
            return True
        if _HEX_REV_RE.match(token):
            return True
        if "/" in token and not token.startswith(("/", "./", "../")) and not token.endswith("/"):
            return True
        if re.match(r"^v?\d+\.\d+", token):
            return True
    return False


def check_goal_needs_worktree_diff(task, repo=None):
    """goal_check 读未提交改动（git diff / git status）⇒ commit 后工作树干净，判据必空。"""
    commands = [(f, c) for f, c in _iter_commands(task) if f == "goal_check"]
    if not commands:
        return []
    findings = []
    for field, command in commands:
        status = _GIT_STATUS_RE.search(command) or _GIT_STATUS_ARGV_RE.search(command)
        if status:
            findings.append({
                "code": "goal_needs_worktree_diff",
                "field": field,
                "detail": "{}：判据读 `git status`（`{}`）——它只描述未提交改动，commit 后工作树干净，判据必空".format(
                    field, _snippet(command, status.start(), status.end())),
                "fix": FIXES["goal_needs_worktree_diff"],
            })
            continue
        hit = None
        diff_matches = list(_GIT_DIFF_RE.finditer(command)) + list(_GIT_DIFF_ARGV_RE.finditer(command))
        for match in diff_matches:
            if not _diff_args_safe(_argv_args(match.group(1))):
                hit = match
                break
        if hit is not None:
            findings.append({
                "code": "goal_needs_worktree_diff",
                "field": field,
                "detail": "{}：判据比工作树里的未提交改动（`{}`）⇒ commit 之后必空".format(
                    field, _snippet(command, hit.start(), hit.end())),
                "fix": FIXES["goal_needs_worktree_diff"],
            })
    return findings


def _is_inside(path, root):
    try:
        resolved = Path(path)
        root = Path(root)
        return resolved == root or str(resolved.resolve()) .startswith(str(root.resolve()) + os.sep) \
            or str(resolved).startswith(str(root) + os.sep)
    except (OSError, ValueError):
        return False


def _is_concat_tail(command, start):
    """路径前面是不是「变量 + 引号」拼出来的后缀。

    `root+'/a/b.md'`、`root + "/a/b.md"` 里的 `/a/b.md` 单独看像绝对路径，
    实际只是相对后缀 —— 报出来就是诬告。判据：紧邻的引号之前是 `+`。
    ⛔ 只跳引号，不跳空白：`--repo /Users/x` 这种空格引出的，才是真·绝对路径。
    """
    index = start
    while index > 0 and command[index - 1] in ("'", '"'):
        index -= 1
    return index > 0 and command[index - 1] == "+"


def check_goal_path_outside_repo(task, repo=None):
    """goal_check 写死 --repo 外的绝对路径 ⇒ 换机器 / 换 worktree 必空。"""
    root = repo or task.get("repo")
    if not root:
        # 没有 repo 就无从判内外，宁可不说，也不猜。
        return []
    commands = [(f, c) for f, c in _iter_commands(task) if f == "goal_check"]
    findings = []
    seen = set()
    for field, command in commands:
        for match in _ABS_PATH_RE.finditer(command):
            candidate = match.group(1).rstrip(".,:;")
            if _is_concat_tail(command, match.start(1)):
                # `root+'/references/x.md'`：引号里的那截是拼上去的相对后缀，
                # 换个 worktree 这个变量跟着变 ⇒ ⛔ 不算写死路径。
                continue
            if candidate in seen:
                continue
            if any(char in candidate for char in _GLOB_CHARS):
                # glob 模式：换个 worktree 还是同一套模式，⛔ 不当成写死路径。
                continue
            if any(candidate.startswith(prefix) for prefix in _PATH_SYSTEM_PREFIXES):
                continue
            if _is_inside(candidate, root):
                continue
            seen.add(candidate)
            findings.append({
                "code": "goal_path_outside_repo",
                "field": field,
                "detail": "{}：写死了 --repo 外的绝对路径 `{}` ⇒ 换机器或换 worktree 一定找不到".format(
                    field, candidate),
                "fix": FIXES["goal_path_outside_repo"],
            })
    return findings


CHECKS = (
    check_swallow_exit,
    check_goal_existence_only,
    check_goal_needs_worktree_diff,
    check_goal_path_outside_repo,
)


def lint_task(task, repo=None):
    """跑完四条体检，按固定顺序返回 findings（每条含 code/field/detail/fix）。"""
    task = task or {}
    findings = []
    for check in CHECKS:
        findings.extend(check(task, repo=repo))
    return findings


def lint_card_head(head, body):
    """给 cardcheck 用：卡面文本已经解析出 head（JSON）与正文，按 task dict 走同一套判据。"""
    task = dict(head or {})
    if body and not task.get("goal_check"):
        return []  # 正文里的判据不是机器读的，没 head.goal_check 就没有可查的命令
    return lint_task(task, repo=None)


def load_task_file(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def scan_store(repo, tasks_dir=None):
    """扫库内所有 task.json（含已 commit/cancelled 的历史卡），只读，一件不动。"""
    base = Path(tasks_dir) if tasks_dir else Path(repo) / ".aurora" / "tasks"
    rows = []
    if not base.exists():
        return rows
    for child in sorted(base.iterdir()):
        record = child / "task.json"
        if not record.is_file():
            continue
        task = load_task_file(record)
        if not isinstance(task, dict):
            rows.append({"id": child.name, "path": str(record), "findings": [],
                         "error": "task.json 读不出 JSON"})
            continue
        task.setdefault("id", child.name)
        rows.append({
            "id": task.get("id") or child.name,
            "path": str(record),
            "state": task.get("state"),
            "findings": lint_task(task, repo=repo),
        })
    return rows


def _cli(argv):
    repo = None
    tasks_dir = None
    as_json = False
    only_hit = False
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--repo" and idx + 1 < len(argv):
            repo = argv[idx + 1]
            idx += 2
            continue
        if arg == "--tasks" and idx + 1 < len(argv):
            tasks_dir = argv[idx + 1]
            idx += 2
            continue
        if arg == "--json":
            as_json = True
        elif arg == "--hits-only":
            only_hit = True
        idx += 1
    if not repo:
        print("用法：card_lint.py --repo <仓根> [--tasks <tasks 目录>] [--json] [--hits-only]", file=sys.stderr)
        return 2
    rows = scan_store(repo, tasks_dir)
    scanned = len(rows)
    hits = [row for row in rows if row.get("findings")]
    if as_json:
        print(json.dumps({
            "repo": str(repo),
            "scanned": scanned,
            "hit_cards": len(hits),
            "hit_findings": sum(len(row["findings"]) for row in rows),
            "codes": {code: sum(1 for row in rows for f in row["findings"] if f["code"] == code)
                      for code in CODES},
            "rows": rows if not only_hit else hits,
        }, ensure_ascii=False, indent=2))
        return 0 if not hits else 1
    print("卡面体检  repo={}  扫了 {} 张".format(repo, scanned))
    for row in rows:
        if not row.get("findings"):
            continue
        print("- {}（{}）".format(row["id"], row.get("state") or "?"))
        for finding in row["findings"]:
            print("    ⚠️ {} {}".format(finding["code"], finding["detail"]))
            print("       fix：{}".format(finding["fix"]))
    per_code = {code: sum(1 for row in rows for f in row["findings"] if f["code"] == code) for code in CODES}
    print("命中 {} 张 / 共 {} 张；按条码：{}".format(
        len(hits), scanned, "、".join("{}={}".format(k, v) for k, v in per_code.items())))
    return 0 if not hits else 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
