#!/usr/bin/env python3
import argparse
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE = ".aurora"
STATE_STATES = {
    "pending", "planning", "implementing", "testing", "fixing",
    "reviewing", "stuck", "ready_to_commit", "committed", "cancelled"
}


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run_git(repo, *args, timeout=30):
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
    )


def log(task_dir, message):
    line = f"{utc_now()} {message}"
    with open(task_dir / "loop.log", "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    print(line)


def validate_task(task):
    required = [
        "id", "description", "acceptance", "allowed_paths", "protected_paths",
        "max_attempts", "timeout_seconds", "cost_ceiling"
    ]
    missing = [key for key in required if key not in task]
    if missing:
        raise ValueError("missing task fields: " + ", ".join(missing))
    for key in ("max_attempts", "timeout_seconds", "cost_ceiling"):
        if isinstance(task[key], bool) or not isinstance(task[key], (int, float)):
            raise ValueError(f"{key} must be a number, got {type(task[key]).__name__}")
    if not task["id"] or "/" in task["id"] or "\\" in task["id"]:
        raise ValueError("invalid task id")
    if not isinstance(task["acceptance"], list) or not task["acceptance"]:
        raise ValueError("acceptance must be a non-empty list")
    if task["max_attempts"] < 1 or task["timeout_seconds"] < 1 or task["cost_ceiling"] < 0:
        raise ValueError("invalid limit value")
    # 可选终局层（2026-11-23 加，向后兼容：旧卡无这两字段照常加载）
    if "goal" in task and (not isinstance(task["goal"], str) or not task["goal"].strip()):
        raise ValueError("goal must be a non-empty string")
    if "goal_check" in task:
        if not isinstance(task["goal_check"], str) or not task["goal_check"].strip():
            raise ValueError("goal_check must be a non-empty command string")
    # 可选反馈层（2026-11-23 加）
    if "feedback_command" in task:
        if not isinstance(task["feedback_command"], str) or not task["feedback_command"].strip():
            raise ValueError("feedback_command must be a non-empty command string")
    # 可选修复层（2026-11-23 加，L0）：第 2 次起改跑它；不给就只试一次
    if "fix_command" in task:
        if not isinstance(task["fix_command"], str) or not task["fix_command"].strip():
            raise ValueError("fix_command must be a non-empty command string")
    # 可选评审席（2026-11-23 加，L1）：2–3 条命令，只作分歧检测，⛔ 无通过权
    if "panel_commands" in task:
        if not isinstance(task["panel_commands"], list) or not task["panel_commands"]:
            raise ValueError("panel_commands must be a non-empty list")
        for command in task["panel_commands"]:
            if not isinstance(command, str) or not command.strip():
                raise ValueError("panel_commands entries must be non-empty command strings")
        if len(task["panel_commands"]) > 3:
            raise ValueError("panel_commands 最多 3 席（成本护栏）")
    if "flip_threshold" in task and int(task["flip_threshold"]) < 1:
        raise ValueError("flip_threshold must be >= 1")
    if "panel_budget" in task and int(task["panel_budget"]) < 1:
        raise ValueError("panel_budget must be >= 1 second")
    # 可选路由组（2026-11-23 加）：只作为 $AURORA_MODEL_GROUP 传给命令，本件不解释、不校验其含义
    if "model_group" in task:
        if not isinstance(task["model_group"], str) or not task["model_group"].strip():
            raise ValueError("model_group must be a non-empty string")


def load_tasks(repo, source=None):
    store = repo / DEFAULT_STORE
    if source:
        source_path = Path(source)
        if not source_path.is_absolute():
            source_path = repo / source_path
    else:
        source_path = store / "tasks.json"
    if not source_path.exists():
        raise FileNotFoundError(f"task file not found: {source_path}")
    data = read_json(source_path)
    tasks = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(tasks, list):
        raise ValueError("task file must contain a tasks list")
    for task in tasks:
        validate_task(task)
    return source_path, tasks


def task_dir(repo, task_id):
    # CLI 传进来的 id 也过同一道校验：status／clean 曾把 --task 直接拼进路径（2026-11-23 补）
    if not isinstance(task_id, str) or not task_id or "/" in task_id or "\\" in task_id or ".." in task_id:
        raise ValueError(f"invalid task id: {task_id!r}")
    return repo / DEFAULT_STORE / "tasks" / task_id


def save_task(repo, task, state, evidence=None, worktree=None, branch=None):
    directory = task_dir(repo, task["id"])
    directory.mkdir(parents=True, exist_ok=True)
    record = dict(task)
    record["state"] = state
    record["updated_at"] = utc_now()
    if evidence is not None:
        record["evidence"] = evidence
    if worktree is not None:
        record["worktree"] = worktree
    if branch is not None:
        record["branch"] = branch
    write_json(directory / "task.json", record)
    return directory


def init(repo, source):
    source_path = Path(source)
    if not source_path.is_absolute():
        source_path = repo / source_path
    _, tasks = load_tasks(repo, str(source_path))
    store = repo / DEFAULT_STORE
    store.mkdir(parents=True, exist_ok=True)
    write_json(store / "tasks.json", {"tasks": tasks})
    for task in tasks:
        save_task(repo, task, "pending")
    return 0


def dry_run(repo):
    _, tasks = load_tasks(repo)
    print(f"Tasks: {len(tasks)}")
    for task in tasks:
        state = task['state'] if 'state' in task else 'pending'
        print(f"- {task['id']}: {state}")
        if task.get("goal") and not task.get("goal_check"):
            print(f"  ⚠️ {task['id']}: 声明了 goal 但没有 goal_check ⇒ run 会停在 missing_check（缺证据不补判）")
        elif not task.get("goal"):
            print(f"  · {task['id']}: 未声明 goal（旧卡兼容路径，只按 build/test/review 判）")
        if task.get("model_group"):
            print(f"  · {task['id']}: model_group={task['model_group']}（只经 $AURORA_MODEL_GROUP 传给命令）")
        blocking, warnings = preflight_refusals(task)
        for item in blocking:
            print(f"  ⛔ {task['id']}: 前置预检会拒（{item['code']}）——run 不建 worktree、不跑实现器")
        for item in warnings:
            print(f"  ⚠️ {task['id']}: {item['code']}（{item['detail']}）")
    return 0


def status(repo, task_id):
    directory = task_dir(repo, task_id)
    path = directory / "task.json"
    if not path.exists():
        raise FileNotFoundError(f"task not initialized: {task_id}")
    record = read_json(path)
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0


def is_within(path, allowed_roots):
    path = path.replace(os.sep, "/")
    for root in allowed_roots:
        root = root.replace(os.sep, "/").rstrip("/")
        if path == root or path.startswith(root + "/"):
            return True
    return False


def changed_paths(repo):
    result = run_git(repo, "diff", "--name-only", "HEAD")
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip())
    staged = run_git(repo, "diff", "--cached", "--name-only")
    names = set(filter(None, result.stdout.splitlines()))
    names.update(filter(None, staged.stdout.splitlines()))
    untracked = run_git(repo, "ls-files", "--others", "--exclude-standard")
    names.update(filter(None, untracked.stdout.splitlines()))
    return sorted(names)


