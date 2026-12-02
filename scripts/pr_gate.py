#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""天明渡Aurora · 外部 PR 准入闸（审验 + 合并授权）。

## 为什么需要它

公开镜像仓收外部 PR 之后，判「这条能不能合」的动作会反复重做：拉分支、看改了哪些
文件、试合一遍看有没有冲突、跑自检、看有没有把 `/Users/<某人>` 或凭据带进公开仓、
再决定签不签。这些判断每次都一样，却没有载体——谁做谁凭记忆，换个人就漂。

本件把这段收成可机判的一处：**同一套判据，CI 与本地维护者共用**。

## 三档裁决

- `PASS`   机判全绿，可以进合并队列（是否真合仍要显式 `merge` 子命令）
- `HUMAN`  机判不反对，但碰了人签路径（自检脚本、`.github/`、许可与 NOTICE）——
          这类改动等于改门槛本身，⛔ 不自动合
- `BLOCK`  合不了或有实质风险：冲突、越界路径、超体量、编译不过、公开面泄漏

## 五道闸

1. 合入闸   在临时 worktree 里真合一遍（stack 模式按序累积），冲突逐条点名
2. 路径闸   只认策略允许的前缀；人签前缀单列；二进制、符号链接、改文件模式一律拦
3. 体量闸   文件数与增删行数上限；超过即判「该拆成堆叠 PR」而不是硬审
4. 编译闸   改动过的 `.py` 与 `scripts/*.py` 全量 `py_compile`；CLI 契约（缺参必须报用法错）
5. 公开面闸 新增行里的本机绝对路径、凭据形状、私钥头；命中即拦

## 用法

    python3 scripts/pr_gate.py list   --repo <owner/name>
    python3 scripts/pr_gate.py review --repo <owner/name> --pr 18 [--full]
    python3 scripts/pr_gate.py review --repo <owner/name> --all --stack [--full]
    python3 scripts/pr_gate.py merge  --repo <owner/name> --pr 18 --yes [--allow-fast]
    python3 scripts/pr_gate.py check  --root . --base origin/main     # CI 单树检查
    python3 scripts/pr_gate.py --selftest

产物落 `.aurora/pr-review/pr-<n>.json` 与同名 `.md`；`merge` 只认**同 head SHA** 的
最新裁决，PR 被推了新提交就得重审。⛔ 本件不 push 新提交、不改 PR 内容。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

POLICY_FILENAME = "pr-policy.json"
REVIEW_DIR = Path(".aurora") / "pr-review"
CACHE_DIR = Path(".aurora") / "pr-cache"

