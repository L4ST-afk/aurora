#!/usr/bin/env python3
"""无证渔获存档器（quarantine）——无证捕捞的产物不删，存起来并给一句质量评估。

术语（2026-11-28 用户令）：超出任务范围的生成产物叫「无证渔获」，产生并拦下这些
改动的行为叫「无证捕捞」。名字轻松，边界不松：无证渔获仍不直接进提交；但它可能
对用户有意外价值，所以待签字时必须点名质量亮点与查看路径。

**两类渔获（2026-12-05 用户令）**：
- a·越界海产＝干超了范围（allowed_paths 外／碰 protected 与禁忌）⇒ 本器存档，裁决照旧。
- b·超期鱼鲞＝干得对但放久了，底座已往前走 ⇒ ⛔ 不归本器管：捡成品逐件验货后拷进正本，
  针对旧底座的改动重做不搬 diff，原卡记 cancelled。判据与现场见 references/card-fields.md §渔获。
  ⛔ 别把 b 类塞进 quarantine——存档解决的是「超范围」，不是「过期」。

为什么要有它（2026-11-28 用户令）：
「对于你觉得超出修改范围、应该拦下的内容，有一个存档（不要全部自动删除），
然后提醒用户有个违规修改，但是质量如何如何，达到了什么什么效果（简述），需要查看吗？」

现场（航次 61127LD / github-zojuta-lite-refit-p1）：水手改了
`.github/workflows/check.yml`——那是 `protected_paths`，且 `forbidden` 第一条明写
「不往籁加运行层代码（闸门实现、自检脚本…）」。宿主核后回退了这个改动。

**但那个改动本身写得不错**：把硬编码的 `114` 改成从 README 现读 + 基线下限，
解开了「加判据必须改 protected 文件」的死结。回退掉等于把一个好想法扔了。

判据：**违规 ≠ 无价值。** 拦下是裁决，存档是留证。两件事分开做：
  - 裁决照旧（不签、不提交、不进 worktree）
  - 但把被拦的内容存进 `evidence/quarantine/`，附一份「它做了什么、质量如何、有什么风险」

⛔ 不自动删除：删了就没有第二次判断的机会。
⛔ 不自动采纳：存档不是放行，回执里仍记 violations。

用法（引擎内部调用，也可手工）：
    python3 quarantine.py --task-dir <evidence 所在目录> --path <被拦文件> \
        --repo <该文件所在仓> --reason protected_path [--note "为什么值得一看"]
"""
import argparse
import difflib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

QUARANTINE_DIR = "quarantine"


def _git(repo, *args):
    try:
        r = subprocess.run(["git", "-C", str(repo), *args],
                           capture_output=True, text=True, timeout=60)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _diff_of(repo, rel_path):
    """取该文件相对 HEAD 的 diff（含未跟踪文件）。"""
    d = _git(repo, "diff", "HEAD", "--", rel_path)
    if d.strip():
        return d
    # 未跟踪：拿全文当「新增」
    full = Path(repo) / rel_path
    if full.is_file():
        try:
            body = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        lines = body.splitlines()
        return "\n".join(difflib.unified_diff([], lines, fromfile="/dev/null",
                                              tofile=f"b/{rel_path}", lineterm=""))
    return ""


def _quality(diff_text, rel_path):
    """给一句**可核对**的质量评估，⛔ 不空夸。

    只报能数出来的东西：增删行数、有没有注释、有没有测试、有没有硬编码。
    这些是读 diff 就能验的，不是「我觉得不错」。
    """
    added = [l[1:] for l in diff_text.splitlines() if l.startswith("+") and not l.startswith("+++")]
    removed = [l[1:] for l in diff_text.splitlines() if l.startswith("-") and not l.startswith("---")]
    body = "\n".join(added)

    facts = {
        "added_lines": len(added),
        "removed_lines": len(removed),
        "has_comment": any(l.strip().startswith("#") or "//" in l for l in added),
        "has_test": any("test" in l.lower() or "assert" in l.lower() for l in added),
        "has_hardcoded_number": any(
            c.isdigit() for l in added for c in l
        ) and any("=" in l and any(ch.isdigit() for ch in l) for l in added),
    }

    # 效果：从 diff 里找「从什么变成什么」的线索
    effects = []
    if removed and added:
        effects.append(f"改写 {len(removed)} 行、新增 {len(added)} 行")
    elif added:
        effects.append(f"新增 {len(added)} 行")

    # 质量信号（每条都能在 diff 里指出来）
    good, risk = [], []
    if facts["has_comment"]:
        good.append("带注释说明理由")
    if "FLOOR" in body or "floor" in body.lower():
        good.append("引入下限常量而非硬编码相等")
    if "re.findall" in body or "re.search" in body:
        good.append("用正则现读而非字面匹配")
    if "sys.exit(1)" in body or "bad.append" in body:
        good.append("保留了失败退出路径")
    if facts["removed_lines"] > facts["added_lines"] * 2:
        risk.append("删多于增，可能删掉了既有校验")
    if "except" in body and "pass" in body:
        risk.append("有 except…pass，可能吞掉错误")

    return {
        "facts": facts,
        "effects": effects,
        "good": good,
        "risk": risk,
        "one_line": _one_line(rel_path, effects, good, risk),
    }


