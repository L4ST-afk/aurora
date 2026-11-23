#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE = ".aurora"
VERSION = "1.10.0"

# 跨平台文件锁（2026-11-24 加）：同目录模块，直接按路径导入，⛔ 不依赖包结构。
sys.path.insert(0, str(Path(__file__).resolve().parent))
import filelock  # noqa: E402  （必须在 sys.path 调整之后）
STATE_STATES = {
    "pending", "planning", "implementing", "testing", "fixing",
    "reviewing", "stuck", "ready_to_commit", "committed", "cancelled"
}

# 退出码表（2026-11-24 加，DX 批）：以前只有 0/2/3 三个值，脚本想区分「预检拒」和「测试红」
# 只能去 grep 中文日志。现在按停因细分，⛔ 不改任何裁决——码只是把既有结论翻译成机器可读的形式。
#   0  成功（ready_to_commit / committed / 查询类命令正常返回）
#   2  通用失败（旧口径保留，未细分的错误仍走这里）
#   3  需要人工签字（commit 缺 --yes 或非交互终端）
#   4  预检拒（卡本身不成立，还没花钱）
#   5  重试用尽（attempts_exhausted：测试红／评审红／目标未达成）
#   6  越界（violations：改动越过 allowed_paths／protected_paths）
#   7  并发冲突（run_locked：同一张卡已有 run 在跑）
#   8  状态门拒（state_gate：当前状态不允许这个动作）
#   9  验收标准变更（acceptance_changed：resume 时标准被改过，需 --rework）
EXIT_OK = 0
EXIT_FAIL = 2
EXIT_NEEDS_HUMAN = 3
EXIT_PREFLIGHT = 4
EXIT_ATTEMPTS = 5
EXIT_VIOLATIONS = 6
EXIT_LOCKED = 7
EXIT_STATE_GATE = 8
EXIT_ACCEPTANCE_CHANGED = 9
EXIT_CLEAN_DIRTY = 10  # clean 遇到脏 worktree，原样保留（D3）

# 停因 → 退出码。⛔ 未列出的停因落 EXIT_FAIL，不猜。
REASON_EXIT = {
    "preflight_refused": EXIT_PREFLIGHT,
    "adapter_missing": EXIT_PREFLIGHT,
    "acceptance_commands_missing": EXIT_PREFLIGHT,
    "review_quorum_invalid": EXIT_PREFLIGHT,
    "reviews_never_pass": EXIT_PREFLIGHT,
    "attempts_exhausted": EXIT_ATTEMPTS,
    "violations": EXIT_VIOLATIONS,
    "tests_fail": EXIT_ATTEMPTS,
    "acceptance_vote": EXIT_ATTEMPTS,
    "reviews_vote": EXIT_ATTEMPTS,
    "goal": EXIT_ATTEMPTS,
    "cost_ceiling": EXIT_FAIL,
}


class AuroraError(Exception):
    """带出路的错误（2026-11-24 加，DX 批）。

    以前报错是光秃秃一句「task not found」——人知道错了，但不知道该敲什么。
    现在错误自带 `fix`：⛔ 不是安慰话，是一条能直接照抄的命令或动作。
    """

    def __init__(self, message, fix=None, code=None):
        super().__init__(message)
        self.message = message
        self.fix = fix
        self.code = code

    def render(self):
        text = self.message
        if self.fix:
            text += f"\n  fix：{self.fix}"
        return text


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