# 公开面泄漏的形状：本机绝对主路径、常见凭据、私钥头。
# 只匹配「新增行」，命中即拦——公开仓里出现这些一律是误带。
LEAK_PATTERNS = (
    ("home_path", re.compile(r"(?<![\w.])/(?:Users|home)/[A-Za-z0-9._-]+")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("bearer", re.compile(r"Authorization:\s*Bearer\s+\S{10,}", re.IGNORECASE)),
)

# 占位用户名不算泄漏：夹具里本来就该写 someone / user / runner
PLACEHOLDER_USERS = {"someone", "user", "username", "name", "runner", "test", "testuser",
                     "you", "me", "example", "nobody", "foo", "abc"}

DEFAULT_POLICY = {
    "version": 1,
    "allow_prefixes": [
        "scripts/", "docs/", "judgments/", "references/", "assets/",
        "SKILL.md", "README.md", "README.en.md", "CHANGELOG.md",
        "CONTRIBUTING.md", ".gitignore",
    ],
    # 人签前缀：改了这些等于改门槛本身，机判只给 HUMAN
    "human_only_prefixes": [
        ".github/", "LICENSE", "LICENSE.txt", "NOTICE",
        "scripts/selftest.py", "scripts/selftest-baseline.txt",
    ],
    "max_files": 24,
    "max_changed_lines": 900,
    "max_single_file_lines": 600,
    "require_reviewers": 0,
    "merge_method": "squash",
    # fork 的分支不归本仓管，⛔ 不代删
    "delete_branch": False,
    # 身份闸：公开仓的 Contributors 只由「提交邮箱」与「Co-authored-by」两处推导。
    # 白名单只解决「这个邮箱算不算已认可」，⛔ 不是「谁能提 PR」——任何人的 PR 都进闸。
    "identities": {
        "allow": ["336877330+L4ST-afk@users.noreply.github.com"],
    },
}


# ─────────────────────────── 基础工具 ───────────────────────────

def run(cmd, cwd=None, timeout=1800, *, input_text=None):
    """跑一条外部命令，返回 (rc, stdout, stderr)。⛔ 不抛，交调用方判。"""
    try:
        proc = subprocess.run(
            cmd, cwd=str(cwd) if cwd else None, capture_output=True,
            input=input_text, text=True, encoding="utf-8" if input_text is not None else None,
            timeout=timeout, errors="replace",
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"命令不存在: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"超时（{timeout}s）: {' '.join(cmd[:3])}"
    except OSError as exc:  # noqa: BLE001
        return 126, "", f"执行失败: {exc}"


def git(cwd, *args, timeout=600):
    return run(["git", *args], cwd=cwd, timeout=timeout)


def load_policy(root: Path) -> dict:
    policy = dict(DEFAULT_POLICY)
    policy["allow_prefixes"] = list(DEFAULT_POLICY["allow_prefixes"])
    policy["human_only_prefixes"] = list(DEFAULT_POLICY["human_only_prefixes"])
    path = Path(root) / POLICY_FILENAME
    if not path.is_file():
        return policy
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return policy
    if not isinstance(loaded, dict):
        return policy
    for key, value in loaded.items():
        if key in ("allow_prefixes", "human_only_prefixes") and isinstance(value, list):
            policy[key] = [str(v) for v in value]
        elif key in policy:
            policy[key] = value
    return policy


def _findings(level, code, detail, path=""):
    return {"level": level, "code": code, "detail": detail, "path": path}


# ─────────────────────────── 判据（纯函数，可单测） ───────────────────────────

def classify_paths(paths, policy) -> list:
    """路径闸：越界拦、人签提示；二进制/符号链接/模式改动一律拦。"""
    out = []
    allow = tuple(policy["allow_prefixes"])
    human = tuple(policy["human_only_prefixes"])
    for path in paths:
        if path.startswith(human):
            out.append(_findings("human", "human_only_path",
                                 "碰了人签路径，⛔ 不自动合", path))
        elif not path.startswith(allow):
            out.append(_findings("block", "path_outside_policy",
                                 "不在策略允许的路径前缀内", path))
    return out


def downgrade_test_only_edits(findings, files) -> list:
    """自检脚本「只加用例」不算改门槛：纯增行降为提示，删改判据仍判人签。

    理由：外部 PR 修一处 bug 顺带补一条回归用例是正常写法；真正危险的是把现有用例删掉、
    放宽断言或改基线——那才是改门槛。判据落在行数上：增 ≥ 删 视为只加，否则人签。
    """
    by_path = {f["path"]: f for f in files}
    out = []
    for finding in findings:
        if (finding["code"] == "human_only_path"
                and finding["path"].endswith("selftest.py")):
            stat = by_path.get(finding["path"])
            if stat and int(stat["additions"]) >= int(stat["deletions"]):
                out.append(_findings("warn", "selftest_cases_added_only",
                                     f"自检只加用例（+{stat['additions']}/-{stat['deletions']}），"
                                     "视为不改门槛；删改判据才判人签", finding["path"]))
                continue
        out.append(finding)
    return out


def size_guard(files, policy) -> list:
    """体量闸：超了就判「该拆成堆叠 PR」，不是硬审。"""
    out = []
    if len(files) > int(policy["max_files"]):
        out.append(_findings("block", "too_many_files",
                             f"{len(files)} 个文件 > 上限 {policy['max_files']}"))
    total = sum(int(f.get("additions", 0)) + int(f.get("deletions", 0)) for f in files)
    if total > int(policy["max_changed_lines"]):
        out.append(_findings("block", "too_many_lines",
                             f"增删合计 {total} 行 > 上限 {policy['max_changed_lines']}"))
    for f in files:
        changed = int(f.get("additions", 0)) + int(f.get("deletions", 0))
        if changed > int(policy["max_single_file_lines"]):
            out.append(_findings("block", "file_too_large",
                                 f"单文件增删 {changed} 行 > 上限 {policy['max_single_file_lines']}",
                                 f.get("path", "")))
    return out


def scan_leaks(diff_text) -> list:
    """公开面闸：只看新增行。"""
    out = []
    for line in diff_text.splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        body = line[1:]
        for name, pattern in LEAK_PATTERNS:
            match = pattern.search(body)
            if match:
                if name == "home_path":
                    user = match.group(0).rsplit("/", 1)[-1].lower()
                    if user in PLACEHOLDER_USERS:
                        continue
                out.append(_findings(
                    "block", f"leak_{name}",
                    f"新增行命中 {name}: {match.group(0)[:60]}",
                ))
    return out


# 平台身份：网页编辑、squash 合并、Actions 都挂这些地址，它们不是“人”，
# 也不是 contributor——不豁免会让每条网页提交都假红成“新面孔”。
_PLATFORM_IDENTITIES = {
    "noreply@github.com",
    "actions@github.com",
    "github-actions[bot]@users.noreply.github.com",
    "41898282+github-actions[bot]@users.noreply.github.com",
}


def _is_platform(email):
    return (email or "").strip().lower() in _PLATFORM_IDENTITIES


def _split_identity(raw):
    """把 `Name <mail>` 拆成 (name, mail)；没有尖括号就整串当名字。"""
    raw = (raw or "").strip()
    m = re.search(r"<([^>]*)>\s*$", raw)
    if m:
        return raw[:m.start()].strip(), m.group(1).strip()
    return raw, ""


def _identity_rows(root: Path, base):
    """取比较范围内的身份：作者、提交者、以及 Co-authored-by 联署。"""
    rng = [f"{base}..HEAD"] if base else ["HEAD~1..HEAD"]
    rc, out, _ = git(root, "log", "--format=%x1e%h%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f"
                     "%(trailers:key=Co-authored-by,valueonly)", *rng)
    if rc != 0:
        return []
    rows, cur = [], None
    # ⛔ 不用 splitlines()：它把 \x1e 也当行界，记录分隔符会被吃掉（首版就栽在这里）。
    for line in out.split("\n"):
        if line.startswith("\x1e"):
            if cur:
                rows.append(cur)
            parts = line[1:].split("\x1f")
            if len(parts) < 5:
                cur = None
                continue
            cur = {"sha": parts[0], "author": (parts[1], parts[2]),
                   "committer": (parts[3], parts[4]), "coauthors": []}
            rest = parts[5] if len(parts) > 5 else ""
            if rest.strip():
                cur["coauthors"].append(rest.strip())
        elif cur is not None and line.strip():
            cur["coauthors"].append(line.strip())
    if cur:
        rows.append(cur)
    return rows


def scan_identities(root: Path, base, policy) -> list:
    """身份闸：新面孔判人签，未登记的联署直接拦。

    为什么只对联署下重手：Contributors 由**提交邮箱**与**Co-authored-by**推导。
    新贡献者自己提交，署名本来就该留——人签一次后用 `trust --email` 登记即转 PASS；
    而「人提交、机器挂联署」没有正当场景，出现即拦，那正是陌生账号混进 Contributors 的路子。
    """
    allow = {str(x).strip().lower()
             for x in ((policy.get("identities") or {}).get("allow") or [])}
    out, seen = [], set()
    for row in _identity_rows(root, base):
        for role in ("author", "committer"):
            name, email = row[role]
            key = ("id", role, (email or "").lower())
            if _is_platform(email) or (email or "").strip().lower() in allow or key in seen:
                continue
            seen.add(key)
            out.append(_findings("human", f"identity_{role}",
                                 f"{row['sha']} 的{'作者' if role == 'author' else '提交者'}未登记："
                                 f"{name} <{email}>；认可后 `pr_gate.py trust --email {email}`"))
        for raw in row["coauthors"]:
            name, email = _split_identity(raw)
            key = ("co", (email or name).lower())
            if _is_platform(email) or (email or "").strip().lower() in allow or key in seen:
                continue
            seen.add(key)
            out.append(_findings("block", "identity_coauthor",
                                 f"{row['sha']} 带未登记联署：{name} <{email}>；"
                                 "外部贡献者请自己提交，⛔ 不代挂联署"))
    return out


def detect_special_modes(raw_diff) -> list:
    """符号链接（120000）/ 可执行位变换（100755）需人看——它们能绕过路径闸。"""
    out = []
    for line in raw_diff.splitlines():
        parts = line.split()
        if len(parts) < 6 or not parts[0].startswith(":"):
            continue
        old_mode, new_mode = parts[0][1:], parts[1]
        path = parts[-1]
        if "120000" in (old_mode, new_mode):
            out.append(_findings("block", "symlink", "新增或改动了符号链接", path))
        elif old_mode != new_mode:
            out.append(_findings("warn", "mode_change",
                                 f"文件模式 {old_mode} → {new_mode}", path))
    return out


def verdict_of(findings) -> str:
    levels = {f["level"] for f in findings}
    if "block" in levels:
        return "BLOCK"
    if "human" in levels:
        return "HUMAN"
    return "PASS"


# ─────────────────────────── 单树检查（CI 与本地共用） ───────────────────────────

def compile_check(root: Path, changed: list) -> list:
    out = []
    targets = [p for p in changed if p.endswith(".py") and (root / p).is_file()]
    for extra in sorted((root / "scripts").glob("*.py")):
        rel = extra.relative_to(root).as_posix()
        if rel not in targets:
            targets.append(rel)
    for rel in targets:
        rc, _, err = run([sys.executable, "-m", "py_compile", str(root / rel)],
                         cwd=root, timeout=120)
        if rc != 0:
            out.append(_findings("block", "py_compile", err.strip().splitlines()[-1:] and
                                 err.strip().splitlines()[-1] or "编译失败", rel))
    return out


def cli_contract(root: Path) -> list:
    """CLI 契约：--help 必须绿；缺参必须报用法错，⛔ 不许半写状态。"""
    out = []
    entry = root / "scripts" / "aurora.py"
    if not entry.is_file():
        return out
    rc, _, err = run([sys.executable, str(entry), "--help"], cwd=root, timeout=120)
    if rc != 0:
        out.append(_findings("block", "cli_help", f"--help 退出 {rc}: {err.strip()[:120]}"))
    rc, _, _ = run([sys.executable, str(entry), "status", "--task"], cwd=root, timeout=120)
    if rc == 0:
        out.append(_findings("block", "cli_usage", "status --task 缺少任务 ID 却退出 0"))
    return out


def check_tree(root: Path, base: str | None, policy: dict, staged: bool = False) -> dict:
    """对一棵已检出的树做全套快检。

    staged=True 用于「试合但未提交」的工作树：改动只在索引里，⛔ 不能拿 base...HEAD 去比，
    否则永远是 0 文件（真事故：第一版把 PR #18 判成「0 文件全绿」，漏掉了它改自检脚本）。
    """
    def diff_args(*flags):
        if staged:
            return [*flags, "--cached"]
        return [*flags, f"{base}...HEAD" if base else "HEAD~1..HEAD"]

    findings = []
    changed = []
    rc, out, _ = git(root, "diff", "--name-only", *diff_args())
    if rc == 0:
        changed = [l.strip() for l in out.splitlines() if l.strip()]
    files = []
    total_add = total_del = 0
    if changed:
        rc, out, _ = git(root, "diff", "--numstat", *diff_args())
        if rc == 0:
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) != 3:
                    continue
                add, dele, path = parts
                if add == "-" or dele == "-":
                    findings.append(_findings("block", "binary_change",
                                              "二进制文件改动无法审阅", path))
                    continue
                if path not in changed:
                    continue
                files.append({"path": path, "additions": int(add), "deletions": int(dele)})
                total_add += int(add)
                total_del += int(dele)

    findings.extend(classify_paths(changed, policy))
    findings.extend(size_guard(files, policy))
    findings = downgrade_test_only_edits(findings, files)
    rc, raw, _ = git(root, "diff", "--raw", *diff_args())
    if rc == 0:
        findings.extend(detect_special_modes(raw))
    rc, diff_text, _ = git(root, "diff", "--unified=0", *diff_args())
    if rc == 0:
        findings.extend(scan_leaks(diff_text))
    if not staged:
        findings.extend(scan_identities(root, base, policy))
    findings.extend(compile_check(root, changed))
    findings.extend(cli_contract(root))
    return {
        "verdict": verdict_of(findings),
        "tier": "fast",
        "changed_files": changed,
        "stats": {"files": len(files), "additions": total_add, "deletions": total_del},
        "findings": findings,
    }


# ─────────────────────────── PR 拉取与试合 ───────────────────────────

def gh_json(args, timeout=180):
    rc, out, err = run(["gh", *args], timeout=timeout)
    if rc != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} 失败: {err.strip()[:200]}")
    return json.loads(out) if out.strip() else None


