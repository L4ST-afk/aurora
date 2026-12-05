#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""天明渡Aurora · 禅院塔·籁（判据层快照）验证闸。

## 为什么需要它

籁是判据层快照，按它自己的 AGENTS.md，⛔ 不放运行层代码。于是它**没有、也不该有**
自检脚本——可它偏偏是最需要机判的东西：113 条四段式条目、17 卷计数、中英 README
同步、脱敏边界，任何一处漂移都是「快照说一套、文件是另一套」。

这正是天明渡的活：验证器住在运行层（本仓），校验对象是判据层（籁），两边职责不混。

## 七道闸（全机判，逐项 PASS/FAIL，全绿 rc=0）

1. 结构闸   每条判据必须有「问题/机制/证据/判据」四段；正文仍含可反查指纹（精确日期／本机路径／精确读数／小数百分比）的，另须「脱敏说明」。缺段或该解释没解释，逐条点名
2. 编号闸   每条必须有「原编号 §N · 脱敏风险 X」注释，X 只能取 低/中/高
3. 计数闸   每卷卷首「本卷 N 条」必须等于实际条目数
4. 总量闸   各卷实际条目之和 == README 中英声明总数
5. 目录闸   README 中英目录表里每卷条数 == 该卷实际条目数
6. 脱敏闸   判据正文命中内部项目名/路径/模型名/日期等指纹即报（定名卷豁免）
7. 同步闸   中英 README 的声明总数一致，且目录表卷集合一致

## 用法

    python3 scripts/check_lite.py --repo <仓根>/zojuta-lite

⛔ 本件只读不写：它报出漂移，不替你改文档。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# 判据条目必备的四段（卷首声明与之一致）
REQUIRED_SECTIONS = ("**问题**", "**机制**", "**证据**", "**判据**")
# 第五段「脱敏说明」按需：只有条目正文里还留着可反查的指纹时才必需。
# 2026-12-05 改（用户令「全批」）：原判据要求每条都写五段，实测 zojuta-lite 459 条里
# 272 条缺该段，而缺的 272 条**没有一条**含日期／路径／精确读数——全是纯通用判据。
# 硬补就是 272 段「已脱敏、无指纹」的套话，正是形式主义；而直接删掉该段又丢了
# 「脱敏时有没有把判据逻辑一起删空」这条防线。故改成：四段必需，指纹在则第五段必需。
# ⛔ 别把这条改回「五段一律必需」——那会让 272 条通用判据被迫写套话。
OPTIONAL_SECTION = "**脱敏说明**"
# 「这条还留着可反查指纹」的形状：精确日期、本机路径、精确百分比、带单位的精确读数。
# 只认这些强信号，⛔ 不认「提到了数字」——判据里的阈值（如 0.6、20%）是判据本身，不是指纹。
FINGERPRINT_PATTERN = re.compile(
    r"20\d{2}-\d{2}-\d{2}"                      # 精确日期
    r"|/Users/|/home/[a-z]|~/[a-zA-Z]"          # 本机路径
    r"|\d{3,}\s*(?:行|条|个|次|MB|KB|GB)"        # 带单位的精确读数
    r"|\d+\.\d+\s*%"                            # 精确到小数的百分比
)
# 脱敏风险合法取值
RISK_LEVELS = ("低", "中", "高")
# 定名卷不是判据条目，不参与结构/脱敏闸
NON_CRITERIA = {"00-定名.md"}
# 外发指纹：内部项目名、本机路径、模型代号、精确日期。定名卷里这些是主题本身，豁免。
LEAK_PATTERN = re.compile(
    r"来雪亭|天明渡|禅院塔主库|教院塔|Quojuta|dia-skills|\.aurora|/Users/|"
    r"2026-\d{2}-\d{2}"
)
# README 专用：日期是快照声明的一部分（合法），只扫内部项目名/路径/模型代号。
README_LEAK_PATTERN = re.compile(
    r"来雪亭|天明渡|教院塔|Quojuta|dia-skills|\.aurora|/Users/"
)


