#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""判据索引生成器（1.30.6）。

为什么有它：判据原来散在三处（SKILL.md 的执行规则、references 各卷、脚本里的断言），
体量闸只数行数，数不出「这条判据有没有对应回归」。于是出现同一句话在代码里改了、
正文里还写着旧说法的漂移。本件把判据变成数据：一条一个文件，索引由本件单向生成。

规矩（⛔ 都是硬拒，不警告了事）：
  1. 文件名＝文件里 `# id` 那个 id；重名即拒。
  2. 每条都要 `> ` 一句话与 `> kind:`（gate／notice／rule）三样里的后两样。
  3. `kind: gate` 必须给 `> proof: <自检用例名>`，且那个名字要真出现在 scripts/selftest.py 里。
     ——没有一次真拒过的样本，就只能叫提醒（notice），⛔ 不许自称闸。
  4. 索引与 judgments/ 不同步即拒（`--check`）。

用法：
  python3 scripts/gen_index.py           重写 references/judgments.md
  python3 scripts/gen_index.py --check   只核对，不同步就 exit 1（自检与 CI 用这个）
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
JUDGMENTS = ROOT / "judgments"
INDEX = ROOT / "references" / "judgments.md"
SELFTEST = HERE / "selftest.py"

KIND_CN = {"gate": "闸门", "notice": "提醒", "rule": "规矩"}
KIND_ORDER = ("闸门", "提醒", "规矩")


def parse_judgment(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    ident = None
    summary = None
    kind = None
    proof = None
    for raw in lines:
        line = raw.strip()
        if ident is None and line.startswith("# "):
            ident = line[2:].strip()
            continue
        if not line.startswith(">"):
            continue
        body = line[1:].strip()
        if body.startswith("kind:"):
            kind = body.split(":", 1)[1].strip()
        elif body.startswith("proof:"):
            proof = body.split(":", 1)[1].strip()
        elif body and summary is None:
            summary = body
    return {"file": path, "id": ident, "summary": summary, "kind": kind, "proof": proof}


def collect() -> tuple[list[dict], list[str]]:
    errors: list[str] = []
    if not JUDGMENTS.exists():
        return [], ["没有 judgments/ 目录"]
    items = []
    seen: dict[str, Path] = {}
    for path in sorted(JUDGMENTS.glob("*.md")):
        item = parse_judgment(path)
        if not item["id"]:
            errors.append("{}：缺 `# id` 标题".format(path.name))
            continue
        if item["id"] != path.stem:
            errors.append("{}：文件名与 id「{}」不一致（⛔ 两处各写一份必漂）".format(path.name, item["id"]))
        if item["id"] in seen:
            errors.append("id「{}」重名：{} 与 {}".format(item["id"], seen[item["id"]].name, path.name))
        seen[item["id"]] = path
        if not item["summary"]:
            errors.append("{}：缺 `> 一句话`".format(path.name))
        if item["kind"] not in KIND_CN:
            errors.append("{}：`kind:` 必须是 gate／notice／rule，现在是 {!r}".format(path.name, item["kind"]))
        if item["kind"] == "gate":
            if not item["proof"]:
                errors.append("{}：闸门没有 `proof:`——没有真拒过的样本就只能叫提醒".format(path.name))
            elif SELFTEST.exists() and item["proof"] not in SELFTEST.read_text(encoding="utf-8"):
                errors.append("{}：proof「{}」在 selftest.py 里找不到（点名了不存在的用例）".format(
                    path.name, item["proof"]))
        if item["kind"] in {"notice", "rule"} and item["proof"]:
            if SELFTEST.exists() and item["proof"] not in SELFTEST.read_text(encoding="utf-8"):
                errors.append("{}：proof「{}」在 selftest.py 里找不到".format(path.name, item["proof"]))
        items.append(item)
    return items, errors


def render(items: list[dict]) -> str:
    counts = {cn: sum(1 for item in items if KIND_CN.get(item["kind"]) == cn) for cn in KIND_ORDER}
    head = [
        "# 判据总表（自动生成 · ⛔ 手改即红）",
        "",
        "> 由 `scripts/gen_index.py` 从 `judgments/` 生成。改判据只改那一个文件，再跑一次生成器；",
        "> 自检里有一条 `--check`，索引与 judgments/ 不同步就红。⛔ 手改这张表＝两处各写一份必漂。",
        "",
        "共 {} 条：{} 条闸门（真拒过的）／{} 条提醒（只说不动裁决）／{} 条规矩。".format(
            len(items), counts["闸门"], counts["提醒"], counts["规矩"]),
        "",
        "| 判据 | 一句话 | 类型 | 证（自检用例） |",
        "|---|---|---|---|",
    ]
    rows = []
    for kind_cn in KIND_ORDER:
        for item in items:
            if KIND_CN.get(item["kind"]) != kind_cn:
                continue
            proof = item["proof"] or "—"
            rows.append("| [{}](../judgments/{}.md) | {} | {} | {} |".format(
                item["id"], item["id"], item["summary"], kind_cn, proof))
    return "\n".join(head + rows) + "\n"


def main(argv: list[str]) -> int:
    items, errors = collect()
    if errors:
        for err in errors:
            print("ERROR " + err)
        return 1
    text = render(items)
    if "--check" in argv:
        current = INDEX.read_text(encoding="utf-8") if INDEX.exists() else ""
        if current != text:
            print("ERROR references/judgments.md 与 judgments/ 不同步：跑 python3 scripts/gen_index.py")
            return 1
        print("OK 判据索引同步（{} 条）".format(len(items)))
        return 0
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(text, encoding="utf-8")
    print("WROTE references/judgments.md（{} 条）".format(len(items)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