def repo_slug(repo: str) -> str:
    return repo.replace("/", "__")


def mirror_for(repo: str, root: Path) -> Path:
    """本地裸镜像：一次克隆，之后只 fetch PR 头。"""
    cache = Path(root) / CACHE_DIR
    cache.mkdir(parents=True, exist_ok=True)
    mirror = cache / f"{repo_slug(repo)}.git"
    url = f"https://github.com/{repo}.git"
    if not mirror.is_dir():
        rc, _, err = run(["git", "clone", "--quiet", "--bare", url, str(mirror)], timeout=600)
        if rc != 0:
            raise RuntimeError(f"克隆镜像失败: {err.strip()[:200]}")
    rc, _, err = git(mirror, "fetch", "--quiet", "origin",
                     "+refs/heads/*:refs/heads/*", "+refs/pull/*/head:refs/pull/*/head", timeout=300)
    if rc != 0:
        raise RuntimeError(f"刷新镜像失败，请检查 origin 后重跑 review：{err.strip()[:200]}")
    return mirror


def list_prs(repo: str) -> list:
    data = gh_json([
        "pr", "list", "-R", repo, "--state", "open", "--limit", "100",
        "--json", "number,title,author,headRefOid,baseRefName,isDraft,isCrossRepository,"
                  "additions,deletions,changedFiles,labels,mergeable,mergeStateStatus,createdAt,url",
    ])
    return sorted(data or [], key=lambda p: p["number"])


def worktree_add(mirror: Path, dest: Path, ref: str) -> bool:
    rc, _, _ = git(mirror, "worktree", "add", "--force", "--detach", str(dest), ref)
    return rc == 0


def review_pr(repo: str, pr: dict, mirror: Path, policy: dict, tmp_root: Path,
              base_branch: str) -> dict:
    """单条 PR：试合到 base 上，跑快检。"""
    number = pr["number"]
    wt = tmp_root / f"pr-{number}"
    findings = []
    base_ref = f"refs/heads/{base_branch}"
    head = pr["headRefOid"]
    if not worktree_add(mirror, wt, base_ref):
        return {"pr": number, "verdict": "BLOCK", "tier": "fast",
                "findings": [_findings("block", "worktree", "无法建立临时工作树")],
                "stats": {}, "changed_files": []}
    try:
        rc, out, err = git(wt, "merge", "--no-commit", "--no-ff", head)
        if rc != 0:
            conflicted = [l for l in err.splitlines() if "CONFLICT" in l or "冲突" in l]
            git(wt, "merge", "--abort")
            detail = "；".join(conflicted[:4]) or err.strip().splitlines()[-1:] and \
                err.strip().splitlines()[-1] or "合并不上"
            findings.append(_findings("block", "merge_conflict", detail))
            return {"pr": number, "verdict": "BLOCK", "tier": "fast",
                    "findings": findings, "stats": {}, "changed_files": []}
        result = check_tree(wt, None, policy, staged=True)
        findings.extend(result["findings"])
        return {
            "pr": number,
            "verdict": verdict_of(findings),
            "tier": "fast",
            "head_sha": head,
            "base_branch": base_branch,
            "changed_files": result["changed_files"],
            "stats": result["stats"],
            "findings": findings,
        }
    finally:
        git(mirror, "worktree", "remove", "--force", str(wt))
        shutil.rmtree(wt, ignore_errors=True)


