#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""天明渡Aurora · 偏好候选清单只读自检（stdlib only）。

## 为什么需要它

偏好三态（P0 单次指令 → P1 候选 → P2 升格约定）里，P1 候选住
`.aurora/preferences/`，是参考层、引擎不判。但候选账要是缺了来源、原话、
适用面、次数或状态，下一轮升格时就指不回血缘——`card-preferences.md` §六
四条人读自检需要一道独立只读闸兜底：只判「账格式齐不齐、状态合不合法、
升格/退役有没有落点或原因」，⛔ 不判偏好口径对错（那是人判的活）。

## 判哪些（每条候选逐条点名）

1. 可读、正文非空；
2. 状态行存在，取值 ∈ candidate／confirmed／promoted／retired；
3. 五件齐备：来源航次/卡 id、用户原话、适用面、出现次数（或相邻航次）；
4. promoted 必须有「上提落点」（指回 references 正本卷）；
5. retired 必须有退役/撤回原因；
6. 文件名前缀（pref-<id>）与文内候选 id 呼应。

## 用法

    python3 scripts/check_preferences.py --repo <仓根>
    python3 scripts/check_preferences.py --json
    python3 scripts/check_preferences.py --selftest

退出码: 0 全过 ｜ 1 有红 ｜ 2 仓库/偏好目录读不成（⛔ 不算全绿）。
⛔ 本件只读不写：报漂移，不替你改候选账。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

STATES = ("candidate", "confirmed", "promoted", "retired")
PREF_GLOB = "pref-*.md"

# 五件关键词（对齐 card-preferences.md §一：来源航次/卡 id、用户原话、
# 适用面、出现次数与相邻航次、状态）
SOURCE_RE = re.compile(r"来源(航次|卡 id|：|:)")
SOURCE_CODE_RE = re.compile(r"\d{5}[A-Z][A-Z]{1,2}|fanbu-p1|p1-p2")
SOURCE_SESSION_RE = re.compile(r"同轮|会话|用户令")
QUOTE_RE = re.compile(r"用户原话")
SCOPE_RE = re.compile(r"适用面")
COUNT_RE = re.compile(r"出现次数|相邻航次")
PROMOTED_LANDING_RE = re.compile(r"上提落点|升格落点|落点")
RETIRED_REASON_RE = re.compile(r"退役|撤回|retired|原因")
STATE_RE = re.compile(r"状态[：:]\s*`?([a-z]+)`?")


def find_repo(arg: str | None) -> Path:
    if arg:
        return Path(arg).resolve()
    # scripts/ -> 天明渡Aurora/ -> skills/ -> 仓根
    return Path(__file__).resolve().parents[3]


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def check_one(path: Path) -> list[tuple[bool, str, str]]:
    """返回 (ok, tag, msg) 列表，每条都能真红。"""
    findings: list[tuple[bool, str, str]] = []

    def need(ok: bool, tag: str, msg: str) -> None:
        findings.append((bool(ok), tag, msg))

    try:
        text = read(path)
    except OSError as e:
        need(False, "PREF-READ", f"读不出来：{path.name}（{e}）")
        return findings

    need(text.strip() != "", "PREF-NONEMPTY", f"{path.name} 正文非空")

    m = STATE_RE.search(text)
    state = m.group(1) if m else None
    need(state is not None, "PREF-STATE", f"{path.name} 状态行在")
    need(state in STATES, "PREF-STATE-VALID",
         f"{path.name} 状态取值合法" if state in STATES else f"{path.name} 状态非法：{state!r}")

    has_source = bool(SOURCE_RE.search(text)) and (
        bool(SOURCE_CODE_RE.search(text)) or bool(SOURCE_SESSION_RE.search(text)))
    need(has_source, "PREF-SOURCE", f"{path.name} 来源航次/卡 id（或同轮会话）齐")
    need(bool(QUOTE_RE.search(text)), "PREF-QUOTE", f"{path.name} 用户原话在")
    need(bool(SCOPE_RE.search(text)), "PREF-SCOPE", f"{path.name} 适用面在")
    need(bool(COUNT_RE.search(text)), "PREF-COUNT", f"{path.name} 出现次数/相邻航次在")

    if state == "promoted":
        need(bool(PROMOTED_LANDING_RE.search(text)), "PREF-LANDING",
             f"{path.name} promoted 上提落点在")
    if state == "retired":
        need(bool(RETIRED_REASON_RE.search(text)), "PREF-RETIRE-REASON",
             f"{path.name} retired 退役原因在")

    stem = path.stem  # pref-001-xxx
    need(stem.split("-", 2)[1] in text or stem in text, "PREF-ID",
         f"{path.name} 文件名 id 呼应文内")
    return findings


def scan(repo: Path) -> tuple[list[Path], list[tuple[bool, str, str]]]:
    pdir = repo / ".aurora" / "preferences"
    if not pdir.is_dir():
        raise FileNotFoundError(f"偏好目录不存在：{pdir}")
    files = sorted(pdir.glob(PREF_GLOB))
    all_findings: list[tuple[bool, str, str]] = []
    for f in files:
        all_findings.extend(check_one(f))
    return files, all_findings


def selftest() -> int:
    """自证有牙：六种变异都必须判红。"""
    base = (
        "# pref-00x 候选\n\n"
        "- 状态：`candidate`\n"
        "- 来源航次：61204PA（some-fanbu-p1）\n"
        "- 用户原话要点：「以后都这样」\n"
        "- 适用面：反哺研判卡归属分档\n"
        "- 出现次数：2 轮\n"
    )
    variants = {
        "空正文": "",
        "缺状态": base.replace("- 状态：`candidate`\n", ""),
        "状态非法": base.replace("candidate", "draft"),
        "promoted 缺落点": base.replace("candidate", "promoted"),
        "retired 缺原因": base.replace("candidate", "retired"),
        "缺原话": base.replace("- 用户原话要点：「以后都这样」\n", ""),
    }
    all_red = True
    for name, text in variants.items():
        f = Path(f".selftest-{name}.md")
        f.write_text(text, encoding="utf-8")
        try:
            res = check_one(f)
        finally:
            f.unlink(missing_ok=True)
        red = any(not ok for ok, _, _ in res)
        print("  %-18s → %s" % (name, "红 ✅" if red else "❌ 没红（闸失效）"))
        all_red = all_red and red
    print("SELFTEST: %s" % ("PASS 六种变异都能红" if all_red else "FAIL 有变异没拦住"))
    return 0 if all_red else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", help="仓根（缺省按脚本位置向上推导）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        return selftest()

    repo = find_repo(a.repo)
    try:
        files, findings = scan(repo)
    except FileNotFoundError as e:
        print("⛔ %s ⇒ 本闸没判，⛔ 不是通过" % e)
        return 2
    except OSError as e:
        print("⛔ 读取失败：%s ⇒ 本闸没判" % e)
        return 2

    hard = [m for ok, _, m in findings if not ok]
    if a.json:
        print(json.dumps({"ok": not hard, "preferences": len(files),
                          "checks": len(findings), "failures": hard}, ensure_ascii=False))
    else:
        print("CHECK-PREF: 偏好候选清单｜%d 条 / 共 %d 条判定 / 红 %d 条"
              % (len(files), len(findings), len(hard)))
        for ok, tag, msg in findings:
            print("  %s %-16s %s" % ("✅" if ok else "⛔", tag, msg))
        print("VERDICT: %s（只判『账格式齐/状态合法/升格退役有落点原因』，⛔ 不等于偏好口径对）"
              % ("OK" if not hard else "FAIL"))
    return 1 if hard else 0


if __name__ == "__main__":
    sys.exit(main())