def create_worktree(repo, task_id):
    parent = run_git(repo, "rev-parse", "--show-toplevel")
    if parent.returncode != 0:
        raise RuntimeError("repository root is not a git worktree")
    root = Path(parent.stdout.strip())
    worktree = root / ".aurora" / "worktrees" / task_id
    branch = f"aurora/{task_id}"
    worktree.parent.mkdir(parents=True, exist_ok=True)
    if worktree.exists():
        raise RuntimeError(f"worktree already exists: {worktree}")
    lock = repo_lock(root)
    try:
        result = run_git(repo, "worktree", "add", "-b", branch, str(worktree), "HEAD")
    finally:
        release_lock(lock)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip())
    return worktree, branch


def repo_lock(repo):
    """跨进程短锁，只保护 git 自己（worktree add/remove、branch -D）。

    并行航次时 worktree 目录各自独立，但 `.git/worktrees` 与 refs 是共享的；
    这把锁只在 git 那几百毫秒里持有，⛔ 不在跑命令时持有。
    """
    store = repo / DEFAULT_STORE
    store.mkdir(parents=True, exist_ok=True)
    handle = open(store / "git.lock", "w")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def release_lock(handle):
    try:
        fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        handle.close()


def preflight_refusals(task):
    """甲批（2026-11-23 加）：在花钱之前就拒掉「按真值表永远不可能 ready」的卡。

    这些缺项以前都在实现+测试跑完之后才被发现（`goal` 无症状缺 `goal_check` 要等到 review 之后、
    `review_commands` 为空要到 `reviews_pass` 计算时），等于先付一整轮模型钱再告诉人「这卡不行」。
    这里只拒**确定性**缺项，⛔ 不猜实现难不难、⛔ 不预判 build/test 会不会失败。
    返回 (blocking, warnings)。
    """
    blocking, warnings = [], []
    if not task.get("implement_command"):
        blocking.append({"code": "adapter_missing", "detail": "没有 implement_command"})
    if not task.get("build_command") or not task.get("test_command"):
        blocking.append({"code": "acceptance_commands_missing", "detail": "缺 build_command 或 test_command"})
    if not (task.get("review_commands") or []):
        blocking.append({"code": "reviews_never_pass",
                          "detail": "review_commands 为空 ⇒ reviews_pass 恒为 False ⇒ ready 合取永不成立"})
    if task.get("goal") and not task.get("goal_check"):
        blocking.append({"code": "goal_without_check",
                          "detail": "声明了 goal 却没给 goal_check ⇒ 必然停在 missing_check"})
    if int(task.get("max_attempts", 1)) > 1 and not task.get("fix_command"):
        warnings.append({"code": "attempts_without_fix",
                         "detail": "max_attempts>1 但没有 fix_command ⇒ 实际只跑 1 次（不浪费钱，只是别指望自愈）"})
    return blocking, warnings


