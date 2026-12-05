#!/usr/bin/env python3
"""文档纪律闸：注释只描述当前行为（aurora-ledger-p1 底线七）。

## 查什么

两类表述出现在**注释与文档串**里，分两档处置（2026-12-05 用户拍板）：

1. **变更史 `change_history`（硬拦，rc=1）**：`以前`／`原先`／`原来`／`旧版`／`新版`／`修复了`／`曾经`／`第一版`／`以前只有`。
   判据：注释讲的是**此刻必须成立什么**，变更史只进 `CHANGELOG.md`。
   存量走**基线制**：基线 = 0（`--write-baseline` 落 `evidence/doc_discipline_baseline.json`，按 文件→行文本计数）；
   基线以内只列不拦（清了也不许涨回去），基线以外新增即红。⛔ 禁整文件豁免——那是把闸关死。
2. **归属 `attribution`（提示，只报不拦）**：`用户令`／`教师令`／`按用户要求`／`根据反馈`／`用户指出`／`用户原话`。
   这些多数是**决策溯源**（「为什么这个比例是 14:7:1」「谁定的、为什么这么定」），删了就永久丢失
   「谁定的、为什么这么定」——那是账本层的立身之本。⛔ 不许按违规清（2026-12-04 那轮清账混删过这类，判为错法）。
   演进方向（未落地）：溯源改写成显式标记（如 `# 决策：<日期> <来源>：<理由>`）才升级为硬拦。

## 为什么要有这条闸

第一轮只删了归属词，评审席照样判红——仓内还有上百处「以前…现在…」。
没有闸，下一轮改动又会悄悄写回来。**闸要有牙**：change_history 新增会真红。

## 白名单（⛔ 不是放宽，是「这些位置本来就在讲规则」）

- `references/maintenance.md`：本纪律的**正本**，禁令表里必须出现这些词。
- 保护路径（`crew_harness.py`／`crew_resolve.py`／`filelock.py`）：本轮不许动。
- 清账工具自身（词表就在里面）。

用法：
    python3 scripts/check_doc_discipline.py            # 人读
    python3 scripts/check_doc_discipline.py --json     # 机器读
退出码：0 干净；1 有违规。
"""
from __future__ import annotations

import io
import json
import re
import sys
import tokenize
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL_ROOT / "scripts"
REFERENCES = SKILL_ROOT / "references"

ATTRIBUTION = re.compile(r"(用户令|教师令|按用户要求|根据反馈|用户指出|用户原话)")
CHANGE_HISTORY = re.compile(r"(以前|原先|原来|原本|旧版|新版|第一版|以前只有|修复了|曾经)")

# 这些文件在讲「规则本身」，禁令词必须出现。
FILE_ALLOWLIST = {
    "maintenance.md",          # 本纪律正本
}
# 保护路径：本轮不许动，闸也不许把它们算成违规。
PROTECTED = {
    "crew_harness.py", "crew_resolve.py", "filelock.py",
}
# 清账工具自身（词表与映射就在里面）。
TOOLING = {
    "clean_comment_history.py", "apply_comment_rewrites.py",
    "_rewrites_aurora.py", "_rewrites_rest.py", "check_doc_discipline.py",
}


def _comment_and_docstring_lines(source):
    """[(行号, 文本)]：注释与文档串的行（⛔ 按 `#` 猜——字符串里的 `#` 不算）。"""
    out = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return out
    prev = None
    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            out.append((tok.start[0], tok.string))
        elif tok.type == tokenize.STRING:
            if prev is None or prev.type in (tokenize.NEWLINE, tokenize.INDENT,
                                             tokenize.DEDENT, tokenize.NL,
                                             tokenize.COMMENT):
                for offset, line in enumerate(tok.string.splitlines()):
                    out.append((tok.start[0] + offset, line))
        if tok.type not in (tokenize.NL, tokenize.COMMENT):
            prev = tok
    return out


def scan_python(path):
    findings = []
    for row, text in _comment_and_docstring_lines(path.read_text(encoding="utf-8")):
        for pattern, kind in ((ATTRIBUTION, "attribution"), (CHANGE_HISTORY, "change_history")):
            match = pattern.search(text)
            if match:
                findings.append({
                    "file": path.name, "line": row, "kind": kind,
                    "word": match.group(0), "text": text.strip()[:120],
                })
    return findings


def scan_markdown(path):
    findings = []
    for row, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        for pattern, kind in ((ATTRIBUTION, "attribution"), (CHANGE_HISTORY, "change_history")):
            match = pattern.search(line)
            if match:
                findings.append({
                    "file": path.name, "line": row, "kind": kind,
                    "word": match.group(0), "text": line.strip()[:120],
                })
    return findings