def log(task_dir, message, **fields):
    """写一行日志（2026-11-24 加结构化）。

    **双写，不是替换**：`loop.log` 保持人读（时间戳 + 中文消息，grep 友好、肉眼可读），
    同时往 `loop.jsonl` 追加一条 JSON。⛔ 不改 loop.log 的格式——已有用例在 grep 它，
    而且人半夜起来看日志，第一眼该看到的是中文，不是 JSON。

    为什么要 jsonl：Aurora 整个卖点是「可核验、留证据」，但日志一直是全仓最不可核验的部分。
    「这张卡在 build 上花了多久、重试几轮、每轮卡在哪」只能靠 grep 中文。有了 jsonl，
    回执里的结论和日志里的过程能对账，也能直接喂给脚本算耗时。

    `fields` 是可选的结构化补充（stage／ok／dur 之类）。⛔ 不传就只记 message，
    所以 21 个老调用点一行都不用改。
    """
    stamp = utc_now()
    line = f"{stamp} {message}"
    with open(task_dir / "loop.log", "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    record = {"ts": stamp, "msg": message}
    if fields:
        record.update(fields)
    try:
        with open(task_dir / "loop.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 日志写不进去不该让整张卡报废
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
    if "total_timeout_seconds" in task:
        if (isinstance(task["total_timeout_seconds"], bool)
                or not isinstance(task["total_timeout_seconds"], (int, float))
                or task["total_timeout_seconds"] < 1):
            raise ValueError("total_timeout_seconds must be a positive number")
    if task.get("approval_policy", "legacy_all") not in {"legacy_all", "majority", "none"}:
        raise ValueError("approval_policy must be legacy_all, majority or none")
    if task.get("approval_policy") == "majority":
        commands = task.get("review_commands")
        reviewer_ids = task.get("reviewer_ids")
        if not isinstance(commands, list) or not 2 <= len(commands) <= 3:
            raise ValueError("majority approval requires 2 or 3 review_commands")
        if not isinstance(reviewer_ids, list) or len(reviewer_ids) != len(commands):
            raise ValueError("reviewer_ids must match review_commands")
        if (any(not isinstance(item, str) or not item.strip() for item in reviewer_ids)
                or len(set(reviewer_ids)) != len(reviewer_ids)):
            raise ValueError("reviewer_ids must be non-empty and unique")
        if (any(not isinstance(item, str) or not item.strip() for item in commands)
                or len(set(commands)) != len(commands)):
            raise ValueError("majority review commands must be non-empty and unique")
        # D5 可选身份层（2026-11-24 加，向后兼容：旧卡无这三字段照常加载）：
        # reviewer_models 与 reviewer_ids 一一对应；sailor_model 是实现器的 (provider, model)。
        # 校验只管字段形状——「是否同源」是运行时机械判（见 run_review_votes），⛔ 不在这里预判。
        reviewer_models = task.get("reviewer_models")
        if reviewer_models is not None:
            if not isinstance(reviewer_models, list) or len(reviewer_models) != len(reviewer_ids):
                raise ValueError("reviewer_models must correspond to reviewer_ids one-to-one")
            for item in reviewer_models:
                if (not isinstance(item, dict)
                        or not str(item.get("provider") or "").strip()
                        or not str(item.get("model") or "").strip()):
                    raise ValueError("reviewer_models entries must be dicts with non-empty provider and model")
        sailor_model = task.get("sailor_model")
        if sailor_model is not None:
            if (not isinstance(sailor_model, dict)
                    or not str(sailor_model.get("provider") or "").strip()
                    or not str(sailor_model.get("model") or "").strip()):
                raise ValueError("sailor_model must be a dict with non-empty provider and model")
        if task.get("require_model_selfreport") and (
                not isinstance(reviewer_models, list) or len(reviewer_models) != len(reviewer_ids)):
            raise ValueError("require_model_selfreport 需要 reviewer_models 与 reviewer_ids 一一对应（自报要有期望值可比）")
    # D5：自报开关本身的形状（不依赖 majority，非 majority 卡上给了也只会被忽略）
    if "require_model_selfreport" in task and not isinstance(task["require_model_selfreport"], bool):
        raise ValueError("require_model_selfreport must be a boolean")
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
        raise AuroraError(
            f"task file not found: {source_path}",
            fix=("这张卡集还没建。先跑 `init --file <你的卡集.json>`；"
                 "想先看流程就跑 `init --file tasks.example.json`（仓库里那份能直接跑通）"),
        )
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
        raise AuroraError(
            f"invalid task id: {task_id!r}",
            fix="id 只能是不含 / \\ 和 .. 的非空字符串，例如 `fix-login-bug`",
        )
    return repo / DEFAULT_STORE / "tasks" / task_id


def save_task(repo, task, state, evidence=None, worktree=None, branch=None):
    directory = task_dir(repo, task["id"])
    directory.mkdir(parents=True, exist_ok=True)
    record = dict(task)
    record["state"] = state
    record["updated_at"] = utc_now()
    if evidence is not None:
        record["evidence"] = (
            enrich_stuck(dict(evidence), state=state) if isinstance(evidence, dict) else evidence
        )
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


def status_all(repo, as_json=False):
    """列出所有卡的一行摘要（2026-11-24 加，Mac/Linux 体验批）。

    以前 `status` 必须给 `--task`，人想知道「我这儿有几张卡、各跑到哪了」得先 `ls` 目录
    再一张张查。现在不给 `--task` 就列全部，一行一张。
    """
    tasks_root = repo / DEFAULT_STORE / "tasks"
    if not tasks_root.exists():
        raise AuroraError(
            "还没有任何卡",
            fix="先跑 `init --file <你的卡集.json>`；想先看流程用 `init --file tasks.example.json`",
        )
    records = []
    for directory in sorted(tasks_root.iterdir()):
        record_path = directory / "task.json"
        if not directory.is_dir() or not record_path.exists():
            continue
        try:
            records.append(read_json(record_path))
        except (json.JSONDecodeError, OSError):
            continue  # 坏文件跳过，⛔ 不因一张坏卡挡住整张列表
    if as_json:
        print(json.dumps({"tasks": records}, ensure_ascii=False, indent=2))
        return 0
    if not records:
        print("还没有任何卡（.aurora/tasks/ 是空的）")
        return 0
    print(f"{len(records)} 张卡")
    for record in records:
        state = record.get("state", "pending")
        evidence = record.get("evidence") or {}
        line = f"  {record.get('id'):<24} {state}"
        if state == "stuck":
            reason = evidence.get("reason") or "unknown"
            blocking = evidence.get("blocking_stage")
            line += f"  ({reason}" + (f" @ {blocking}" if blocking else "") + ")"
        attempts = evidence.get("attempts") or []
        if attempts:
            line += f"  {len(attempts)} 轮"
        print(line)
    print(f"\n看某一张：status --task <id>    详情：.aurora/tasks/<id>/evidence/result.md")
    return 0


def status(repo, task_id, as_json=False):
    """看一张卡现在什么样（2026-11-24 改，DX 批）。

    以前这里就是把 `task.json` 原样 dump 出来——几十行字段，人想知道的三件事一件都没回答：
    跑到哪了、卡在哪、下一步敲什么。现在默认输出人读摘要，`--json` 才吐原始记录。
    """
    directory = task_dir(repo, task_id)
    path = directory / "task.json"
    if not path.exists():
        raise FileNotFoundError(
            f"task not initialized: {task_id}\n"
            f"  fix：这张卡还没 init 过。先跑 `init --file <你的卡集.json>`，"
            f"或 `status --task <id>` 前先确认 `.aurora/tasks.json` 里有这张卡。"
        )
    record = read_json(path)
    if as_json:
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0

    state = record.get("state", "pending")
    evidence = record.get("evidence") or {}
    # 状态 → 一句话人话 + 下一步该敲什么。⛔ 不猜：没有对应动作的就明说「等」。
    NEXT_STEP = {
        "pending": ("还没开始", f"run --task {task_id}"),
        "planning": ("正在建 worktree", "等这一轮跑完（或看 loop.log）"),
        "implementing": ("正在跑实现器", "等这一轮跑完（或看 loop.log）"),
        "testing": ("正在跑构建与测试", "等这一轮跑完（或看 loop.log）"),
        "fixing": ("正在跑修复器（重试中）", "等这一轮跑完（或看 loop.log）"),
        "reviewing": ("正在跑评审", "等这一轮跑完（或看 loop.log）"),
        "ready_to_commit": ("跑完了，等你签字", f"commit --task {task_id} --yes（必须在交互终端）"),
        "committed": ("已提交", "clean --task " + task_id + " 收尾"),
        "cancelled": ("已取消", f"要重跑就 init 换卡集（⛔ 别改 task.json 的 state）"),
        "stuck": ("停住了，等人处理", None),  # 下面按停因细分
    }
    label, next_cmd = NEXT_STEP.get(state, (state, None))

    print(f"任务  {task_id}")
    print(f"状态  {state}  —— {label}")

    if state == "stuck":
        reason = evidence.get("reason") or "unknown"
        blocking = evidence.get("blocking_stage")
        waiting = evidence.get("waiting_on")
        kind = evidence.get("resume_kind")
        print(f"停因  {reason}" + (f"（卡在 {blocking}）" if blocking else ""))
        if kind:
            print(f"分类  {kind}")
        if waiting:
            print(f"在等  {waiting}")
        # 停因 → 下一步。⛔ 不写「再试一次」这种空话，每条都要能直接敲。
        if reason == "preflight_refused":
            next_cmd = f"按 result.md 里的 refusals[].fix 补卡，然后 run --task {task_id}"
        elif reason == "attempts_exhausted":
            next_cmd = (f"看 evidence/result.md 与 attempts；改完卡后 run --task {task_id} --resume"
                        f"（标准改过它会自己重来）")
        elif reason == "cost_ceiling":
            next_cmd = f"提高 cost_ceiling 后 run --task {task_id} --resume"
        elif reason in {"violations", "tests_fail", "goal"}:
            next_cmd = f"看 evidence/result.md 定位；改完 run --task {task_id} --resume"
        elif reason in {"acceptance_vote", "reviews_vote"}:
            next_cmd = f"看 evidence/escalation.json 定夺；定完 run --task {task_id} --resume"
        else:
            next_cmd = f"看 evidence/ 与 loop.log；然后 run --task {task_id} --resume"

    # 进度与证据：只打人真正会看的几行，⛔ 不 dump 整个 attempts 数组。
    attempts = evidence.get("attempts") or []
    if attempts:
        last = attempts[-1]
        print(f"尝试  {len(attempts)} 轮，最后一轮 "
              f"build={last.get('build')} test={last.get('test')} "
              f"review={last.get('review')} goal={last.get('goal')}")
    goal = evidence.get("goal") or {}
    if goal.get("status"):
        print(f"目标  {goal['status']}")
    fp = evidence.get("fingerprint")
    if fp:
        print(f"指纹  {fp}")

    if next_cmd:
        print(f"下一步  {next_cmd}")
    print(f"详情  {directory / 'evidence' / 'result.md'}")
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
    return filelock.open_locked(store / "git.lock", blocking=True)


def release_lock(handle):
    filelock.release(handle)


def preflight_refusals(task):
    """甲批（2026-11-23 加）：在花钱之前就拒掉「按真值表永远不可能 ready」的卡。

    这些缺项以前都在实现+测试跑完之后才被发现（`goal` 无症状缺 `goal_check` 要等到 review 之后、
    `review_commands` 为空要到 `reviews_pass` 计算时），等于先付一整轮模型钱再告诉人「这卡不行」。
    这里只拒**确定性**缺项，⛔ 不猜实现难不难、⛔ 不预判 build/test 会不会失败。
    返回 (blocking, warnings)。

    放宽（2026-11-23 晚）：`goal` 缺 `goal_check` 从阻断降为警告——goal 本来就不进裁决，
    缺验证手段不该让整张卡在夜间报废；`approval_policy=none` 是显式豁免，不再要求 review_commands。
    """
    blocking, warnings = [], []
    if not task.get("implement_command"):
        blocking.append({"code": "adapter_missing", "detail": "没有 implement_command",
                         "fix": '补 implement_command，例如 --implement "你的实现器命令"'})
    if not task.get("build_command") or not task.get("test_command"):
        blocking.append({"code": "acceptance_commands_missing", "detail": "缺 build_command 或 test_command",
                         "fix": '补两条可运行命令：--build "npm run build" --test "npm test"'})
    review_commands = task.get("review_commands") or []
    if task.get("approval_policy") == "none":
        # 显式豁免：卡上声明「这活不需要独立评审」，退化为单模型连续尝试。
        # ⛔ 不是偷偷跳过——回执记 review_waived，commit 仍要人工签字。
        if review_commands:
            warnings.append({"code": "reviews_ignored",
                             "detail": "approval_policy=none，卡上的 review_commands 不会被执行"})
    elif task.get("approval_policy") == "majority":
        reviewer_ids = task.get("reviewer_ids") or []
        if (not 2 <= len(review_commands) <= 3
                or len(reviewer_ids) != len(review_commands)
                or len(set(reviewer_ids)) != len(reviewer_ids)
                or len(set(review_commands)) != len(review_commands)):
            blocking.append({"code": "review_quorum_invalid",
                             "detail": "majority approval requires 2–3 distinct review commands and matching unique reviewer_ids",
                             "fix": "给 2–3 条不同的 review_commands，并让 reviewer_ids 与之一一对应且不重复"})
    elif not review_commands:
        blocking.append({"code": "reviews_never_pass",
                         "detail": "review_commands 为空 ⇒ reviews_pass 恒为 False ⇒ ready 合取永不成立",
                         "fix": '至少给一条评审命令，末行输出 {"reviewer_id": "...", "verdict": "pass|fail|abstain"}；'
                                '确实不需要评审就写 approval_policy: "none"'})
    if task.get("goal") and not task.get("goal_check"):
        warnings.append({"code": "goal_without_check",
                         "detail": "声明了 goal 但没给 goal_check ⇒ 按 ignored_no_check 处理（goal 不进裁决，不阻断）",
                         "fix": '想让它真起作用就补 goal_check；否则删掉 goal 更诚实'})
    if int(task.get("max_attempts", 1)) > 1 and not task.get("fix_command"):
        warnings.append({"code": "attempts_without_fix",
                         "detail": "max_attempts>1 但没有 fix_command ⇒ 实际只跑 1 次（不浪费钱，只是别指望自愈）"})
    # 成本上限缺失（D1，2026-11-24 加）：⛔ 别把「没写上限」当成「无限」。
    # 以前 `cost_ceiling=0` 等于成本闸开着——并行器一律传 0，闸就永远不响。
    # 现在没有上限＝不成立：要么写一个数，要么别跑。
    ceiling = task.get("cost_ceiling")
    if isinstance(ceiling, bool) or not isinstance(ceiling, (int, float)) or ceiling <= 0:
        blocking.append({"code": "cost_ceiling_unset",
                         "detail": f"cost_ceiling={ceiling!r} ⇒ 没有成本上限（等于成本闸一直开着）",
                         "fix": "给卡写一个大于 0 的 cost_ceiling：这张卡允许花的上限（单位随你的计价口径）"})
    return blocking, warnings


# 停因分级（2026-11-23 加，乙批）：停在 `stuck` 不等于「这活失败了」。
# 有些停因是在等外部条件（人答复、额度、合议定夺），有些是真做不下去（重试用尽、越界）。
# 分级的用处只有一个：回执要能一眼看出「在等谁做什么」，以及续跑算不算合理。
# ⛔ 分级不改裁决：ready 的合取条件一律不动，这里只多写两个字段。
STUCK_META = {
    "preflight_refused": ("fix_card", "改卡：按 refusals[].fix 补齐后再 run（这张卡还没花过钱）"),
    "adapter_missing": ("fix_card", "改卡：补 implement_command"),
    "acceptance_commands_missing": ("fix_card", "改卡：补 build_command 与 test_command"),
    "cost_ceiling": ("awaiting_budget", "等额度：提高 cost_ceiling 或另立预算后 run --resume"),
    "attempts_exhausted": ("rework", "人接手：看 evidence/attempts 与 result.md，改实现、补 fix_command，"
                                       "或写答复后 run --resume（⛔ 尝试次数用尽后 resume 不再放行：换标准／--rework／换新卡才作废重来）"),
    "violations": ("rework", "人接手：改动越过 allowed_paths／protected_paths，先决定这些路径该不该动"),
    "tests_fail": ("rework", "人接手：build/test 没过，看 ledger 定位哪一步红"),
    "acceptance_vote": ("awaiting_panel", "等合议：看 evidence/escalation.json 定夺"),
    "reviews_vote": ("awaiting_panel", "等合议：看 evidence/escalation.json 定夺"),
    "goal": ("rework", "人接手：goal_check 未过或缺证据，缺证据不补判"),
    "unknown": ("unknown", "未分类停因：先看 evidence/ 与 result.md 再定"),
}


def stuck_meta(reason):
    """把停因映射成 (resume_kind, waiting_on)；未知停因不猜，落 unknown。"""
    kind, hint = STUCK_META.get(reason or "unknown", STUCK_META["unknown"])
    return {"resume_kind": kind, "waiting_on": hint}


def enrich_stuck(payload, reason=None, state=None):
    """给任何要落盘的 stuck 材料补 resume_kind／waiting_on（已有值不覆盖）。

    `state` 参数给 save_task 用：那张卡的 evidence 只是一段摘要，自己不带 state，
    要靠调用方把这张卡的状态递进来，否则永远判不成 stuck。
    """
    if not isinstance(payload, dict):
        return payload
    if (payload.get("state") or state) != "stuck":
        return payload
    reason = reason or payload.get("reason") or "unknown"
    for key, value in stuck_meta(reason).items():
        payload.setdefault(key, value)
    return payload


def write_receipt(path, receipt, reason=None):
    """统一出口：回执落盘前一律过一遍 enrich_stuck（⛔ 别绕过它直接 write_json）。"""
    write_json(path, enrich_stuck(receipt, reason))


REPLY_FIELDS = ("from", "text", "at")


def write_reply(repo, task_id, text, sender="human"):
    """人给这张卡留一句答复（2026-11-23 加，乙批）。

    park 之后要能续跑，光「人接手」不够——答复得有个一等位置放下来，
    否则 `run --resume` 只能拿同一份旧卡再跑一遍。答复落
    `.aurora/tasks/<id>/reply.json`，⛔ 不写 tasks.json（卡集仍是裁决正本）。
    """
    if not isinstance(text, str) or not text.strip():
        raise AuroraError("reply text required", fix='给 `reply --text "你的答复"` 一个非空字符串')
    directory = task_dir(repo, task_id)
    directory.mkdir(parents=True, exist_ok=True)
    payload = {"from": str(sender), "text": text.strip(), "at": utc_now()}
    write_json(directory / "reply.json", payload)
    return directory / "reply.json", payload


def read_reply(directory):
    """读答复；没有就返回 None。坏文件按缺失处理，⛔ 不因此中止航次。"""
    path = directory / "reply.json"
    if not path.exists():
        return None
    try:
        data = read_json(path)
    except (json.JSONDecodeError, ValueError, OSError):
        log(directory, "reply.json 无法解析，按缺失处理")
        return None
    if not isinstance(data, dict) or not str(data.get("text") or "").strip():
        return None
    return data


def ledger_append(directory, entry):
    """丙批（2026-11-23 加）：统一执行账本。每次外部命令一条，只记事实，⛔ 不参与裁决。

    `source` 目前恒为 `live`（本轮真跑）；缓存（T1）落地时必须写 `cached` 并附指纹，
    `counts_toward_ready` 标明这一条能不能进 ready 合取（implement/fix/panel/feedback 不能）。
    """
    path = directory / "evidence" / "ledger.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ── 持久预算账本（D1/D2，2026-11-24 加）────────────────────────────────────
# 每卡一份：`.aurora/tasks/<id>/ledger.json`。
# ⛔ 与 `evidence/ledger.jsonl` 不是一回事：那份是「每条外部命令一行」的执行流水（只记事实）；
#    这份是**预算账**——这张卡已经用掉几次尝试、累计花了多少。续跑能不能再花一次钱，看它。
LEDGER_FILE = "ledger.json"

# 外部命令自报花费的格式：单独一行 `cost: 0.6` 或 `AURORA_COST=0.6`。
# ⛔ 不猜别的形状：没有按调用回报用量的适配器就报不出花费——那时成本闸只能按**已知**的那部分挡，
#    ⛔ 也不把「没报」当成「没花」（那是未知，不是零）。
COST_LINE_RE = re.compile(r"^\s*(?:AURORA_)?cost\s*[:=]\s*(\d+(?:\.\d+)?)\s*$",
                           re.IGNORECASE | re.MULTILINE)


def ledger_path(directory):
    """这张卡的预算账本在哪。"""
    return Path(directory) / LEDGER_FILE


def read_ledger(directory):
    """读预算账本。⛔ 读不到就当空账本继续（不猜内容），⛔ 不因为账本坏了就不跑这张卡。"""
    empty = {
        "task_id": None,
        "episode": 0,
        "episodes": [],
        "attempts": [],
        "cost": 0.0,
        "cost_declared": 0.0,
        "skipped_reason": None,
    }
    path = ledger_path(directory)
    if not path.exists():
        return empty
    try:
        data = read_json(path)
    except (json.JSONDecodeError, ValueError, OSError):
        log(directory, "ledger.json 读不出来，按空账本继续（⛔ 不猜里面的内容）")
        return empty
    if not isinstance(data, dict):
        return empty
    merged = dict(empty)
    merged.update(data)
    if not isinstance(merged.get("attempts"), list):
        merged["attempts"] = []
    if not isinstance(merged.get("episodes"), list):
        merged["episodes"] = []
    for key in ("cost", "cost_declared"):
        try:
            merged[key] = float(merged.get(key) or 0.0)
        except (TypeError, ValueError):
            merged[key] = 0.0
    try:
        merged["episode"] = int(merged.get("episode") or 0)
    except (TypeError, ValueError):
        merged["episode"] = 0
    return merged


def write_ledger(directory, data):
    """原子写预算账本：先写同目录临时文件，再 `os.replace` 换名。

    ⛔ 为什么必须原子：账本是「续跑还能不能再花一次钱」的凭据。写到一半被 kill，
    下一次续跑读到半截 JSON，预算就算错了——那正是这条要防的事。
    `os.replace` 是 rename(2)：换名要么整体生效、要么完全没生效，不会留下半截文件。
    """
    path = ledger_path(directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data)
    payload["updated_at"] = utc_now()
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".ledger-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def episode_attempts(ledger, episode):
    """当前这段（episode）里已经用掉的尝试次数。"""
    return [item for item in ledger.get("attempts", [])
            if isinstance(item, dict) and item.get("episode") == episode]


def start_episode(ledger, reason):
    """开新的一段预算：上一段的尝试作废（人明确换了标准／明确重来／换卡集重开）。

    ⛔ 历史一条都不删：`attempts` 只追加，`episodes` 记下每次换段的来由。
    ⛔ 累计花费**不**清零——`cost_ceiling` 是这张卡的上限，不是这一段的。
    """
    episodes = list(ledger.get("episodes") or [])
    episode = int(ledger.get("episode") or 0) + 1
    episodes.append({"episode": episode, "reason": reason, "started_at": utc_now()})
    ledger["episode"] = episode
    ledger["episodes"] = episodes
    return ledger


def reported_cost(output):
    """从一条外部命令的输出里读它自报的花费；没报就是 None（⛔ 不当 0 装）。"""
    if not output:
        return None
    found = COST_LINE_RE.findall(output)
    if not found:
        return None
    try:
        return float(found[-1])
    except ValueError:
        return None


def review_outputs(reviews):
    """把评审结果摊平成「一条命令一份输出」，⛔ 两种形状都认（legacy 列表／majority 投票表）。"""
    outputs = []
    if isinstance(reviews, dict):
        for vote in reviews.get("votes") or []:
            result = vote.get("result") if isinstance(vote, dict) else None
            outputs.append((result or {}).get("output"))
    elif isinstance(reviews, list):
        for item in reviews:
            result = item.get("result") if isinstance(item, dict) else None
            outputs.append((result or {}).get("output"))
    return outputs


def measure_round_cost(*results):
    """这一轮实测花了多少：把各阶段命令**自报**的花费加起来。

    返回 (总额, 自报了几条)。没自报花费的阶段不计入——⛔ 那叫「没报」，不叫「没花」。
    """
    total = 0.0
    reported = 0
    for result in results:
        if not isinstance(result, dict):
            continue
        value = reported_cost(result.get("output"))
        if value is None:
            continue
        total += value
        reported += 1
    return round(total, 6), reported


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


def run_stage_command(directory, task, stage, command, cwd, counts_toward_ready,
                      deadline=None, extra_env=None, reviewer_id=None):
    """跑一条外部命令并记一条账本（丙批）。"""
    result = None
    timeout = float(task["timeout_seconds"])
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result = {
                "ok": False, "exit": None, "timeout": True,
                "output": "total_timeout_exceeded",
                "elapsed_seconds": 0.0,
            }
        else:
            timeout = min(timeout, remaining)
    if result is None:
        env = stage_env(task, stage)
        if extra_env:
            env.update(extra_env)
        result = run_command(command, cwd, timeout, env=env)
    entry = {
        "at": utc_now(),
        "stage": stage,
        "command": command,
        "exit": result.get("exit"),
        "ok": bool(result.get("ok")),
        "timeout": bool(result.get("timeout", False)),
        "elapsed_seconds": result.get("elapsed_seconds"),
        "source": "live",
        "counts_toward_ready": bool(counts_toward_ready),
    }
    if reviewer_id is not None:
        entry["reviewer_id"] = reviewer_id
    ledger_append(directory, entry)
    return result


# ── D5：评审身份机械校验（2026-11-24 加）────────────────────────────────────
# 以前「评审席与实现器是否真由不同模型/供应商执行」只靠卡片配置约定，无机械验证；
# `--model X` 这类参数实测可能被静默忽略（不报错、内容正常、实际换了档）。D5 做三件事：
#   ① MODEL= 首行自证（opt-in，由卡片字段 require_model_selfreport 控制）
#   ② reviewer 与 sailor 的 (provider, model) 二元组必须不同源
#   ③ 放行判据写死 ≥2/3 有效通过票；平票/缺票/身份不符/同源自评一律不放行
#
# ⚠️ 身份自证是**弱证据，不是强身份证明**：`MODEL=` 由模型自己写出，模型可以撒谎，
#    它只能配合行为指纹拦「派发说了 X、实际跑的是 Y」这类换模型事故。
#    ⛔ 任何场合不得声称「已验证身份」——本件只提供可审计的票面记录与机械判据。
MODEL_SELFREPORT_RE = re.compile(r"^MODEL=(\S+)\s*$")


def model_pair(entry):
    """把 {"provider":..., "model":...} 归一成二元组；不合法返回 None（⛔ 不猜、不兜底）。"""
    if not isinstance(entry, dict):
        return None
    provider = str(entry.get("provider") or "").strip()
    model = str(entry.get("model") or "").strip()
    if not provider or not model:
        return None
    return (provider, model)


def parse_model_selfreport(output):
    """读评审输出首行的 `MODEL=<provider/model>` 自报；没有返回 None。

    看的是**第一个非空行**（容忍开头空行），格式不匹配即视为没自报——
    ⛔ 不全文搜索：自报必须是首行约定，夹在正文中间的 MODEL= 不算数。
    """
    if not output:
        return None
    for line in output.splitlines():
        if not line.strip():
            continue
        found = MODEL_SELFREPORT_RE.match(line.strip())
        return found.group(1) if found else None
    return None


def run_review_votes(directory, task, stage, cwd, deadline=None):
    """跑评审席并做身份机械校验（D5），只认真实可核的票。

    「有效」＝ 票面 reviewer_id 与注册一致 **且** 身份校验（②不同源）通过
            **且** 自报匹配（①，若启用）。
    放行判据（③）：pass_count * 3 >= valid_total * 2（≥2/3），且 valid_total 必须
    等于注册席位数（缺票不算有效票）。平票、缺票、身份不符、同源自评一律不放行，
    blocked_reason 四种情形各不相同，⛔ 不许一句通用话盖住。

    返回里带 `ledger_votes`：每票的 reviewer_id/verdict/valid/reason/provider/model/
    selfreported_model/at，由调用方（run_task）并进预算账本 review_votes 数组落盘，
    ⛔ 不能只在内存里聚合——人要看得到每一票为什么算/不算。
    """
    reviewers = task["reviewer_ids"]
    reviewer_models = task.get("reviewer_models") or []
    sailor_pair = model_pair(task.get("sailor_model"))
    require_selfreport = bool(task.get("require_model_selfreport"))
    identity_active = bool(reviewer_models) and sailor_pair is not None
    votes = []
    for index, (reviewer_id, command) in enumerate(zip(reviewers, task["review_commands"])):
        expected = model_pair(reviewer_models[index]) if index < len(reviewer_models) else None
        extra_env = {"AURORA_REVIEWER_ID": reviewer_id}
        if require_selfreport and expected:
            # ①：把期望的 provider/model 二元组传进命令侧，要求首行 MODEL= 自证。
            extra_env["AURORA_REQUIRE_MODEL_SELFREPORT"] = "1"
            extra_env["AURORA_EXPECTED_MODEL"] = f"{expected[0]}/{expected[1]}"
        result = run_stage_command(
            directory, task, stage, command, cwd, counts_toward_ready=True,
            deadline=deadline,
            extra_env=extra_env,
            reviewer_id=reviewer_id,
        )
        verdict = "unknown"
        if result["ok"]:
            for line in reversed((result.get("output") or "").splitlines()):
                if not line.strip():
                    continue
                try:
                    response = json.loads(line)
                except json.JSONDecodeError:
                    break
                if isinstance(response, dict) and response.get("reviewer_id") == reviewer_id:
                    candidate = response.get("verdict")
                    if candidate in {"pass", "fail", "abstain"}:
                        verdict = candidate
                break
        selfreported = parse_model_selfreport(result.get("output"))
        valid = verdict != "unknown"
        reason = None
        if not valid:
            reason = "command_failed" if not result["ok"] else "no_matching_vote"
        if identity_active and expected == sailor_pair:
            # ②：reviewer 与实现器同源 ⇒ 这票不是独立评审，作废。只比二元组，不比别的。
            valid = False
            reason = "same_source_as_sailor"
        elif require_selfreport and expected:
            # ①：自报是弱证据（见文件头注释）——能拦换模型事故，但不是强身份证明。
            if selfreported is None:
                valid = False
                reason = "model_not_reported"
            elif selfreported != f"{expected[0]}/{expected[1]}":
                valid = False
                reason = "model_mismatch"
        votes.append({
            "reviewer_id": reviewer_id,
            "command": command,
            "verdict": verdict,
            "valid": valid,
            "reason": reason,
            "provider": expected[0] if expected else None,
            "model": expected[1] if expected else None,
            "selfreported_model": selfreported,
            "result": result,
        })
    valid_total = sum(1 for vote in votes if vote["valid"])
    pass_count = sum(1 for vote in votes if vote["valid"] and vote["verdict"] == "pass")
    required_pass = -(-valid_total * 2 // 3)  # ⌈valid_total * 2 / 3⌉
    invalid_reasons = {vote["reason"] for vote in votes if vote["reason"]}
    if "same_source_as_sailor" in invalid_reasons:
        blocked_reason = "review_identity_mismatch"
    elif invalid_reasons & {"model_mismatch", "model_not_reported"}:
        blocked_reason = "review_model_mismatch"
    elif valid_total < len(reviewers):
        blocked_reason = "review_quorum_not_reached"
    elif pass_count * 3 < valid_total * 2:
        blocked_reason = "review_tie"
    else:
        blocked_reason = None
    ledger_votes = [{
        "at": utc_now(),
        "stage": stage,
        "reviewer_id": vote["reviewer_id"],
        "verdict": vote["verdict"],
        "valid": vote["valid"],
        "reason": vote["reason"],
        "provider": vote["provider"],
        "model": vote["model"],
        "selfreported_model": vote["selfreported_model"],
    } for vote in votes]
    return {
        "votes": votes,
        "ledger_votes": ledger_votes,
        "quorum": len(reviewers),  # 注册席位（仅供参考）；放行看 valid_total 与 2/3 判据，⛔ 不是半数
        "registered_seats": len(reviewers),
        "valid_total": valid_total,
        "required_pass": required_pass,
        "pass_count": pass_count,
        "passed": blocked_reason is None,
        "blocked_reason": blocked_reason,
        "identity_check": "active" if identity_active else "skipped_no_model_declared",
        "selfreport": "enabled" if require_selfreport else "disabled",
    }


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
    started = time.monotonic()
    proc = None
    try:
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            start_new_session=True,
        )
        output, _ = proc.communicate(timeout=timeout)
        return {
            "ok": proc.returncode == 0,
            "exit": proc.returncode,
            "output": output[-8000:],
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
    except subprocess.TimeoutExpired:
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                output, _ = proc.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                output, _ = proc.communicate()
        return {
            "ok": False,
            "exit": None if proc is None else proc.returncode,
            "timeout": True,
            "output": (output or "")[-8000:],
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }


def scan_violations(changes, task):
    """按白名单与保护路径扫改动面（纯函数，便于每轮重算，⛔ 不缓存中途快照）。"""
    violations = []
    for path in changes:
        if not is_within(path, task["allowed_paths"]):
            violations.append({"type": "outside_allowlist", "path": path})
        if is_within(path, task["protected_paths"]):
            violations.append({"type": "protected_path", "path": path})
    return violations


def can_skip_implement(prior_receipt, worktree_path):
    """续跑时能不能跳过实现器（2026-11-24 加）。

    **为什么只跳实现器，不跳 build/test**：实现器是模型调用，一次几毛到几块；build/test 是
    shell 命令，几秒。所以「重跑 build/test 确认 worktree 还是好的」几乎免费，而「重跑实现器」
    是真花钱。同类的 Temporal／Dagster 也是这个思路：从失败的节点续跑，不重跑已完成的。

    四个条件全满足才跳，⛔ 少一条就老实重跑实现器：
      1. 上一轮确实跑过实现器，且它成功了（`step == 0`）——否则代码可能是半成品。
      2. 上一轮 build 和 test 都过了（`build == 0 and test == 0`）——证明这份代码是好的。
      3. 上一轮卡在评审或目标，不是卡在测试——测试红说明代码有问题，得让实现器修。
      4. worktree 指纹与上一轮一致——人可能手工改过文件，改过就不认旧结论。

    返回 (能不能跳, 一句话原因)。原因要进日志，⛔ 不能悄悄跳。
    """
    if not prior_receipt:
        return False, "没有上一轮回执，无从对账"
    if not worktree_path.exists():
        return False, "worktree 不在了"
    attempts = prior_receipt.get("attempts") or []
    if not attempts:
        return False, "上一轮没有 attempt 记录"
    last = attempts[-1]
    if last.get("step") != 0:
        return False, f"上一轮实现器没成功（step={last.get('step')}），代码可能是半成品"
    if last.get("build") != 0 or last.get("test") != 0:
        return False, (f"上一轮 build/test 没过（build={last.get('build')} "
                       f"test={last.get('test')}），得让实现器修")
    if last.get("review") == "pass" and last.get("goal") in {"pass", "not_declared", "ignored_no_check"}:
        return False, "上一轮其实是全绿的，没有可跳的东西"
    reviewed = prior_receipt.get("fingerprint")
    if not reviewed:
        return False, "上一轮回执没记指纹（旧版本留下的），无法确认 worktree 没被动过"
    if worktree_fingerprint(worktree_path) != reviewed:
        return False, "worktree 内容与上一轮不一致（可能被人改过），不认旧结论"
    return True, (f"上一轮实现/build/test 都过了（step=0 build=0 test=0），"
                  f"只卡在 review={last.get('review')}／goal={last.get('goal')}；"
                  f"worktree 指纹未变，跳过实现器省钱")


def acceptance_fingerprint(task):
    """卡上「判什么算过」的指纹：acceptance／goal／goal_check 三者。

    resume 时拿它比对，就能回答「人是不是改了验收标准」——
    以前无条件复用旧 worktree，改了标准再 resume 等于拿旧代码验新标准（已知缺口 #4）。
    """
    payload = {
        "acceptance": task.get("acceptance"),
        "goal": task.get("goal"),
        "goal_check": task.get("goal_check"),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def evaluate_escalation(directory, task, worktree_path, attempts, tests_ok, review_results,
                        reviews_pass, goal_result, deadline=None):
    """分歧闸（L1）：只在三种**可计算**情况下升级，⛔ 不接受「模型觉得难」。

    抽成函数是为了让「次数用尽停卡」那条路径也能产出诊断——以前评审一挂就直接
    attempts_exhausted 返回，人连 escalation.json 都拿不到，等于夜里报废且不知为什么。
    评审席（panel_commands）有分歧检测权、**没有通过权**：只产出 settled/split，
    ⛔ 永远不写 state、不进 ready 合取。
    """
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
    if not triggers:
        return escalation
    panel_commands = task.get("panel_commands") or []
    if not panel_commands:
        escalation["verdict"] = "no_panel"
        escalation["note"] = "触发了分歧闸但卡上没给 panel_commands；保持原判，等人定夺"
    else:
        # 串行＋盲评：一次只开一席，出现互斥或两席一致就停。
        # 盲＝后席只拿到 `AURORA_PANEL_SEAT` 与同一份证据，⛔ 不拿前席 verdict 喂它
        # （锚定会把「席位数＝独立意见来源」做成假的）。
        seats = []
        budget = int(task.get("panel_budget") or 0)
        started = time.monotonic()  # ⛔ 别用 time.time()：和 monotonic 相减会得出巨大的负数剩余时间，预算永远用不完
        stop_reason = "seats_exhausted"
        for index, command in enumerate(panel_commands, start=1):
            elapsed = time.monotonic() - started
            remaining = float(task["timeout_seconds"])
            if budget:
                remaining = min(remaining, budget - elapsed)
            if deadline is not None:
                remaining = min(remaining, deadline - time.monotonic())
            if remaining <= 0:
                stop_reason = "budget_exhausted"
                break
            env = stage_env(task, "panel")
            env["AURORA_PANEL_SEAT"] = str(index)
            seat = run_command(command, worktree_path, remaining, env=env)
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
        escalation["panel_elapsed"] = round(time.monotonic() - started, 3)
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
    return escalation


def run_task(repo, task_id, cost=None, resume=False, rework=False, as_json=False):
    # 按阶段续跑（2026-11-24 加）：默认 False＝老实重跑实现器。只有 resume 分支会置 True。
    skip_implement = False
    _, tasks = load_tasks(repo)
    task = next((item for item in tasks if item["id"] == task_id), None)
    if task is None:
        # 打错 id 是最常见的新手坑；⛔ 别只说「找不到」，把可选的列出来。
        available = [item["id"] for item in tasks]
        raise AuroraError(
            f"task not found: {task_id!r}",
            fix=(f"卡集里现有这些 id：{', '.join(available)}"
                 if available else "卡集是空的，先 `init --file <你的卡集.json>` 写卡"),
        )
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
            "cost": None if cost is None else float(cost),
            "cost_source": "caller" if cost is not None else "unknown",
            "updated_at": utc_now(),
        }
        write_receipt(directory / "evidence" / "receipt.json", receipt)
        (directory / "evidence" / "result.md").write_text(
            "# 未运行（前置预检拒）\n\n"
            + "\n".join(
                f"- `{item['code']}`：{item['detail']}\n  - fix：{item.get('fix', '（未给修法，按 refusals 字段自查）')}"
                for item in blocking)
            + "\n",
            encoding="utf-8",
        )
        save_task(repo, task, "stuck", evidence=receipt)
        log(directory, "STOP preflight refused: " + ",".join(item["code"] for item in blocking))
        if as_json:
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return EXIT_PREFLIGHT

    # 单写者锁（2026-11-23 加）：同一 task 同时只允许一个 run。拿不到锁立即退出，
    # ⛔ 不改状态——并发下写 task.json 本身就是事故。
    try:
        lock_handle = filelock.open_locked(directory / ".lock", blocking=False)
    except filelock.LockBusy:
        print(f"run_locked: {task_id} 已被另一个 run 持有", file=sys.stderr)
        return EXIT_LOCKED

    cost_so_far = None if cost is None else float(cost)
    # 预算账本（D2）：这张卡的「已用尝试次数／累计花费」记在磁盘上，⛔ 不随进程结束消失。
    # ⛔ 与 `evidence/ledger.jsonl` 分开：那份记每条命令的事实，这份记预算。
    ledger = read_ledger(directory)
    ledger["task_id"] = task_id
    if cost_so_far is not None:
        # --cost 是「这次运行之前已经花掉的绝对数」⇒ 取历史最大值，⛔ 不累加（免得续跑重复计）。
        ledger["cost_declared"] = max(float(ledger.get("cost_declared") or 0.0), cost_so_far)
    max_attempts = int(task.get("max_attempts", 1))
    cost_ceiling = float(task["cost_ceiling"])
    if cost_so_far is not None and cost_so_far > cost_ceiling:
        receipt = {
            "task_id": task_id,
            "state": "stuck",
            "reason": "cost_ceiling",
            "blocked_reason": "cost_ceiling",
            "cost": cost_so_far,
            "cost_source": "caller",
            "cost_ceiling": cost_ceiling,
            "updated_at": utc_now(),
        }
        write_receipt(directory / "evidence" / "receipt.json", receipt)
        ledger["skipped_reason"] = "cost_ceiling"
        write_ledger(directory, ledger)
        save_task(repo, task, "stuck", evidence=receipt)
        log(directory, "STOP cost_ceiling exceeded")
        return REASON_EXIT["cost_ceiling"]

    worktree_record = directory / "task.json"
    old_record = read_json(worktree_record) if worktree_record.exists() else {}

    def apply_budget(reason):
        """换段（有人明确换标准／明确重来）＋查尝试预算（D2）。

        返回 True＝可以继续跑；False＝预算用尽（回执与账本已写好，调用方直接返回即可）。
        ⛔ 裸 resume 不换段：它不是重置按钮。以前每次 resume 都把 attempts 归零，
        等于 max_attempts 只管第一次那一轮，续跑可以无限重来。
        """
        nonlocal ledger
        if reason:
            ledger = start_episode(ledger, reason)
            write_ledger(directory, ledger)
            log(directory, f"attempt budget 新起一段（{reason}）：本段尝试次数从头算，⛔ 历史一条都没删",
                event="episode", episode=ledger["episode"], reason=reason)
        used = len(episode_attempts(ledger, ledger["episode"]))
        if used < max_attempts:
            return True
        receipt = {
            "task_id": task_id,
            "state": "stuck",
            "reason": "attempts_exhausted",
            "blocked_reason": "max_attempts",
            "attempts_used": used,
            "attempts_total": len(ledger.get("attempts") or []),
            "max_attempts": max_attempts,
            "episode": ledger["episode"],
            "acceptance_fingerprint": acceptance_fingerprint(task),
            "cost": cost_so_far,
            "cost_source": "caller" if cost_so_far is not None else "unknown",
            "updated_at": utc_now(),
        }
        write_receipt(directory / "evidence" / "receipt.json", receipt)
        ledger["skipped_reason"] = "max_attempts"
        write_ledger(directory, ledger)
        save_task(repo, task, "stuck", evidence=receipt,
                  worktree=old_record.get("worktree"), branch=old_record.get("branch"))
        (directory / "evidence" / "result.md").write_text(
            "# 未运行（尝试次数已达上限）\n\n"
            f"- 本段已用 {used}/{max_attempts} 次尝试；⛔ 续跑不是重置按钮。\n"
            "- 要重来：`run --task <id> --resume --rework`（显式丢弃旧 worktree 重来），或换一张新卡。\n",
            encoding="utf-8",
        )
        log(directory, f"STOP attempts 已达上限（{used}/{max_attempts}），不再启动新一轮",
            event="stop", reason="max_attempts", attempts_used=used, max_attempts=max_attempts)
        return False
    # 状态门（2026-11-23 加）：只有 pending 能进 run。其余态（含 stuck／committed）一律拒，
    # 要重跑须人工 `init` 重置（⛔ 别靠改 task.json 的 state 口令绕过）。
    prior_state = old_record.get("state", "pending")
    reply_info = None
    # 换段的来由（D2）：人明确换标准／明确重来 ⇒ 上一段的尝试作废，本段预算从头算。
    # ⛔ 裸 resume **不**换段——它不是重置按钮（这正是本条要修的绕过）。
    episode_reason = None
    if prior_state == "stuck" and (resume or rework):
        # --rework 单独给也当 resume 处理：它本来就是「丢掉旧 worktree 重来」，
        # ⛔ 不该因为少写一个 --resume 就什么都不做。
        resume = True
        # resume（2026-11-23 加）：复用原 worktree 与改动，⛔ 不重新 checkout、⛔ 不清空已实现的代码。
        # 这是「重跑」的唯一正确入口——`init` 是换卡集，用它来重跑会丢 worktree 字段（实测会报
        # worktree already exists）。
        log(directory, "resume from stuck（尝试次数不归零：沿用持久账本，worktree 保留）")
        # 验收标准对账（2026-11-23 晚，补已知缺口 #4）：以前无条件复用旧 worktree，
        # 人改了 acceptance／goal 再 resume，等于拿旧代码去验新标准——验过了也是假的。
        # 现在比指纹：标准变了就不许裸续跑，要么 --rework 明确重来，要么把标准改回去。
        # 指纹从 evidence/receipt.json 读：task.json 的 evidence 只是摘要，不带这个字段。
        previous_acceptance = None
        prior_receipt = directory / "evidence" / "receipt.json"
        if prior_receipt.exists():
            try:
                previous_acceptance = read_json(prior_receipt).get("acceptance_fingerprint")
            except (json.JSONDecodeError, ValueError, OSError):
                previous_acceptance = None
        if not previous_acceptance:
            previous_acceptance = (old_record.get("evidence") or {}).get("acceptance_fingerprint")
        current_acceptance = acceptance_fingerprint(task)
        acceptance_changed = bool(previous_acceptance and previous_acceptance != current_acceptance)
        # 自判断（2026-11-24 改，DX 批）：以前标准变了就拒跑，要人再补一个 --rework。
        # 但「标准改了」这件事机器自己看得见，⛔ 没理由让人记住两个开关的组合。
        # 现在 --resume 自己判断：标准变了就按新标准重来，并在日志里说清楚为什么。
        # `--rework` 保留为「强制重来」——标准没变但人就是想丢掉旧 worktree 时用。
        if acceptance_changed:
            log(directory, "acceptance changed：旧 worktree 是按旧标准写的，自动按新标准重来")
            episode_reason = "acceptance_changed"
        elif rework:
            log(directory, "rework：按你的要求丢弃旧 worktree 重来（验收标准未变）")
            episode_reason = "rework"
        # 预算闸（D2）放在 destructive 之前：没预算就别动旧 worktree。
        if not apply_budget(episode_reason):
            return EXIT_ATTEMPTS
        if acceptance_changed or rework:
            old_worktree = old_record.get("worktree")
            old_branch = old_record.get("branch")
            if old_worktree:
                lock = repo_lock(repo)
                try:
                    run_git(repo, "worktree", "remove", "--force", str(old_worktree))
                finally:
                    release_lock(lock)
            if old_branch:
                lock = repo_lock(repo)
                try:
                    run_git(repo, "branch", "-D", old_branch)
                finally:
                    release_lock(lock)
            old_record = {}
        # 人的答复（乙批）：有就注入所有后续阶段（$AURORA_REPLY），没有就明说在裸续跑——
        # ⛔ 不因为缺答复就拒跑（人可能已在别处解决了问题），但回执要记下这次是等了谁／没等到。
        # 按阶段续跑（2026-11-24 加）：上一轮实现/build/test 都过了、只卡在评审或目标时，
        # 续跑不该再烧一遍实现器。判断放在这里，结论带进下面的循环。
        # ⛔ 只在「标准没变、worktree 没被 --rework 丢掉」时才算——重来了就没有旧结论可认。
        if not (acceptance_changed or rework):
            prior_receipt_for_skip = None
            if prior_receipt.exists():
                try:
                    prior_receipt_for_skip = read_json(prior_receipt)
                except (json.JSONDecodeError, ValueError, OSError):
                    prior_receipt_for_skip = None
            skip_implement, skip_reason = can_skip_implement(
                prior_receipt_for_skip, Path(old_record.get("worktree") or "")
            )
            log(directory, ("skip implement：可以跳过实现器 —— " if skip_implement
                            else "no skip：老实重跑实现器 —— ") + skip_reason,
                event="resume_decision", skip_implement=skip_implement, reason=skip_reason)
        reply_info = read_reply(directory)
        if reply_info:
            os.environ["AURORA_REPLY"] = str(reply_info["text"])
            log(directory, f"reply from {reply_info.get('from')} at {reply_info.get('at')}（已注入 $AURORA_REPLY）")
        else:
            log(directory, "resume without reply（没有 reply.json：这次是裸续跑）")
    elif prior_state != "pending":
        print(f"state_gate: {task_id} 当前 {prior_state}，只有 pending 可进 run", file=sys.stderr)
        if prior_state == "stuck":
            print(f"  fix：这张卡停住了，要续跑用 `run --task {task_id} --resume`"
                  f"（标准改过它会自己重来；想强制丢掉旧 worktree 再加 --rework）", file=sys.stderr)
        elif prior_state == "ready_to_commit":
            print(f"  fix：这张卡已经跑完在等你签字，用 `commit --task {task_id} --yes`", file=sys.stderr)
        elif prior_state == "committed":
            print(f"  fix：已经提交过了；要重跑就换一张新卡（⛔ 别改 task.json 的 state）", file=sys.stderr)
        else:
            print(f"  fix：`init --file <卡集.json>` 换卡集会重置成 pending（⛔ 会丢 worktree 字段）", file=sys.stderr)
        return EXIT_STATE_GATE

    # ── 预算闸（D2）：pending 这条路是新开的一段（换卡集重开／首次跑）──────────
    # 换段只有三种来由，每一种都留痕（`ledger.episodes`）：换卡集重开／人改了验收标准／人明确 --rework。
    # ⛔ 裸 `--resume` **不**换段——它不是重置按钮。以前每次 resume 都把 attempts 归零，
    #    等于 max_attempts 只管第一次那一轮，续跑可以无限重来（D2 的病根）。
    if prior_state == "pending":
        if not apply_budget("initial"):
            return EXIT_ATTEMPTS
    attempts_used = len(episode_attempts(ledger, ledger["episode"]))

    deadline = (
        time.monotonic() + float(task["total_timeout_seconds"])
        if task.get("total_timeout_seconds") is not None else None
    )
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
            "cost_source": "caller" if cost_so_far is not None else "unknown",
            "updated_at": utc_now(),
        }
        write_receipt(directory / "evidence" / "receipt.json", receipt)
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

    # 尝试循环（2026-11-23 加，L0；同日放宽：评审与目标也进循环）。
    # 以前 build/test 一过就跳出循环，评审或 goal 一挂直接 stuck——max_attempts 一次都没用上，
    # 夜间无人值守等于「稍有不顺就报废」。现在每一轮都跑到 ready 的全部条件：
    # 实现/修复 → build → test →（build/test 过了才跑评审与 goal，省钱）→ 判全绿。
    # 任何一环不过且还有剩余次数，就进下一轮跑 fix_command。
    fix = task.get("fix_command")
    max_attempts = int(task.get("max_attempts", 1))
    approval = task.get("approval_policy", "legacy_all")
    majority = approval == "majority"
    no_review = approval == "none"
    attempts = []
    implementation = None
    build_result = test_result = None
    review_results = []
    acceptance_reviews = None
    reviews_pass = False
    acceptance_pass = True
    goal_result = None
    goal_status = "not_declared"
    goal_pass = True
    changes = []
    violations = []
    cost_blocked = False
    cost_blocked_at = None
    while True:
        # 成本闸（D1）：每轮开始前查一次累计花费——超了就不再启动下一轮。
        # 比的是**已知花费**：调用方声明的（--cost）＋各阶段命令自报的实测值。
        # ⛔ 没自报的那部分算未知，⛔ 不当 0 装——回执里 cost_source 会说清来源。
        effective_cost = round(
            float(ledger.get("cost_declared") or 0.0) + float(ledger.get("cost") or 0.0), 6)
        if effective_cost > cost_ceiling:
            cost_blocked = True
            cost_blocked_at = effective_cost
            log(directory, f"STOP cost_ceiling：累计花费 {effective_cost} 已超上限 {cost_ceiling}，本轮不启动",
                event="cost_gate", blocked_reason="cost_ceiling",
                cost=effective_cost, ceiling=cost_ceiling)
            break
        run_index = len(attempts) + 1
        # attempt 是**本段**里的第几次尝试（跨 run 连号）：resume 接着数，⛔ 不从头数。
        attempt = attempts_used + run_index
        stage = "implement" if run_index == 1 else "fix"
        step_command = implement if run_index == 1 else fix
        if run_index > 1 and not step_command:
            break
        if run_index == 1 and skip_implement:
            # 跳过实现器（2026-11-24 加）：上一轮实现/build/test 都过了、只卡在评审或目标，
            # 且 worktree 指纹未变。这里造一个「已通过」的合成结果，让后面的 build/test
            # 照常跑一遍确认代码还是好的——build/test 是 shell 命令，几乎免费。
            # ⛔ 不伪造 exit=0 之外的任何东西：回执里记 skipped=True，人一眼看得出这轮没跑实现器。
            log(directory, "skip implement：本轮不跑实现器，直接进 build/test 复核",
                event="skip_implement", reason="reused_prior_implementation")
            step = {"ok": True, "exit": 0, "skipped": True,
                    "reason": "reused_prior_implementation"}
            implementation = step
            save_task(repo, task, "testing", worktree=worktree, branch=branch)
        else:
            save_task(repo, task, "implementing" if run_index == 1 else "fixing", worktree=worktree, branch=branch)
            step = run_stage_command(directory, task, stage, step_command, worktree_path,
                                     counts_toward_ready=False, deadline=deadline)
            if run_index == 1:
                implementation = step
        save_task(repo, task, "testing", worktree=worktree, branch=branch)
        build_result = run_stage_command(directory, task, "build", build, worktree_path,
                                         counts_toward_ready=True, deadline=deadline)
        test_result = run_stage_command(directory, task, "test", test, worktree_path,
                                        counts_toward_ready=True, deadline=deadline) if build_result["ok"] else {"ok": False, "exit": None, "skipped": True}
        tests_ok = bool(build_result["ok"] and test_result["ok"])
        # 评审与目标只在 build/test 过了才跑：测试就红的时候评审没有意义，先省钱。
        if tests_ok:
            save_task(repo, task, "reviewing", worktree=worktree, branch=branch)
            if no_review:
                # approval_policy=none（2026-11-23 放宽）：卡上显式声明「这活不需要独立评审」，
                # 退化为单模型连续尝试。⛔ 这不是偷偷跳过评审——回执记 review_waived，
                # 且 commit 仍要人工签字，不可逆动作的边界一点没松。
                reviews_pass = True
                acceptance_pass = True
                review_results = []
                acceptance_reviews = None
            elif majority:
                acceptance_reviews = run_review_votes(
                    directory, task, "acceptance_review", worktree_path, deadline=deadline
                )
                review_results = run_review_votes(
                    directory, task, "review", worktree_path, deadline=deadline
                )
                reviews_pass = review_results["passed"]
                acceptance_pass = acceptance_reviews["passed"]
                # D5④：每票落预算账本 review_votes 数组（可审计）——并进本轮账本，
                # 随 attempts 在同一次原子写（write_ledger）里落盘，⛔ 不另开写路径、
                # ⛔ 不在 run_review_votes 里直接写（那样会与本轮账本写互踩、丢票）。
                for vote_set in (acceptance_reviews, review_results):
                    ledger.setdefault("review_votes", []).extend(vote_set.get("ledger_votes") or [])
            else:
                review_results = []
                for command in task.get("review_commands", []):
                    review_results.append({
                        "command": command,
                        "result": run_stage_command(directory, task, "review", command, worktree_path,
                                                    counts_toward_ready=True, deadline=deadline),
                    })
                reviews_pass = bool(review_results) and all(item["result"]["ok"] for item in review_results)
                acceptance_pass = True
            goal = task.get("goal")
            goal_check = task.get("goal_check")
            goal_result = None
            if goal_check:
                goal_result = run_stage_command(directory, task, "goal", goal_check, worktree_path,
                                                counts_toward_ready=True, deadline=deadline)
                goal_status = "pass" if goal_result["ok"] else "fail"
            elif goal:
                # 声明了 goal 却没给 goal_check：以前是 missing_check ⇒ 整卡 stuck。
                # 放宽：goal 本来就不进裁决（只是人可读的终局描述），缺验证手段不该让夜间报废。
                # 记 goal_ignored 留痕，按「没声明」处理，⛔ 不补判通过。
                goal_status = "ignored_no_check"
            else:
                goal_status = "not_declared"
            goal_pass = goal_status in {"not_declared", "ignored_no_check"} or bool(goal_result and goal_result["ok"])
        else:
            # 测试没过就不跑评审：本轮判红，等下一轮修完再评（省一轮评审钱）。
            reviews_pass = False
            acceptance_pass = False
            goal_status = "not_declared"
            goal_pass = False
        changes = changed_paths(worktree_path)
        violations = scan_violations(changes, task)
        # 实现/修复这一步本身也必须成功：它超时或非零退出，后面 build/test 碰巧过了也不算这轮绿
        # （旧口径如此，放宽的是「评审与目标进循环」，⛔ 不是「实现器挂了也算过」）。
        step_ok = bool(step["ok"])
        round_ok = step_ok and tests_ok and reviews_pass and acceptance_pass and goal_pass and not violations
        # 本轮实测花费（D1）：各阶段命令自报多少就算多少，⛔ 没自报的不当 0 装。
        round_cost, cost_reported = measure_round_cost(
            step, build_result, test_result,
            *review_outputs(review_results), *review_outputs(acceptance_reviews),
            goal_result or {},
        )
        ledger["cost"] = round(float(ledger.get("cost") or 0.0) + round_cost, 6)
        attempts.append({
            "attempt": attempt,
            "stage": stage,
            "step": step["exit"],
            "build": build_result["exit"],
            "test": test_result["exit"],
            "review": "pass" if reviews_pass else "fail",
            "goal": goal_status,
            "ok": round_ok,
            "cost": round_cost,
        })
        # 预算账本（D2）：这一条进账本就再也删不掉——续跑接着数，⛔ 不许从头数。
        ledger.setdefault("attempts", []).append({
            "episode": ledger["episode"],
            "attempt": attempt,
            "stage": stage,
            "ok": round_ok,
            "cost": round_cost,
            "cost_reported_by": cost_reported,
            "at": utc_now(),
        })
        write_ledger(directory, ledger)
        log(directory, f"attempt {attempt}/{max_attempts} stage={stage} step={step['exit']} "
                       f"build={build_result['exit']} test={test_result['exit']} "
                       f"review={'pass' if reviews_pass else 'fail'} goal={goal_status}",
            event="attempt", attempt=attempt, max_attempts=max_attempts, stage=stage,
            step_exit=step["exit"], build_exit=build_result["exit"], test_exit=test_result["exit"],
            review="pass" if reviews_pass else "fail", goal=goal_status, ok=round_ok,
            skipped_implement=bool(step.get("skipped")),
            cost=round_cost,
            # 耗时（2026-11-24 加）：以前只能靠人肉看时间戳相减。现在直接可算。
            elapsed={"step": step.get("elapsed_seconds"),
                     "build": build_result.get("elapsed_seconds"),
                     "test": test_result.get("elapsed_seconds")})
        if round_ok or attempt >= max_attempts:
            break

    # D5：评审停卡的细因。四种 blocked_reason 各不相同，⛔ 不许一句通用话盖住四种情形。
    # 验收/评审两席的停因按「验收席优先」报出——两席同源同命令时停因一致，不矛盾。
    review_blocked_reason = None
    identity_check = None
    for vote_set in (acceptance_reviews, review_results):
        if not isinstance(vote_set, dict):
            continue
        if review_blocked_reason is None and vote_set.get("blocked_reason"):
            review_blocked_reason = vote_set["blocked_reason"]
        if identity_check is None and vote_set.get("identity_check"):
            identity_check = vote_set["identity_check"]

    if cost_blocked:
        # 成本闸拦下的（D1）：这一轮**没有启动**（外部命令一条没跑）。
        # ⛔ 不改裁决口径：只是把「为什么停」说清楚——blocked_reason=cost_ceiling，账本记 skipped_reason。
        receipt = {
            "task_id": task_id,
            "state": "stuck",
            "reason": "cost_ceiling",
            "blocked_reason": "cost_ceiling",
            "attempts": attempts,
            "acceptance_fingerprint": acceptance_fingerprint(task),
            "implementation": implementation,
            "build": build_result or {},
            "test": test_result or {},
            "reviews": review_results,
            "acceptance_reviews": acceptance_reviews,
            "goal": {"goal": task.get("goal"), "status": goal_status, "check": goal_result},
            "changes": changes,
            "violations": violations,
            "cost": cost_so_far,
            "cost_source": "caller" if cost_so_far is not None else "unknown",
            "cost_measured": round(float(ledger.get("cost") or 0.0), 6),
            "cost_effective": cost_blocked_at,
            "cost_ceiling": cost_ceiling,
            "updated_at": utc_now(),
        }
        write_receipt(directory / "evidence" / "receipt.json", receipt)
        ledger["skipped_reason"] = "cost_ceiling"
        write_ledger(directory, ledger)
        save_task(repo, task, "stuck", evidence=receipt, worktree=worktree, branch=branch)
        (directory / "evidence" / "result.md").write_text(
            "# 天明渡航次报告\n\n"
            f"- Task: `{task_id}`\n"
            "- State: `stuck`\n"
            f"- Blocked: `cost_ceiling`（累计花费 {cost_blocked_at} > 上限 {cost_ceiling}）\n"
            f"- Attempts: {len(attempts)}/{max_attempts}\n"
            "- ⛔ 成本闸拦下的这一轮**没有启动**：外部命令一条没跑。\n",
            encoding="utf-8",
        )
        log(directory, f"STOP cost_ceiling（累计 {cost_blocked_at} > 上限 {cost_ceiling}）",
            event="stop", reason="cost_ceiling", blocked_reason="cost_ceiling",
            cost=cost_blocked_at, ceiling=cost_ceiling)
        return REASON_EXIT["cost_ceiling"]

    if not attempts[-1]["ok"]:
        # 次数用尽（或没给 fix_command 只跑了一轮）才停。细分原因留在 blocking_stage，
        # 让人一眼看出「是测试红、评审红还是目标没达成」——停因分级仍按 attempts_exhausted 归 rework。
        if not tests_ok:
            blocking_stage = "tests_fail"
        elif violations:
            blocking_stage = "violations"
        elif not acceptance_pass:
            blocking_stage = "acceptance_vote"
        elif not reviews_pass:
            blocking_stage = "reviews_vote"
        elif not goal_pass:
            blocking_stage = "goal"
        else:
            blocking_stage = "unknown"
        # 停卡前也跑一次分歧闸：评审一挂就返回的话，人连「为什么挂」的诊断都拿不到。
        # 这一步只写 escalation.json 与回执，⛔ 不改裁决、⛔ 不放行。
        tests_ok_now = bool(build_result["ok"] and test_result["ok"])
        escalation = evaluate_escalation(directory, task, worktree_path, attempts, tests_ok_now,
                                         review_results, reviews_pass, goal_result, deadline=deadline)
        save_task(repo, task, "stuck", evidence={"attempts": attempts, "reason": "attempts_exhausted",
                                                 "blocking_stage": blocking_stage},
                  worktree=worktree, branch=branch)
        write_receipt(directory / "evidence" / "receipt.json", {
            "task_id": task_id,
            "state": "stuck",
            "reason": "attempts_exhausted",
            "blocking_stage": blocking_stage,
            "acceptance_fingerprint": acceptance_fingerprint(task),
            # 指纹（2026-11-24 加）：resume 要靠它判断「worktree 还是不是上一轮验过的那份」。
            # 以前只有成功路径写 fingerprint，停卡路径没有，于是续跑时无从对账。
            "fingerprint": worktree_fingerprint(worktree_path),
            "attempts": attempts,
            "implementation": implementation,
            "build": build_result,
            "test": test_result,
            "reviews": review_results,
            "acceptance_reviews": acceptance_reviews,
            "goal": {"goal": task.get("goal"), "status": goal_status, "check": goal_result},
            "escalation": escalation,
            "changes": changes,
            "violations": violations,
            "cost": cost_so_far,
            "cost_source": "caller" if cost_so_far is not None else "unknown",
            "cost_measured": round(float(ledger.get("cost") or 0.0), 6),
            "cost_ceiling": cost_ceiling,
            "attempts_used": attempts_used + len(attempts),
            "attempts_total": len(ledger.get("attempts") or []),
            "updated_at": utc_now(),
        })
        log(directory, f"STOP attempts exhausted ({len(attempts)}/{max_attempts}) blocking={blocking_stage}",
            event="stop", reason="attempts_exhausted", blocking_stage=blocking_stage,
            attempts_used=len(attempts), max_attempts=max_attempts)
        # 越界优先于「重试用尽」：改动越过白名单是另一类事故，脚本该分开处理。
        return EXIT_VIOLATIONS if blocking_stage == "violations" else EXIT_ATTEMPTS

    # 分歧闸（L1）：抽成 evaluate_escalation，停卡路径与正常路径共用同一份诊断。
    tests_ok = bool(build_result["ok"] and test_result["ok"])
    escalation = evaluate_escalation(directory, task, worktree_path, attempts, tests_ok,
                                     review_results, reviews_pass, goal_result, deadline=deadline)

    # 反馈层（2026-11-23 加，可选）：只收建议，⛔ 退出码不计 ready、⛔ 不驱动状态。
    # 跑完做二次 diff 扫描：worktree 内任何新写入都判 feedback_side_effect——
    # 反馈阶段唯一允许的落点是任务目录的 evidence/feedback.md（在 worktree 之外）。
    feedback = task.get("feedback_command")
    feedback_info = None
    if feedback:
        feedback_result = run_stage_command(directory, task, "feedback", feedback, worktree_path,
                                            counts_toward_ready=False, deadline=deadline)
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
    ready = tests_pass and not violations and acceptance_pass and reviews_pass and goal_pass

    if ready:
        receipt_reason = None
    elif violations:
        receipt_reason = "violations"
    elif not tests_pass:
        receipt_reason = "tests_fail"
    elif not acceptance_pass:
        receipt_reason = "acceptance_vote"
    elif not reviews_pass:
        receipt_reason = "reviews_vote"
    elif not goal_pass:
        receipt_reason = "goal"
    else:
        receipt_reason = "unknown"
    receipt = {
        "task_id": task_id,
        "state": "ready_to_commit" if ready else "stuck",
        "reason": receipt_reason,
        "reply": reply_info,
        "fingerprint": worktree_fingerprint(worktree),
        "acceptance_fingerprint": acceptance_fingerprint(task),
        "worktree": worktree,
        "branch": branch,
        "implementation": implementation,
        "build": build_result,
        "test": test_result,
        "reviews": review_results,
        "acceptance_reviews": acceptance_reviews,
        "approval_policy": task.get("approval_policy", "legacy_all"),
        "review_waived": no_review,
        "warnings": warnings,
        "attempts": attempts,
        "goal": {"goal": task.get("goal"), "status": goal_status, "check": goal_result},
        "escalation": escalation,
        "feedback": feedback_info,
        "changes": changes,
        "violations": violations,
        "cost": cost_so_far,
        "cost_source": "caller" if cost_so_far is not None else "unknown",
        "cost_measured": round(float(ledger.get("cost") or 0.0), 6),
        "cost_ceiling": cost_ceiling,
        "attempts_used": attempts_used + len(attempts),
        "attempts_total": len(ledger.get("attempts") or []),
        "updated_at": utc_now(),
    }
    evidence_dir = directory / "evidence"
    write_receipt(evidence_dir / "receipt.json", receipt, reason=receipt_reason)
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
        f"- Reviews: {'WAIVED（approval_policy=none）' if no_review else ('PASS' if reviews_pass else 'FAIL')}",
        f"- Acceptance votes: {'WAIVED' if no_review else ('PASS' if acceptance_pass else 'FAIL')}",
        f"- Goal: `{goal_status}`" + ("" if goal_result is None else f"（exit {goal_result['exit']}）"),
        f"- Attempts: {len(attempts)}/{max_attempts}",
        f"- Fingerprint: `{receipt['fingerprint']}`",
        f"- Escalation: `{escalation['verdict']}`" + (f"（{', '.join(escalation['triggers'])}）" if escalation["triggers"] else ""),
        f"- Feedback: {feedback_line}",
        f"- Violations: {len(violations)}",
    ]
    (evidence_dir / "result.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    save_task(repo, task, receipt["state"], evidence=receipt, worktree=worktree, branch=branch)
    log(directory, f"result {receipt['state']}",
        event="result", state=receipt["state"], attempts_used=len(attempts),
        fingerprint=receipt.get("fingerprint"))
    if as_json:
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
    if ready:
        return EXIT_OK
    return REASON_EXIT.get(receipt_reason, EXIT_FAIL)


def diff_task(repo, task_id, patch=False, as_json=False):
    """看一张卡改了什么（2026-11-24 加）。

    以前 commit 前想看改动，得自己 `cd .aurora/worktrees/<id>` 再 `git diff`——而
    `commit_task` 里明明已经算过 `changed_paths` 和 `worktree_fingerprint`，数据都在手上，
    就是没给入口。「给我看改动」该是一等命令，不是让人自己去翻。

    默认给统计摘要（每个文件增删行数）；`--patch` 给完整 diff。
    ⛔ 只读：不动 worktree、不改任何状态。
    """
    directory = task_dir(repo, task_id)
    record_path = directory / "task.json"
    if not record_path.exists():
        available = sorted(
            item.name for item in (repo / DEFAULT_STORE / "tasks").iterdir()
            if (item / "task.json").exists()
        ) if (repo / DEFAULT_STORE / "tasks").exists() else []
        raise AuroraError(
            f"没有这张卡：{task_id}",
            fix=("可选的卡：" + "、".join(available)) if available else "先跑 `init --file <卡集.json>`",
        )
    record = read_json(record_path)
    worktree = record.get("worktree")
    if not worktree or not Path(worktree).exists():
        raise AuroraError(
            f"{task_id} 还没有 worktree（没跑过 run）",
            fix=f"先跑 `run --task {task_id}`",
        )
    worktree_path = Path(worktree)
    changes = changed_paths(worktree_path)
    if as_json:
        print(json.dumps({
            "task_id": task_id,
            "state": record.get("state"),
            "worktree": str(worktree_path),
            "changed_paths": changes,
            "fingerprint": worktree_fingerprint(worktree_path),
        }, ensure_ascii=False, indent=2))
        return 0
    if not changes:
        print(f"{task_id}：worktree 里没有改动（和 HEAD 一致）")
        return 0
    print(f"{task_id} 改了 {len(changes)} 个文件（{record.get('state')}）")
    print(f"worktree  {worktree_path}")
    print()
    if patch:
        # --patch：完整 diff。untracked 文件 git diff 看不到，单独列出来并提示。
        tracked = run_git(worktree_path, "diff", "HEAD", "--", *changes)
        if tracked.returncode == 0 and tracked.stdout.strip():
            print(tracked.stdout.rstrip())
        untracked = run_git(worktree_path, "ls-files", "--others", "--exclude-standard")
        new_files = sorted(filter(None, untracked.stdout.splitlines()))
        if new_files:
            print()
            print(f"# 新增文件（git diff 不显示内容，共 {len(new_files)} 个）：")
            for name in new_files:
                print(f"#   {name}")
    else:
        # 默认：每个文件一行增删统计。--numstat 对 untracked 不生效，所以分开算。
        stats = run_git(worktree_path, "diff", "HEAD", "--numstat", "--", *changes)
        seen = set()
        if stats.returncode == 0:
            for line in stats.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) != 3:
                    continue
                added, removed, name = parts
                seen.add(name)
                print(f"  +{added:<6} -{removed:<6} {name}")
        untracked = run_git(worktree_path, "ls-files", "--others", "--exclude-standard")
        for name in sorted(filter(None, untracked.stdout.splitlines())):
            if name in seen:
                continue
            line_count = 0
            try:
                line_count = len((worktree_path / name).read_text(encoding="utf-8", errors="replace").splitlines())
            except OSError:
                pass
            print(f"  +{line_count:<6} {'新文件':<6} {name}")
    print()
    print(f"看完整 diff：diff --task {task_id} --patch")
    return 0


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


def worktree_dirty_files(worktree_path):
    """worktree 里有未提交改动吗？返回文件清单（空列表＝干净）。

    2026-11-24 加（D3）。防的事故：`git worktree remove --force` 会连未提交改动一起丢，
    而人往往不知道里面还有东西——夜间跑完，早上 clean 一下，昨天的半成品就没了。
    ⛔ 只读，不碰盘。
    """
    if not worktree_path or not Path(worktree_path).exists():
        return []
    result = run_git(Path(worktree_path), "status", "--porcelain")
    if result.returncode != 0:
        # 读不出状态时按「脏」处理：宁可不动，也不要盲删。
        return ["<status unreadable: " + (result.stderr or "").strip()[:200] + ">"]
    return [line for line in (result.stdout or "").splitlines() if line.strip()]


def clean_task(repo, task_id, force=False, interactive=None):
    """回收 worktree 与分支。

    脏保护（2026-11-24 加，D3）：worktree 里有未提交改动时，
    ⛔ 既不 remove 也不删分支——打印清单 + 给出后续选项，让人自己决定。
    只有 `--force` **且**交互确认为真才回收。`--force` 单独不够：
    非交互（stdin 关掉／不是 tty）一律不动盘。
    """
    directory = task_dir(repo, task_id)
    record_path = directory / "task.json"
    if not record_path.exists():
        return 0
    record = read_json(record_path)
    worktree = record.get("worktree")
    branch = record.get("branch")
    if worktree:
        dirty = worktree_dirty_files(worktree)
        if dirty:
            if interactive is None:
                interactive = sys.stdin.isatty()
            confirmed = False
            if force and interactive:
                print(f"⚠️ {task_id} 的 worktree 有 {len(dirty)} 处未提交改动：", file=sys.stderr)
                for line in dirty[:40]:
                    print(f"    {line}", file=sys.stderr)
                if len(dirty) > 40:
                    print(f"    …还有 {len(dirty) - 40} 处", file=sys.stderr)
                print("", file=sys.stderr)
                print("丢弃这些改动会永久丢失。要继续吗？输入 yes 确认：", file=sys.stderr)
                try:
                    confirmed = input().strip().lower() == "yes"
                except (EOFError, KeyboardInterrupt):
                    confirmed = False
            if not confirmed:
                # 保留 worktree 与分支，把选项摆出来——⛔ 不替人做决定。
                print(f"clean 未执行：{task_id} 的 worktree 有未提交改动，已原样保留。", file=sys.stderr)
                for line in dirty[:40]:
                    print(f"  {line}", file=sys.stderr)
                if len(dirty) > 40:
                    print(f"  …还有 {len(dirty) - 40} 处", file=sys.stderr)
                print("", file=sys.stderr)
                print("两个选项：", file=sys.stderr)
                print(f"  1) 先保住改动：git -C {worktree} stash 或 commit，再跑 clean --task {task_id}", file=sys.stderr)
                print(f"  2) 确认丢弃：aurora clean --task {task_id} --force（需在交互终端里输入 yes）", file=sys.stderr)
                log(directory, f"clean skipped: worktree dirty ({len(dirty)} files)",
                    event="clean_skipped", reason="worktree_dirty", files=len(dirty))
                return EXIT_CLEAN_DIRTY
        lock = repo_lock(repo)
        try:
            result = run_git(repo, "worktree", "remove", str(worktree))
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
    parser.add_argument("--json", action="store_true",
                        help="机器可读输出（给脚本/CI 用）；默认是人读摘要")
    parser.add_argument("--version", action="version", version=f"Aurora {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    init_parser = sub.add_parser("init")
    init_parser.add_argument("--file", required=True)
    sub.add_parser("dry-run")
    status_parser = sub.add_parser("status")
    status_parser.add_argument("--task", default=None,
                               help="不给就列出所有卡的一行摘要")
    status_parser.add_argument("--json", dest="json_sub", action="store_true",
                               help="吐原始 task.json（给脚本/CI 用）；默认是人读摘要")
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--task", required=True)
    run_parser.add_argument("--cost", default=None, help="known cost spent before this run; omit when unknown")
    run_parser.add_argument("--resume", action="store_true",
                            help="从 stuck 继续，复用原 worktree（⛔ 不要用 init 重跑）")
    run_parser.add_argument("--rework", action="store_true",
                            help="强制丢弃旧 worktree 重来（标准改过时 --resume 会自动这么做，"
                                 "只有标准没变但你想重来时需显式加）")
    run_parser.add_argument("--json", dest="json_sub", action="store_true",
                            help="机器可读输出（给脚本/CI 用）；默认是人读摘要")
    reply_parser = sub.add_parser("reply")
    reply_parser.add_argument("--task", required=True)
    reply_parser.add_argument("--text", required=True, help="人对这张卡的答复（park 之后续跑时注入 $AURORA_REPLY）")
    reply_parser.add_argument("--from", dest="sender", default="human")
    diff_parser = sub.add_parser("diff", help="看一张卡改了什么（commit 前用）")
    diff_parser.add_argument("--task", required=True)
    diff_parser.add_argument("--patch", action="store_true",
                             help="给完整 diff；默认只给每个文件的增删行数")
    commit_parser = sub.add_parser("commit")
    commit_parser.add_argument("--task", required=True)
    commit_parser.add_argument("--yes", action="store_true")
    clean_parser = sub.add_parser("clean")
    clean_parser.add_argument("--task", required=True)
    clean_parser.add_argument(
        "--force", action="store_true",
        help="worktree 有未提交改动时仍要回收（须在交互终端里输入 yes 确认）")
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
    # 全局 --json 与子命令 --json 用不同 dest，避免 argparse 同名覆盖；这里合并成一个事实。
    args.json = bool(getattr(args, "json", False) or getattr(args, "json_sub", False))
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
            if not args.task:
                return status_all(repo, as_json=getattr(args, "json", False))
            return status(repo, args.task, as_json=getattr(args, "json", False))
        if args.command == "reply":
            path, payload = write_reply(repo, args.task, args.text, args.sender)
            print(f"reply written: {path}")
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.command == "run":
            return run_task(repo, args.task, args.cost, resume=getattr(args, "resume", False),
                            rework=getattr(args, "rework", False),
                            as_json=getattr(args, "json", False))
        if args.command == "diff":
            return diff_task(repo, args.task, patch=args.patch,
                             as_json=getattr(args, "json", False))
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
            return clean_task(repo, args.task, force=getattr(args, "force", False))
    except AuroraError as exc:
        # 带出路的错误：先打错在哪，再打 fix；⛔ 不吞 fix。
        print(exc.render(), file=sys.stderr)
        return exc.code if exc.code is not None else EXIT_FAIL
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_FAIL
    return 2


if __name__ == "__main__":
    sys.exit(main())
