#!/usr/bin/env python3
"""天明渡并行调度器（甲方案 2026-11-23）。

只做三件事：挑卡、按并发数起子进程、汇总结果。
⛔ 不产生任何裁决：ready 仍由 aurora.py 的固定代码路径给出；本文件只读 state 汇总。
⛔ 不碰 commit：并行只到 ready_to_commit，提交仍逐卡人工。

用法：
  python3 scripts/aurora_parallel.py --repo . --jobs 2
  python3 scripts/aurora_parallel.py --repo . --jobs 2 --budget 3.0
  python3 scripts/aurora_parallel.py --repo . --jobs 2 --tasks a,b
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
AURORA = HERE / "aurora.py"
MAX_JOBS = 4
PRINT_LOCK = threading.Lock()


def load_store(repo):
    path = repo / ".aurora" / "tasks.json"
    if not path.exists():
        raise FileNotFoundError(f"task file not found: {path}")
    tasks = json.loads(path.read_text(encoding="utf-8")).get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("task file must contain a tasks list")
    return tasks


def state_of(repo, task_id):
    path = repo / ".aurora" / "tasks" / task_id / "task.json"
    if not path.exists():
        return "pending"
    return json.loads(path.read_text(encoding="utf-8")).get("state", "pending")


def emit(line):
    with PRINT_LOCK:
        print(line, flush=True)


def worker(repo, task, group_locks, results):
    group = task.get("resource_group")
    started = time.time()
    lock = group_locks.get(group) if group else None
    if lock is not None:
        emit(f"[{task['id']}] waiting on resource_group={group}")
        lock.acquire()
    try:
        proc = subprocess.Popen(
            [sys.executable, str(AURORA), "--repo", str(repo), "run", "--task", task["id"], "--cost", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        for line in proc.stdout:
            emit(f"[{task['id']}] {line.rstrip()}")
        code = proc.wait()
    finally:
        if lock is not None:
            lock.release()
    results[task["id"]] = {"exit": code, "elapsed": round(time.time() - started, 1)}
    return code


def main():
    parser = argparse.ArgumentParser(description="Aurora parallel dispatcher (pending tasks only)")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--budget", type=float, default=None,
                        help="本次总预算上限；只做『上限之和』预检，不是真实计量")
    parser.add_argument("--tasks", default=None, help="逗号分隔的 task id，缺省=全部 pending")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    jobs = max(1, min(int(args.jobs), MAX_JOBS))
    try:
        tasks = load_store(repo)
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.tasks:
        wanted = [item.strip() for item in args.tasks.split(",") if item.strip()]
        unknown = [item for item in wanted if item not in {t["id"] for t in tasks}]
        if unknown:
            print("unknown task: " + ", ".join(unknown), file=sys.stderr)
            return 2
        candidates = [t for t in tasks if t["id"] in wanted]
    else:
        candidates = list(tasks)

    selected, skipped = [], []
    for task in candidates:
        state = state_of(repo, task["id"])
        if state == "pending":
            selected.append(task)
        else:
            skipped.append((task["id"], state))

    for task_id, state in skipped:
        emit(f"[{task_id}] skip: state={state}（只有 pending 可进 run）")

    if not selected:
        emit("nothing to run")
        return 0

    if args.budget is not None:
        ceiling_sum = sum(float(t.get("cost_ceiling", 0)) for t in selected)
        if ceiling_sum > args.budget:
            emit(
                f"budget_refused: 所选 {len(selected)} 卡的 cost_ceiling 之和 {ceiling_sum} "
                f"超过总预算 {args.budget}；请减卡或提预算（本件只做上限预检，不做真实计量）"
            )
            return 3

    emit(f"dispatch: {len(selected)} task(s), jobs={jobs}"
         + (f", budget={args.budget}" if args.budget is not None else ""))

    group_locks = {}
    for task in selected:
        group = task.get("resource_group")
        if group and group not in group_locks:
            group_locks[group] = threading.Lock()

    results = {}
    started = time.time()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        list(pool.map(lambda t: worker(repo, t, group_locks, results), selected))

    emit("")
    emit("summary")
    for task in selected:
        info = results.get(task["id"], {})
        state = state_of(repo, task["id"])
        emit(f"  {task['id']}: exit={info.get('exit')} state={state} elapsed={info.get('elapsed')}s")
    ready = sum(1 for t in selected if state_of(repo, t["id"]) == "ready_to_commit")
    emit(f"  ready_to_commit {ready}/{len(selected)}，总耗时 {round(time.time() - started, 1)}s")
    emit("  ⛔ commit 未执行：逐卡人工确认后跑 aurora.py commit")
    return 0 if ready == len(selected) else 1


if __name__ == "__main__":
    sys.exit(main())