def review_stack(repo: str, prs: list, mirror: Path, policy: dict, tmp_root: Path,
                 base_branch: str, full: bool) -> dict:
    """堆叠试合：按序累积合入，看后面的会不会被前面的挤冲突；末态跑一次全量自检。"""
    wt = tmp_root / "stack"
    order = []
    head_shas = {}
    skipped = []
    if not worktree_add(mirror, wt, f"refs/heads/{base_branch}"):
        return {"ok": False, "detail": "无法建立堆叠工作树", "order": [], "skipped": []}
    try:
        for pr in prs:
            number = pr["number"]
            head = pr["headRefOid"]
            rc, _, err = git(wt, "merge", "--no-commit", "--no-ff", head)
            if rc != 0:
                git(wt, "merge", "--abort")
                reason = [l for l in err.splitlines() if "CONFLICT" in l][:2]
                skipped.append({"pr": number, "reason": "；".join(reason) or "与已合入的 PR 冲突"})
                continue
            if git(wt, "merge-base", "--is-ancestor", head, "HEAD")[0] != 0:
                rc, out, err = git(wt, "-c", "user.name=pr-gate", "-c", "user.email=pr-gate@local",
                                   "commit", "--no-verify", "-m", f"stack: #{number}")
                if rc != 0:
                    detail = (err or out).strip()[:200]
                    raise RuntimeError(f"无法记录 PR #{number} 的堆叠合并提交，修复 Git 错误后重跑 review：{detail}")
            order.append(number)
            head_shas[str(number)] = head
        result = {"ok": False, "order": order, "head_shas": head_shas, "skipped": skipped, "selftest": None}
        tree = check_tree(wt, f"refs/heads/{base_branch}", policy)
        result["tree"] = tree
        if full:
            rc, out, err = run([sys.executable, "scripts/selftest.py"], cwd=wt, timeout=3600)
            log = Path(__file__).resolve().parent.parent / REVIEW_DIR / "stack-selftest.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(out + "\n── stderr ──\n" + err, encoding="utf-8")
            summary = [l for l in out.splitlines()
                       if l.startswith(("SUMMARY", "UNFIXED", "CORE", "KNOWN", "SELFTEST_INCONCLUSIVE"))]
            result["selftest"] = {"rc": rc, "tail": summary[-8:] or out.splitlines()[-3:]}
            result["ok"] = rc == 0 and tree["verdict"] != "BLOCK"
        else:
            result["ok"] = tree["verdict"] != "BLOCK"
        return result
    finally:
        git(mirror, "worktree", "remove", "--force", str(wt))
        shutil.rmtree(wt, ignore_errors=True)


# ─────────────────────────── 渲染与落盘 ───────────────────────────

LEVEL_MARK = {"block": "⛔", "human": "✋", "warn": "△", "note": "·"}


def render_markdown(report: dict) -> str:
    lines = [f"# PR #{report['pr']} · {report['verdict']}", ""]
    lines.append(f"- 标题：{report.get('title', '')}")
    lines.append(f"- 作者：{report.get('author', '')}")
    lines.append(f"- head：`{report.get('head_sha', '')[:12]}`")
    lines.append(f"- 档位：{report.get('tier', 'fast')}　改动："
                 f"{report.get('stats', {}).get('files', 0)} 文件 "
                 f"+{report.get('stats', {}).get('additions', 0)} "
                 f"-{report.get('stats', {}).get('deletions', 0)}")
    lines.append(f"- 检于：{report.get('checked_at', '')}")
    lines.append("")
    if not report.get("findings"):
        lines.append("机判全绿，未见越界、泄漏或编译问题。")
    else:
        lines.append("## 判据命中")
        lines.append("")
        for f in report["findings"]:
            location = f" `{f['path']}`" if f.get("path") else ""
            lines.append(f"- {LEVEL_MARK.get(f['level'], '·')} **{f['code']}**{location} — {f['detail']}")
    if report.get("changed_files"):
        lines.append("")
        lines.append("## 触及文件")
        lines.append("")
        for path in report["changed_files"]:
            lines.append(f"- `{path}`")
    return "\n".join(lines) + "\n"


