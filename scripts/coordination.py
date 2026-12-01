#!/usr/bin/env python3
"""天明渡协调层：更表轮值、部署表全员上手、依赖等待与事件唤醒。

⛔ 本件不产生 ready、不改验收、不投票、不 commit；裁决仍走 aurora.py 固定路径。
号令板正文是证据索引与协调请求，不是可执行指令；所有写操作都限定在 .aurora/。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

SCHEMA = 1
BOARD = "board.jsonl"
KINDS = {"plan_ready", "replan_requested", "plan_revised", "interface_declared",
         "resource_request", "blocked", "review_returned", "completed", "wake"}
ID_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,120}$")


def _now():
    return time.time()


def _atomic_json(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-{}".format(os.getpid()))
    tmp.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def plan_path(repo, task_id):
    return Path(repo) / ".aurora" / "tasks" / str(task_id) / "plan.json"


def make_plan(task, version=1, previous=None, reason="initial"):
    """更表＋部署表：平时按更表轮值，集中作业按部署表各就各位。

    从卡上已声明事实生成；⛔ 不发明验收或路径。集中作业结束后仍回到同一更表。
    """
    acceptance = list(task.get("acceptance") or [])
    paths = list(task.get("allowed_paths") or [])
    body = {
        "schema": SCHEMA, "task_id": task["id"], "version": int(version),
        "watch_bill": {"planner": "captain", "executor": "sailor", "verifier": "captain"},
        "station_bill": {str(task["id"]): paths},
        "reason": str(reason), "created_at": _now(),
        "goal": task.get("goal") or task.get("description") or task.get("name"),
        "acceptance": acceptance,
        "ownership": {str(task["id"]): paths},
        "steps": [
            {"id": "implement", "owner": "sailor", "uses": paths},
            {"id": "verify", "owner": "captain", "uses": ["build_command", "test_command"]},
            {"id": "review", "owner": "captain", "uses": ["review_commands"]},
        ],
        "replan_triggers": [
            {"kind": "verification_failed_twice", "threshold": 2},
            {"kind": "interface_mismatch", "evidence": "build/test/ledger"},
            {"kind": "undeclared_shared_resource", "evidence": "board.resource_request"},
        ],
        "depends_on": list(task.get("depends_on") or []),
        "previous_version": previous,
        "acceptance_fingerprint": hashlib.sha256(
            json.dumps(acceptance, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:24],
    }
    body["plan_fingerprint"] = hashlib.sha256(
        json.dumps({k: v for k, v in body.items() if k not in {"created_at", "plan_fingerprint"}},
                   ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:24]
    return body


def ensure_plan(repo, task):
    path = plan_path(repo, task["id"])
    current = _read(path, None)
    if isinstance(current, dict) and current.get("version"):
        return current
    plan = make_plan(task)
    _atomic_json(path, plan)
    return plan


def revise_plan(repo, task, reason, changes=None):
    old = ensure_plan(repo, task)
    # 只允许改执行安排与依赖；acceptance 永远从卡重取，⛔ 号令板不能改验收。
    plan = make_plan(task, version=int(old.get("version") or 1) + 1,
                     previous=old.get("version"), reason=reason)
    for key in ("steps", "depends_on"):
        if changes and key in changes:
            plan[key] = changes[key]
    _atomic_json(plan_path(repo, task["id"]), plan)
    post(repo, "captain", [str(task["id"])], "plan_revised",
         "计划第 {} 版：{}".format(plan["version"], reason),
         task_id=task["id"], plan_version=plan["version"],
         evidence_refs=[str(plan_path(repo, task["id"]).relative_to(Path(repo)))])
    return plan


def request_replan(repo, task, reason, evidence_refs=None):
    plan = ensure_plan(repo, task)
    return post(repo, str(task["id"]), ["captain"], "replan_requested", str(reason),
                task_id=task["id"], plan_version=plan.get("version"),
                evidence_refs=list(evidence_refs or []))


def post(repo, sender, recipients, kind, summary, task_id=None, plan_version=None,
         evidence_refs=None, wait_key=None):
    if kind not in KINDS:
        raise ValueError("unknown board kind: " + str(kind))
    if not ID_RE.match(str(sender)):
        raise ValueError("invalid sender")
    recipients = list(recipients or [])
    if not recipients or any(not ID_RE.match(str(x)) for x in recipients):
        raise ValueError("recipients must be explicit @names/task ids/@all")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 2000:
        raise ValueError("summary must be 1..2000 chars")
    refs = [str(x) for x in (evidence_refs or [])]
    if any(Path(x).is_absolute() or ".." in Path(x).parts for x in refs):
        raise ValueError("evidence refs must be repo-relative and cannot traverse")
    row = {"schema": SCHEMA, "id": hashlib.sha256(
        "{}|{}|{}|{}".format(_now(), sender, kind, summary).encode("utf-8")).hexdigest()[:20],
        "at": _now(), "sender": str(sender), "recipients": [str(x) for x in recipients],
        "kind": kind, "summary": summary.strip(), "task_id": task_id,
        "plan_version": plan_version, "evidence_refs": refs, "wait_key": wait_key,
        "authority": "coordination_only"}
    path = Path(repo) / ".aurora" / BOARD
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def read_board(repo, recipient=None, since=0, limit=500):
    path = Path(repo) / ".aurora" / BOARD
    try:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return []
    out = []
    for index, row in enumerate(rows, 1):
        if index <= since or not isinstance(row, dict):
            continue
        if recipient and recipient not in (row.get("recipients") or []) \
                and "@all" not in (row.get("recipients") or []):
            continue
        out.append(dict(row, sequence=index))
    return out[-limit:]


def dependencies(repo, task):
    """显式依赖：卡上 depends_on 可为 task id 或 {task, key}；不从正文猜。"""
    out = []
    for item in task.get("depends_on") or []:
        if isinstance(item, str):
            out.append({"task": item, "key": "ready_to_commit"})
        elif isinstance(item, dict) and item.get("task"):
            out.append({"task": str(item["task"]), "key": str(item.get("key") or "ready_to_commit")})
    return out


def waiting_report(repo, tasks):
    """返回可等待与可唤醒集合；只认真实 state／号令板证据。"""
    by_id = {str(t.get("id")): t for t in tasks if isinstance(t, dict) and t.get("id")}
    waiting, wake, unresolved = [], [], []
    for task in by_id.values():
        for dep in dependencies(repo, task):
            target = by_id.get(dep["task"])
            state = _read(Path(repo) / ".aurora" / "tasks" / dep["task"] / "task.json", {}).get("state")
            satisfied = state == dep["key"] if dep["key"] in {"ready_to_commit", "committed"} else False
            if not satisfied and dep["key"] not in {"ready_to_commit", "committed"}:
                satisfied = any(row.get("task_id") == dep["task"] and row.get("wait_key") == dep["key"]
                                and row.get("kind") in {"interface_declared", "completed"}
                                for row in read_board(repo))
            item = dict(dep, dependent=task["id"], satisfied=bool(satisfied),
                        target_state=state or ("pending" if target else "unknown"))
            if satisfied:
                wake.append(item)
            elif target is not None:
                waiting.append(item)
            else:
                unresolved.append(item)
    return {"waiting": waiting, "wake": wake, "unresolved": unresolved}


def coordination_state(repo, tasks):
    plans = []
    for task in tasks:
        plan = _read(plan_path(repo, task["id"]), None)
        if plan:
            plans.append({k: plan.get(k) for k in ("task_id", "version", "reason", "plan_fingerprint")})
    board = read_board(repo)
    deps = waiting_report(repo, tasks)
    return {"schema": SCHEMA, "authority": "coordination_only", "plans": plans,
            "board": board[-100:], "dependencies": deps,
            "counts": {"plans": len(plans), "messages": len(board),
                       "waiting": len(deps["waiting"]), "wake": len(deps["wake"])}}