def ledger_append(directory, entry):
    """丙批（2026-11-23 加）：统一执行账本。每次外部命令一条，只记事实，⛔ 不参与裁决。

    `source` 目前恒为 `live`（本轮真跑）；缓存（T1）落地时必须写 `cached` 并附指纹，
    `counts_toward_ready` 标明这一条能不能进 ready 合取（implement/fix/panel/feedback 不能）。
    """
    path = directory / "evidence" / "ledger.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _decode_timeout_output(exc):
    """`text=True` 下 `TimeoutExpired.stdout` 仍是 bytes（CPython 行为）——
    直接塞进 receipt 会让 `json.dumps` 抛 TypeError，整条航次收不了尾（2026-11-23 补）。"""
    captured = exc.stdout or ""
    if isinstance(captured, bytes):
        captured = captured.decode("utf-8", "replace")
    return captured[-8000:]


def ignored_paths(repo):
    """被 `.gitignore` 忽略的未跟踪文件（2026-11-23 补）。

    `changed_paths` 走 `ls-files --others --exclude-standard`，看不见这些文件；
    于是命令在被忽略的路径外写文件，路径闸也不会报。这里只取名字供提交闸复核。
    """
    result = run_git(repo, "status", "--porcelain", "--ignored")
    names = []
    for line in result.stdout.splitlines():
        if line.startswith("!! "):
            names.append(line[3:].strip())
    return sorted(names)


def worktree_fingerprint(path):
    """被测内容指纹（丙批）：worktree 相对 HEAD 的改动＋未跟踪文件内容。

    commit hash 不够——实现器的改动是未提交内容，同一 HEAD 下不同实现会撞键。
    """
    path = Path(path)
    diff = run_git(path, "diff", "HEAD")
    status = run_git(path, "status", "--porcelain=v1", "-uall")
    untracked = run_git(path, "ls-files", "--others", "--exclude-standard")
    digest = hashlib.sha256()
    digest.update((diff.stdout or "").encode("utf-8", "ignore"))
    digest.update((status.stdout or "").encode("utf-8", "ignore"))
    for name in sorted(filter(None, (untracked.stdout or "").splitlines())):
        digest.update(name.encode("utf-8", "ignore"))
        candidate = path / name
        try:
            if candidate.is_file() and candidate.stat().st_size <= 512 * 1024:
                digest.update(candidate.read_bytes())
        except OSError:
            pass
    return "sha256:" + digest.hexdigest()[:32]


def run_stage_command(directory, task, stage, command, cwd, counts_toward_ready):
    """跑一条外部命令并记一条账本（丙批）。"""
    result = run_command(command, cwd, task["timeout_seconds"], env=stage_env(task, stage))
    ledger_append(directory, {
        "at": utc_now(),
        "stage": stage,
        "command": command,
        "exit": result.get("exit"),
        "ok": bool(result.get("ok")),
        "timeout": bool(result.get("timeout", False)),
        "elapsed_seconds": result.get("elapsed_seconds"),
        "source": "live",
        "counts_toward_ready": bool(counts_toward_ready),
    })
    return result


def stage_env(task, stage):
    """把阶段身份传给外部命令（magpie 等网关/CLI 的接口位）。

    命令可用 $AURORA_STAGE 判断自己在哪一阶段、$AURORA_MODEL_GROUP 取卡上声明的路由组。
    本件不读、不校验、不解释这些值——只提供名字，怎么用由命令侧决定。
    """
    env = dict(os.environ)
    env["AURORA_TASK_ID"] = str(task["id"])
    env["AURORA_STAGE"] = str(stage)
    if task.get("model_group"):
        env["AURORA_MODEL_GROUP"] = str(task["model_group"])
    return env


def run_command(command, cwd, timeout, env=None):
    started = time.time()
    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            env=env,
        )
        return {
            "ok": result.returncode == 0,
            "exit": result.returncode,
            "output": result.stdout[-8000:],
            "elapsed_seconds": round(time.time() - started, 3),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "exit": None,
            "timeout": True,
            "output": _decode_timeout_output(exc),
            "elapsed_seconds": round(time.time() - started, 3),
        }


