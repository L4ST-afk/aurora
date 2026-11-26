#!/usr/bin/env python3
"""船长：几何对账闸的「能不能说不」验证（seat-parity）。

## 为什么需要它

2026-11-25 复盘 `geo-parity-p0` 时发现：那张卡的两条 review_commands 是**关键字 grep**——
检查 `check-shape-parity.py` 里有没有 `G1c`、`G9`、`G10` 这些字符串。它能返回 fail，
但它判的是「文件里有没有这几个字」，不是「这几条判据真的会响」。

这正是 `references/首航问话.md` 第 28 行要防的形态的变种：恒 0 的船长是「永远说 pass」，
grep 船长是「说的不是那件事」。两者都让闸变装饰，后者更隐蔽——它有 fail 路径，看起来像在验。

## 这个船长判什么

拿**已知答案的夹具**跑被测闸，验证它在该红的时候红、该绿的时候绿：

1. `parity-ok.pptx`（adj=2083，正确）⇒ 必须 rc=0
2. `parity-fixture.pptx`（adj=2500，圆角偏大 1.20×）⇒ 必须 rc=1
3. `wrong-canvas.pptx`（画布尺寸不对）⇒ 必须 rc=2（输入错，子码 2b）

三条里任何一条不符，说明闸的判据坏了或退出码语义混了 ⇒ fail。

⛔ 本件不验「闸覆盖了所有该覆盖的」——那要人判。它只验「闸还活着」。
⛔ 本件不读卡、不改文件。它只跑命令、看退出码。

## 用法

    python3 scripts/review-parity.py --repo <仓库根> --reviewer-id seat-parity

末行输出 `{"reviewer_id": "...", "verdict": "pass|fail|abstain"}`。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

# 夹具路径：优先用仓内，回落 /tmp（首航现场生成的那批）
FIXTURES = {
    "ok": ("parity-ok.pptx", 0, "正确 adj=2083，应绿"),
    "radius": ("parity-fixture.pptx", 1, "adj=2500 圆角偏大，应红"),
    "canvas": ("wrong-canvas.pptx", 2, "画布尺寸不对，应报输入错"),
}


def find_fixture(repo: Path, name: str) -> Path | None:
    for base in (repo / ".aurora" / "fixtures", Path("/tmp")):
        candidate = base / name
        if candidate.exists():
            return candidate
    return None


def run_gate(python: str, gate: Path, fixture: Path, declarations: Path | None) -> tuple[int, str]:
    cmd = [python, str(gate), str(fixture)]
    if declarations and declarations.exists():
        cmd += ["--declarations", str(declarations)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        return -1, "闸超时（120s）"


def main() -> int:
    ap = argparse.ArgumentParser(description="几何对账闸的「能不能说不」验证")
    ap.add_argument("--repo", default=".", help="仓库根")
    ap.add_argument("--reviewer-id", default="seat-parity")
    ap.add_argument("--gate", default=None, help="被测闸路径（默认按仓内约定推）")
    ap.add_argument("--python", default=None, help="跑闸的 python（默认仓内 .venv）")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    skill = repo / "skills" / "来雪亭Lesciotia"

    gate = Path(args.gate) if args.gate else skill / "scripts" / "check-shape-parity.py"
    python = args.python or str(skill / ".venv" / "bin" / "python")
    declarations = skill / "references" / "geometry-exits.md"

    def verdict(v: str, reason: str, detail: dict | None = None) -> int:
        payload = {"reviewer_id": args.reviewer_id, "verdict": v, "reason": reason}
        if detail:
            payload["detail"] = detail
        print(json.dumps(payload, ensure_ascii=False))
        return 0 if v == "pass" else 1

    # 前置：闸和 python 得在，否则是环境问题（abstain，不是 fail）
    if not Path(python).exists():
        return verdict("abstain", f"找不到 python：{python}")
    if not gate.exists():
        return verdict("abstain", f"找不到被测闸：{gate}")

    results = {}
    problems = []
    for key, (fname, expect_rc, why) in FIXTURES.items():
        fixture = find_fixture(repo, fname)
        if fixture is None:
            problems.append(f"{key}: 夹具 {fname} 不存在（无法验证「{why}」）")
            results[key] = {"fixture": None, "expected": expect_rc, "actual": None}
            continue
        rc, out = run_gate(python, gate, fixture, declarations)
        results[key] = {
            "fixture": str(fixture),
            "expected": expect_rc,
            "actual": rc,
            "tail": out.strip().splitlines()[-1] if out.strip() else "",
        }
        if rc != expect_rc:
            problems.append(f"{key}: 期望 rc={expect_rc}（{why}），实际 rc={rc}")

    if problems:
        return verdict("fail", "；".join(problems), results)
    return verdict("pass", "三态全符：该绿的绿、该红的红、输入错报 2", results)


if __name__ == "__main__":
    sys.exit(main())
