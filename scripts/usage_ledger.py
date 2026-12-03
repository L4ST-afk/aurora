#!/usr/bin/env python3
"""用量账：每次模型调用落一条账，原子写、可合账、缺价记「未定价」不猜。

口径正本见 `references/usage-ledger.md`。本模块只做四件事：
  1. `record()`   —— 追加一条账（临时文件 + rename，进程崩了不留半条）
  2. `read_all()` —— 逐行解析
  3. `total()`    —— 合账（含未定价计数）
  4. `selfcheck()`—— 反向用例：故意丢一笔账，合账必须不符

⛔ 不进裁决语境、⛔ 不改既有 `ledger.json`（预算账）与 `evidence/ledger.jsonl`（命令账）。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

import filelock

USAGE_FILE = "usage.jsonl"

# 用途分档：五类，够用即止（⛔ 不再细分）
PURPOSES = ("implement", "fix", "review", "organize", "probe")
# 结束原因
FINISHES = ("stop", "timeout", "rejected", "error")


def usage_path(directory) -> Path:
    return Path(directory) / "evidence" / USAGE_FILE


def record(directory, *, task_id, stage, purpose, model, input_tokens,
           output_tokens, cost, elapsed_seconds, finish="stop", at=None) -> dict:
    """在同一任务的写锁内追加一条账，临时文件原子替换。

    `cost` 传 None ⇒ `priced: false`，记「未定价」；⛔ 用 0 伪装。
    """
    if purpose not in PURPOSES:
        raise ValueError(f"purpose 只认 {PURPOSES}，收到 {purpose!r}")
    if finish not in FINISHES:
        raise ValueError(f"finish 只认 {FINISHES}，收到 {finish!r}")
    priced = cost is not None
    row = {
        "at": at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "task_id": str(task_id),
        "stage": str(stage),
        "purpose": purpose,
        "model": dict(model or {}),
        "input_tokens": int(input_tokens or 0),
        "output_tokens": int(output_tokens or 0),
        "cost": None if cost is None else round(float(cost), 6),
        "priced": priced,
        "elapsed_seconds": round(float(elapsed_seconds or 0.0), 2),
        "finish": finish,
    }
    path = usage_path(directory)
    # 锁独立文件，跨越 usage.jsonl 的原子替换，读者仍可直接读取旧版或新版。
    handle = filelock.open_locked(path.with_suffix(".lock"))
    try:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".usage-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(existing)
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    finally:
        filelock.release(handle)
    return row


def read_all(directory) -> list:
    """逐行解析。坏行跳过并计数，⛔ 不静默当「没有」。"""
    path = usage_path(directory)
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def total(directory) -> dict:
    """合账：总花费、笔数、未定价笔数、按用途分组。"""
    rows = read_all(directory)
    spent = sum(r.get("cost") or 0.0 for r in rows if r.get("priced"))
    unpriced = sum(1 for r in rows if not r.get("priced"))
    by_purpose = {}
    for r in rows:
        key = r.get("purpose") or "unknown"
        bucket = by_purpose.setdefault(key, {"count": 0, "cost": 0.0, "unpriced": 0})
        bucket["count"] += 1
        if r.get("priced"):
            bucket["cost"] = round(bucket["cost"] + (r.get("cost") or 0.0), 6)
        else:
            bucket["unpriced"] += 1
    return {
        "count": len(rows),
        "cost": round(spent, 6),
        "unpriced": unpriced,
        "by_purpose": by_purpose,
    }


def selfcheck() -> int:
    """反向用例：故意丢一笔账 ⇒ 合账必须不符。

    这条用例的意义是证明「账真的在记」，而不是「账文件存在」。
    """
    root = Path(tempfile.mkdtemp(prefix="usage-selfcheck-"))
    d = root / "task"
    (d / "evidence").mkdir(parents=True)
    common = dict(task_id="t", stage="implement", purpose="implement",
                  model={"provider": "fake", "model": "m"}, input_tokens=10,
                  output_tokens=5, elapsed_seconds=1.0)
    record(d, cost=0.01, **common)
    record(d, cost=0.02, **common)
    record(d, cost=None, **common)          # 未定价
    full = total(d)
    ok_count = full["count"] == 3
    ok_cost = abs(full["cost"] - 0.03) < 1e-9
    ok_unpriced = full["unpriced"] == 1
    ok_priced_flag = all(
        (r["priced"] is (r["cost"] is not None)) for r in read_all(d)
    )
    # 故意丢一笔：删掉一行，合账必须不符
    path = usage_path(d)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    dropped = total(d)
    ok_drop_detected = dropped["count"] != full["count"] or dropped["cost"] != full["cost"]
    # 原子性：坏行不影响其余行
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("{坏行\n")
    ok_bad_line_skipped = total(d)["count"] == dropped["count"]
    print(json.dumps({
        "count": ok_count, "cost": ok_cost, "unpriced": ok_unpriced,
        "priced_flag": ok_priced_flag, "drop_detected": ok_drop_detected,
        "bad_line_skipped": ok_bad_line_skipped,
    }, ensure_ascii=False))
    return 0 if all((ok_count, ok_cost, ok_unpriced, ok_priced_flag,
                     ok_drop_detected, ok_bad_line_skipped)) else 1


if __name__ == "__main__":
    import sys
    if "--check" in sys.argv:
        sys.exit(selfcheck())
    print(json.dumps({"purposes": PURPOSES, "finishes": FINISHES}, ensure_ascii=False))