def _criteria_files(repo: Path) -> list[Path]:
    d = repo / "criteria"
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.md") if p.name not in NON_CRITERIA)


def _entries(path: Path) -> list[str]:
    """按 `## ` 切出条目正文（含标题行）。"""
    return re.split(r"(?m)^## ", path.read_text(encoding="utf-8"))[1:]


def _title(entry: str) -> str:
    return entry.splitlines()[0].strip() if entry.splitlines() else "(空标题)"


def check_structure(repo: Path):
    bad = []
    for p in _criteria_files(repo):
        for entry in _entries(p):
            miss = [s for s in REQUIRED_SECTIONS if s not in entry]
            if miss:
                bad.append(f"{p.name} :: {_title(entry)} 缺 {', '.join(miss)}")
            # 第五段按需：正文里还留着可反查指纹（日期／路径／精确读数）却没写
            # 「脱敏说明」⇒ 红。这是本条改动的实质：闸不再数段数，改判「该解释的
            # 有没有解释」。⛔ 纯通用判据不触发——它们本来就没有可解释的变换。
            elif OPTIONAL_SECTION not in entry and FINGERPRINT_PATTERN.search(entry):
                fp = FINGERPRINT_PATTERN.search(entry).group(0)
                bad.append(f"{p.name} :: {_title(entry)} 正文含指纹 {fp!r} 却无 {OPTIONAL_SECTION}")
    if bad:
        return False, [f"{len(bad)} 条结构不全："] + ["  " + b for b in bad]
    total = sum(len(_entries(p)) for p in _criteria_files(repo))
    return True, [f"{total} 条四段齐全（含指纹者另附脱敏说明）"]


def check_numbering(repo: Path):
    bad = []
    for p in _criteria_files(repo):
        for entry in _entries(p):
            # 合并条可能写 §2.389·§2.390，编号部分允许中点连接的多个 §N
            m = re.search(r"原编号\s+(§[\d.]+(?:·§[\d.]+)*)\s*·\s*脱敏风险\s*(\S+)", entry)
            if not m:
                bad.append(f"{p.name} :: {_title(entry)} 缺原编号/风险注释")
            elif m.group(2) not in RISK_LEVELS:
                bad.append(f"{p.name} :: {_title(entry)} 风险取值 {m.group(2)!r} 非法")
    if bad:
        return False, [f"{len(bad)} 条编号注释有问题："] + ["  " + b for b in bad]
    return True, ["每条均有原编号与合法风险等级"]


def _declared_volume_count(path: Path) -> int | None:
    m = re.search(r"> 本卷 (\d+) 条。", path.read_text(encoding="utf-8"))
    return int(m.group(1)) if m else None


def check_volume_counts(repo: Path):
    bad = []
    for p in _criteria_files(repo):
        decl = _declared_volume_count(p)
        actual = len(_entries(p))
        if decl != actual:
            bad.append(f"{p.name} 卷首声明 {decl} 条，实际 {actual} 条")
    if bad:
        return False, [f"{len(bad)} 卷计数不符："] + ["  " + b for b in bad]
    return True, [f"{len(_criteria_files(repo))} 卷卷首计数与实际一致"]


def _readme_total(text: str) -> int | None:
    for pat in (r"17 卷 (\d+) 条", r"criteria, (\d+) entries", r"(\d+) entries / 17 volumes"):
        m = re.search(pat, text)
        if m:
            return int(m.group(1))
    return None


def check_total(repo: Path):
    actual = sum(len(_entries(p)) for p in _criteria_files(repo))
    bad = []
    for name in ("README.md", "README.en.md"):
        p = repo / name
        if not p.exists():
            bad.append(f"{name} 不存在")
            continue
        decl = _readme_total(p.read_text(encoding="utf-8"))
        if decl != actual:
            bad.append(f"{name} 声明 {decl} 条，实际 {actual} 条")
    if bad:
        return False, bad
    return True, [f"中英 README 均声明 {actual} 条，与实际一致"]