def run_task(repo, task_id, cost=None, resume=False):
    _, tasks = load_tasks(repo)
    task = next((item for item in tasks if item["id"] == task_id), None)
    if task is None:
        raise ValueError("task not found")
    directory = task_dir(repo, task_id)
    directory.mkdir(parents=True, exist_ok=True)
    directory.joinpath("evidence").mkdir(parents=True, exist_ok=True)

    # 前置预检（甲批）：确定性缺项在花钱前就拒，⛔ 不建 worktree、⛔ 不跑实现器。
    blocking, warnings = preflight_refusals(task)
    for item in warnings:
        log(directory, f"preflight warn {item['code']}: {item['detail']}")
    if blocking:
        receipt = {
            "task_id": task_id,
            "state": "stuck",
            "reason": "preflight_refused",
            "refusals": blocking,
            "warnings": warnings,
            "cost": 0.0 if cost is None else float(cost),
            "updated_at": utc_now(),
        }
        write_json(directory / "evidence" / "receipt.json", receipt)
        (directory / "evidence" / "result.md").write_text(
            "# 未运行（前置预检拒）\n\n"
            + "\n".join(f"- `{item['code']}`：{item['detail']}" for item in blocking)
            + "\n",
            encoding="utf-8",
        )
        save_task(repo, task, "stuck", evidence=receipt)
        log(directory, "STOP preflight refused: " + ",".join(item["code"] for item in blocking))
        return 2

    # 单写者锁（2026-11-23 加）：同一 task 同时只允许一个 run。拿不到锁立即退出，
    # ⛔ 不改状态——并发下写 task.json 本身就是事故。
    lock_handle = open(directory / ".lock", "w")
    try:
        fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"run_locked: {task_id} 已被另一个 run 持有", file=sys.stderr)
        return 2

    cost_so_far = 0.0 if cost is None else float(cost)
    if cost_so_far > task["cost_ceiling"]:
        save_task(repo, task, "stuck", evidence={"reason": "cost_ceiling"})
        log(directory, "STOP cost_ceiling exceeded")
        return 2

    worktree_record = directory / "task.json"
    old_record = read_json(worktree_record) if worktree_record.exists() else {}
    # 状态门（2026-11-23 加）：只有 pending 能进 run。其余态（含 stuck／committed）一律拒，
    # 要重跑须人工 `init` 重置（⛔ 别靠改 task.json 的 state 口令绕过）。
    prior_state = old_record.get("state", "pending")
    if prior_state == "stuck" and resume:
        # resume（2026-11-23 加）：复用原 worktree 与改动，⛔ 不重新 checkout、⛔ 不清空已实现的代码。
        # 这是「重跑」的唯一正确入口——`init` 是换卡集，用它来重跑会丢 worktree 字段（实测会报
        # worktree already exists）。
        log(directory, f"resume from stuck（attempts 归零，worktree 保留）")
    elif prior_state != "pending":
        print(f"state_gate: {task_id} 当前 {prior_state}，只有 pending 可进 run（重跑请人工 init 重置）", file=sys.stderr)
        return 2
    worktree = old_record.get("worktree")
    branch = old_record.get("branch")
    if not worktree:
        worktree, branch = create_worktree(repo, task_id)
    else:
        worktree = Path(worktree)

    worktree = str(worktree)
    worktree_path = Path(worktree)
    save_task(repo, task, "planning", worktree=worktree, branch=branch)
    log(directory, f"worktree {worktree}")

    implement = task.get("implement_command")
    if not implement:
        receipt = {
            "task_id": task_id,
            "state": "stuck",
            "reason": "adapter_missing",
            "implement": "not configured",
            "cost": cost_so_far,
            "updated_at": utc_now(),
        }
        write_json(directory / "evidence" / "receipt.json", receipt)
        save_task(repo, task, "stuck", evidence=receipt, worktree=worktree, branch=branch)
        (directory / "evidence" / "result.md").write_text(
            "# 未运行\n\n外部实现适配器未配置；这是停止项，不代表实现完成。\n",
            encoding="utf-8",
        )
        log(directory, "STOP adapter_missing")
        return 2

    build = task.get("build_command")
    test = task.get("test_command")
    if not build or not test:
        save_task(repo, task, "stuck", evidence={"reason": "acceptance_commands_missing"}, worktree=worktree, branch=branch)
        log(directory, "STOP build/test commands missing")
        return 2

    # 尝试循环（2026-11-23 加，L0）：`max_attempts` 真接线。
    # 第 1 次跑 implement；之后的每次跑 fix_command（卡上没给就只试一次，⛔ 不假装自愈）。
    # 每轮都重跑 build/test，所以「失败」在卡内消耗次数，而不是一失败就把人叫醒。
    fix = task.get("fix_command")
    max_attempts = int(task.get("max_attempts", 1))
    attempts = []
    implementation = None
    build_result = test_result = None
    while True:
        attempt = len(attempts) + 1
        stage = "implement" if attempt == 1 else "fix"
        step_command = implement if attempt == 1 else fix
        if attempt > 1 and not step_command:
            break
        save_task(repo, task, "implementing" if attempt == 1 else "fixing", worktree=worktree, branch=branch)
        step = run_stage_command(directory, task, stage, step_command, worktree_path, counts_toward_ready=False)
        if attempt == 1:
            implementation = step
        save_task(repo, task, "testing", worktree=worktree, branch=branch)
        build_result = run_stage_command(directory, task, "build", build, worktree_path, counts_toward_ready=True)
        test_result = run_stage_command(directory, task, "test", test, worktree_path, counts_toward_ready=True) if build_result["ok"] else {"ok": False, "exit": None, "skipped": True}
        attempts.append({
            "attempt": attempt,
            "stage": stage,
            "step": step["exit"],
            "build": build_result["exit"],
            "test": test_result["exit"],
            "ok": bool(step["ok"] and build_result["ok"] and test_result["ok"]),
        })
        log(directory, f"attempt {attempt}/{max_attempts} stage={stage} step={step['exit']} build={build_result['exit']} test={test_result['exit']}")
        if attempts[-1]["ok"] or attempt >= max_attempts:
            break

    if not attempts[-1]["ok"]:
        save_task(repo, task, "stuck", evidence={"attempts": attempts, "reason": "attempts_exhausted"}, worktree=worktree, branch=branch)
        write_json(directory / "evidence" / "receipt.json", {
            "task_id": task_id,
            "state": "stuck",
            "reason": "attempts_exhausted",
            "attempts": attempts,
            "implementation": implementation,
            "cost": cost_so_far,
            "updated_at": utc_now(),
        })
        log(directory, f"STOP attempts exhausted ({len(attempts)}/{max_attempts})")
        return 2

    violations = []
    changes = changed_paths(worktree_path)
    for path in changes:
        if not is_within(path, task["allowed_paths"]):
            violations.append({"type": "outside_allowlist", "path": path})
        if is_within(path, task["protected_paths"]):
            violations.append({"type": "protected_path", "path": path})

    review_results = []
    for command in task.get("review_commands", []):
        review_results.append({"command": command, "result": run_stage_command(directory, task, "review", command, worktree_path, counts_toward_ready=True)})

    reviews_pass = bool(review_results) and all(item["result"]["ok"] for item in review_results)

    # 目标层（2026-11-23 加，可选）：goal 只作人类可读的终局描述，裁决只认 goal_check 退出码。
    # 真值表：声明了 goal 却没给 goal_check ＝ 缺证据 ＝ 失败（不补判通过）；两字段都无＝旧卡，照常跑。
    goal = task.get("goal")
    goal_check = task.get("goal_check")
    goal_result = None
    if goal and not goal_check:
        goal_status = "missing_check"
    elif goal_check:
        goal_result = run_stage_command(directory, task, "goal", goal_check, worktree_path, counts_toward_ready=True)
        goal_status = "pass" if goal_result["ok"] else "fail"
    else:
        goal_status = "not_declared"

    # 分歧闸（2026-11-23 加，L1）：只在三种**可计算**情况下升级，⛔ 不接受「模型觉得难」。
    # 评审席（panel_commands）有分歧检测权、**没有通过权**：它只能产出 settled/split，
    # ⛔ 永远不写 state、不进 ready 合取。
    tests_ok = build_result["ok"] and test_result["ok"]
    triggers = []
    flips = [item["test"] for item in attempts if item.get("test") is not None]
    threshold = int(task.get("flip_threshold", 2))
    pass_at = [index for index, code in enumerate(flips) if code == 0]
    fail_at = [index for index, code in enumerate(flips) if code != 0]
    # 真 flaky = 同一份代码给出两种结果。有 fix_command 时「先失败后通过」是自愈，
    # 不算翻转；只有「通过之后又失败」才算。没有 fix_command 时同一条命令跑两次结果不同即算。
    if len(flips) >= threshold and pass_at and fail_at:
        if max(fail_at) > min(pass_at) or not task.get("fix_command"):
            triggers.append("flaky_evidence")
    if tests_ok and review_results and not reviews_pass:
        triggers.append("review_contradicts_tests")
    if goal_result is not None and bool(goal_result["ok"]) != tests_ok:
        triggers.append("goal_contradicts_tests")

    escalation = {"triggers": triggers, "panel": [], "verdict": "not_triggered", "note": ""}
    if triggers:
        panel_commands = task.get("panel_commands") or []
        if not panel_commands:
            escalation["verdict"] = "no_panel"
            escalation["note"] = "触发了分歧闸但卡上没给 panel_commands；保持原判，等人定夺"
        else:
            # 串行＋盲评（乙批，2026-11-23 加）：一次只开一席，出现互斥或两席一致就停。
            # 盲＝后席只拿到 `AURORA_PANEL_SEAT` 与同一份证据，⛔ 不拿前席 verdict 喂它
            # （锚定会把「席位数＝独立意见来源」做成假的）。
            seats = []
            budget = int(task.get("panel_budget") or 0)
            started = time.time()
            stop_reason = "seats_exhausted"
            for index, command in enumerate(panel_commands, start=1):
                if budget and time.time() - started >= budget:
                    stop_reason = "budget_exhausted"
                    break
                env = stage_env(task, "panel")
                env["AURORA_PANEL_SEAT"] = str(index)
                seat = run_command(command, worktree_path, task["timeout_seconds"], env=env)
                ledger_append(directory, {
                    "at": utc_now(), "stage": "panel", "seat": index, "command": command,
                    "exit": seat.get("exit"), "ok": bool(seat.get("ok")),
                    "elapsed_seconds": seat.get("elapsed_seconds"),
                    "source": "live", "counts_toward_ready": False,
                })
                text = (seat["output"] or "").lower()
                verdict = "unknown"
                for word in ("split", "pass", "fail"):
                    if f"verdict: {word}" in text or f"verdict:{word}" in text:
                        verdict = word
                        break
                seats.append({"seat": index, "command": command, "exit": seat["exit"],
                              "verdict": verdict, "output": seat["output"]})
                known = [item["verdict"] for item in seats if item["verdict"] != "unknown"]
                if "split" in known:
                    stop_reason = "split_found"
                    break
                if len(set(known)) > 1:
                    stop_reason = "disagreement"
                    break
                if len(known) >= 2:
                    stop_reason = "agreement"
                    break
            escalation["panel"] = seats
            escalation["panel_budget"] = budget or None
            escalation["panel_elapsed"] = round(time.time() - started, 3)
            escalation["panel_stop"] = stop_reason
            known = [item["verdict"] for item in seats if item["verdict"] != "unknown"]
            if "split" in known or len(set(known)) > 1:
                escalation["verdict"] = "split"
            elif len(known) >= 2 and len(set(known)) == 1:
                escalation["verdict"] = known[0]
            else:
                # 单席（或唯一一席 unknown）不足以构成「合议」，也不足以定分歧
                escalation["verdict"] = "panel_incomplete"
            escalation["note"] = ("评审席只作分歧检测，⛔ 不改 state；"
                                  + ("split ⇒ 该开双路（L2 未实现），请人工定夺" if escalation["verdict"] == "split"
                                     else "席数/预算不足，结果不完整；保持原判，请人工定夺"))
        write_json(directory / "evidence" / "escalation.json", escalation)
        log(directory, "escalation triggers=" + ",".join(triggers) + " verdict=" + escalation["verdict"])

    # 反馈层（2026-11-23 加，可选）：只收建议，⛔ 退出码不计 ready、⛔ 不驱动状态。
    # 跑完做二次 diff 扫描：worktree 内任何新写入都判 feedback_side_effect——
    # 反馈阶段唯一允许的落点是任务目录的 evidence/feedback.md（在 worktree 之外）。
    feedback = task.get("feedback_command")
    feedback_info = None
    if feedback:
        feedback_result = run_stage_command(directory, task, "feedback", feedback, worktree_path, counts_toward_ready=False)
        evidence_dir = directory / "evidence"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        (evidence_dir / "feedback.md").write_text(
            "# 反馈（说明性证据，⛔ 非裁决输入）\n\n"
            f"- task: `{task_id}`\n"
            f"- exit: {feedback_result['exit']}\n"
            f"- elapsed: {feedback_result['elapsed_seconds']}s\n\n"
            "```\n" + (feedback_result["output"] or "").rstrip() + "\n```\n",
            encoding="utf-8",
        )
        post_changes = changed_paths(worktree_path)
        side_effects = [path for path in post_changes if path not in changes]
        for path in side_effects:
            violations.append({"type": "feedback_side_effect", "path": path})
        feedback_info = {
            "exit": feedback_result["exit"],
            "elapsed_seconds": feedback_result["elapsed_seconds"],
            "side_effects": side_effects,
            "adopted": False,
        }
        log(directory, f"feedback exit={feedback_result['exit']} side_effects={len(side_effects)}")

    tests_pass = build_result["ok"] and test_result["ok"]
    goal_pass = goal_status != "missing_check" and (goal_result is None or goal_result["ok"])
    ready = tests_pass and not violations and reviews_pass and goal_pass

    receipt = {
        "task_id": task_id,
        "state": "ready_to_commit" if ready else "stuck",
        "fingerprint": worktree_fingerprint(worktree),
        "worktree": worktree,
        "branch": branch,
        "implementation": implementation,
        "build": build_result,
        "test": test_result,
        "reviews": review_results,
        "attempts": attempts,
        "goal": {"goal": goal, "status": goal_status, "check": goal_result},
        "escalation": escalation,
        "feedback": feedback_info,
        "changes": changes,
        "violations": violations,
        "cost": cost_so_far,
        "updated_at": utc_now(),
    }
    evidence_dir = directory / "evidence"
    write_json(evidence_dir / "receipt.json", receipt)
    if feedback_info is None:
        feedback_line = "none"
    else:
        feedback_line = f"exit {feedback_info['exit']}（side_effects {len(feedback_info['side_effects'])}，未采用）"
    lines = [
        "# 天明渡航次报告",
        "",
        f"- Task: `{task_id}`",
        f"- State: `{receipt['state']}`",
        f"- Build: {'PASS' if build_result['ok'] else 'FAIL'}",
        f"- Test: {'PASS' if test_result['ok'] else 'FAIL'}",
        f"- Reviews: {'PASS' if reviews_pass else 'FAIL'}",
        f"- Goal: `{goal_status}`" + ("" if goal_result is None else f"（exit {goal_result['exit']}）"),
        f"- Attempts: {len(attempts)}/{max_attempts}",
        f"- Fingerprint: `{receipt['fingerprint']}`",
        f"- Escalation: `{escalation['verdict']}`" + (f"（{', '.join(triggers)}）" if triggers else ""),
        f"- Feedback: {feedback_line}",
        f"- Violations: {len(violations)}",
    ]
    (evidence_dir / "result.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    save_task(repo, task, receipt["state"], evidence=receipt, worktree=worktree, branch=branch)
    log(directory, f"result {receipt['state']}")
    return 0 if ready else 2


def commit_task(repo, task_id):
    directory = task_dir(repo, task_id)
    record_path = directory / "task.json"
    if not record_path.exists():
        raise FileNotFoundError("task not initialized")
    record = read_json(record_path)
    if record.get("state") != "ready_to_commit":
        raise RuntimeError("task is not ready_to_commit")
    worktree = Path(record["worktree"])
    if not worktree.exists():
        raise RuntimeError("worktree is missing")
    changes = changed_paths(worktree)
    if not changes:
        raise RuntimeError("no changes to commit")
    # 验收指纹对账：ready_to_commit 之后再动 worktree，提交的就不是验收过的东西（2026-11-23 补）
    reviewed = (record.get("evidence") or {}).get("fingerprint")
    if reviewed and worktree_fingerprint(worktree) != reviewed:
        raise RuntimeError("content_changed_after_review: worktree 内容与验收时的指纹不一致；"
                           "先 run --resume 重验，别直接 commit")
    for path in ignored_paths(worktree):
        if not any(is_within(path, root) for root in record["allowed_paths"]):
            raise RuntimeError(f"ignored_path_outside_allowlist: {path}")
    for path in changes:
        if not any(is_within(path, record["allowed_paths"]) for path_root in record["allowed_paths"]):
            raise RuntimeError("outside allowlist")
        if any(is_within(path, record["protected_paths"]) for protected in record["protected_paths"]):
            raise RuntimeError("protected path")
    add = run_git(worktree, "add", "--", *changes)
    if add.returncode != 0:
        raise RuntimeError(add.stderr.strip())
    message = f"aurora: {record['name'] if 'name' in record else task_id}"
    commit = run_git(worktree, "commit", "-m", message)
    if commit.returncode != 0:
        raise RuntimeError(commit.stderr.strip())
    save_task(repo, record, "committed", worktree=str(worktree), branch=record.get("branch"))
    log(directory, f"committed {commit.stdout.strip().splitlines()[0] if commit.stdout.strip() else 'ok'}")
    return 0


def clean_task(repo, task_id):
    directory = task_dir(repo, task_id)
    record_path = directory / "task.json"
    if not record_path.exists():
        return 0
    record = read_json(record_path)
    worktree = record.get("worktree")
    branch = record.get("branch")
    if worktree:
        lock = repo_lock(repo)
        try:
            result = run_git(repo, "worktree", "remove", "--force", str(worktree))
        finally:
            release_lock(lock)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())
    if branch and record.get("state") != "committed":
        lock = repo_lock(repo)
        try:
            deleted = run_git(repo, "branch", "-D", branch)
            if deleted.returncode != 0:
                # 删不掉就别报成功：以前这里不看返回码，屏幕照样打 worktree cleaned（2026-11-23 补）
                raise RuntimeError(f"branch_delete_failed: {branch}: {deleted.stderr.strip()}")
        finally:
            release_lock(lock)
    if record.get("state") == "committed":
        save_task(repo, record, "committed", worktree=None, branch=branch)
    else:
        save_task(repo, record, "cancelled", worktree=None, branch=None)
    log(directory, "worktree cleaned")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description="Aurora crossing controlled engineering loop")
    parser.add_argument("--repo", default=".", help="repository root")
    sub = parser.add_subparsers(dest="command", required=True)
    init_parser = sub.add_parser("init")
    init_parser.add_argument("--file", required=True)
    sub.add_parser("dry-run")
    status_parser = sub.add_parser("status")
    status_parser.add_argument("--task", required=True)
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--task", required=True)
    run_parser.add_argument("--cost", default="0")
    run_parser.add_argument("--resume", action="store_true",
                            help="从 stuck 继续，复用原 worktree（⛔ 不要用 init 重跑）")
    commit_parser = sub.add_parser("commit")
    commit_parser.add_argument("--task", required=True)
    commit_parser.add_argument("--yes", action="store_true")
    clean_parser = sub.add_parser("clean")
    clean_parser.add_argument("--task", required=True)
    sub.add_parser("selftest")
    return parser