def scan():
    findings = []
    for path in sorted(SCRIPTS.glob("*.py")):
        if path.name in PROTECTED or path.name in TOOLING:
            continue
        findings.extend(scan_python(path))
    for path in sorted(REFERENCES.glob("*.md")):
        if path.name in FILE_ALLOWLIST:
            continue
        findings.extend(scan_markdown(path))
    skill_md = SKILL_ROOT / "SKILL.md"
    if skill_md.is_file():
        findings.extend(scan_markdown(skill_md))
    return findings


BASELINE_PATH = SKILL_ROOT / "evidence" / "doc_discipline_baseline.json"


def _baseline_key(item):
    """基线键＝(文件, 命中词, 文本前 120 字)。行号会漂，所以不进键——按文本计数。"""
    return (item["file"], item["word"], item["text"])


def load_baseline():
    if not BASELINE_PATH.is_file():
        return {}
    try:
        data = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for key, count in (data.get("counts") or {}).items():
        f, w, t = key.split("|", 2)
        out[(f, w, t)] = int(count)
    return out


def split_findings(findings, baseline):
    """(硬拦的新增 change_history, 存量清单, attribution 提示)。

    基线制：同一 (文件,词,文本) 在基线计数以内算存量（只列不拦）；超出即新增（红）。
    清掉一处 ⇒ 计数下降 ⇒ 基线要重落（--write-baseline），否则又长回来会再红——这是有意的。
    """
    from collections import Counter
    seen = Counter()
    new_blocking, stock, advisory = [], [], []
    for item in findings:
        if item["kind"] == "attribution":
            advisory.append(item)
            continue
        key = _baseline_key(item)
        seen[key] += 1
        allowed = baseline.get(key, 0)
        # 第 n 次出现：前 allowed 次是存量，其余是新增
        prior = sum(1 for k2, c2 in ((key, seen[key] - 1),) if c2 < allowed)
        if seen[key] <= allowed:
            stock.append(item)
        else:
            new_blocking.append(item)
    return new_blocking, stock, advisory


def write_baseline(findings):
    from collections import Counter
    counts = Counter()
    for item in findings:
        if item["kind"] == "change_history":
            counts["|".join(_baseline_key(item))] += 1
    BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "note": "change_history 存量基线（2026-12-05 落）：基线内只列不拦，新增即红；attribution 是提示档，不进基线。",
        # counts 的键在 180 行已 join 成字符串；⛔ 这里再 join 一次会把字符串拆成逐字符（自检抓到的）
        "counts": dict(sorted(counts.items())),
        "total": sum(counts.values()),
    }
    BASELINE_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload["total"]


def main(argv):
    as_json = "--json" in argv
    as_write = "--write-baseline" in argv
    findings = scan()
    if as_write:
        total = write_baseline(findings)
        print("基线已落 %s：change_history 存量 %d 条（attribution %d 条不进基线）"
              % (BASELINE_PATH.name, total,
                 sum(1 for i in findings if i["kind"] == "attribution")))
        return 0
    baseline = load_baseline()
    new_blocking, stock, advisory = split_findings(findings, baseline)
    if as_json:
        print(json.dumps({"ok": not new_blocking, "new": len(new_blocking),
                          "stock": len(stock), "advisory": len(advisory),
                          "new_findings": new_blocking, "stock_findings": stock,
                          "advisory_findings": advisory}, ensure_ascii=False, indent=2))
    else:
        print("文档纪律  新增 %d｜存量 %d｜归属提示 %d%s"
              % (len(new_blocking), len(stock), len(advisory),
                 "" if baseline else "（⚠ 无基线：全部 change_history 都算新增，先跑 --write-baseline）"))
        for item in new_blocking:
            print("  ✗ %s:%d  [%s] %s  %s" % (item["file"], item["line"], item["kind"],
                                              item["word"], item["text"]))
        if stock or advisory:
            print("\n存量与提示（不拦，清了要重落基线）：")
            for item in (stock + advisory)[:20]:
                print("  · %s:%d  [%s] %s" % (item["file"], item["line"], item["kind"], item["word"]))
            if len(stock) + len(advisory) > 20:
                print("  …另 %d 条（--json 看全量）" % (len(stock) + len(advisory) - 20))
        if not new_blocking and not stock and not advisory:
            print("  0 处变更史／归属表述（注释只描述当前行为）")
        print("\n判据：注释讲此刻必须成立什么；变更史只进 CHANGELOG.md；归属＝决策溯源，只提示。")
        print("正本：references/maintenance.md §四")
    return 0 if not new_blocking else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
