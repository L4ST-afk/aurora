#!/usr/bin/env python3
"""段级并行跑自检（2026-12-02，第四层）。

为什么不改 selftest.py 内部：`total`/`passed` 是 `main()` 局部变量（798/741 处引用），
段函数化成本极高。这里用**子进程 + 段锁**：每段一个独立进程，各建自己的临时世界。

安全前提（已实测）：
  · `host`／`review` 两段**零处写 SKILL_ROOT**（只读）⇒ 可并行
  · `aurora` 段写 `judgments.md` 与 `zz-selftest-*` ⇒ 它拿全局锁，独占
  · 段锁由 `selftest._segment_lock_path()` 决定：单段且不写 SKILL_ROOT ⇒ 段锁

用法：
    python3 selftest_parallel.py                 # 并行跑可并行的段，串行跑 aurora
    python3 selftest_parallel.py --jobs 2        # 并发度
    python3 selftest_parallel.py --dry           # 只打印计划

退出码：全绿 0；有红 1；有段不可用／异常 3（⛔ 不把「没跑成」记成绿）。
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SELFTEST = HERE / "selftest.py"

# 独占段（写 SKILL_ROOT，必须串行）
EXCLUSIVE = ("aurora",)
# 可并行段（只读）
DEFAULT_PARALLEL = ("host", "review", "crew", "capacity", "parallel", "view", "gate", "usage", "patrol", "docs")


def run_segment(seg: str, timeout: int = 1800) -> dict:
    """跑一段，返回 {seg, rc, seconds, summary, fails}。"""
    t0 = time.time()
    try:
        proc = subprocess.run(
            [sys.executable, str(SELFTEST), "--only", seg],
            capture_output=True, text=True, timeout=timeout, cwd=str(HERE.parent.parent))
    except subprocess.TimeoutExpired:
        return {"seg": seg, "rc": 3, "seconds": round(time.time() - t0, 1),
                "summary": None, "fails": ["timeout"], "error": "timeout"}
    out = proc.stdout or ""
    summary = None
    for line in out.splitlines():
        if line.startswith("SUMMARY "):
            summary = line.strip()
    fails = [l.strip() for l in out.splitlines() if l.startswith("FAIL ")]
    return {"seg": seg, "rc": proc.returncode, "seconds": round(time.time() - t0, 1),
            "summary": summary, "fails": fails,
            "error": (proc.stderr or "").strip()[:200] if proc.returncode == 3 else None}


def main() -> int:
    ap = argparse.ArgumentParser(description="段级并行跑自检")
    ap.add_argument("--jobs", type=int, default=3, help="并发度（默认 3）")
    ap.add_argument("--dry", action="store_true", help="只打印计划")
    ap.add_argument("--segments", default="", help="逗号分隔，覆盖默认段集")
    args = ap.parse_args()

    parallel = tuple(s.strip() for s in args.segments.split(",") if s.strip()) or DEFAULT_PARALLEL
    print("计划：")
    print(f"  独占（串行）：{'、'.join(EXCLUSIVE)}")
    print(f"  并行（{args.jobs} 路）：{'、'.join(parallel)}")
    if args.dry:
        return 0

    t0 = time.time()
    results = []
    # 先并行跑只读段
    with futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as ex:
        for r in ex.map(run_segment, parallel):
            results.append(r)
            print(f"  [{r['seg']:10}] rc={r['rc']} {r['seconds']:6.1f}s {r['summary'] or ''}")
    # 再串行跑独占段
    for seg in EXCLUSIVE:
        r = run_segment(seg)
        results.append(r)
        print(f"  [{r['seg']:10}] rc={r['rc']} {r['seconds']:6.1f}s {r['summary'] or ''}（独占）")

    wall = round(time.time() - t0, 1)
    bad = [r for r in results if r["rc"] != 0]
    print()
    print(f"并行总墙钟：{wall}s")
    print(f"段数：{len(results)}，非零退出：{len(bad)}")
    for r in bad:
        print(f"  ✗ {r['seg']} rc={r['rc']} {r.get('error') or ''}")
        for f in r["fails"][:3]:
            print(f"      {f}")
    if bad:
        return 1 if all(r["rc"] == 1 for r in bad) else 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