# 透传入口（2026-11-23 加）：setup / meter 的参数空间原样交给子脚本。
# ⛔ 不塞进上面的解析器——argparse 的 REMAINDER 在子命令后遇选项会吞参数，
#    而且自己的 flag 一旦重名，就会把子脚本的语义搅乱（「取值走命名参数」那课）。
PASSTHROUGH = {"setup": "setup.py", "meter": "aurora_meter.py"}


def maybe_passthrough(repo):
    argv = sys.argv[1:]
    for verb, script in PASSTHROUGH.items():
        if verb in argv:
            idx = argv.index(verb)
            head, rest = argv[:idx], argv[idx + 1:]
            if "--repo" in head:
                repo = Path(head[head.index("--repo") + 1]).resolve()
            elif "--repo" in rest:
                repo = Path(rest[rest.index("--repo") + 1]).resolve()
            return passthrough(script, repo, rest)
    return None


def passthrough(script_name, repo, rest):
    script = SKILL_ROOT / "scripts" / script_name
    if not script.exists():
        print(f"{script_name} missing", file=sys.stderr)
        return 2
    argv = list(rest)
    if "--repo" not in argv:
        argv = ["--repo", str(repo)] + argv
    return subprocess.run([sys.executable, str(script), *argv], check=False).returncode