def _readme_table_counts(text: str) -> dict[str, int]:
    out = {}
    for m in re.finditer(r"criteria/([^/)]+\.md)\)\s*\|\s*(\d+)\s*\|", text):
        out[m.group(1)] = int(m.group(2))
    return out


def check_readme_table(repo: Path):
    bad = []
    for name in ("README.md", "README.en.md"):
        p = repo / name
        if not p.exists():
            continue
        table = _readme_table_counts(p.read_text(encoding="utf-8"))
        for f in _criteria_files(repo):
            decl = table.get(f.name)
            actual = len(_entries(f))
            if decl != actual:
                bad.append(f"{name} 目录表 {f.name} 写 {decl}，实际 {actual}")
    if bad:
        return False, [f"{len(bad)} 处目录表计数不符："] + ["  " + b for b in bad]
    return True, ["中英目录表逐卷计数与实际一致"]


def check_redaction(repo: Path):
    hits = []
    # 判据条目 + 中英 README 都扫：README 里的定名段也曾漏出内部项目名（Quojuta）。
    targets = [(p, LEAK_PATTERN) for p in _criteria_files(repo)]
    targets += [(repo / n, README_LEAK_PATTERN)
                for n in ("README.md", "README.en.md") if (repo / n).exists()]
    for p, pattern in targets:
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                hits.append(f"{p.name}:{i} {line.strip()[:70]}")
    if hits:
        return False, [f"{len(hits)} 处疑似外发指纹："] + ["  " + h for h in hits[:20]]
    return True, ["判据与 README 未命中内部指纹"]


def check_bilingual_sync(repo: Path):
    zh = repo / "README.md"
    en = repo / "README.en.md"
    if not zh.exists() or not en.exists():
        return False, ["README 中英缺一"]
    t_zh, t_en = zh.read_text(encoding="utf-8"), en.read_text(encoding="utf-8")
    a, b = _readme_total(t_zh), _readme_total(t_en)
    bad = []
    if a != b:
        bad.append(f"声明总数不一致：中文 {a} / 英文 {b}")
    cols_zh = set(_readme_table_counts(t_zh))
    cols_en = set(_readme_table_counts(t_en))
    if cols_zh != cols_en:
        bad.append(f"目录表卷集合不一致：仅中文 {sorted(cols_zh - cols_en)} / 仅英文 {sorted(cols_en - cols_zh)}")
    if bad:
        return False, bad
    return True, ["中英 README 声明总数与目录卷集合一致"]


CHECKS = [
    ("结构闸", check_structure),
    ("编号闸", check_numbering),
    ("计数闸", check_volume_counts),
    ("总量闸", check_total),
    ("目录闸", check_readme_table),
    ("脱敏闸", check_redaction),
    ("同步闸", check_bilingual_sync),
]


def run_all(repo: Path) -> tuple[bool, list[tuple[str, bool, list[str]]]]:
    """供 selftest / 其他闸调用。返回 (全绿, [(闸名, ok, 明细), ...])。"""
    results = [(name, fn(repo)) for name, fn in CHECKS]
    return all(ok for _, (ok, _) in results), results


def main() -> int:
    ap = argparse.ArgumentParser(description="天明渡 · 禅院塔·籁验证闸")
    ap.add_argument("--repo", required=True, help="籁仓库根目录")
    args = ap.parse_args()
    repo = Path(args.repo)
    print(f"天明渡Aurora 判据层验证闸 · 对象：{repo}")
    print()
    all_ok, results = run_all(repo)
    n_pass = sum(1 for _, (ok, _) in results if ok)
    for i, (name, (ok, lines)) in enumerate(results, 1):
        status = "PASS" if ok else "FAIL"
        print(f"[{i}/{len(results)}] {name} {status} {lines[0]}")
        for ln in lines[1:]:
            print(f"    {ln}")
    print()
    print(f"汇总：{n_pass} PASS / {len(results) - n_pass} FAIL")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