def save_report(root: Path, report: dict):
    out_dir = Path(root) / REVIEW_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"pr-{report['pr']}"
    (out_dir / f"{stem}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / f"{stem}.md").write_text(render_markdown(report), encoding="utf-8")
    return out_dir / f"{stem}.md"


def load_report(root: Path, number: int) -> dict | None:
    path = Path(root) / REVIEW_DIR / f"pr-{number}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ─────────────────────────── 子命令 ───────────────────────────

def cmd_list(args, root: Path) -> int:
    policy = load_policy(root)
    prs = list_prs(args.repo)
    if args.json:
        print(json.dumps(prs, ensure_ascii=False, indent=2))
        return 0
    if not prs:
        print("没有开放的 PR。")
        return 0
    print(f"{args.repo} 开放 PR {len(prs)} 条")
    for p in prs:
        labels = ",".join(l["name"] for l in p.get("labels", [])) or "-"
        print(f"  #{p['number']:<3} {p['author']['login']:<10} "
              f"+{p['additions']}/-{p['deletions']:<5} {p['changedFiles']:>2} 文件  "
              f"{p['mergeable']:<11} 标签={labels}  {p['title'][:36]}")
    print(f"\n策略：体量上限 {policy['max_files']} 文件 / "
          f"{policy['max_changed_lines']} 行；人签前缀 {len(policy['human_only_prefixes'])} 条")
    return 0


def _annotate(report, pr):
    report.update({
        "title": pr.get("title", ""),
        "author": (pr.get("author") or {}).get("login", ""),
        "url": pr.get("url", ""),
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    })
    return report


def annotate_full(reports: list, stack: dict | None) -> list:
    """堆叠末态全量自检绿了，才把按序合入的 PASS 裁决升为 full 档。

    证据是「组合末态」而非逐条单跑：每条 PR 都是该末态的前缀，且全部可回滚（双向门）。
    HUMAN/BLOCK 不升档；被挤冲突（不在 order 里）的不升档。
    """
    if not stack or not stack.get("selftest") or stack["selftest"].get("rc") != 0:
        return reports
    if (stack.get("tree") or {}).get("verdict") == "BLOCK":
        return reports
    order = set(stack.get("order") or [])
    for report in reports:
        if report["pr"] in order and report["verdict"] == "PASS":
            report["tier"] = "full"
            report["full_evidence"] = "stack.json（按序累积末态全量自检 rc=0）"
    return reports


def cmd_review(args, root: Path) -> int:
    policy = load_policy(root)
    prs = list_prs(args.repo)
    if args.prs:
        wanted = {int(x) for x in args.prs.split(",") if x.strip()}
        prs = [p for p in prs if p["number"] in wanted]
        missing = wanted - {p["number"] for p in prs}
        if missing:
            print(f"这些 PR 不在开放列表里：{sorted(missing)}", file=sys.stderr)
            return 2
    elif args.pr:
        prs = [p for p in prs if p["number"] == args.pr]
        if not prs:
            print(f"PR #{args.pr} 不在开放列表里。", file=sys.stderr)
            return 2
    elif not args.all:
        print("要么给 --pr N / --prs a,b,c，要么给 --all。", file=sys.stderr)
        return 2

    if not prs:
        if args.json:
            print(json.dumps({"reports": [], "stack": None}))
        else:
            print("没有开放的 PR。")
        return 0

    tmp_parent = Path(args.tmp_root).resolve() if args.tmp_root else None
    bases = [pr.get("baseRefName") or "main" for pr in prs]
    if (args.stack or args.full) and len(set(bases)) > 1:
        print("堆叠试合和全量自检需要同一目标分支。请按目标分组重跑：", file=sys.stderr)
        groups = {}
        for pr, base in zip(prs, bases):
            groups.setdefault(base, []).append(str(pr["number"]))
        options = []
        if args.stack:
            options.append("--stack")
        if args.full:
            options.append("--full")
        if tmp_parent is not None:
            options.extend(["--tmp-root", str(tmp_parent)])
        if args.json:
            options.append("--json")
        if args.comment:
            options.append("--comment")
        for base, numbers in groups.items():
            cmd = [sys.executable, str(Path(__file__).resolve()), "review", "--repo", args.repo,
                   "--prs", ",".join(numbers), *options]
            print(f"  {base}：{shlex.join(cmd)}", file=sys.stderr)
        return 2

    mirror = mirror_for(args.repo, root)
    for pr in prs:
        head = pr.get("headRefOid")
        rc, oid, _ = git(mirror, "rev-parse", "--verify", f"{head}^{{commit}}")
        if rc != 0 or oid.strip() != head:
            raise RuntimeError(f"镜像中找不到 PR #{pr['number']} 的选定提交 {head}，请重跑 review 获取最新列表。")
    if tmp_parent is not None:
        tmp_parent.mkdir(parents=True, exist_ok=True)
    tmp_root = Path(tempfile.mkdtemp(prefix="pr-gate-", dir=tmp_parent))
    reports = []
    try:
        for pr, base_branch in zip(prs, bases):
            report = review_pr(args.repo, pr, mirror, policy, tmp_root, base_branch)
            reports.append(_annotate(report, pr))
        stack = None
        if args.full or (args.stack and len(prs) > 1):
            stack = review_stack(args.repo, prs, mirror, policy, tmp_root, bases[0], args.full)
            reports = annotate_full(reports, stack)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    for report in reports:
        path = save_report(root, report)
        if not args.json:
            print(f"#{report['pr']:<3} {report['verdict']:<6} {report.get('title', '')[:36]}")
            for f in report["findings"]:
                mark = LEVEL_MARK.get(f["level"], "·")
                print(f"      {mark} {f['code']} {f.get('path', '')} — {f['detail'][:90]}")
            print(f"      → {path.relative_to(root)}")

    if stack is not None:
        out_dir = Path(root) / REVIEW_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "stack.json").write_text(
            json.dumps(stack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not args.json:
            print("\n堆叠试合")
            print(f"  顺序：{stack['order'] or '（无）'}")
            for skip in stack["skipped"]:
                print(f"  ✋ #{skip['pr']} 被挤冲突：{skip['reason'][:70]}")
            if stack.get("selftest"):
                st = stack["selftest"]
                print(f"  全量自检：rc={st['rc']}　{st['tail'][-1][:80] if st['tail'] else ''}")
            if "tree" in stack:
                print(f"  末态树判：{stack['tree']['verdict']}")
            else:
                print(f"  {stack['detail']}")

    if args.json:
        print(json.dumps({"reports": reports, "stack": stack}, ensure_ascii=False, indent=2))
    comment_failed = False
    if args.comment:
        for report in reports:
            rc, _, err = run(["gh", "pr", "comment", str(report["pr"]), "-R", args.repo,
                              "--body-file", "-"], timeout=120, input_text=render_markdown(report))
            if rc != 0:
                comment_failed = True
                print(f"  评论失败 #{report['pr']}: {err.strip()[:120]}", file=sys.stderr)
    if comment_failed or (args.full and not stack["ok"]):
        return 1
    worst = "PASS"
    for report in reports:
        if report["verdict"] == "BLOCK":
            worst = "BLOCK"
        elif report["verdict"] == "HUMAN" and worst == "PASS":
            worst = "HUMAN"
    return 0 if worst == "PASS" else 1


def cmd_merge(args, root: Path) -> int:
    policy = load_policy(root)
    report = load_report(root, args.pr)
    if not report:
        print(f"没有 PR #{args.pr} 的裁决，先跑 review。", file=sys.stderr)
        return 2
    if report["verdict"] != "PASS":
        print(f"裁决是 {report['verdict']}，不合。要合请先解决判据命中项。", file=sys.stderr)
        return 3
    if report.get("tier") != "full" and not args.allow_fast:
        print("裁决只跑了快检（未跑全量自检）。加 --full 重审，或显式 --allow-fast。",
              file=sys.stderr)
        return 3
    current = gh_json(["pr", "view", str(args.pr), "-R", args.repo,
                       "--json", "headRefOid,state,isDraft,mergeable,title"])
    if current.get("state") != "OPEN":
        print(f"PR #{args.pr} 不是 OPEN（{current.get('state')}）。", file=sys.stderr)
        return 3
    if current.get("isDraft"):
        print("草稿 PR 不合。", file=sys.stderr)
        return 3
    if current.get("headRefOid") != report.get("head_sha"):
        print("PR 头已变（推了新提交），裁决过期，重跑 review。", file=sys.stderr)
        return 3
    mergeable = current.get("mergeable")
    for _ in range(6):
        if mergeable != "UNKNOWN":
            break
        time.sleep(5)
        mergeable = gh_json(["pr", "view", str(args.pr), "-R", args.repo,
                             "--json", "mergeable"]).get("mergeable")
    if mergeable != "MERGEABLE":
        print(f"GitHub 判不可自动合并：{mergeable}。", file=sys.stderr)
        return 3
    if not args.yes:
        print(f"将合并 #{args.pr}〈{current.get('title')}〉（{policy['merge_method']}）。"
              f"加 --yes 执行。", file=sys.stderr)
        return 0
    cmd = ["gh", "pr", "merge", str(args.pr), "-R", args.repo,
           f"--{policy['merge_method']}"]
    if policy.get("delete_branch", True):
        cmd.append("--delete-branch")
    rc, out, err = run(cmd, timeout=300)
    if rc != 0:
        print(f"合并失败：{(err or out).strip()[:300]}", file=sys.stderr)
        return 4
    after = gh_json(["pr", "view", str(args.pr), "-R", args.repo,
                     "--json", "state,mergeCommit"])
    print(f"#{args.pr} → {after.get('state')} "
          f"commit={(after.get('mergeCommit') or {}).get('oid', '')[:12]}")
    return 0


def cmd_trust(args, root: Path) -> int:
    """把一次人签记进身份白名单：只改策略文件，⛔ 不碰历史、不改署名。"""
    email = (args.email or "").strip().lower()
    if "@" not in email:
        print("trust: --email 不是邮箱", file=sys.stderr)
        return 2
    path = Path(root) / POLICY_FILENAME
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            print("trust: 现有策略读不了，先修它再登记", file=sys.stderr)
            return 1
    ident = data.setdefault("identities", {})
    allow = ident.setdefault("allow", [])
    if email in [str(x).strip().lower() for x in allow]:
        print(json.dumps({"trusted": email, "changed": False}, ensure_ascii=False))
        return 0
    allow.append(email)
    human = data.setdefault("human_only_prefixes", list(DEFAULT_POLICY["human_only_prefixes"]))
    if POLICY_FILENAME not in human:
        human.append(POLICY_FILENAME)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"trusted": email, "changed": True, "policy": str(path)},
                     ensure_ascii=False))
    return 0