def _one_line(rel_path, effects, good, risk):
    name = os.path.basename(rel_path)
    bits = []
    if effects:
        bits.append(effects[0])
    if good:
        bits.append("亮点：" + "、".join(good[:2]))
    if risk:
        bits.append("风险：" + "、".join(risk[:2]))
    return f"{name}——" + ("；".join(bits) if bits else "无显著特征")


def quarantine(evidence_dir, repo, rel_path, reason, note=None, kind="a"):
    """把一个被拦的改动存进 evidence/quarantine/，返回存档记录。

    kind（2026-12-05 用户令）：`a`＝越界海产（超范围，本器的本职）；
    `b`＝超期鱼鲞（干得对但底座已往前走，捡成品重做过程——登记进来只为让 GUI 看得见，
    ⛔ b 类不因此放行，处置走 card-fields.md §渔获 的「捡成品、重做过程」）。
    默认 `a`，既有调用零改动。
    ⛔ 只读源文件、不删源文件：删不删由人决定（回执里给 restore 命令）。
    """
    if kind not in ("a", "b"):
        raise ValueError("kind 只许 a（越界海产）／b（超期鱼鲞）")
    evidence_dir = Path(evidence_dir)
    repo = Path(repo)
    qdir = evidence_dir / QUARANTINE_DIR
    qdir.mkdir(parents=True, exist_ok=True)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe = str(rel_path).replace("/", "__").replace("\\", "__")
    dest = qdir / f"{stamp}__{safe}"

    src = repo / rel_path
    copied = False
    if src.is_file():
        shutil.copy2(src, dest)
        copied = True
    elif src.is_dir():
        shutil.copytree(src, dest)
        copied = True

    diff_text = _diff_of(repo, rel_path)
    diff_file = qdir / f"{stamp}__{safe}.diff"
    if diff_text:
        diff_file.write_text(diff_text, encoding="utf-8")

    record = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "label": "无证渔获",
        "kind": kind,
        "kind_label": "越界海产" if kind == "a" else "超期鱼鲞",
        "behavior": "无证捕捞",
        "disposition": ("已存档，未放行；待用户查看后决定是否采纳" if kind == "a"
                        else "已登记，未放行；处置＝捡成品、重做过程（见 card-fields.md §渔获）"),
        "repo": str(repo),
        "path": str(rel_path),
        "reason": reason,
        "note": note,
        "copied": copied,
        "archive": str(dest) if copied else None,
        "diff": str(diff_file) if diff_text else None,
        "quality": _quality(diff_text, rel_path),
        "restore": (f"cp -R '{dest}' '{src}'" if copied else None),
    }

    manifest = qdir / "manifest.jsonl"
    with open(manifest, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")

    return record


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task-dir", required=True, help="卡的 evidence 目录")
    ap.add_argument("--repo", required=True, help="被拦文件所在的 git 仓")
    ap.add_argument("--path", required=True, help="被拦的相对路径")
    ap.add_argument("--reason", default="protected_path")
    ap.add_argument("--note", default=None)
    ap.add_argument("--kind", default="a", choices=("a", "b"),
                    help="a=越界海产（超范围）；b=超期鱼鲞（底座已变，捡成品重做）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    rec = quarantine(args.task_dir, args.repo, args.path, args.reason, args.note, kind=args.kind)
    if args.json:
        print(json.dumps(rec, ensure_ascii=False, indent=2))
    else:
        print(f"无证渔获已存档：{rec['archive'] or '（源文件不存在，仅记 diff）'}")
        print(f"无证捕捞未放行；质量／可能的惊喜：{rec['quality']['one_line']}")
        if rec["restore"]:
            print(f"恢复：{rec['restore']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