def main():
    # 透传要在解析器之前：否则形如 `aurora.py setup --yes` 会先被主讲机解析器判成未知参数。
    early = maybe_passthrough(Path("."))
    if early is not None:
        return early
    args = build_parser().parse_args()
    repo = Path(args.repo).resolve()
    if args.command == "selftest":
        selftest = SKILL_ROOT / "scripts" / "selftest.py"
        if not selftest.exists():
            print("selftest missing", file=sys.stderr)
            return 2
        return subprocess.run([sys.executable, str(selftest)], check=False).returncode
    try:
        if args.command == "init":
            return init(repo, args.file)
        if args.command == "dry-run":
            return dry_run(repo)
        if args.command == "status":
            return status(repo, args.task)
        if args.command == "run":
            return run_task(repo, args.task, args.cost, resume=getattr(args, "resume", False))
        if args.command == "commit":
            if not args.yes:
                print("commit requires --yes", file=sys.stderr)
                return 3
            # 人机门（2026-11-23 加）：--yes 只是标志位，⛔ 不是在场证明。
            # 非交互终端（cron／git hook／无人值守）默认拒；要在脚本里提交须显式声明
            # AURORA_MANUAL_COMMIT=1，等于「这一次由人签字」。
            if not sys.stdin.isatty() and os.environ.get("AURORA_MANUAL_COMMIT") != "1":
                print(
                    "commit 必须来自交互终端；非交互调用需 AURORA_MANUAL_COMMIT=1（人工当次签字）",
                    file=sys.stderr,
                )
                return 3
            return commit_task(repo, args.task)
        if args.command == "clean":
            return clean_task(repo, args.task)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