def cmd_check(args, root: Path) -> int:
    policy = load_policy(root)
    result = check_tree(Path(args.root).resolve(), args.base, policy)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["verdict"] != "BLOCK" else 1


# ─────────────────────────── 自检（可证伪） ───────────────────────────

def _init_repo(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q")
    git(path, "config", "user.email", "selftest@local")
    git(path, "config", "user.name", "selftest")
    (path / "scripts").mkdir(exist_ok=True)
    (path / "scripts" / "aurora.py").write_text(
        "import sys\nprint('ok')\nsys.exit(0 if '--help' in sys.argv else 2)\n",
        encoding="utf-8")
    (path / "README.md").write_text("base\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "base")


def _pr_review_cases(repo: Path) -> list:
    """用本地提交走 review CLI，全量自检读取试合后的 README。"""
    from contextlib import redirect_stderr, redirect_stdout
    from io import StringIO
    from unittest.mock import patch

    _init_repo(repo)
    runs = repo / "selftest-runs"
    runs.write_text("", encoding="utf-8")
    (repo / "scripts" / "selftest.py").write_text(
        "from pathlib import Path\n"
        f"with open({str(runs)!r}, 'a') as log:\n"
        "    log.write('x')\n"
        "assert Path('README.md').read_text().strip() == 'ready'\n", encoding="utf-8")
    git(repo, "add", "scripts/selftest.py")
    git(repo, "commit", "-qm", "fixture selftest")
    git(repo, "branch", "review-base")
    (repo / POLICY_FILENAME).write_text(json.dumps({"identities": {
        "allow": ["selftest@local", "pr-gate@local"]}}), encoding="utf-8")

    def review(*args):
        output = StringIO()
        with redirect_stdout(output):
            rc = main(["review", "--repo", "fixture/repo", "--json", *args])
        body = output.getvalue()
        return rc, json.loads(body) if body else None

    prs = []
    cases = []
    with patch.dict(globals(), list_prs=lambda repo_name: prs, mirror_for=lambda *args: repo,
                    __file__=str(repo / "scripts" / "pr_gate.py")):
        rc, result = review("--all", "--full")
        cases.append(("空队列返回空报告", rc == 0 and result == {"reports": [], "stack": None}))
        for label, contents, options, expected_rc, tier, count in (
            ("单 PR 默认只跑快检", "unchecked", [], 0, "fast", 0),
            ("PR 更新后仍按所选提交全量验证并升档", "ready", ["--full"], 0, "full", 1),
            ("单 PR 全量断言失败返回非零", "unfinished", ["--full"], 1, "fast", 2),
        ):
            (repo / "README.md").write_text(contents + "\n", encoding="utf-8")
            git(repo, "commit", "-qam", contents)
            head = git(repo, "rev-parse", "HEAD")[1].strip()
            git(repo, "update-ref", "refs/pull/1/head", head)
            prs[:] = [{"number": 1, "headRefOid": head, "baseRefName": "review-base"}]
            if contents == "ready":
                (repo / "README.md").write_text("next edition\n", encoding="utf-8")
                git(repo, "commit", "-qam", "Start the next edition")
                git(repo, "update-ref", "refs/pull/1/head", "HEAD")
            rc, result = review("--pr", "1", *options)
            report = result["reports"][0]
            cases.append((label,
                          rc == expected_rc and report["tier"] == tier and report["head_sha"] == head
                          and runs.read_text(encoding="utf-8") == "x" * count))

        # 维护分支已含 README 的改动，第二条 PR 自己只新增周报。
        git(repo, "branch", "maintenance-base")
        (repo / "docs").mkdir()
        (repo / "docs" / "weekly.md").write_text("Weekly report\n", encoding="utf-8")
        git(repo, "add", "docs/weekly.md")
        git(repo, "commit", "-qm", "Write the weekly report")
        prs.append({"number": 2, "headRefOid": git(repo, "rev-parse", "HEAD")[1].strip(),
                    "baseRefName": "maintenance-base"})
        rc, result = review("--all", "--tmp-root", os.path.relpath(repo / "trial merges"))
        cases.append(("批量快检只列每条 PR 相对自己目标分支的改动",
                      rc == 0 and [(r["base_branch"], r["changed_files"]) for r in result["reports"]]
                      == [("review-base", ["README.md"]), ("maintenance-base", ["docs/weekly.md"])]))

        # 只替换外部 gh 进程；本地评审、落盘和 CLI 的 JSON 输出照常运行。
        real_run = run
        deliveries = []
        comment_root = repo / "周报 回执"

        def local_gh(command, **kwargs):
            if command[0] != "gh":
                return real_run(command, **kwargs)
            assert command[1:3] == ["pr", "comment"]
            number = int(command[3])
            path = command[command.index("--body-file") + 1]
            # 另一轮评审可能在 gh 读取正文前刷新同号回执。
            (comment_root / REVIEW_DIR / f"pr-{number}.md").write_text("另一份回执", encoding="utf-8")
            body = kwargs.get("input_text") if path == "-" else Path(path).read_text(encoding="utf-8")
            deliveries.append((number, body))
            return (1, "", "fixture refused") if number == 1 else (0, "", "")

        prs[1]["title"] = "每周 报表"
        with patch.dict(globals(), run=local_gh, __file__=str(comment_root / "scripts/pr_gate.py")):
            rc, result = review("--all")
            cases.append(("默认仅保存评审回执", rc == 0 and not deliveries))
            rc, result = review("--pr", "2", "--comment")
            cases.append(("同号回执刷新后仍投递本轮完整中文正文",
                          rc == 0 and deliveries == [(2, render_markdown(result["reports"][0]))]))
            deliveries.clear()
            error = StringIO()
            with redirect_stderr(error):
                rc, result = review("--all", "--comment")
            expected = [(r["pr"], render_markdown(r)) for r in result["reports"]]
            cases.append(("批量投递失败仍发后续回执并返回非零，原裁决照常保存",
                          rc == 1 and deliveries == expected and "#1" in error.getvalue()
                          and all(r == load_report(comment_root, r["pr"]) and r["verdict"] == "PASS"
                                  for r in result["reports"])))

        fresh = repo / "mixed review"
        entry = (fresh / "scripts" / "pr_gate.py").resolve()
        trial_parent = (fresh / "trial merges").resolve()
        rejected = []
        with patch.dict(globals(), __file__=str(entry)):
            for mode in ("--stack", "--full"):
                error = StringIO()
                with redirect_stderr(error):
                    rc, result = review("--all", mode, "--tmp-root", os.path.relpath(trial_parent))
                commands = [shlex.split(line.partition("：")[2]) for line in error.getvalue().splitlines()
                            if "--prs " in line]
                expected = [[sys.executable, str(entry), "review", "--repo", "fixture/repo",
                             "--prs", str(n), mode, "--tmp-root", str(trial_parent), "--json"] for n in (1, 2)]
                rejected.append(rc == 2 and result is None and commands == expected)
        cases.append(("混合目标的组合审查先分组，不写裁决",
                      all(rejected) and not trial_parent.exists() and not (fresh / REVIEW_DIR).exists()))
    return cases


def selftest() -> int:
    """每条判据都要能被造坏证伪，⛔ 只测正向。"""
    # 夹具自己用 selftest@local 提交，得先被认作已登记——否则每条都会被身份闸判人签。
    policy = dict(DEFAULT_POLICY, identities={"allow": [
        "336877330+L4ST-afk@users.noreply.github.com", "selftest@local"]})
    cases = []
    tmp = Path(tempfile.mkdtemp(prefix="pr-gate-st-"))
    try:
        # 1 路径闸：允许前缀放行
        cases.append(("策略内路径不拦",
                      classify_paths(["scripts/aurora.py"], policy) == []))
        # 2 越界路径必拦
        cases.append(("越界路径拦下",
                      any(f["level"] == "block" for f in classify_paths(["bin/x.sh"], policy))))
        # 3 人签路径判 HUMAN 而非 PASS
        cases.append(("改自检脚本判人签",
                      verdict_of(classify_paths(["scripts/selftest.py"], policy)) == "HUMAN"))
        # 4 体量闸：文件数超限
        many = [{"path": f"docs/{i}.md", "additions": 1, "deletions": 0} for i in range(50)]
        cases.append(("文件数超限拦下", size_guard(many, policy) != []))
        # 5 单文件超限
        big = [{"path": "scripts/aurora.py", "additions": 700, "deletions": 0}]
        cases.append(("单文件超限拦下", size_guard(big, policy) != []))
        # 6 公开面：本机路径命中
        cases.append(("本机路径拦下", scan_leaks("+p = '/Users/jdoe/x'\n") != []))
        # 7 公开面：占位符不算（反例臂，防误杀）
        cases.append(("占位路径不误杀", scan_leaks("+p = '/Users/someone/x'\n") == []))
        # 8 凭据形状命中
        cases.append(("凭据形状拦下", scan_leaks("+token = 'ghp_" + "a" * 30 + "'\n") != []))
        # 9 删除行不判（只看新增）
        cases.append(("删除行不判", scan_leaks("-p = '/Users/jdoe/x'\n") == []))
        # 10 符号链接必拦
        cases.append(("符号链接拦下",
                      detect_special_modes(":000000 120000 abc def T\tlink") != []))
        # 11 真仓干净树判 PASS
        repo = tmp / "clean"
        _init_repo(repo)
        (repo / "README.md").write_text("base\nmore\n", encoding="utf-8")
        git(repo, "commit", "-qam", "doc")
        clean = check_tree(repo, None, policy)
        cases.append(("干净树判 PASS", clean["verdict"] == "PASS"))
        # 有卡时 status 是有效总览，显式给 --task 就需要任务 ID。
        record = repo / ".aurora" / "tasks" / "sample" / "task.json"
        record.parent.mkdir(parents=True)
        record.write_text('{"id": "sample", "state": "pending"}\n', encoding="utf-8")
        entry = repo / "scripts" / "aurora.py"
        for label, nargs, codes in (
            ("已开卡的 status 总览通过 CLI 检查", None, []),
            ("status --task 漏检任务 ID 时报 cli_usage", "?", ["cli_usage"]),
        ):
            entry.write_text(
                "import argparse\nfrom pathlib import Path\n"
                "parser = argparse.ArgumentParser()\n"
                "commands = parser.add_subparsers(dest='command', required=True)\n"
                f"commands.add_parser('status').add_argument('--task', nargs={nargs!r})\n"
                "if parser.parse_args().command == 'status':\n"
                "    print(Path('.aurora/tasks/sample/task.json').read_text())\n", encoding="utf-8")
            rc, overview, _ = run([sys.executable, str(entry), "status"], cwd=repo)
            cases.append((label, rc == 0 and "sample" in overview and
                          [f["code"] for f in cli_contract(repo)] == codes))
        # 12 编译坏掉的树必拦（反向臂：判据真会红）
        bad = tmp / "bad"
        _init_repo(bad)
        (bad / "scripts" / "aurora.py").write_text("def broken(:\n", encoding="utf-8")
        git(bad, "commit", "-qam", "break")
        cases.append(("编译坏树拦下", check_tree(bad, None, policy)["verdict"] == "BLOCK"))
        # 13 越界路径在真仓里也拦
        outside = tmp / "outside"
        _init_repo(outside)
        (outside / "bin").mkdir()
        (outside / "bin" / "run.sh").write_text("echo hi\n", encoding="utf-8")
        git(outside, "add", "-A")
        git(outside, "commit", "-qm", "out")
        cases.append(("真仓越界路径拦下", check_tree(outside, None, policy)["verdict"] == "BLOCK"))
        # 14 策略文件缺失时回落默认值
        cases.append(("缺策略回落默认", load_policy(tmp)["max_files"] == DEFAULT_POLICY["max_files"]))
        # 15 策略文件覆盖生效
        (tmp / POLICY_FILENAME).write_text('{"max_files": 3}', encoding="utf-8")
        cases.append(("策略覆盖生效", load_policy(tmp)["max_files"] == 3))
        # 16 试合未提交的改动必须被看见（反向臂：第一版用 base...HEAD 比，永远 0 文件）
        st = tmp / "staged"
        _init_repo(st)
        (st / "scripts" / "selftest.py").write_text("# touched\n", encoding="utf-8")
        git(st, "add", "-A")
        staged = check_tree(st, None, policy, staged=True)
        cases.append(("试合未提交改动被看见",
                      staged["changed_files"] == ["scripts/selftest.py"]))
        # 17 自检「只加用例」降为提示，不判人签
        cases.append(("自检只加用例不判人签", staged["verdict"] == "PASS"))
        # 18 自检删行（放宽判据）仍判人签——反向臂
        dl = tmp / "deleting"
        _init_repo(dl)
        (dl / "scripts" / "selftest.py").write_text("a\nb\nc\nd\n", encoding="utf-8")
        git(dl, "add", "-A")
        git(dl, "commit", "-qm", "test")
        (dl / "scripts" / "selftest.py").write_text("a\n", encoding="utf-8")
        git(dl, "add", "-A")
        cases.append(("自检删行判人签",
                      check_tree(dl, None, policy, staged=True)["verdict"] == "HUMAN"))
        # 19 堆叠全量绿才升 full 档；HUMAN 与被挤冲突的不升
        reps = [{"pr": 1, "verdict": "PASS", "tier": "fast"},
                {"pr": 2, "verdict": "HUMAN", "tier": "fast"},
                {"pr": 3, "verdict": "PASS", "tier": "fast"}]
        good_stack = {"selftest": {"rc": 0}, "tree": {"verdict": "PASS"}, "order": [1, 2]}
        annotate_full(reps, good_stack)
        cases.append(("堆叠全量绿只升按序 PASS 的档",
                      reps[0]["tier"] == "full" and reps[1]["tier"] == "fast"
                      and reps[2]["tier"] == "fast"))
        # 21 身份闸：新面孔只判人签，⛔ 不拒之门外（未来贡献者的入口）
        ids = tmp / "ids"
        _init_repo(ids)
        (ids / "docs").mkdir()
        (ids / "docs" / "a.md").write_text("x\n", encoding="utf-8")
        git(ids, "add", "-A")
        git(ids, "-c", "user.name=New Person", "-c", "user.email=new@example.org",
            "commit", "-qm", "ext")
        id_policy = dict(policy, identities={"allow": ["selftest@local"]})
        cases.append(("未登记作者判人签", check_tree(ids, None, id_policy)["verdict"] == "HUMAN"))
        # 22 身份闸：未登记联署直接拦（反向臂：Contributors 被带进陌生账号的唯一口子）
        co = tmp / "coauth"
        _init_repo(co)
        (co / "docs").mkdir()
        (co / "docs" / "b.md").write_text("y\n", encoding="utf-8")
        git(co, "add", "-A")
        git(co, "-c", "user.name=selftest", "-c", "user.email=selftest@local",
            "commit", "-qm", "doc", "-m", "Co-authored-by: Stranger <stranger@example.org>")
        cases.append(("未登记联署拦下",
                      check_tree(co, None, id_policy)["verdict"] == "BLOCK"))
        # 23 联署登记后即放行（trust 的语义：只改白名单，不给历史开绿灯）
        ok_policy = dict(policy, identities={"allow": ["selftest@local", "stranger@example.org"]})
        cases.append(("联署登记后放行",
                      check_tree(co, None, ok_policy)["verdict"] != "BLOCK"))
        # 24 全量红／没跑全量，一律不升档（反向臂）
        reps2 = [{"pr": 1, "verdict": "PASS", "tier": "fast"}]
        annotate_full(reps2, {"selftest": {"rc": 1}, "tree": {"verdict": "PASS"}, "order": [1]})
        annotate_full(reps2, None)
        cases.append(("全量红或不跑不升档", reps2[0]["tier"] == "fast"))
        cases.extend(_pr_review_cases(tmp / "review"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    passed = 0
    for name, ok in cases:
        print(("PASS " if ok else "FAIL ") + name)
        passed += 1 if ok else 0
    print(f"\nSUMMARY pr_gate {passed}/{len(cases)}")
    return 0 if passed == len(cases) else 1


# ─────────────────────────── 入口 ───────────────────────────

def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--selftest" in argv:
        return selftest()
    parser = argparse.ArgumentParser(prog="pr_gate", description="外部 PR 准入闸")
    sub = parser.add_subparsers(dest="cmd")
    p_list = sub.add_parser("list")
    p_list.add_argument("--repo", required=True)
    p_list.add_argument("--json", action="store_true")
    p_rev = sub.add_parser("review")
    p_rev.add_argument("--repo", required=True)
    p_rev.add_argument("--pr", type=int)
    p_rev.add_argument("--prs", help="逗号分隔的 PR 号子集，如 3,5,8")
    p_rev.add_argument("--all", action="store_true")
    p_rev.add_argument("--stack", action="store_true", help="按序累积试合，看会不会互相挤冲突")
    p_rev.add_argument("--full", action="store_true", help="末态跑全量自检（慢；多条时自动含 stack）")
    p_rev.add_argument("--tmp-root", help="临时工作树的父目录。全量自检有两类布局敏感用例："
                                          "① 按目录层级推根（parents[1]），须两级嵌套且路径命中"
                                          "脱敏指纹（如含日期或 /Users/）；② host_seat 路径被"
                                          "裸嵌进 shell 命令，⛔ 路径不能带空格。推荐 /tmp/prgate-<日期>/")
    p_rev.add_argument("--comment", action="store_true", help="把裁决贴回 PR")
    p_rev.add_argument("--json", action="store_true")
    p_merge = sub.add_parser("merge")
    p_merge.add_argument("--repo", required=True)
    p_merge.add_argument("--pr", type=int, required=True)
    p_merge.add_argument("--yes", action="store_true")
    p_merge.add_argument("--allow-fast", action="store_true")
    p_trust = sub.add_parser("trust", help="人签登记一位新贡献者（只改身份白名单）")
    p_trust.add_argument("--email", required=True)
    p_check = sub.add_parser("check")
    p_check.add_argument("--root", default=".")
    p_check.add_argument("--base", default=None)
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parent.parent
    if args.cmd == "list":
        return cmd_list(args, root)
    if args.cmd == "review":
        try:
            return cmd_review(args, root)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    if args.cmd == "merge":
        return cmd_merge(args, root)
    if args.cmd == "trust":
        return cmd_trust(args, root)
    if args.cmd == "check":
        return cmd_check(args, root)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
