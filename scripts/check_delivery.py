#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""天明渡Aurora · 交付面闸。

可复跑检查，每项一行 PASS/FAIL + 说明；全绿退出码 0，有红 1。只用 Python 标准库。

1. 体量闸     剔除 ignore 规则后的文件数与字节数，对照上限（200 文件 / 5 MB），超了报红并说明超在哪
2. 交付面闸   必需文件齐不齐（缺一个报红）
3. 引用闸     SKILL.md 与 README*.md 的 markdown 链接 + 反引号路径，断链报红并列出
4. P7 闸      调 pack.py 打包→解包→find mcp.json/工具目录 计数必须为 0（原始输出打印）
5. 禁用词扫描 SKILL.md、README*.md、references/** 命中即逐条列出 file:line（只报不改文档）

用法：python3 scripts/check_delivery.py（无需参数）
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

# 不落 __pycache__ 到技能目录（本脚本 import 同目录 pack 时不写字节码）
sys.dont_write_bytecode = True

import pack  # 与 pack.py 同目录；ignore 规则单一真源

SKILL_DIR = pack.SKILL_DIR
SCRIPT_DIR = Path(__file__).resolve().parent

MAX_FILES = 200
MAX_BYTES = 5 * 1024 * 1024

REQUIRED_FILES = [
    "SKILL.md",
    "README.md",
    "LICENSE.txt",
    "scripts/aurora.py",
    "scripts/selftest.py",
    "tasks.example.json",
]

# 禁用词口径钉死：命中即逐条列出（文档口径改写期间命中属预期，本闸只报不改）
BANNED_WORDS = ["隔离", "沙箱", "sandbox", "sandboxed", "防止越权", "安全边界"]

# 否定语境（2026-11-24 加）：本件必须能**否认**自己有隔离能力，这是诚实声明，不是违规。
# 「不是 OS 级沙箱」「不宣称具备文件系统隔离能力」「not an OS-level sandbox」这类句子
# 恰恰是我们要的措辞——扫描器若把它判红，等于逼人删掉免责声明，方向反了。
# 判据：命中词前方一个窗口内出现否定标记 ⇒ 记为「否定式声明」，不算违规，但仍列出来供人看。
NEGATION_CN = ("不是", "不宣称", "不提供", "不具备", "不能", "无法", "而非", "并非",
               "非 OS", "不阻止", "不保证", "没有", "不构成")
NEGATION_EN = ("not ", "never ", "cannot ", "no ", "isn't ", "aren't ", "doesn't ",
               "don't ", "without ", "non-")
NEGATION_WINDOW = 40  # 命中词前多少个字符内找否定标记


def _is_negated(line, word):
    """命中词是否处于否定语境（前后窗口内出现否定标记）。"""
    low = line.lower()
    idx = low.find(word.lower())
    if idx < 0:
        return False
    before = low[max(0, idx - NEGATION_WINDOW):idx]
    after = low[idx + len(word):idx + len(word) + NEGATION_WINDOW]
    for mark in NEGATION_CN:
        if mark in before or mark in after:
            return True
    for mark in NEGATION_EN:
        if mark in before or mark in after:
            return True
    return False


def fmt_bytes(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.2f} MB（{n} 字节）"
    if n >= 1024:
        return f"{n / 1024:.1f} KB（{n} 字节）"
    return f"{n} 字节"


# ---------------------------------------------------------------- 1. 体量闸

def check_size():
    included, _excluded = pack.collect(SKILL_DIR)
    n = len(included)
    total = sum(s for _, s in included)
    problems = []
    if n > MAX_FILES:
        problems.append(f"文件数 {n} 超上限 {MAX_FILES}")
    if total > MAX_BYTES:
        problems.append(f"总字节 {fmt_bytes(total)} 超上限 {fmt_bytes(MAX_BYTES)}")
    summary = (
        f"剔除 ignore 规则后 {n} 个文件 / {fmt_bytes(total)}"
        f"（上限 {MAX_FILES} 文件 / {fmt_bytes(MAX_BYTES)}）"
    )
    if problems:
        lines = [summary, "超限：" + "；".join(problems), "体量最大的 5 个文件："]
        lines += [
            f"  {rel}（{fmt_bytes(sz)}）"
            for rel, sz in sorted(included, key=lambda x: -x[1])[:5]
        ]
        return False, lines
    return True, [summary]


# ---------------------------------------------------------------- 2. 交付面闸

def check_required():
    missing = [rel for rel in REQUIRED_FILES if not (SKILL_DIR / rel).is_file()]
    summary = f"必需文件 {len(REQUIRED_FILES)} 个：{'、'.join(REQUIRED_FILES)}"
    if missing:
        return False, [summary, "缺失：" + "、".join(missing)]
    return True, [summary, "全部存在"]


# ---------------------------------------------------------------- 3. 引用闸

FENCE_RE = re.compile(r"^\s*```")
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
INLINE_BT_RE = re.compile(r"`([^`\n]+)`")
# 反引号 token 里出现这些字符即视为命令/占位符/表达式，不是包内路径
BT_METACHARS = set("<>{}$|;&*!?()^~")


def _strip_fenced(text: str) -> str:
    """去掉围栏代码块（``` 块里的命令与示例路径不在引用闸扫描面）。"""
    out, in_fence = [], False
    for ln in text.split("\n"):
        if FENCE_RE.match(ln):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append(ln)
    return "\n".join(out)


def _is_bt_path_candidate(token: str, root_entries: set):
    """反引号 token 是否算「包内相对路径」。返回 (是否候选, 跳过原因)。"""
    if re.search(r"\s", token):
        return False, "含空白（命令或整句）"
    if any(c in BT_METACHARS for c in token):
        return False, "含占位符/shell 元字符"
    if token.startswith(("/", "~", "#", "-", ".")):
        return False, "绝对路径/锚点/隐藏或运行期路径"
    if "/" not in token:
        return False, "无路径分隔符（字段名/命令/状态名）"
    first = token.split("/", 1)[0]
    if first not in root_entries:
        return False, f"首段 {first!r} 不在技能目录（疑似运行期路径）"
    return True, ""


def check_refs():
    root_entries = {p.name for p in SKILL_DIR.iterdir()}
    targets = sorted(SKILL_DIR.glob("README*.md")) + [SKILL_DIR / "SKILL.md"]
    md_checked = bt_checked = skipped = 0
    broken = []
    for p in targets:
        text = _strip_fenced(p.read_text(encoding="utf-8"))
        # markdown 链接
        for m in MD_LINK_RE.finditer(text):
            target = m.group(1)
            if target.startswith("#") or "://" in target or target.startswith(
                ("mailto:", "tel:")
            ):
                continue
            md_checked += 1
            if not (SKILL_DIR / target).exists():
                broken.append((p.name, "md-link", target))
        # 反引号路径
        for m in INLINE_BT_RE.finditer(text):
            token = m.group(1)
            is_cand, _reason = _is_bt_path_candidate(token, root_entries)
            if not is_cand:
                skipped += 1
                continue
            bt_checked += 1
            if not (SKILL_DIR / token).exists():
                broken.append((p.name, "backtick", token))

    summary = (
        f"扫描 {'、'.join(p.name for p in targets)}："
        f"检查 {md_checked + bt_checked} 条引用"
        f"（markdown 链接 {md_checked} / 反引号路径 {bt_checked}），"
        f"跳过 {skipped} 条非包内路径"
    )
    if broken:
        lines = [summary, "断链："]
        lines += [f"  {f} [{kind}] {tok}" for f, kind, tok in broken]
        return False, lines
    return True, [summary, "无断链"]


# ---------------------------------------------------------------- 4. P7 闸

def check_p7():
    tmp = tempfile.mkdtemp(prefix=f"aurora-pack-{os.getpid()}-", dir="/tmp")
    try:
        out_tar = Path(tmp) / "aurora.tar.gz"
        unpacked = Path(tmp) / "unpacked"
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_DIR / "pack.py"), "--out", str(out_tar)],
            capture_output=True,
            text=True,
        )
        pack_lines = ["pack.py 原始输出："]
        pack_lines += [f"  {ln}" for ln in proc.stdout.splitlines()]
        if proc.stderr.strip():
            pack_lines += [f"  {ln}" for ln in proc.stderr.splitlines()]
        if proc.returncode != 0:
            return (
                False,
                [f"pack.py 退出码 {proc.returncode}"] + pack_lines,
            )
        if not out_tar.is_file():
            return False, ["pack.py 未产出 tar.gz"] + pack_lines

        unpacked.mkdir()
        with tarfile.open(out_tar, "r:gz") as tar:
            tar.extractall(unpacked, filter="data")

        _tool_names = " -o ".join(f'-name "{d.strip("/")}"' for d in _tool_dirs_for_pack())
        find_cmd = f'find "{unpacked}" \\( -name mcp.json -o {_tool_names} \\) | wc -l'
        fp = subprocess.run(find_cmd, shell=True, capture_output=True, text=True)
        raw = fp.stdout.strip()
        find_lines = [
            f"解包检查命令：{find_cmd}",
            f"原始输出：{raw}",
        ]
        try:
            count = int(raw)
        except ValueError:
            return False, ["无法解析 find 输出"] + pack_lines + find_lines

        if count != 0:
            return (
                False,
                [f"解包面混入宿主残留：find 计数 = {count}（期望 0）"]
                + pack_lines
                + find_lines,
            )

        # 2026-11-25 补：P7 第一版只查文件名（mcp.json / 工具目录），漏了「内容里的宿主残留」。
        # 外发件里出现本机绝对路径或宿主配置根，等于把写作者的机器布局带出去——
        # 对读者无用，对作者是泄露。判「需补件」。
        leaks = scan_host_leaks(unpacked)
        if leaks:
            return (
                False,
                [f"解包面文档里泄露宿主残留 {len(leaks)} 处（期望 0）"]
                + [f"  {path}:{ln}  {text}" for path, ln, text in leaks]
                + pack_lines
                + find_lines,
            )

        return (
            True,
            [f"调 pack.py 打包→解包，find 计数 = {count}（期望 0），"
             f"内容泄露 0 处，P7 达标"]
            + pack_lines
            + find_lines,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# 内容里的宿主残留：本机绝对路径 + 宿主配置根
# ⛔ 判据是「泄露了写作者的机器布局」，不是「出现了斜杠路径」。
# 所以示例/占位符不算：`/Users/someone/`、`<配置根>`、`~/` 开头的通用示例都是给别人看的。
HOST_LEAK_PATTERNS = [
    (re.compile(r"/Users/(?!someone\b|you\b|example\b|username\b)[A-Za-z0-9._-]+/"),
     "本机绝对路径"),
    (re.compile(r"/home/(?!someone\b|you\b|example\b|username\b)[A-Za-z0-9._-]+/"),
     "本机绝对路径"),
    (re.compile(r"[A-Za-z]:\\\\Users\\\\(?!someone\b|you\b|example\b)[A-Za-z0-9._-]+"),
     "本机绝对路径"),
]

# 只扫这些后缀的文本文件
SCAN_SUFFIXES = {".md", ".txt", ".json", ".py", ".sh", ".yml", ".yaml", ".toml"}

# 宿主配置根：只认「~/<具体宿主目录>/」，不认泛指的 ~/.local 之类安装位置
def _tool_dirs_for_pack() -> list[str]:
    """打包面要剔除的工具目录（与 pack.py 同源：本机 `tool_dirs`）。"""
    try:
        import channels  # noqa: PLC0415
        return [str(d) for d in channels.tool_dirs()]
    except Exception:  # noqa: BLE001
        return [".claude/", ".cursor/", ".idea/", ".vscode/"]


HOST_ROOT_RE = re.compile(r"~/\.(orca|dsh|copilot|codex|claude)/")

# 允许出现宿主配置根的文件：这些是「告诉用户怎么装」的说明书，
# 里面的 `~/.claude/settings.json` 是给读者用的通用路径，不是作者的本机布局。
# ⛔ 只放行这几个文件，别把整类都放行——否则真泄露也看不见。
HOST_ROOT_ALLOWLIST = {
    "scripts/hooks/install.py",     # 用法示例
    "scripts/check_delivery.py",    # 本闸自己的正则字面量（自指，不是泄露）
}


def scan_host_leaks(root: Path) -> list[tuple[str, int, str]]:
    """扫解包后的文本文件，找本机绝对路径与宿主配置根。

    返回 [(相对路径, 行号, 命中片段)]。⛔ 只报不改。
    """
    hits = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in SCAN_SUFFIXES:
            continue
        rel = str(p.relative_to(root))
        allow_host_root = rel in HOST_ROOT_ALLOWLIST
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for pat, label in HOST_LEAK_PATTERNS:
                m = pat.search(line)
                if m:
                    hits.append((rel, lineno, f"[{label}] {m.group(0)}"))
                    break
            else:
                if allow_host_root:
                    continue
                m = HOST_ROOT_RE.search(line)
                if m:
                    hits.append((rel, lineno, f"[宿主配置根] {m.group(0)}"))
    return hits


# ---------------------------------------------------------------- 5. 禁用词扫描

def check_banned():
    targets = [SKILL_DIR / "SKILL.md"]
    targets += sorted(SKILL_DIR.glob("README*.md"))
    targets += sorted(
        p for p in (SKILL_DIR / "references").rglob("*.md") if p.is_file()
    )
    hits = []       # 真违规：非否定语境
    negated = []    # 否定式声明：合规，仅列出
    for p in targets:
        for i, ln in enumerate(p.read_text(encoding="utf-8").split("\n"), 1):
            low = ln.lower()
            for w in BANNED_WORDS:
                if w in low:
                    rel = p.relative_to(SKILL_DIR).as_posix()
                    if _is_negated(ln, w):
                        negated.append((rel, i, w, ln.strip()))
                    else:
                        hits.append((rel, i, w, ln.strip()))
                    break  # 每行只记第一个命中词，不重复计

    summary = (
        f"扫描 {len(targets)} 个文档（SKILL.md、README*.md、references/**），"
        f"违规 {len(hits)} 处，否定式声明 {len(negated)} 处（合规）"
    )
    lines = [summary]
    if negated:
        lines.append("否定式声明（本件否认自己有隔离能力，属正确措辞，不算违规）：")
        lines += [
            f"  {rel}:{ln_no} [{word}] {text[:100]}"
            for rel, ln_no, word, text in negated
        ]
    if hits:
        lines.append("违规明细（只报不改）：")
        lines += [
            f"  {rel}:{ln_no} [{word}] {text[:100]}"
            for rel, ln_no, word, text in hits
        ]
        return False, lines
    return True, lines


# ---------------------------------------------------------------- main

CHECKS = [
    ("体量闸", check_size),
    ("交付面闸", check_required),
    ("引用闸", check_refs),
    ("P7 闸", check_p7),
    ("禁用词扫描", check_banned),
]


def main() -> int:
    print(f"天明渡Aurora 交付面闸 · 技能目录：{SKILL_DIR}")
    print()
    n_pass = 0
    for i, (name, fn) in enumerate(CHECKS, 1):
        ok, lines = fn()
        status = "PASS" if ok else "FAIL"
        if ok:
            n_pass += 1
        print(f"[{i}/{len(CHECKS)}] {name} {status} {lines[0]}")
        for ln in lines[1:]:
            print(f"    {ln}")
    n_fail = len(CHECKS) - n_pass
    print()
    print(f"汇总：{n_pass} PASS / {n_fail} FAIL")
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
