#!/usr/bin/env python3
import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE = ".aurora"
VERSION = "1.29.4"

# 跨平台文件锁（2026-11-24 加）：同目录模块，直接按路径导入，⛔ 不依赖包结构。
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crew
import filelock  # noqa: E402  （必须在 sys.path 调整之后）
import executor as executor_layer  # noqa: E402  （executor 契约层，2026-11-25 落）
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
    """写一行日志（2026-11-24 加结构化；2026-11-25 加实时回显）。

    **双写，不是替换**：`loop.log` 保持人读（时间戳 + 中文消息，grep 友好、肉眼可读），
    同时往 `loop.jsonl` 追加一条 JSON。⛔ 不改 loop.log 的格式——已有用例在 grep 它，
    而且人半夜起来看日志，第一眼该看到的是中文，不是 JSON。

    为什么要 jsonl：Aurora 整个卖点是「可核验、留证据」，但日志一直是全仓最不可核验的部分。
    「这张卡在 build 上花了多久、重试几轮、每轮卡在哪」只能靠 grep 中文。有了 jsonl，
    回执里的结论和日志里的过程能对账，也能直接喂给脚本算耗时。

    **为什么还要回显**（2026-11-25 用户提）：`run` 一张卡要跑几分钟到几十分钟，
    以前全程静默——只有跑完才吐一行摘要。人坐在那儿不知道它在干什么、是不是卡死了、
    卡在哪一步。日志写进文件不等于「看得见」。现在每行同时打到 stderr（`flush=True`），
    终端里就是一条滚动的航海日志。

    ⛔ 打到 stderr 而不是 stdout：`--json` 的 stdout 要留给机器读的 JSON，
    混进日志就解析不了。stderr 是日志该去的地方，`2>/dev/null` 也能一键关掉。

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
    if _ECHO["on"]:
        try:
            print(line, file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass  # 终端没了（管道被关）也不该让卡报废
        # 1.26.0（豆包等 GUI harness）：那些 harness 只把 stdout 当回执，stderr 直接吞掉，
        # 于是「日志在打、会话里看不见」。开了镜像后同一行也进 stdout，肉眼能读。
        # ⛔ 只在 --json 之外开（JSON 分支的 stdout 必须干净），由 main() 统一裁决。
        if _ECHO["stdout"]:
            try:
                print(line, flush=True)
            except (OSError, ValueError):
                pass


# 实时回显开关。默认关，由 main() 按 --json / --quiet 打开。
# ⛔ 用可变容器而不是 global 语句：模块级 bool 在函数里赋值要 global，容易漏。
_ECHO = {"on": False, "stdout": False}


def set_echo(on: bool, mirror_stdout: bool = False) -> None:
    """打开／关闭日志实时回显（打到 stderr）。

    `mirror_stdout` 为真时同一行再往 stdout 打一份——给「只认 stdout 的 harness」用
    （豆包 GUI 会话、某些 IDE 的 exec 面板都把 stderr 丢掉了）。default 关，
    以免污染 `2>/dev/null` 这类既有用法。
    """
    _ECHO["on"] = bool(on)
    _ECHO["stdout"] = bool(on) and bool(mirror_stdout)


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
    # 评审席单独预算（2026-11-25 加）：评审要读被改的文件、跑闸门、再逐条判，
    # 比实现器慢得多。实测（geo-parity-p0）：实现 102 s，评审 300 s 被杀。
    # ⛔ 不能因为评审慢就判它「不通过」——那是把「没跑完」读成「不合格」。
    if "review_timeout_seconds" in task:
        if (isinstance(task["review_timeout_seconds"], bool)
                or not isinstance(task["review_timeout_seconds"], (int, float))
                or task["review_timeout_seconds"] < 1):
            raise ValueError("review_timeout_seconds must be a positive number")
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
        # 独立性档位（1.13.0 加）：默认仍是跨厂商。⛔ 三档不是「松紧旋钮」，是三件不同的事：
        #   cross_vendor         不同厂商不同模型才算独立票（现状，唯一能声称「独立评审」的档）
        #   multi_session        同一 (provider, model) 允许多席，票有效但打标 same_vendor，
        #                        只有「全票一致」才放行；隔离 ≠ 独立，回执里写明不含跨厂商证据
        #   single_model_serial  单模型串行，评审只进回执与 result.md，不参与放行（等同务必人签字）
        policy = task.get("independence_policy", "cross_vendor")
        if policy not in {"cross_vendor", "multi_session", "single_model_serial"}:
            raise ValueError(
                "independence_policy must be cross_vendor, multi_session or single_model_serial")
        if policy in {"multi_session", "single_model_serial"}:
            # ⛔ 不给模型二元组就声明放宽 = 偷偷退化成「不作校验」，直接拒。
            if not isinstance(reviewer_models, list) or len(reviewer_models) != len(reviewer_ids):
                raise ValueError(
                    f"independence_policy={policy} 需要 reviewer_models 与 reviewer_ids 一一对应"
                    "（没有期望值就无从判同源，等于偷偷不校验）")
            if model_pair(sailor_model) is None:
                raise ValueError(
                    f"independence_policy={policy} 需要 sailor_model（不说实现器是谁，同源判定就没有参照）")
        if policy == "single_model_serial":
            pairs = {model_pair(item) for item in reviewer_models}
            if len(pairs) != 1:
                raise ValueError(
                    "independence_policy=single_model_serial 要求所有评审席同一 (provider, model)"
                    "（既然是单模型串行，⛔ 别混多厂商假装有独立性；那该用 cross_vendor）")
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
    # 用户规则的形状（2026-11-25 加，E 批）：白名单与保护路径是「用户规则」，
    # 一条空串会让 is_within 永远不命中（等于静默全拦），⛔ 不能等跑到一半才发现。
    for key in ("allowed_paths", "protected_paths"):
        value = task[key]
        if not isinstance(value, list) or any(
                not isinstance(item, str) or not item.strip() for item in value):
            raise ValueError(f"{key} must be a list of non-empty path strings")
    validate_sources(task)
    # 可选禁区声明（2026-11-24 加，$AURORA_FORBIDDEN）：写「这活不许做的事」，⛔ 本件不解析、不进裁决。
    # 只验形状——它是一串给人/给评审命令看的自由文本，本件没有语义判断权。
    if "forbidden" in task:
        if not isinstance(task["forbidden"], list) or not task["forbidden"]:
            raise ValueError("forbidden must be a non-empty list")
        for item in task["forbidden"]:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("forbidden entries must be non-empty strings")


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
    if state in ("stuck", "ready_to_commit", "committed", "cancelled"):
        try:
            executor_layer.append_event(
                directory, "exit", attempt=len((record.get("evidence") or {}).get("attempts") or []) or None,
                name="state=%s" % state, exit_code=None,
                tail=(record.get("evidence") or {}).get("reason") or state)
        except Exception as exc:
            log(directory, "exit event failed: %s" % exc)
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


# 交接批（2026-11-24 加）：这条来自一段外部判读（BV1BJyDzqEdX，Hermes 迁移之所以难）。
# 它的立论是「该成长的是你的自动化系统，不是某个 agent」——四件套里第三件正好是任务状态：
# 换一个 agent／换一台机器，先读任务状态就能接着干。本件能保证的是「状态本身可搬」，
# 所以这里补三件只读、只显示、绝不改裁决的东西：可移植性审计、同组活卡、陈旧卡。

ACTIVE_STATES = {"planning", "implementing", "testing", "fixing", "reviewing"}
# 可移植性审计时豁免的键：这些字段是**机器本地状态**，天生是绝对路径（worktree 就在本机盘上）。
PORTABLE_EXEMPT_KEYS = {"worktree", "worktree_path", "repo"}
ABS_PATH_RE = re.compile(r"(^|[\s\"'=:(])/(?:[A-Za-z0-9._~-]+|[^\s\"']+)/")
WIN_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _walk_strings(obj, key=None):
    """遍历 JSON 里的字符串，带上一层键名（审计要知道是哪个字段写的绝对路径）。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_strings(v, k)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk_strings(item, key)
    elif isinstance(obj, str):
        yield key, obj


def portability_audit(repo, tasks=None):
    """查「这张卡集能不能跟着仓库一起搬走」。

    判据只有一条：卡（`.aurora/tasks.json` 与 `.aurora/tasks/<id>/task.json`）里除本地状态字段外，
    ⛔ 不许出现绝对路径。因为绝对路径一写进卡，换机器／换目录就得手工改卡——
    这正是「换 agent 才发现迁不过去」的第一步。
    ⚠️ 这是审计，不是门禁：`run` 不会因为它拒跑（老仓库里带绝对路径的旧卡照常能用）。
    """
    findings = []
    store = repo / DEFAULT_STORE
    card_files = []
    if (store / "tasks.json").exists():
        card_files.append(store / "tasks.json")
    tasks_root = store / "tasks"
    if tasks_root.exists():
        card_files.extend(sorted(p for p in tasks_root.glob("*/task.json")))
    for path in card_files:
        try:
            data = read_json(path)
        except (json.JSONDecodeError, OSError):
            findings.append({"file": str(path.relative_to(repo)), "field": None,
                             "value": "<无法解析>", "why": "文件读不出来，搬走也带不动"})
            continue
        for key, value in _walk_strings(data):
            if key in PORTABLE_EXEMPT_KEYS:
                continue
            if value.startswith("~/") or ABS_PATH_RE.search(value) or WIN_ABS_RE.match(value):
                # 同一条禁忌路径会同时出现在卡集与每张卡的副本里——报一次就够，
                # ⛔ 别让「2 处」这种重复计数把真问题淹掉（改一条卡集是唯一修法）。
                if any(item["field"] == key and item["value"] == value for item in findings):
                    continue
                findings.append({"file": str(path.relative_to(repo)), "field": key,
                                 "value": value, "why": "绝对路径：换目录／换机器后失效"})
    return findings


def store_size(repo):
    """`.aurora` 占多大（字节）——顺手给一个「盘别被它写满」的读数。"""
    root = repo / DEFAULT_STORE
    if not root.exists():
        return 0
    total = 0
    for path in root.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def human_size(num):
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.1f}{unit}" if unit != "B" else f"{int(num)}B"
        num /= 1024
    return f"{num:.1f}GB"


def age_days(stamp):
    """`utc_now()` 的字符串 → 距今多少天（浮点，坏值返回 None）。⛔ 按 UTC 算，不借本机时区。"""
    try:
        when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return (datetime.now(timezone.utc) - when).total_seconds() / 86400.0


# ── 船名与航次号（显示层，⛔ 不碰 task_id／账本／worktree 分支）──────────────────
# 去 I/O 的 24 字母表：A=0点 … H=7点, J=8点 … N=13点, P=14点 … Z=23点。
# 去掉 I、O 是为了终端里不跟 1、0 看花眼；正好剩 24 个，跟小时一一对应。
_VOYAGE_HOURS = "ABCDEFGHJKLMNPQRSTUVWXYZ"


def vessel_name():
    """执航船舶名：AURORA_VESSEL > git user.name > USER > 民主号（致敬十六铺客轮）。

    纯显示层，一个用户一艘船；⛔ 不当主键。末尾统一去掉「号」，免得出现「Zane号号」。
    """
    raw = ""
    env = (os.environ.get("AURORA_VESSEL") or "").strip()
    if env:
        raw = env
    if not raw:
        try:
            p = subprocess.run(["git", "config", "user.name"], capture_output=True,
                               text=True, timeout=3)
            raw = (p.stdout or "").strip()
        except (OSError, subprocess.SubprocessError):
            raw = ""
    if not raw:
        raw = (os.environ.get("USER") or os.environ.get("USERNAME") or "").strip()
    if not raw or raw.lower() in {"root", "none", "unknown"}:
        raw = "民主"
    return raw[:-1] if raw.endswith("号") else raw


def voyage_code(directory):
    """航次号：年末位+月日+小时字母+序号字母，如 61126XA。

    时间源用 task.json 的 st_birthtime（建卡时刻，稳定）；⛔ 不用 updated_at——
    它每次 save_task 都刷新，拿它算会让航次号随任务推进漂移。序号位按同小时
    （同年月日+小时字母）已有航次的 id 排序推导，A 起顺延，避免撞号。
    取不到建卡时间返回 None——显示层就不写，⛔ 不编造。
    """
    path = Path(directory) / "task.json"
    try:
        st = path.stat()
        born = getattr(st, "st_birthtime", None)
        if born is None:
            born = st.st_mtime
        dt = datetime.fromtimestamp(born)
    except OSError:
        return None
    prefix = "{}{:02d}{:02d}{}".format(
        dt.year % 10, dt.month, dt.day, _VOYAGE_HOURS[dt.hour])
    # 同小时已有航次：扫同级 tasks 目录，按各自建卡时间排序定序号。
    siblings = []
    parent = Path(directory).parent
    try:
        for d in parent.iterdir():
            if not d.is_dir() or not (d / "task.json").exists():
                continue
            try:
                s = (d / "task.json").stat()
                b = getattr(s, "st_birthtime", s.st_mtime)
                bdt = datetime.fromtimestamp(b)
            except OSError:
                continue
            if (bdt.year, bdt.month, bdt.day, bdt.hour) == (dt.year, dt.month, dt.day, dt.hour):
                siblings.append((b, d.name))
    except OSError:
        pass
    siblings.sort()
    idx = next((i for i, (_, name) in enumerate(siblings) if name == Path(directory).name), 0)
    if idx < 26:
        seq = chr(ord("A") + idx)
    else:  # 超过 26 进位成两位，防批量建卡撞号
        seq = chr(ord("A") + idx // 26 - 1) + chr(ord("A") + idx % 26)
    return prefix + seq


def group_peers(repo, task, probe_lock=False):
    """同 `resource_group` 的**别的卡**里，谁是活的（在跑 / 卡着等人）。

    视频里那条「先查有没有同类任务，有就认领」在本件只做一半：本件不认领（那是调度器的事），
    只回答「这组现在有人吗」。`probe_lock=True` 时额外探 `.lock`（跨进程才看得出真在跑），
    只在 `run` 里用——`status` 是只读的，⛔ 不去创建锁文件。
    """
    group = task.get("resource_group")
    if not group:
        return []
    peers = []
    tasks_root = repo / DEFAULT_STORE / "tasks"
    if not tasks_root.exists():
        return peers
    for directory in sorted(tasks_root.iterdir()):
        record_path = directory / "task.json"
        if not directory.is_dir() or not record_path.exists() or directory.name == task.get("id"):
            continue
        try:
            record = read_json(record_path)
        except (json.JSONDecodeError, OSError):
            continue
        if record.get("resource_group") != group:
            continue
        state = record.get("state", "pending")
        live = state in ACTIVE_STATES
        if probe_lock and not live:
            try:
                handle = filelock.open_locked(directory / ".lock", blocking=False)
                filelock.release(handle)   # 能拿到＝没人跑
            except filelock.LockBusy:
                live = True               # 拿不到＝另一个进程正持有
        peers.append({"id": record.get("id") or directory.name, "state": state, "live": live})
    return peers


# ── 航海语气（1.13.0 加，趣味层）──────────────────────────────────────────
# 借温州→上海这条真实航线的形态去讲进度，⛔ 不替换事实：状态名、数字、下一步命令
# 一律原样单独成行，语气块只是加在摘要下面的一块「航海日志」，`--voice plain` 可关。
# 每个说法都对应真实环节：瓯江口拦门沙要候潮、台州湾与舟山渔场是渔网与渔船密集区（雷达与瞭望都要用上）、
# 杭州湾潮差大流向急（可达 5–6 m）、长江口是浑水与咸淡水交界、吴淞口要引航员登轮；
# 纬度从 28.0°N 走到 31.2°N 就是航程本身，⛔ 不虚构里程与时间。
NAUTICAL_STATE = {
    "pending": ("瓯江口外，等潮水", 28.0, "潮到了就发船。Aye, aye, Captain"),
    "planning": ("过拦门沙，抬脚出港", 28.2, "这段最浅，跟着标走"),
    "implementing": ("洞头洋到台州湾，主机全速", 28.6, "Steady as she goes"),
    "fixing": ("回舵，重测一遍再进", 29.0, "Aye。浅滩不是终点，是读数"),
    "testing": ("台州湾外，过测深线", 29.3, "读数说话，不看水色"),
    "reviewing": ("舟山渔场，瞭望员报灯", 30.0, "左红右绿，别抢渔船的道"),
    "ready_to_commit": ("吴淞口外，等引航员", 31.0, "引航员不点头，船不进黄浦江"),
    "committed": ("靠泊上海港", 31.2, "缆已上车。All hands，收工"),
    "cancelled": ("掉头回温州", 28.0, "这趟作废，风还是那阵风"),
    "stuck": ("航道中途，抛锚待援", 29.5, "先抛锚，再测深。别硬顶"),
}
NAUTICAL_HAZARD = {
    "preflight_refused": "出港文书没齐，拦门沙外只能候着",
    "attempts_exhausted": "连着触浅，得派人下水看船底",
    "cost_ceiling": "煤仓见了底，风顺也开不动",
    "violations": "误入禁航区，先退出来再说",
    "tests_fail": "测深见红线，不敢再压舵",
    "acceptance_vote": "验收席意见不一，搁在锚地等仲裁",
    "reviews_vote": "引航意见不一，搁在锚地等仲裁",
    "goal": "目的港的灯不认这趟货",
}
NAUTICAL_UNKNOWN = "海图上没画这一带，先抛锚测深"
# ── 时代带（1.19.0）───────────────────────────────────────────────────────
# 本船的时代不钉死：一条船漂在 1912–1999 之间，船型／动力／设备都随这一段走。
# 规矩：**同一次任务内必须自洽**（呼号、助航设备、术语都按这一段的说法），
# 任务之间可以不同——换一张卡就是换一条船。时代由卡上的 `era`（可选）指定，
# 不给就按 task_id 确定性抽一段，所以同一张卡反复 status 永远是同一个时代。
ERA_BANDS = {
    "republic_early": {
        "range": "1912–1937", "ship": "铁壳沿海汽船，烧煤，单螺旋桨",
        "nav": "回声测深仪每隔一阵打一次，磁罗经配灯浮与山头叠标",
        "nav_en": "echo sounder at intervals, magnetic compass, lighted buoys and transit marks",
        "signal": "旗语与汽笛",
    },
    "republic_late": {
        "range": "1937–1949", "ship": "沿海汽船，烧煤，机器老旧常要停机",
        "nav": "贴着灯浮走，测深仪不离手，无线电时断时续",
        "nav_en": "hugging the lighted buoys, echo sounder always in hand, wireless often failing",
        "signal": "汽笛为主，灯语为辅",
    },
    "postwar": {
        "range": "1950–1979", "ship": "汽船与早期柴油机船混着用，铁壳，舱面刷得雪白",
        "nav": "雷达扫浮标，认左红右绿与尾灯，天文定位备份",
        "nav_en": "radar sweeping for buoys, red-right-green and stern lights, celestial fix as backup",
        "signal": "汽笛与无线电话",
    },
    "late": {
        "range": "1980–1999", "ship": "柴油机货轮，驾驶台有雷达与卫导",
        "nav": "雷达＋GPS，浮标与叠标照旧看一眼",
        "nav_en": "radar and GPS, buoys and transit marks still checked by eye",
        "signal": "VHF 与汽笛",
    },
}
ERA_ORDER = ("republic_early", "republic_late", "postwar", "late")


def era_for(record):
    """这张卡是哪一段的船：卡上写了 `era` 就用它，否则按 task_id 确定性抽一段。

    ⛔ 不读时钟：同一张卡反复 status 必须还是同一条船，否则「昨天烧煤今天用 GPS」就是事故。
    """
    key = (record or {}).get("era")
    if key in ERA_BANDS:
        return key
    digest = int(hashlib.sha256(
        (((record or {}).get("id") or "") + "|era").encode("utf-8")).hexdigest()[:8], 16)
    return ERA_ORDER[digest % len(ERA_ORDER)]

# ── 克苏鲁彩蛋（1.15.0 加）────────────────────────────────────────────────
# 风格取自洛夫克拉夫特那套「不可言说」的写法：不正面描写，只报一个不该出现的读数、
# 一次对不上的记录、一种只有值班员听见的动静；形容词成群，句子在关键处断开。
# ⚠️ 三条硬规矩：
#  ① 它只是显示层，⛔ 不进裁决、⛔ 不改 state，`--json` 里一个字都不出现；
#  ② 触发是**确定性**的（按 task_id＋state＋停因做哈希），同一张卡反复 `status` 看到的是同一句
#     ——⛔ 不用随机数，否则「昨晚看见异象、今早又没了」会让人怀疑自己记错；
#  ③ 频率低：航程中途约 4%，搁浅／各类失败约 22%，`AURORA_CTHULHU=always|never` 可强制开关。
CTHULHU_CHANCE = {"stuck": 220, "mid": 40}
CTHULHU_MID = (
    "测深仪空响了一声。屏幕还是 41.6，纸卷上却多出一行没人写过的读数。",
    "右舷外有东西跟了一阵，速度和我们一样。值班员记完，铅笔芯断了。",
    "雷达上多出一条不动的回波，位置始终在船底那一格。",
    "海图边角有块颜色不对。那不是本航次任何人的笔迹。",
)
CTHULHU_STUCK = (
    "船底传来三下叩击，间隔均匀。不像水压。",
    "测深仪报四米，锚链放出六十米，还没到底。",
    "船钟停在搁浅那一刻，之后没再走过。",
    "值班日志翻到搁浅前那页，字迹换了手。",
)



# ── 风物彩蛋（1.17.0 加，开放式）───────────────────────────────────────────
# 与「异象」分开：这一层写的是**这条航线上真有的东西**——风景／他船／天气／海物，
# 由一个「手笨、字也笨、但眼里有东西」的维护日志员记下来。它不制造任何项目含义：
# ⛔ 不写故障、不写天气危害、不写怪物。触发仍是确定性掷骰，内容可以由运行的 agent 现场生成。
# 频率：航程中途约 12%、靠泊后约 8%；搁浅不放风景（失败时该出现的是异象，不是晚霞）。
ATMOSPHERE_CHANCE = {"mid": 120, "committed": 80}
ATMOSPHERE_BUCKETS = ("scenery", "ships", "weather", "sea")
ATMOSPHERE_BUCKET_NAMES = {
    "scenery": "沿途风景（地理、昼夜光影、星空）",
    "ships": "遇见的船（可跨整个海洋文明史，以中国近海能出现的为多）",
    "weather": "天气（真实，但不影响航行）",
    "sea": "海域与海物（这带真有的鱼、贝、海兽）",
}
ATMOSPHERE_FALLBACK = {
    "scenery": (
        "嵊泗外面那串灯浮，一盏一盏数过去，数到第七盏时天就亮了。",
        "傍晚长江口浑水压在清水上面，界线像有人拿尺子划过，一会儿又散了。",
        "夜里北极星低低挂在桅顶左边，比昨天高了半指——往北走的全部凭据就这半指。",
        "日出在左舷偏后，海面一层铜色。值班员说这个季节就是这个方位，我记下来，怕明年忘。",
    ),
    "ships": (
        "下午遇一条招商局的江轮，烟囱把船名熏得看不清；它先拉了一声汽笛，我愣了愣才回。",
        "一条两烟囱的汽船从右舷过去，吃水比我们深，稳得让我记错了时辰，划掉重写。",
        "一条挂米字旗的货轮在北边慢吞吞地走，甲板上木头堆得像房子，我看了好一会儿才看明白。",
        "渔船队回港，几十条木壳船挤在一处，柴油味压过海腥味，我数了两遍没数清，就写了个「很多」。",
    ),
    "weather": (
        "海面起了一层薄雾，只到桅顶那么高，太阳一出来就收了。",
        "东南风三级，浪花只在船舷上舔一下，人站得稳。",
        "午后云从西边堆起来，到傍晚自己散了，一滴雨没落。",
        "梅雨天，空气湿得能拧出水，甲板一直没干过。",
    ),
    "sea": (
        "拖网捞上来一兜小黄鱼，混着几只梭子蟹，倒回海里时比上船时还精神。",
        "舟山外面有江豚跟船走，灰背，出水只露一个弧。",
        "带鱼群从水下过，探鱼仪上整片发白，像有人在纸上涂了一笔。",
        "嵊泗的贻贝苗绳一排排挂在水上，远看像另一条航道。",
    ),
}
# 他船方向的两层彩蛋（1.19.0）：「遇见的船」本来允许混时代，这里再往下分两级——
# 异代船（福船、沙船、飞剪船、盖伦……以中国近海能出现的为多）每千次约 140；
# 未来器物每千次约 20，写得越像记录越好：形状不对、没有桨没有烟、静默、不回应。
SHIPS_MIX = {"anachronism": 140, "future": 20}
SHIPS_ANACHRONISM = (
    "一条船从雾里出来，三道桅，帆横着挂、硬的，不像我们这种；走得比我们稳——不知道该叫什么，先记「三桅横帆，船身高」。",
    "一条船桅矮得很，底是平的，贴着浅滩走，船尾拖着一串草鞋似的东西；我写「平底、矮桅」，名字划掉了。",
    "一条船帆挂得满，压得极低，快得不讲道理，一会儿只剩一片帆影；先写「帆多得像翅膀」，划掉，改成「不像船该有的快」。",
    "一条船的船头画着两只眼睛，木头黑得发亮，吃水比看上去深得多；我看了半天，只敢写「船头有画」。",
    "远处横着一条大帆船，桅比船身还长，比例不对，看久了发晕；记下「桅高得不像话」，又疑自己没睡好。",
)
SHIPS_FUTURE = (
    "水面贴着一条白影过去，没有桅、没有烟、没有声音，尾迹细得像划痕；我不确定那算不算船，笔停在半空。",
    "有个东西在水上滑，流线，两头一样尖，看不出哪头是船头，转弯也不倾侧；写「像船」，又划掉，改「像一只放大的梭子」。",
    "一条东西过去，通身金属，没有一处像船，快过任何螺旋桨，整齐得让人不安；我合上本子又打开，只写「金属的，很快」。",
    "水面上浮着一片扁平的曲面，反着天光，靠近时极轻一声，像叹气；不知道该记天气还是船，两栏都写了。",
)
# 朔门古港层（1.19.0）：温州古城北门外的宋元港，2022 年度全国十大考古新发现。
# 8 座宋代码头（石包土心、木桩打底）、宋代福船沉船（龙骨、水密隔舱）、数十吨龙泉窑瓷片，
# 瓷片多无使用痕迹（贸易损耗），有的被拿去填路；江心屿双塔是古航标。
# 这一层给得不小气：每千次约 150。写它时只写「看见」，⛔ 不解释年代、⛔ 不写伤亡与求救。
SHUOMEN_CHANCE = 150
SHUOMEN_LINES = (
    "靠近朔门那一段，退潮后水底露出一截黑木头，像桅，也像码头的桩。",
    "一条船横在浅滩上，舱里全是碗，青的，一层压一层，没人去搬。",
    "码头边的滩上全是瓷片，踩上去咯吱响，像走在碎冰上。",
    "水下有一排木桩，整齐得不像自然长的，拴船用的那种，绳子早没了。",
    "一条老船斜插在泥里，船板一层压一层钉着，缝里塞着瓷，看不出船头船尾。",
    "退潮露出一段石砌的岸，石缝里嵌着碎瓷，抠出来一片，底上有个墨字。",
    "江心那两座塔今天特别清楚，老辈人说，船上就靠它对船位。",
    "一条载满瓷器的老船在浅滩上搁住了，船身斜着，舱口的碗一只没碎，像刚装上去。",
)
# 阻塞期日志（1.22.0，用户令 2026-11-25）：**长阶段静默时屏幕不能是死的**。
# 实测：评审席跑 300 秒，屏幕上 300 秒一个字都没有，人以为卡死了。
# 光把子进程输出流式回显还不够——子进程自己也可能几十秒不吐一个字（模型在想）。
# 所以另起一个心跳线程：静默超过 SILENCE_TICK 秒就往 stderr 吐一条。
#
# 两类内容，按确定性掷骰选：
#   ① 沿途风景（复用 ATMOSPHERE 池）——与进度无关，纯粹淡化等待感；
#   ② **阻塞本身变成日志**（用户令）：迷雾打转、海带缠桨、锚链卡住……
#      ⛔ 这一层只写「船此刻的样子」，⛔ 不写「任务失败」「判据不过」——那是裁决层的事，
#      日志层抢着下结论就会变成假信号（§2.385 同族）。
# ⛔ 不进回执、不参与裁决、不影响任何判据。纯显示层。
SILENCE_TICK = 45          # 静默多少秒吐一条（可用 AURORA_SILENCE_TICK 覆盖）
BLOCKED_LINES = (
    "雾从东南上来，压得很低，桅顶都看不见了。船在原地打转，罗经晃得厉害，先记一笔。",
    "桨叶被海带缠住了，缠得紧，得停一会儿才能清。海面平得像块布，一点风都没有。",
    "锚链放到一半卡住了，铁锈和贝壳糊在一处。值班的说再等等，我就等着。",
    "潮水退得太急，船搁在浅滩上，船身斜着。等下一潮，急也没用。",
    "前面一片浑水，看不出深浅，探深锤放下去半天没到底。先停，别硬闯。",
    "风忽然停了，帆软下来贴在桅上。船不动，海面映着云，一动也不动。",
    "夜里起了涌，不大，但一直推着船往一边偏。舵要一直扶着，手都酸了。",
    "雾里听见别处有钟声，一下一下，不知道是哪条船。我们照着原航向慢慢走。",
    "船底蹭到什么东西，闷闷一声，像木头。停下来听了一会儿，没再响。",
    "海面上浮着一层油光，船走过去留下一道黑线，好久不散。",
    "网缠在舵上，解了半天。海鸟在桅上站着看，一点不怕人。",
    "浅滩的水色变了，绿得发浑。船速降下来，一点一点摸着走。",
)
_BLOCKED_STATE = {"last": 0.0, "n": 0}


def blocked_line(record, evidence, voice=None, directory=None):
    """阻塞期的一条日志：静默太久时吐一句。返回 None＝这次不吐。

    ⛔ 与 atmosphere_line 分开：那个是「航程中途偶尔看见的风景」，这个是「船停住了」。
    两者都只进显示层，但语气不同——风景可以轻快，阻塞必须承认「船没在走」。
    """
    mode = (os.environ.get("AURORA_ATMOSPHERE") or "auto").strip().lower()
    if voice_mode(voice) == "plain" or mode in {"off", "never", "0", "no"}:
        return None
    state = record.get("state", "pending")
    if state not in {"implementing", "fixing", "testing", "reviewing"}:
        return None
    seed, _ = _roll(record, evidence, "blocked", 1000)
    idx = int(hashlib.sha256((seed + "|blocked").encode("utf-8")).hexdigest()[:8], 16)
    return BLOCKED_LINES[idx % len(BLOCKED_LINES)]


def _record_getter(directory):
    """返回一个「现在这张卡是什么状态」的取值函数，给心跳线程用。

    ⛔ 心跳线程里不能读盘太频繁：每 45 秒一次可以接受，但读失败必须静默降级——
    日志层不该因为读不到状态就把船弄停。
    """
    def _get():
        if not directory:
            return {"state": "implementing"}
        # ⛔ 路径实测（2026-11-25）：状态不在 `.aurora/state.json`，而在
        # `.aurora/tasks/<id>/task.json`。写错路径的后果是心跳永远拿不到 state，
        # 于是 `blocked_line` 一直返回 None——**日志层静默失效，且不报错**。
        # 这里按「先找 task.json，再退到 state.json」的顺序读，两个都没有就用默认。
        base = str(directory)
        candidates = []
        task_dir = os.environ.get("AURORA_TASK_DIR")
        if task_dir:
            candidates.append(os.path.join(task_dir, "task.json"))
        candidates.append(os.path.join(base, ".aurora", "state.json"))
        for path in candidates:
            try:
                if not os.path.exists(path):
                    continue
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict) and data.get("state"):
                    return data
            except Exception:  # noqa: BLE001
                continue
        return {"state": "implementing"}
    return _get


def _silence_tick():
    """静默阈值（秒）。⛔ 下限 1 秒而不是 10 秒：自检要能在几秒内验到它真的会吐。"""
    try:
        return max(1, int(os.environ.get("AURORA_SILENCE_TICK") or SILENCE_TICK))
    except (TypeError, ValueError):
        return SILENCE_TICK


def _heartbeat(state_ref, stage, record_getter):
    """心跳线程：主线程静默超过阈值就吐一条日志。

    `state_ref` 是个 dict，主线程每次有输出就更新 `state_ref["last"] = time.monotonic()`。
    ⛔ 用 daemon 线程：主线程一结束它就跟着死，不会拖住进程。
    """
    tick = _silence_tick()
    while not state_ref.get("done"):
        time.sleep(min(5, tick / 3))
        if state_ref.get("done"):
            return
        idle = time.monotonic() - state_ref.get("last", time.monotonic())
        if idle < tick:
            continue
        state_ref["last"] = time.monotonic()
        try:
            record = record_getter() or {}
            line = blocked_line(record, None, directory=state_ref.get("dir"))
        except Exception:  # noqa: BLE001
            line = None
        if not line:
            continue
        try:
            sys.stderr.write(f"    │ ~ {line}\n")
            sys.stderr.flush()
        except (BrokenPipeError, ValueError):
            return


# 浙南沿海口气（1.19.2）：温州一带的说法，仅供中文日志。每千次约 500 —— 一半的卡带家乡味。
# ⛔ 只借词与口气，不注音、不整段方言化；看不懂的词在写入端拒。底本见 references/浙南沿海用语.md。
LOCAL_VOICE_CHANCE = 500
LOCAL_BAN = ("娒", "老安", "恁", "箇", "方言注音", "用温州话")
FLAVOR_MAX = 48
ANOMALY_MAX = 60
# 两层共用的禁词：任何把「项目出问题」读成风景、或把风景读成灾祸的写法都拒。
SLOT_BAN = (
    "故障", "报错", "失败", "超时", "回滚", "崩溃", "异常", "错误", "重试",
    "exception", "error", "fail", "timeout", "retry", "stack",
    "风暴", "台风", "大浪", "巨浪", "暴雨", "浓雾", "能见度", "触礁", "搁浅",
    "怪物", "鬼", "血", "尸", "触手", "咒", "祭",
    "项目", "代码", "测试", "评审", "部署", "接口", "仓库",
    "pending", "planning", "implementing", "fixing", "testing", "reviewing",
    "ready_to_commit", "committed", "cancelled", "stuck",
    "!", "！",
)
# 记录员不是船史专家：他只能写看得见的形状，再犹豫地猜一句。⛔ 不点断然的船型名。
SHIP_NAME_BAN = (
    "福船", "沙船", "广船", "鸟船", "飞剪船", "盖伦", "卡拉维尔", "克拉克帆船",
    "junk", "clipper", "galleon",
)
# 异象层额外要求：它必须是一处「对不上的记录」，不是一段恐怖描写。
ANOMALY_NEED = ("读数", "记录", "笔迹", "钟", "海图", "回波", "日志", "纸", "名", "声", "影")
# 英文版一律用**威妥玛式／当时通行的罗马化**，⛔ 不用汉语拼音：日志的年代感就在这套拼法里。
# （上海、宁波这类早已定型的写法本来就是通行式，照用。）
WADE_GILES = {
    "温州": "Wenchow", "浙江": "Chekiang", "瓯江": "Ou-chiang", "瓯江口": "the Ou-chiang mouth",
    "洞头": "Tungt'ou", "洞头列岛": "the Tungt'ou islands", "台州": "T'aichou", "台州湾": "T'aichou Bay",
    "舟山": "Chusan", "舟山渔场": "the Chusan fishing grounds", "嵊泗": "Sheng-ssu",
    "杭州湾": "Hangchow Bay", "长江": "the Yangtze", "长江口": "the Yangtze estuary",
    "吴淞": "Woosung", "吴淞口": "Woosung", "黄浦江": "the Whangpoo", "上海": "Shanghai",
    "宁波": "Ningpo", "定海": "Tinghai", "东海": "the East China Sea",
}
# 拼音写法 → 应改成什么。英文句子里见到这些词直接拒，并给出正字。
PINYIN_FORMS = {
    "wenzhou": "Wenchow", "zhejiang": "Chekiang", "dongtou": "Tungt'ou", "taizhou": "T'aichou",
    "zhoushan": "Chusan", "shengsi": "Sheng-ssu", "hangzhou": "Hangchow",
    "huangpu": "Whangpoo", "wusong": "Woosung", "ningbo": "Ningpo", "dinghai": "Tinghai",
    "oujiang": "Ou-chiang", "ou jiang": "Ou-chiang", "changjiang": "the Yangtze",
}
EN_BAN = (
    "failure", "failed", "error", "exception", "timeout", "retry", "rollback", "crash",
    "storm", "typhoon", "gale", "hurricane", "heavy sea", "fog bank", "monster", "ghost",
    "blood", "corpse", "tentacle", "project", "codebase", "deploy", "pipeline",
    "pending", "implementing", "testing", "reviewing", "committed", "stuck",
)
FLAVOR_MAX_EN = 120
# 英文提示词里也得报英文船位，⛔ 不能把中文地名塞进英文句子里。
NAUTICAL_PLACE_EN = {
    "pending": "off the Ou-chiang mouth, waiting for the tide",
    "planning": "crossing the bar, outward bound",
    "implementing": "between the Tungt'ou islands and T'aichou Bay, full speed",
    "fixing": "back on the helm, taking soundings again",
    "testing": "off T'aichou Bay, on the sounding line",
    "reviewing": "on the Chusan fishing grounds, lookout reporting the lights",
    "ready_to_commit": "off Woosung, waiting for the pilot",
    "committed": "moored at Shanghai",
    "cancelled": "turned about for Wenchow",
    "stuck": "anchored mid-channel, awaiting help",
}
SEASON_EN = {"初春": "early spring", "梅雨": "the plum rains", "盛夏": "high summer",
             "秋汛": "the autumn run", "冬汛": "the winter run", "隆冬": "deep winter"}


# 可写的显示层槽位：flavor/anomaly 是老两名，place/star/light 是 1.29.5 扩的航海三行。
# ⛔ 呼号/hail、触礁、来源账、投递账是真值，不在此列，agent 写不了。
_SLOT_FILES = {
    "flavor": "atmosphere", "anomaly": "anomaly",
    "place": "place", "star": "star", "light": "light",
}
# 各槽字数上限：航海三行比旁白更短，逼它写所见、不写感想。
SLOT_MAX = {"flavor": 48, "anomaly": 60, "place": 32, "star": 32, "light": 40}


def _slot_name(slot, lang="zh"):
    base = _SLOT_FILES.get(slot, "atmosphere")
    return base + (".en" if lang == "en" else "")


def slot_file(directory, slot, lang="zh"):
    return directory / "evidence" / (_slot_name(slot, lang) + ".txt")


def validate_slot_text(slot, text, lang="zh"):
    """这两层都只进显示层，所以校验放在写入端：⛔ 不许把未校验的话印给人看。

    返回 (ok, why)。拒的理由要具体到词，好让人知道改哪。
    """
    line = (text or "").strip()
    if not line:
        return False, "空的"
    if "\n" in line or "\r" in line:
        return False, "只写一句，不要换行"
    if "[" in line or "]" in line:
        return False, "⛔ 不写方括号——那是真值锚点，由代码生成，轮不到现场写作"
    limit = SLOT_MAX.get(slot, FLAVOR_MAX)
    if lang == "en" and slot == "flavor":
        limit = FLAVOR_MAX_EN
    if len(line) > limit:
        return False, f"太长（{len(line)} 字，上限 {limit}）"
    # 航海三行的专属限制：⛔ 不许编坐标数字、不许伪天文、不许把天光写成灾祸。
    if slot == "place" and re.search(r"\d", line):
        return False, "船位地名只写所见（山、湾、岙、滩、灯浮），⛔ 不写经纬度数字——那是状态真值"
    if slot == "star" and re.search(r"\d", line):
        return False, "星位只写认向所见的方位，⛔ 不写度数数字——那是天文常识，代码里已有"
    if slot == "light":
        for word in ("看不清", "看不见", "伸手不见", "白茫茫", "漆黑一片"):
            if word in line:
                return False, f"天光写的是正常能见度下的光，⛔ 不写「{word}」这种妨航的能见度"
    low = line.lower()
    if lang == "en":
        for pinyin, proper in PINYIN_FORMS.items():
            if pinyin in low:
                return False, (f"用了拼音「{pinyin}」——英文版地名一律用威妥玛式／当时通行写法："
                               f"改成 {proper}")
        for word in EN_BAN:
            if word in low:
                return False, f"用了「{word}」——这一层不写故障、不写天气危害、不写怪物，也不报状态名"
        if slot == "flavor":
            for word in SHIP_NAME_BAN:
                if word in low:
                    return False, (f"点了船型名「{word}」——记录员不是船史专家：先写看得见的形状"
                                   "（几道桅、帆怎么挂、吃水、烟囱、船头有没有画），再犹豫地猜一句「像是……」")
        return True, ""
    for word in SLOT_BAN:
        if word.lower() in low:
            return False, f"出现了「{word}」——这层不写故障、不写天气危害、不写怪物，也不报状态名"
    if slot == "flavor":
        for word in LOCAL_BAN:
            if word in line:
                return False, (f"用了「{word}」——外人看不懂：浙南口气只借词与句式，不用方言记音，"
                               "也不写「用温州话讲就是」这类注解")
        for word in SHIP_NAME_BAN:
            if word in line:
                return False, (f"点了船型名「{word}」——记录员不是船史专家：先写看得见的形状"
                               "（几道桅、帆怎么挂、吃水、烟囱、船头有没有画），再犹豫地猜一句「像是……」")
    if slot == "anomaly" and not any(word in line for word in ANOMALY_NEED):
        return False, ("异象必须落在「对不上的记录」上：句子里要有 "
                       + "／".join(ANOMALY_NEED[:6]) + " 里至少一个")
    return True, ""


def read_slot(directory, slot, lang="zh"):
    """读 agent 现场写的那一句；没有、或没过校验就返回 None（回落到固定池）。"""
    if directory is None:
        return None
    path = slot_file(directory, slot, lang)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    ok, _ = validate_slot_text(slot, first, lang)
    return first if ok else None


def _roll(record, evidence, tag, chance):
    """确定性掷骰：seed 只由 task_id＋state＋停因拼成，⛔ 不读随机数、不读时钟。"""
    state = record.get("state", "pending")
    seed = "{}|{}|{}|{}".format(record.get("id") or "", state,
                               (evidence or {}).get("reason") or "", tag)
    digest = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16)
    return seed, digest % 1000


def atmosphere_line(record, evidence, voice=None, directory=None):
    """风物彩蛋：一条维护日志。返回 None＝这次不写。

    内容优先用 agent 现场写的那句（`atmosphere --set`），否则从固定池里确定性抽一句。
    池按四个方向分桶，先按 seed 选桶再选句，所以不同卡看到的是不同的东西。
    """
    mode = (os.environ.get("AURORA_ATMOSPHERE") or "auto").strip().lower()
    if voice_mode(voice) == "plain" or mode in {"off", "never", "0", "no"}:
        return None
    state = record.get("state", "pending")
    if state == "committed":
        chance = ATMOSPHERE_CHANCE["committed"]
    elif state in {"implementing", "fixing", "testing", "reviewing"}:
        chance = ATMOSPHERE_CHANCE["mid"]
    else:
        return None
    seed, roll = _roll(record, evidence, "atmosphere", chance)
    if mode != "always" and roll >= chance:
        return None
    custom = read_slot(directory, "flavor")
    if custom:
        return custom, "zh"
    custom_en = read_slot(directory, "flavor", "en")
    if custom_en:
        return custom_en, "en"
    bucket = ATMOSPHERE_BUCKETS[
        int(hashlib.sha256((seed + "|bucket").encode("utf-8")).hexdigest()[:8], 16)
        % len(ATMOSPHERE_BUCKETS)]
    mix_port = int(hashlib.sha256((seed + "|shuomen").encode("utf-8")).hexdigest()[:8], 16) % 1000
    if mix_port < SHUOMEN_CHANCE:
        return SHUOMEN_LINES[
            int(hashlib.sha256((seed + "|portpick").encode("utf-8")).hexdigest()[:8], 16)
            % len(SHUOMEN_LINES)], "zh"
    if bucket == "ships":
        mix = int(hashlib.sha256((seed + "|mix").encode("utf-8")).hexdigest()[:8], 16) % 1000
        if mix < SHIPS_MIX["future"]:
            bucket_pool = SHIPS_FUTURE
        elif mix < SHIPS_MIX["future"] + SHIPS_MIX["anachronism"]:
            bucket_pool = SHIPS_ANACHRONISM
        else:
            bucket_pool = ATMOSPHERE_FALLBACK["ships"]
        return bucket_pool[
            int(hashlib.sha256((seed + "|shippick").encode("utf-8")).hexdigest()[:8], 16)
            % len(bucket_pool)], "zh"
    pool = ATMOSPHERE_FALLBACK[bucket]
    return pool[int(hashlib.sha256((seed + "|pick").encode("utf-8")).hexdigest()[:8], 16)
                % len(pool)], "zh"


def _atmosphere_prompt_en(record, place, lat, state, light, entry):
    """英文版提示词：同样的四方向与硬规矩，地名全部走威妥玛式。"""
    light_en = {"夜航": "night watch", "天将亮未亮": "before daybreak", "昼航": "daylight watch"}[light]
    place_en = NAUTICAL_PLACE_EN.get(state, state)
    era = ERA_BANDS[era_for(record)]
    lines = [
        "You keep the maintenance log of a small coastal freighter. Your hand is clumsy, your prose is",
        "clumsier, and your eye is better than both. Write one entry for today, one or two sentences,",
        "at most 120 characters, from one of four directions only:",
        "",
        f"Facts for this entry: the ship is {place_en}" + (f", lat. {lat:.1f}°N" if lat else "")
        + f"; season {SEASON_EN.get(_season(time.localtime().tm_mon), 'the season')}; {light_en}."
        + f" Present state: {state}.",
        "",
        f"This passage the ship is a {era['range']} vessel: {era['ship']}; aids: {era['nav_en']}.",
        "Within one task nothing may change: era, hull, aids and vocabulary stay of that band.",
        "Changing cards is changing ships; changing ships inside one card is an error.",
        "",
        "· scenery: landfalls, day and night light, the stars overhead",
        "One source you may use fairly often: the old harbour of Shuo-men, outside the north gate of",
        "Wenchow. Song piers of stone packed with earth over wooden piles, Fukien traders with water-",
        "tight bulkheads lying in the mud, tens of tons of Lung-ch'üan celadon shards — most never used,",
        "some carted in to fill the road. The twin pagodas on the river island were the landfall mark.",
        "Write the wooden piles and stone revetment at low water, bowls stacked in a broken hull, a",
        "celadon-laden ship aground on a shoal. Only that it was seen: no dates explained, no injuries,",
        "no rescue, no salvage, and it never alters the ship's course.",
        "",
        "When you write a ship, put the keeper's own reaction in it — surprise, disbelief, confusion,",
        "losing track of the time — carried by one small act of the hand: rubbing the eyes, the pencil",
        "stopping, a line crossed out and written again, counting twice and giving up. No exclamation",
        "marks, no verdicts like \"it was terrifying\".",
        "You keep a log, you are no ship historian: never name a type outright (no junk, no clipper, no",
        "galleon, no Sha-ch'uan). Write what the eye catches — how many masts, square or fore-and-aft sails,",
        "stiff or soft canvas, flat or deep hull, draught, funnels, what the bow and stern look like, eyes",
        "painted on the bow — and then guess at it, unsure: \"something like …\", \"I do not know what to",
        "call it\", \"wrote down flat-bottomed, low-masted, crossed the name out\". Getting it wrong is right.",
        "· shipping met: other vessels — and eras may be mixed across the whole history of the sea,",
        "  weighted towards what these waters could actually show: three-masted square-rigged hulls,",
        "  flat-bottomed low-masted craft, a bow with painted eyes, canvas piled like wings, a hull",
        "  faster than any hull should be, masts absurdly tall for the length, China Merchants' steamers.",
        "  More rarely something that belongs to no period at all: a white shape gliding flush with",
        "  the water, no masts, no smoke, no sound, a hull that answers no rule of hydrodynamics.",
        "  That is the easter egg, not a research error. Write only that it was seen: it never comes",
        "  close, never answers, leaves no reading, changes neither speed nor course — and the ship",
        "  herself never mixes.",
        "· weather: real, but mild — it must never suggest the voyage is in trouble",
        "· sea and its creatures: fish, shellfish, marine mammals actually found here",
        "",
        "Real things you may use, in the spelling of the period:",
        "the Ou-chiang mouth and its bar (tide must be waited for), the Tungt'ou islands, T'aichou Bay",
        "full of nets, the Chusan fishing grounds, Sheng-ssu's mussel ropes, Hangchow Bay's big tides",
        "and muddy water, the Yangtze estuary where fresh meets salt, the pilot at Woosung.",
        "Fish and creatures here: large and small yellow croaker, hairtail, swimming crab, cuttlefish,",
        "the finless porpoise, Sheng-ssu mussels. Ships of the time: China Merchants' river steamers,",
        "Nisshin Kisen liners, British freighters under the flag, fleets of wooden fishing junks.",
        "",
        "Hard rules: no failures, errors, timeouts, retries, rollbacks; no project, codebase, deploy;",
        "no state names or state codes; no monsters, ghosts, blood, tentacles;",
        "no storm, typhoon, gale, heavy sea, dense fog, poor visibility; no titles, no quotes, no explaining,",
        "no reflection longer than the event itself.",
        "",
        "PLACE NAMES: always Wade-Giles or the established spelling of the period — Wenchow, Chekiang,",
        "Tungt'ou, T'aichou, Chusan, Sheng-ssu, Hangchow Bay, the Yangtze, Woosung, the Whangpoo, Ningpo,",
        "Tinghai. Pinyin (Wenzhou, Zhejiang, Dongtou, Zhoushan, Shengsi, Hangzhou) is refused outright.",
        "",
        ("This card already has: " + entry) if entry else "This card has no entry yet (a fixed pool line will be used).",
        "Write it in: python3 scripts/aurora.py atmosphere --task <id> --lang en --set 'your line'",
    ]
    return "\n".join(lines)


def _season(month):
    return ("初春" if month in (2, 3, 4) else "梅雨" if month in (5, 6)
            else "盛夏" if month in (7, 8) else "秋汛" if month in (9, 10)
            else "冬汛" if month in (11, 12) else "隆冬")


def local_voice(record, evidence):
    """这一张卡的日志要不要带浙南口气：确定性掷骰，一半一半。"""
    return _roll(record, evidence, "voice", LOCAL_VOICE_CHANCE)[1] < LOCAL_VOICE_CHANCE


def atmosphere_prompt(record, directory=None, lang="zh", slot="flavor"):
    """给运行的 agent 的开放式提示词：把这张卡的现在填进去，硬规矩列在最后。

    slot 决定写哪一行：flavor/anomaly 走长提示词，place/star/light 走各自的短提示词。
    """
    evidence = record.get("evidence") or {}
    state = record.get("state", "pending")
    place, lat, _ = NAUTICAL_STATE.get(state, (state, None, ""))
    era = ERA_BANDS[era_for(record)]
    hour = time.localtime().tm_hour
    light = "夜航" if hour >= 19 or hour < 5 else ("天将亮未亮" if hour < 7 else "昼航")
    entry = (read_slot(directory, slot, lang) if directory else None)
    if lang == "en":
        return _atmosphere_prompt_en(record, place, lat, state, light, entry)
    # 航海三行（船位/星位/天光）：短提示词，各给各的限制，⛔ 不灌旁白那套船史考据素材。
    _nav_prompts = {
        "place": [
            f"维护日志记录员写船位这一行：此刻船在 {place}。",
            "只写你眼睛看得见的定位凭据：山头、岙口、滩涂、灯浮、叠标、岸线，至多 32 字一句。",
            "⛔ 不写经纬度数字（那是状态真值，代码里已有）；⛔ 不写故障、天气危害、怪物、状态名；",
            "⛔ 不点断然船型名；写所见即可，像随手记的一笔。",
        ],
        "star": [
            "维护日志记录员写星位这一行：夜里靠北极星认向。",
            "只写你抬头看见的认向凭据与心里的把握，至多 32 字一句。",
            "⛔ 不写度数数字（天文常识代码里已有）；⛔ 不写故障、怪物、状态名；",
            "⛔ 不故作考据；写「看着像在正北」这种带一点不确定的口气最好。",
        ],
        "light": [
            f"维护日志记录员写天光这一行：此刻是{light}。",
            "只写正常能见度下你看见的光：天色、日头、灯浮亮起来、水面反光，至多 40 字一句。",
            "⛔ 不写妨航的能见度（看不清／看不见／白茫茫／漆黑一片）；⛔ 不写天气危害、故障、状态名；",
            "⛔ 不写风暴台风大浪暴雨浓雾；只写看得见的光，带一点笨和好看。",
        ],
    }
    if slot in _nav_prompts:
        nav = _nav_prompts[slot]
        nav += ["", "硬规矩：一句、不加标题、不加引号、不自称别的身份；写完像随手记的一笔。", ""]
        nav.append(("本卡已有的一句：" + entry) if entry else "本卡还没有现场写的一句（会用固定写法）。")
        nav.append(f"写进去：python3 scripts/aurora.py atmosphere --slot {slot} --task <id> --set '你写的那句'")
        return "\n".join(nav)
    lines = [
        "你是一条沿海货轮的维护日志记录员：手笨，字也笨，可眼里有东西。",
        "",
        f"今天这一条要记的真事：船位 {place}" + (f"（北纬 {lat:.1f}°）" if lat else "")
        + f"，{_season(time.localtime().tm_mon)}，{light}，当前状态 {state}。",
        "",
        f"本船这一趟是 {era['range']} 的船：{era['ship']}；助航：{era['nav']}；联络：{era['signal']}。",
        "⛔ 同一次任务里不许换船：时代、船型、助航设备、术语都按这一段说，换卡才是换船。",
        "",
        "只写一件小事，一句到两句，不超过 48 字，从下面四个方向里挑一个：",
    ]
    for key in ATMOSPHERE_BUCKETS:
        lines.append(f"· {ATMOSPHERE_BUCKET_NAMES[key]}")
    lines += [
        "",
        "温州到上海这条航线可以用的真东西：瓯江口拦门沙与候潮、洞头列岛、台州湾的渔网、",
        "舟山渔场与嵊泗的贻贝苗绳、杭州湾的潮差与浑水、长江口的咸淡交界、吴淞口的引航员；",
        "这带真有的：大黄鱼、小黄鱼、带鱼、梭子蟹、曼氏无针乌贼、江豚、嵊泗贻贝。",
        "遇见的船要带上记录员自己的反应：惊讶、发愣、不敢确定、看得忘了记时间。用一个小动作带出来",
        "（揉了揉眼睛、笔停了一下、写完又划掉、数了两遍没数清），⛔ 不堆感叹号，⛔ 不写「太可怕了」这种点评。",
        "你只是个记日志的，不是船史专家：⛔ 不点断然的船型名（福船、沙船、广船、飞剪船、盖伦一律不许写）。",
        "先写看得见的形状——几道桅、帆横挂还是纵挂、帆是硬的还是软的、底是平的还是深的、吃水多深、",
        "有没有烟囱、船头船尾什么样子、船头有没有画眼睛——再犹豫地猜一句：「像是……」「不知道叫什么」「先记「平底、矮桅」」。",
        "猜错了也不要紧，猜错才像真的。",
        "海面上可能出现的样子（只写形状，不点名字）：三道桅横帆的大船、平底矮桅的、船头画眼睛的、",
        "帆多得像翅膀、快得不像船该有的快、桅比船身还长比例不对的；以及招商局的江轮、日清汽船的班轮、",
        "挂米字旗的货轮、回港的木壳渔船。",
        "另有一路素材可以常常用（概率不小）：温州朔门古港。宋元港，在北门之外，江对面是江心屿双塔，",
        "当年船就靠那两座塔对船位。那里挖出过 8 座宋代码头（石包土心，底下打一排木桩）、",
        "宋代福船沉船（龙骨、水密隔舱）、几十吨龙泉窑瓷片，成堆的碗大多没使过，有的被拿去填路；",
        "还有木石组合的船锚、写着墨字的碗底。可以写退潮露出的木桩与石岸、舱里压着的青碗、",
        "搁在浅滩上的载瓷老船。⛔ 只写看见：⛔ 不解释年代、⛔ 不写伤亡、求救、打捞，⛔ 不改变本船航向。",
        "",
        "更低的概率会出现不属于这一段的东西：贴水滑行、没有桅没有烟、形状说不出道理——",
        "那是彩蛋，不是考据错误。遇见它时，先别断定那是船：写「我不确定那算不算船」「不知道该记在天气还是船」，",
        "记下它像什么（像一只放大的梭子、一片反着天光的曲面），再停笔。⛔ 不靠近、不回应、不给读数、不留痕迹、",
        "⛔ 不因此改变航速或航向；本船自己更不许混。",
        "",
    ]
    if local_voice(record, evidence):
        lines += [
            "",
            "这一条换个口气：按浙南沿海（温州一带）的说法写，懂吴语的人听得出家乡味，旁人也不至于看不懂。",
            "可以用的词：天光（早上／早饭）、日昼（中午／午饭）、黄昏（傍晚／晚饭）、接力（午后点心）、",
            "明朝（明天）、该年（今年）、旧年（去年）、岙（小湾，能泊船）、涂（滩涂）、落涂（下滩）、",
            "埠头（码头）、山头（当陆标看的山）、水口（航道口）、起流头（潮头起来了）、小流水（潮差小的日子）、",
            "候潮、涨水、退水、平潮、讨海、船老大、老轨（轮机长）、引水（领港）、缆、索。",
            "老话可当骨头用一句：初一十五两头潮、八月十五大水潮、潮涨吃鲜潮落点咸、行船不等爸、驶船全靠四边风。",
            "⛔ 只借几个词和短句的口气，一句里这类词不超过两个，不整段方言化；",
            "⛔ 不用外地人看不懂的（娒、老安、恁、箇、渠），⛔ 不写「用温州话讲就是……」这种注解；",
            "⛔ 不注音。细则见 references/浙南沿海用语.md。",
        ]
    lines += [
        "硬规矩：⛔ 不写故障、报错、失败、超时、回滚、崩溃；⛔ 不写项目、代码、测试、评审、部署；",
        "⛔ 不出现状态名或英文状态码；⛔ 不写怪物、鬼、血、触手；",
        "⛔ 天气只写不影响航行的那种（不写风暴、台风、大浪、暴雨、浓雾、能见度不足）；",
        "⛔ 不解释、不加标题、不加引号、不自称「我」以外的身份；⛔ 不写第二句以上的感慨。",
        "写完像人随手记的一句，带一点笨，带一点好看。",
        "⛔ 英文版（--lang en）：地名一律用威妥玛式／当时通行写法——Wenchow（温州）、Chekiang（浙江）、",
        "Tungt'ou（洞头）、T'aichou（台州）、Chusan（舟山）、Sheng-ssu（嵊泗）、Hangchow Bay（杭州湾）、",
        "the Yangtze estuary（长江口）、Woosung（吴淞）、the Whangpoo（黄浦江）；⛔ 不用拼音。",
        "",
        ("本卡已有的一句：" + entry) if entry else "本卡还没有现场写的一句（会从固定池里抽）。",
        "写进去：python3 scripts/aurora.py atmosphere --task <id> --set '你写的那句'",
    ]
    return "\n".join(lines)


def atmosphere_cli(repo, task_id, slot="flavor", set_text=None, clear=False,
                   as_json=False, prompt_only=False, lang="zh"):
    """把「开放式彩蛋」的接口摆出来：看提示词／写一句／撤一句。

    ⛔ 这一层只进显示层：不写进回执、不参与裁决、`--json` 里也不出现。
    """
    task, directory = _load_one_task(repo, task_id)
    record = read_json(directory / "task.json")
    path = slot_file(directory, slot, lang)
    entry = read_slot(directory, slot, lang)
    raw = None
    if path.exists():
        try:
            raw = next((ln.strip() for ln in path.read_text(encoding="utf-8").splitlines()
                        if ln.strip()), None)
        except OSError:
            raw = None
    if clear:
        try:
            path.unlink()
        except OSError:
            pass
        entry, raw = None, None
    if set_text is not None:
        ok, why = validate_slot_text(slot, set_text, lang)
        if not ok:
            raise AuroraError(
                f"{slot} 这句没过校验：{why}",
                fix=(f"改一句再试：一句、{SLOT_MAX.get(slot, FLAVOR_MAX)} 字内"
                     "（英文旁白 120 字内）、不写故障与天气危害、不写怪物、不报状态名、不写方括号锚点；"
                     "船位/星位不写数字；异象要落在「对不上的记录」上；"
                     "英文地名一律威妥玛式（Wenchow／Chekiang），⛔ 不用拼音"),
                code=2,
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(set_text.strip() + "\n", encoding="utf-8")
        entry = set_text.strip()
    if as_json:
        print(json.dumps({
            "task_id": task_id, "slot": slot, "state": record.get("state"),
            "entry": entry, "stored": raw, "lang": lang,
            "path": str(path.relative_to(repo)),
            "prompt": atmosphere_prompt(record, directory, lang=lang, slot=slot),
        }, ensure_ascii=False, indent=2))
        return 0
    if prompt_only or set_text is None:
        if voice_mode() != "plain":
            section("日志纸", "atmosphere")
        print(atmosphere_prompt(record, directory, lang=lang, slot=slot))
        print()
    if entry:
        print(f"本卡现场写的一句：{entry}  [slot={slot} lang={lang}]")
    elif raw:
        print(f"本卡存过一句但没通过校验，已按固定池走：{raw}")
    return 0


def section(name, tag):
    """打印一段「—— 名字 [命令] ——」段头；plain 模式不加，免得给脚本输出添噪。

    ⛔ 必须 flush：日志走 stderr、段头走 stdout，两个流各自缓冲，不 flush 就会
    出现「日志先滚完、段头最后才冒出来」的错序（2026-11-25 实测踩到）。
    """
    if voice_mode() != "plain":
        print(f"—— {name} [{tag}] ——", flush=True)


def cthulhu_line(record, evidence, voice=None, directory=None):
    """按确定性掷骰决定这次要不要出一条「异象」；不出就返回 None。

    ⛔ 不读 clock、不读随机数：seed 只由任务标识与当前状态拼成，
    所以同一张卡在同一状态下永远同一个结果；状态或停因一变，才会重新掷。
    """
    mode = (os.environ.get("AURORA_CTHULHU") or "auto").strip().lower()
    if voice_mode(voice) == "plain" or mode in {"off", "never", "0", "no"}:
        return None
    state = record.get("state", "pending")
    if state == "stuck":
        chance, pool = CTHULHU_CHANCE["stuck"], CTHULHU_STUCK
    elif state in {"implementing", "fixing", "testing", "reviewing"}:
        chance, pool = CTHULHU_CHANCE["mid"], CTHULHU_MID
    else:
        return None
    seed = "{}|{}|{}|cthulhu".format(
        record.get("id") or "", state, (evidence or {}).get("reason") or "")
    digest = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16)
    roll = 0 if mode == "always" else digest % 1000
    if roll >= chance:
        return None
    custom = read_slot(directory, "anomaly")
    if custom:
        return custom
    pick = int(hashlib.sha256((seed + "|pick").encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    return pool[pick]


def voice_mode(explicit=None):
    """nautical（默认）或 plain。`--voice` 优先，其次 AURORA_VOICE；⛔ 不认得的值按默认。"""
    mode = (explicit or os.environ.get("AURORA_VOICE") or "nautical").strip().lower()
    return "plain" if mode == "plain" else "nautical"


def nautical_block(record, evidence, resolved, delivery_records, voice=None, directory=None,
                   label="status"):
    """摘要下面那块「航海日志」：船位／星位／天光／触礁／测深／信旗。

    status 与 run 靠岸都调用它；`label` 只改标题里的来源标记（[status]／[run]），
    内容一律只读 caller 已经算好的数字，不另算、不猜；plain 模式返回空列表。
    这块里出现的每个数字都能在上面的正经行里找到同一份，⛔ 不许这里多一个新数。
    """
    if voice_mode(voice) == "plain":
        return []
    state = record.get("state", "pending")
    place, lat, hail = NAUTICAL_STATE.get(state, (state, None, ""))
    era_key = era_for(record)
    era = ERA_BANDS[era_key]
    lines = ["", f"—— 航海日志 [{label}] ——"]
    # 每一行末尾的方括号是**真值锚点**：里面放的就是上面正经行里的那个字段，
    # 修辞看不懂时照它读即可。⛔ 锚点里不许出现正经行里没有的值。
    # 航海三行：agent 现场写的那句只替换「所见」那半句；⛔ 真值锚点仍由代码生成，agent 碰不到。
    place_text = (read_slot(directory, "place") if directory else None) or place
    star_text = (read_slot(directory, "star") if directory else None) or "北极星在正北，靠它认向"
    if lat is not None:
        lines.append(f"船位  {lat:.1f}°N  {place_text}  [state={state} era={era['range']}]")
        lines.append(f"星位  {star_text}  [lat={lat:.1f}]")
    else:
        lines.append(f"船位  {place_text}  [state={state} era={era['range']}]")
    hour = time.localtime().tm_hour
    night = hour >= 19 or hour < 5
    lights = "夜航：雷达扫浮标，认左红右绿与尾灯" if night else "昼航：雷达＋目视，认浮标、山头叠标与浑水线"
    if era_key in ("republic_early", "republic_late"):
        lights = ("夜航：认灯浮与尾灯，测深仪不离手" if night
                  else "昼航：目视浮标与山头叠标，测深仪每隔一阵打一次")
    elif era_key == "postwar":
        lights = ("夜航：雷达扫浮标，认左红右绿与尾灯" if night
                  else "昼航：雷达＋目视，认浮标、山头叠标与浑水线")
    else:
        lights = ("夜航：雷达＋GPS，浮标与尾灯照旧看一眼" if night
                  else "昼航：雷达＋GPS，浮标与叠标照旧看一眼")
    # agent 现场写的天光只替换描述半句；⛔ [night/day] 锚点来自时钟，不让它改。
    light_text = (read_slot(directory, "light") if directory else None) or lights
    lines.append(f"天光  {light_text}  [{'night' if night else 'day'} era={era['range']}]")
    aside = atmosphere_line(record, evidence, voice=voice, directory=directory)
    if aside:
        text, lang = aside
        lines.append(f"旁白  {text}  [{'atmosphere.en' if lang == 'en' else 'atmosphere'}]")
    if hail:
        lines.append(f"呼号  {hail}  [hail]")
    if state == "stuck":
        reason = evidence.get("reason") or "unknown"
        lines.append("触礁  " + NAUTICAL_HAZARD.get(reason, NAUTICAL_UNKNOWN) + f"  [reason={reason}]")
        if evidence.get("blocking_stage"):
            lines.append(f"停点  {evidence['blocking_stage']}  [stage={evidence['blocking_stage']}]")
    oddity = cthulhu_line(record, evidence, voice=voice, directory=directory)
    if oddity:
        lines.append(f"异象  {oddity}  [anomaly]")
    if resolved:
        failed = [name for name, entry in resolved.items() if entry.get("last_fail")]
        depth = f"来源账  {len(resolved)} 个来源已推进"
        depth += f"，{len(failed)} 个待重试（{', '.join(sorted(failed))}）" if failed else "，0 个待重试"
        lines.append(depth + f"  [sources={len(resolved)} stale={len(failed)}]")
    if delivery_records:
        counts = {status: sum(1 for item in delivery_records if item.get("status") == status)
                  for status in DELIVERY_STATUSES}
        pending = counts.get("maybe", 0)
        flag = f"投递账  已确认 {counts.get('confirmed', 0)}，未发 {counts.get('not_sent', 0)}"
        flag += f"；{pending} 条状态待核（调用者报告，未独立核实）" if pending else "；无待核"
        lines.append(flag + (f"  [confirmed={counts.get('confirmed', 0)} maybe={pending} "
                             f"not_sent={counts.get('not_sent', 0)}]"))
    return lines


def status_all(repo, as_json=False, stale_days=7, portable=False, voice=None):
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
        payload = {"tasks": records, "store_size_bytes": store_size(repo)}
        if portable:
            payload["portability"] = portability_audit(repo)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if portable:
        findings = portability_audit(repo)
        if not findings:
            print("可移植性  0 处绝对路径（卡集能跟着仓库一起搬）")
        else:
            print(f"可移植性  {len(findings)} 处绝对路径（搬走前先改相对路径）")
            for item in findings:
                print(f"  {item['file']} · {item['field']}：{item['value'][:60]}")
        if not records:
            return 0
        print()
    if not records:
        print("还没有任何卡（.aurora/tasks/ 是空的）")
        return 0
    if voice_mode(voice) != "plain":
        stuck_count = sum(1 for record in records if record.get("state") == "stuck")
        print("—— 航海日志 [status] ——")
        print("{:d} 张卡散在瓯江口—长江口（28.0°N—31.2°N）".format(len(records))
              + ("，{:d} 张触礁抛锚".format(stuck_count) if stuck_count else "，没有船搁浅"))
    else:
        print(f"{len(records)} 张卡")
    groups = {}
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
        # 陈旧提示（A4）：卡完事没人管、或停着没人看，最容易被忘。⛔ 只提示，不劝人做什么。
        if stale_days and state in {"ready_to_commit", "stuck"}:
            days = age_days(record.get("updated_at"))
            if days is not None and days >= stale_days:
                line += f"  · 陈旧 {int(days)} 天没动"
        if record.get("resource_group"):
            groups.setdefault(record["resource_group"], []).append(record.get("id"))
        print(line)
    # 同组活卡（A2 的一半）：`run` 里还会在预检后打一次带锁探测的警告。
    for group, ids in groups.items():
        if len(ids) > 1:
            print(f"  · resource_group={group} 有 {len(ids)} 张卡（{', '.join(ids)}）——同组不并发，别一起 run")
    print(f"\n看某一张：status --task <id>    详情：.aurora/tasks/<id>/evidence/result.md")
    print(f"占用  .aurora {human_size(store_size(repo))}（clean 只回收 worktree，⛔ 不删 evidence）")
    return 0


def status(repo, task_id, as_json=False, voice=None):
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
    # 船名与航次号（显示层仪式感）：⛔ --json／--voice plain 不打，task_id 仍是唯一主键。
    if voice_mode(voice) != "plain":
        code = voyage_code(directory)
        print("执航  ⚓ {}号 · 航次 {}".format(vessel_name(), code) if code
              else "执航  ⚓ {}号 · 航次号不可考（无建卡时间）".format(vessel_name()))
    print(f"状态  {state}  —— {label}")

    if state == "stuck":
        reason = evidence.get("reason") or "unknown"
        blocking = evidence.get("blocking_stage")
        waiting = evidence.get("waiting_on")
        kind = evidence.get("resume_kind")
        print(f"停因  {reason}" + (f"（卡在 {blocking}）" if blocking else ""))
        # 第九层补漏：判定者没跑要直说，⛔ 别让人对着 review=fail 去改产物。
        unavailable = evidence.get("review_unavailable") or []
        if unavailable:
            print(f"⚠️ 评审席没跑（{len(unavailable)} 席额度/鉴权不可用）——这是外部条件，")
            print("   不是产物不合格。去换席或等额度重置，⛔ 别改代码；改了也过不了。")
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

    # 两张新账（2026-11-25 加，E 批）：游标答「读到哪」，投递答「发出去没有」。
    resolved = resolve_sources(record, directory)
    if resolved:
        failed = sorted(name for name, entry in resolved.items() if entry.get("last_fail"))
        print(f"游标    {len(resolved)} 个来源" + (f"；⚠️ 读不到：{', '.join(failed)}" if failed else ""))
        for name in sorted(resolved):
            entry = resolved[name]
            print(f"        {name}  cursor={entry.get('cursor') or '—'}  "
                  f"last_ok={entry.get('last_ok_at') or '—'}"
                  + (f"  ⚠️ last_fail={entry['last_fail']}" if entry.get("last_fail") else ""))
    records = read_delivery(directory)
    if records:
        counts = [sum(1 for item in records if item.get("status") == status) for status in DELIVERY_STATUSES]
        print("投递    confirmed={} maybe={} not_sent={}".format(*counts))
        for item in pending_deliveries(directory)[:5]:
            print(f"        ⚠️ 待核 {item.get('key')}（{item.get('at')}）")

    if next_cmd:
        print(f"下一步  {next_cmd}")
    # 交接（2026-11-24 加）：换 agent／换机器时，读到的第一样东西就是这条——卡在仓库里，不在宿主目录。
    print(f"交接    {DEFAULT_STORE}/tasks/{task_id}/（相对仓库，跟着仓走）"
          f"；换 agent 先读 status --json")
    print(f"详情  {directory / 'evidence' / 'result.md'}")
    for line in nautical_block(record, evidence, resolved, records, voice=voice,
                               directory=directory):
        print(line)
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


def backup_dirty_worktree(worktree: Path, task_dir: Path) -> Path | None:
    """rework 前把 worktree 的未提交改动整体拷走，返回备份目录（无改动则 None）。

    2026-11-26 事故：`--rework` 用 `git worktree remove --force` 丢掉旧 worktree，而宿主实现模式
    （implementer: host）下新写的文件**还没 commit**，一并消失——P0-3 的语料脚本与 JSON 就这么没了一遍，
    只能从溯写和 /tmp 中间件重建。备份很便宜，丢一次很贵：删之前先拷，并在日志里点名备份位置。
    """
    import shutil
    worktree = Path(worktree)
    if not worktree.is_dir():
        return None
    try:
        status = subprocess.run(['git', '-C', str(worktree), 'status', '--porcelain'],
                                capture_output=True, text=True, timeout=30)
    except Exception:
        status = None
    if status is None or status.returncode != 0 or not status.stdout.strip():
        return None
    stamp = datetime.now().strftime('%Y%m%dT%H%M%S')
    dest = Path(task_dir) / 'evidence' / f'rework-backup-{stamp}'
    try:
        shutil.copytree(worktree, dest, ignore=shutil.ignore_patterns('.git'), symlinks=True)
        dirty = len(status.stdout.strip().splitlines())
        log(task_dir, f'⛔ rework 将删除未提交改动 {dirty} 处，已先备份到 {dest}')
        return dest
    except Exception as e:  # 备份失败不许静默，但也不拦着人做他明确要求的 rework
        log(task_dir, f'! rework 前备份失败（{e}）：未提交改动会丢，请先自己 commit')
        return None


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
    if not task.get("implement_command") and task.get("implementer") != "host":
        blocking.append({"code": "adapter_missing", "detail": "没有 implement_command",
                         "fix": '补 implement_command，例如 --implement "你的实现器命令"；'
                                '或声明 "implementer": "host" 由宿主（人/主 agent）代实现'})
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
    # 评审席能力闸（2026-11-25 加，本次真实航班事故）：
    # 卡上自带 review_commands 时，以前**无条件放行**——不问那条命令有没有能力判。
    # 事故形态：卡上硬编码 `perch run ... --mode ask`，ask 模式没有读文件/跑命令的工具，
    # 评审席诚实地说「我看不到，不能判」，进程退出码仍是 0，legacy_all 记成 pass。
    # 于是「它明确判了 fail」与「它判了 pass」在回执上完全一样。
    # ⛔ 这条闸只查**确定性**的错：命令被放进一个明确没有工具的档位。不预判它会不会判对。
    if review_commands and task.get("approval_policy") != "none":
        for idx, command in enumerate(review_commands, 1):
            cap = crew.probe_review_capability(command)
            if not cap.get("ok"):
                blocking.append({
                    "code": "reviewer_capability_missing",
                    "detail": f"第 {idx} 条评审命令没有判的能力：{cap.get('reason')}",
                    "fix": ("perch 类评审命令加 `--mode agents`（⛔ 不是 ask）；"
                            "本地脚本评审不受此限。改完再发船——"
                            "否则它说「看不到不能判」时退出码 0 会被读成通过。"),
                })
    if task.get("goal") and not task.get("goal_check"):
        warnings.append({"code": "goal_without_check",
                         "detail": "声明了 goal 但没给 goal_check ⇒ 按 ignored_no_check 处理（goal 不进裁决，不阻断）",
                         "fix": '想让它真起作用就补 goal_check；否则删掉 goal 更诚实'})
    # 慢脑配短超时（2026-11-26 加，本次真实事故）：loomy156/spark-x2.6 每回合约 2 分钟，
    # 读几轮文件就把 timeout_seconds=1800 花完、零落盘（两次 run 实测）。
    # 这不是「实现失败」，是卡给的时间不够；不阻断（有些卡确实 30 分钟够），只警告。
    if task.get("implementer") != "host" and task.get("implement_command"):
        try:
            budget = int(task.get("timeout_seconds") or 0)
        except (TypeError, ValueError):
            budget = 0
        if 0 < budget < 3600:
            warnings.append({"code": "slow_brain_timeout",
                             "detail": f"实现器是外部慢脑（每回合约 2 分钟），timeout_seconds={budget}s 偏短："
                                       f"实测 1800s 跑不完一个改文件的任务",
                             "fix": "把 timeout_seconds 提到 5400 以上，或声明 implementer: host 由宿主代实现"})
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
                                       "或写答复后 run --resume（尝试次数用尽后：改标准（验收/路径/命令/席次/max_attempts）会自动重开一段预算；"
                                       "--rework 丢弃 worktree 重来）"),
    "violations": ("rework", "人接手：改动越过 allowed_paths／protected_paths，先决定这些路径该不该动"),
    "tests_fail": ("rework", "人接手：build/test 没过，看 ledger 定位哪一步红"),
    "acceptance_vote": ("awaiting_panel", "等合议：看 evidence/escalation.json 定夺"),
    "host_implement_required": ("awaiting_agent", "等宿主实现：改完代码写 evidence/implement.done.json，再 run --resume"),
    "host_handoff_invalid": ("awaiting_agent", "宿主交接单不是合法 JSON：改 evidence/implement.done.json 后 --resume"),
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
    if isinstance(receipt, dict):
        # 投递结果不明的（E 批）：回执里点名，⛔ 不改裁决、⛔ 不把 maybe 当失败。
        pending = pending_deliveries(path.parent.parent)
        if pending:
            receipt.setdefault("delivery_pending",
                               [{"key": item.get("key"), "at": item.get("at")} for item in pending])
    write_json(path, enrich_stuck(receipt, reason))
    if isinstance(receipt, dict) and (receipt.get("state") == "stuck"):
        try:
            executor_layer.write_resume_brief(Path(path).parent.parent, receipt)
        except Exception as exc:
            log(Path(path).parent.parent, "resume-brief failed: %s" % exc)

# ── E 批（2026-11-25）：来源游标、投递三态、用户规则读不到就停 ────────────
# 这一批借自一份外部判读（B 站 BV1PX1wzyE7P，Anthropic「Building effective
# agent automations」）：定时/长程任务最容易错的地方不是「模型不会做」，而是三件记账事故——
# ① 用固定时间窗代替「上次读到哪」⇒ 晚跑漏、早跑重；
# ② 外部动作还没确认就把进度记成完成 ⇒ 下一轮以为发过了，内容真丢；
# ③ 用户规则（偏好）读不到就退回默认值 ⇒ 卡的约束悄悄失效。
# 本批只做机械部分：⛔ 不替实现器决定读什么、⛔ 不替投递方判定成没成。
SOURCE_FIELDS = ("cursor", "last_ok_at", "last_fail")
DELIVERY_STATUSES = ("confirmed", "maybe", "not_sent")


def validate_sources(task):
    """`sources` 的形状校验（可选字段）。只验形状；游标语义由卡上的命令自己解释。"""
    if "sources" not in task:
        return
    sources = task["sources"]
    if not isinstance(sources, list) or not sources:
        raise ValueError("sources must be a non-empty list of {name, cursor?} objects")
    names = []
    for item in sources:
        if not isinstance(item, dict):
            raise ValueError("sources entries must be objects")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("sources entries need a non-empty name")
        names.append(name.strip())
        for key in SOURCE_FIELDS:
            if key in item and item[key] is not None and not isinstance(item[key], str):
                raise ValueError(f"sources[{name}].{key} must be a string or null")
    if len(set(names)) != len(names):
        raise ValueError("sources names must be unique")


def sources_path(directory):
    return directory / "sources.json"


def read_sources(directory):
    """读这张卡的游标账；没有／坏了按空账处理（游标仍有卡集声明的初值兜底）。"""
    path = sources_path(directory)
    if not path.exists():
        return {}
    try:
        data = read_json(path)
    except (json.JSONDecodeError, ValueError, OSError):
        log(directory, "sources.json 无法解析，按空账处理")
        return {}
    sources = data.get("sources") if isinstance(data, dict) else None
    return sources if isinstance(sources, dict) else {}


def resolve_sources(task, directory):
    """卡集声明 ∪ 已记录的游标。名字以卡集为准，⛔ 不许记出一个卡上没声明的来源。"""
    resolved = {}
    for item in (task.get("sources") or []):
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        resolved[name] = {key: item.get(key) for key in SOURCE_FIELDS}
    for name, entry in read_sources(directory).items():
        if name in resolved and isinstance(entry, dict):
            for key in SOURCE_FIELDS:
                if key in entry:
                    resolved[name][key] = entry[key]
    return resolved


def write_sources(directory, task_id, sources):
    write_json(sources_path(directory),
               {"task_id": task_id, "updated_at": utc_now(), "sources": sources})


def update_source(task, directory, name, cursor=None, fail=None):
    """推进或标记一个来源。读失败**只记 last_fail，游标不动**——这条是整批的核心。

    「没读到」和「今天没有新内容」是两件事。把前者记成后者，下一轮就再也不会回头补。
    """
    resolved = resolve_sources(task, directory)
    if name not in resolved:
        raise AuroraError(
            f"source not declared on this card: {name!r}",
            fix=("卡集里先给这个来源一个名字：`\"sources\": [{\"name\": \"" + name +
                 "\", \"cursor\": null}]`，重跑 `init` 后再记（⛔ 别只改 .aurora 里的 task.json）"),
            code=2,
        )
    entry = resolved[name]
    if fail is not None:
        entry["last_fail"] = str(fail) if fail else utc_now()
    if cursor is not None:
        entry["cursor"] = str(cursor)
        entry["last_ok_at"] = utc_now()
        entry["last_fail"] = None
    write_sources(directory, task.get("id") or "", resolved)
    return entry


def delivery_path(directory):
    return directory / "evidence" / "delivery.json"


def read_delivery(directory):
    path = delivery_path(directory)
    if not path.exists():
        return []
    try:
        data = read_json(path)
    except (json.JSONDecodeError, ValueError, OSError):
        log(directory, "delivery.json 无法解析，按空账处理")
        return []
    records = data.get("records") if isinstance(data, dict) else None
    return records if isinstance(records, list) else []


def pending_deliveries(directory):
    """同一 key 以最后一条为准：最后状态是 maybe 才算「结果不明」。"""
    latest = {}
    for record in read_delivery(directory):
        if isinstance(record, dict) and str(record.get("key") or "").strip():
            latest[str(record["key"])] = record
    return [record for record in latest.values() if record.get("status") == "maybe"]


def record_delivery(directory, task_id, status, key, note=None):
    """记一条投递结果。`confirmed` 幂等：同一个 key 已经 confirmed 过就不再记第二遍。"""
    if status not in DELIVERY_STATUSES:
        raise AuroraError(f"invalid delivery status: {status!r}",
                          fix="只认 confirmed／maybe／not_sent 三档", code=2)
    if not str(key or "").strip():
        raise AuroraError("delivery key required", fix="给一个幂等键（标题／消息号／文件名都行）", code=2)
    records = read_delivery(directory)
    if status == "confirmed":
        for record in records:
            if record.get("key") == key and record.get("status") == "confirmed":
                return {"status": "duplicate", "key": key, "at": record.get("at"),
                        "detail": "这个 key 已经 confirmed 过：⛔ 不重复记账"}
    record = {"status": status, "key": str(key), "at": utc_now(), "task_id": task_id}
    if note:
        record["note"] = str(note)
    records.append(record)
    write_json(delivery_path(directory),
               {"task_id": task_id, "updated_at": utc_now(), "records": records})
    return record


def verify_rules_readable(repo, task, directory):
    """用户规则（卡内副本）读不到就停，⛔ 不退回默认值。

    卡集（`.aurora/tasks.json`）是裁决正本；卡内 `task.json` 只是给人看的副本。
    副本坏了说明「这张卡的规则来源不明」，不是「没有规则」。这里只做两件事：
    ① 副本存在但解析不了 ⇒ 抛错停跑；② 副本与卡集在 allowed_paths／protected_paths 上不一致 ⇒ 警告。
    """
    copy_path = directory / "task.json"
    if not copy_path.exists():
        return []
    try:
        copy = read_json(copy_path)
    except (json.JSONDecodeError, ValueError, OSError) as exc:
        raise AuroraError(
            f"hard_gate_unreadable: 卡内副本 {copy_path} 读不出来（{exc}）",
            fix=("这张卡的规则来源不明，⛔ 不按默认值继续跑。修法二选一："
                 "① 从卡集重铺 `init --file <卡集.json>`（⛔ 会丢 worktree 字段，先 status --json 留档）；"
                 "② 从 `status --json` 的旧记录重建副本。"),
            code=EXIT_PREFLIGHT,
        )
    warnings = []
    if isinstance(copy, dict):
        for key in ("allowed_paths", "protected_paths"):
            if key in copy and copy.get(key) != task.get(key):
                warnings.append({"code": "card_copy_stale",
                                 "detail": f"卡内副本的 {key} 与卡集不一致，裁决按卡集"})
    return warnings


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


def start_episode(ledger, reason, standard_fp=None):
    """开新的一段预算：上一段的尝试作废（人明确换了标准／明确重来／换卡集重开）。

    ⛔ 历史一条都不删：`attempts` 只追加，`episodes` 记下每次换段的来由。
    ⛔ 累计花费**不**清零——`cost_ceiling` 是这张卡的上限，不是这一段的。
    """
    episodes = list(ledger.get("episodes") or [])
    episode = int(ledger.get("episode") or 0) + 1
    episodes.append({"episode": episode, "reason": reason, "started_at": utc_now(),
                     "standard_fp": standard_fp})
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

    **2026-11-25 修两处**：
    ① 去掉 512 KB 上限。旧版对大于 512 KB 的未跟踪文件**只哈希文件名、不哈希内容**——
       两个不同的 600 KB 产物指纹相同，`--resume` 会误判「worktree 没变」而跳过实现器，
       等于把新产物当成旧的复用。这正是「指纹只覆盖 ≤512 KB」那条自认缺口。
    ② 改流式读。整份 `read_bytes()` 会把大文件一次读进内存；分块喂 hasher 只占 64 KB。
       ⛔ 不是性能优化，是让「去掉上限」这件事真的能跑在大文件上而不炸内存。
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
            if not candidate.is_file():
                continue
            # 流式：分块喂 hasher，⛔ 不整份读进内存。
            with open(candidate, "rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    digest.update(chunk)
        except OSError:
            # 读不到就只留名字（已在上面 update 过），⛔ 不假装读到了内容。
            digest.update(b"<unreadable>")
    return "sha256:" + digest.hexdigest()[:32]


EVENT_KIND_BY_STAGE = {"impl": "impl", "build": "build", "test": "test",
                       "goal": "goal", "review": "review", "panel": "review",
                       "feedback": "review"}


def _attempt_no(directory):
    """第几轮：从 task.json 的 evidence.attempts 数出来；读不到就留 null，⛔ 猜 1。"""
    try:
        record = read_json(Path(directory) / "task.json")
        return len((record.get("evidence") or {}).get("attempts") or []) + 1
    except (OSError, ValueError, TypeError):
        return None


def record_stage_event(directory, stage, command, result):
    """把一次阶段执行写成一条本地事件（旁路，⛔ 不参与裁决）。

    为什么要有：控制面（DeskFleet/ssh）消失后，执行机本地仍要能回答「跑到哪一步、
    最后一条事件是几号」——这是禅院塔 §2.170 判据⑥的落地件。
    """
    kind = EVENT_KIND_BY_STAGE.get(stage)
    if kind is None:
        return None
    return executor_layer.append_event(
        directory, kind, attempt=_attempt_no(directory), name=command,
        exit_code=result.get("exit"), tail=result.get("output") or "")


def run_stage_command(directory, task, stage, command, cwd, counts_toward_ready,
                      deadline=None, extra_env=None, reviewer_id=None):
    """跑一条外部命令并记一条账本（丙批）。"""
    result = None
    # 评审阶段单独预算（2026-11-25 加）：评审要读文件、跑闸门、逐条判，
    # 比实现器慢得多。实测 geo-parity-p0：实现 102 s 过，评审 300 s 被杀。
    # ⛔ 缺省取 timeout_seconds 的 3 倍——「评审慢」不是「评审不合格」。
    base_timeout = float(task["timeout_seconds"])
    if stage in ("review", "acceptance_review", "panel"):
        base_timeout = float(task.get("review_timeout_seconds") or base_timeout * 3)
    timeout = base_timeout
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
    if result is None and task.get("approval_required"):
        gate = executor_layer.consume_approval(directory, command,
                                               paths=task.get("approval_paths"), attempt=_attempt_no(directory))
        if not gate["ok"]:
            result = {"ok": False, "exit": 126, "timeout": False,
                      "output": "approval_required: %s（aurora approve --task %s）"
                                % (gate["reason"], task.get("id")), "elapsed_seconds": 0.0}
    if result is None:
        env = stage_env(task, stage, directory)
        if extra_env:
            env.update(extra_env)
        # 回显前缀带上阶段名（2026-11-25）：长阶段里一眼看出这行是评审席说的
        # 还是实现器说的。⛔ 不带阶段名的话，300 秒滚动里全是「│ xxx」，分不清谁在说。
        result = run_command(command, cwd, timeout, env=env, label=stage, directory=directory)
        # 正文抽取已在 `run_command` 的 `finish_output()` 里做过（第七层）：
        # ⛔ 抽取必须在截断之前，否则拿到的是残片。这里只兜底「跑完才发现是信封」
        # 的情形（比如 `result` 是外部注入的），⛔ 不重复抽第二次。
        if not result.get("output_source"):
            raw = result.get("output") or ""
            body, how = extract_assistant_text(raw)
            if how:
                result["raw_output"] = raw
                result["output"] = body
                result["output_source"] = how
        how = result.get("output_source")
        if how and how != "assistant_text":
            log(directory, "output 抽取：%s（正文缺失，原始 JSON 已另存）" % how)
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
    try:
        record_stage_event(directory, stage, command, result)
    except Exception as exc:  # 事件账本坏了不许顶掉裁决，但也不许装作没发生
        log(directory, "event log failed: %s" % exc)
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
    # 独立性档位（1.13.0 加）：只看这一处，⛔ 别在别处另判一遍。
    policy = task.get("independence_policy", "cross_vendor")
    advisory = policy == "single_model_serial"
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
        # ⛔ 第五层假阳性（2026-11-25 实测）：**票面优先于退出码**。
        # 旧版只在 `result["ok"]`（退出码 0）时才去读票。但 `perch run` 的退出码
        # 是它自己的约定（2 = 有工具调用失败/被拦），跟「评审席判了什么」无关。
        # 实测：评审席逐条核了 7 项 acceptance、末行明确 `"verdict":"pass"`，
        # 而 perch 退 2 ⇒ 票被丢掉 ⇒ 记成 review=fail ⇒ 好产物被判死。
        # 现在无条件读票：**它说了什么，比它怎么退出的重要**。
        # 退出码只用来区分「没说话」（no_matching_vote）与「说了别的」。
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
            # 没读到票时，才轮到退出码说话。⛔ 三种情形要分开，别一句 command_failed 盖住：
            #   timeout        —— 它没跑完，不是它不同意
            #   no_matching_vote —— 跑完了，但没说票（或说了别人的票）
            #   command_failed —— 真起不来
            if result.get("timeout"):
                reason = "reviewer_timeout"
            elif _is_reviewer_unavailable(result.get("output") or ""):
                # ⛔ 第九层（2026-11-25 实测）：周限额／鉴权失败／模型忙 ⇒ **评审席根本没跑**，
                # 不是「它审完判 fail」。混成一类会让「额度耗尽」看起来像「产物不合格」，
                # 于是人去改代码而不是去换席／等重置。这类是可恢复的外部条件，单独记。
                reason = "reviewer_unavailable"
            elif not result["ok"] and not (result.get("output") or "").strip():
                reason = "command_failed"
            else:
                reason = "no_matching_vote"
        same_vendor = bool(identity_active and expected == sailor_pair)
        if same_vendor and not advisory:
            if policy == "cross_vendor":
                # ②：reviewer 与实现器同源 ⇒ 这票不是独立评审，作废。只比二元组，不比别的。
                valid = False
                reason = "same_source_as_sailor"
            # multi_session：同源票仍然有效，但打标 same_vendor（下面进票面与账本），
            # ⛔ 不在这里说它「独立」——隔离上下文不等于独立意见。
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
            # 每票的来源档位（1.13.0）：same_vendor 明确写进票面，⛔ 不靠记忆里那句「应该没问题」。
            "independence": ("same_vendor" if same_vendor
                             else ("cross_vendor" if identity_active else "undeclared")),
            "result": result,
        })
    valid_total = sum(1 for vote in votes if vote["valid"])
    pass_count = sum(1 for vote in votes if vote["valid"] and vote["verdict"] == "pass")
    same_vendor_seats = sum(1 for vote in votes if vote["independence"] == "same_vendor")
    required_pass = -(-valid_total * 2 // 3)  # ⌈valid_total * 2 / 3⌉
    invalid_reasons = {vote["reason"] for vote in votes if vote["reason"]}
    if advisory:
        # 单模型串行（1.13.0）：结果只作建议，⛔ 不设 blocked_reason、不拦 ready。
        blocked_reason = None
    elif "same_source_as_sailor" in invalid_reasons:
        blocked_reason = "review_identity_mismatch"
    elif invalid_reasons & {"model_mismatch", "model_not_reported"}:
        blocked_reason = "review_model_mismatch"
    elif valid_total < len(reviewers):
        blocked_reason = "review_quorum_not_reached"
    elif same_vendor_seats and pass_count < valid_total:
        # multi_session：同厂商席次之间一致性会虚高，所以门槛不是 2/3 而是「全票一致」。
        blocked_reason = "review_not_unanimous_same_vendor"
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
        "independence": vote["independence"],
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
        "independence_policy": policy,
        # 这一卡的来源档位：advisory_single_model < same_vendor < cross_vendor 是「证据强度」，
        # ⛔ 不是「通过与否」——通过与否看 passed/blocked_reason。
        "independence": ("advisory_single_model" if advisory
                         else "same_vendor" if same_vendor_seats
                         else "cross_vendor" if identity_active else "undeclared"),
        "same_vendor_seats": same_vendor_seats,
        "advisory": advisory,
        "identity_check": "active" if identity_active else "skipped_no_model_declared",
        "selfreport": "enabled" if require_selfreport else "disabled",
    }


def stage_env(task, stage, directory=None):
    """把阶段身份传给外部命令（magpie 等网关/CLI 的接口位）。

    命令可用 $AURORA_STAGE 判断自己在哪一阶段、$AURORA_MODEL_GROUP 取卡上声明的路由组。
    本件不读、不校验、不解释这些值——只提供名字，怎么用由命令侧决定。

    `$AURORA_FORBIDDEN`（2026-11-24 加）：卡上 `forbidden` 的原样拼接（一条一行）。
    它回答的是「方向偏了」那一半——换目录／加依赖／换域名／换字体这类**选择**，
    ⛔ 本件不检测，只把人的禁令递到实现器和评审命令手里，由它自己遵守／自己判。
    """
    env = dict(os.environ)
    env["AURORA_TASK_ID"] = str(task["id"])
    env["AURORA_STAGE"] = str(stage)
    if task.get("model_group"):
        env["AURORA_MODEL_GROUP"] = str(task["model_group"])
    if task.get("forbidden"):
        env["AURORA_FORBIDDEN"] = "\n".join(str(item) for item in task["forbidden"])
    # 来源游标（2026-11-25 加，E 批）：把「各来源读到哪」以 JSON 递给命令，
    # 由命令决定从哪个位置续读。⛔ 本件不替它读、也不解释游标格式。
    if directory is not None:
        sources = resolve_sources(task, directory)
        if sources:
            env["AURORA_SOURCES"] = json.dumps(sources, ensure_ascii=False, sort_keys=True)
    return env


# 回显单行上限（2026-11-25）：`perch run --json` 会把整个上下文吐成一行几千字，
# 原样回显会把屏幕刷成墙、航海日志反而看不见。缓冲区仍留全文，只截显示。
ECHO_LINE_MAX = 400
# JSON 结构行的判定（1.22.0）：`--json` 输出里绝大多数行是这种，回显它们没有信息量。
# ⛔ 只折叠「纯结构」行——带中文、带长文本、带 verdict/state 这类关键词的行一律照显。
_JSON_NOISE_RE = re.compile(r'^\s*(?:[\{\}\[\],]+|"[^"]{1,40}"\s*:\s*(?:[\d.\-]+|true|false|null|"[^"]{0,60}"|\[|\{)?,?)\s*$')


# 这几个键一出现就**必须照显**——它们是裁决与状态，正是人要看的东西。
# ⛔ 折叠它们等于把结论藏起来，比不折叠更糟。
_JSON_KEEP_KEYS = ("verdict", "state", "ok", "reason", "error", "status",
                   "pass", "fail", "abstain", "blocking", "exit")


# 第十层（2026-11-25 实测）：`contextSnapshot` 里的大内容字段会把航海日志整屏刷没。
# 实测一条 `"content"` 行 226,296 字、`"contentPreview"` 735 字，前缀 `│implement` 反复刷屏，
# 真正的进度行（resume/attempt/result）被埋掉——用户「看不到航海日志」的技术真相。
# 这些字段是**喂给模型的上下文**，不是模型说的话，也不是裁决 ⇒ 一律折叠。
_JSON_BULK_CONTENT_KEYS = (
    "content", "contentpreview", "prompt", "assistanttext", "contextsnapshot",
    "segments", "events", "messages", "systemprompt", "threadmessages",
    # 第十层补漏（2026-11-25 实跑）：skill 清单里每条 `description` 几百字，
    # 几十条连着刷屏，把 result 行又埋了。它也是喂给模型的上下文，不是裁决。
    "description", "body", "text", "value", "source", "snippet",
)


def _is_json_noise(line: str) -> bool:
    """这行是不是纯 JSON 结构或大块上下文（没有航海信息量）。"""
    if not line.strip():
        return True
    # ⛔ 先判大内容字段（按精确键名），再判长度——否则 22 万字的 content 行会
    # 因为「有中文／超长」被当成有话要说而原样回显。
    m = re.match(r'^\s*"([^"]+)"\s*:', line)
    if m and m.group(1).lower() in _JSON_BULK_CONTENT_KEYS:
        return True
    # ⛔ 按键名**精确**匹配，不做子串：`inputTokens` 里含 "ok"，子串匹配会误伤。
    if m and m.group(1).lower() in _JSON_KEEP_KEYS:       # 裁决/状态键 ⇒ 必显
        return False
    if len(line) > 120:          # 长行可能有内容，不折
        return False
    if any("\u4e00" <= ch <= "\u9fff" for ch in line):   # 有中文 ⇒ 可能有话，不折
        return False
    return bool(_JSON_NOISE_RE.match(line))


_REVIEWER_UNAVAILABLE_MARKERS = (
    "weekly limit reached", "daily limit reached", "rate limit",
    "model is busy", "quota exceeded", "insufficient quota",
    "unauthorized", "authentication failed", "401 unauthorized",
    "model not found", "no model", "not available in your plan",
)


def _is_reviewer_unavailable(output: str) -> bool:
    """评审席没跑成（额度／鉴权／模型不可用）⇒ 不是它判了 fail。"""
    low = (output or "").lower()
    return any(marker in low for marker in _REVIEWER_UNAVAILABLE_MARKERS)


def extract_assistant_text(output):
    """从 `perch run --json` 的输出里抽出**模型正文**（`assistantText`）。

    **2026-11-25 实测（第六层）**：`perch run --json` 的顶层字段是
    `{ok, status, prompt, cwd, threadId, runId, durationMs, assistantText, events,
      segments, contextSnapshot, error}`——**模型说的话在 `assistantText`**，
    而 `contextSnapshot` 一个字段就占整个 JSON 的 96%（实测 147,897 / 200,714 字）。

    旧逻辑把整段 JSON 当「输出」截头留尾，于是头尾全落在 contextSnapshot 的
    lane 清单上，**评审正文一个字都进不了账本**。这不是截断策略的问题，
    是**根本没去打开装答案的那个字段**。

    返回 (正文, 说明)。不是 perch JSON 就原样返回 (output, None)。
    """
    if not output:
        return output or "", None
    text = output.strip()
    # 只认「整段就是一个 JSON 对象」的情况；流式日志里夹的 JSON 片段不算。
    if not (text.startswith("{") and text.endswith("}")):
        return output, None
    try:
        data = json.loads(text)
    except ValueError:
        return output, None
    if not isinstance(data, dict):
        return output, None
    body = data.get("assistantText")
    if not isinstance(body, str) or not body.strip():
        # 没有正文时，至少把 error 捞出来——⛔ 别让人对着空账本猜。
        err = data.get("error")
        if isinstance(err, str) and err.strip():
            return "（无 assistantText）error: " + err.strip(), "error_only"
        return output, "no_assistant_text"
    return body, "assistant_text"


def smart_keep(text, limit=8000):
    """截长输出：**头尾都留**，⛔ 不只留尾。

    2026-11-25 实测踩到：`perch run --json` 的输出顺序是「正文在前、contextSnapshot 在后」，
    而旧版 `output[-8000:]` 只留尾部 ⇒ 评审席说了什么被 contextSnapshot 整段挤掉，
    账本里只剩 token 统计。**评审的理由比它的 token 数重要得多。**

    规则：总长 ≤ limit 原样返回；否则头留 60%、尾留 40%，中间插一行说明截了多少字。
    ⛔ 尾部仍要留，因为退出码、末行 JSON、错误栈都在尾部。
    """
    if not text or len(text) <= limit:
        return text or ""
    head_n = int(limit * 0.6)
    tail_n = limit - head_n
    dropped = len(text) - head_n - tail_n
    return (text[:head_n]
            + f"\n…（中间截掉 {dropped} 字）…\n"
            + text[-tail_n:])


def finish_output(raw, limit=8000):
    """收尾：**先抽正文，再截断**（2026-11-25 第七层）。

    `run_command` 原来直接 `smart_keep("".join(buf), keep)`——于是 JSON 信封在
    抽取之前就被截断了，`extract_assistant_text` 拿到的是一段残片，`json.loads`
    必然失败，正文永远抽不出来。**抽取必须发生在截断之前**：先按字段取到答案，
    再决定这段答案要不要截。顺序反了，两层修复互相抵消。

    返回 (要落账的文本, 原始文本或 None, 抽取方式或 None)。
    """
    body, how = extract_assistant_text(raw)
    if how:
        return smart_keep(body, limit), smart_keep(raw, limit * 4), how
    return smart_keep(raw, limit), None, None


def run_command(command, cwd, timeout, env=None, echo=None, label=None, directory=None):
    """跑一条命令，**边跑边回显**，跑完返回尾部输出。

    **2026-11-25 重写（用户令）**：旧版用 `proc.communicate(timeout=...)`，那是**全程阻塞**——
    子进程的输出被 PIPE 吞住，直到进程结束才一次性返回。实测后果：评审席跑 300 秒，
    屏幕上 300 秒一个字都没有，人以为卡死了。日志写进文件不等于「看得见」。

    现在改成流式：起一个读线程逐行读，每行立刻打到 `echo`（默认 stderr），
    同时攒进缓冲区（只留尾部 8000 字，⛔ 不无限涨）。

    ⛔ 为什么用线程而不是 select：Windows 上 select 不能用于管道（本仓要跨平台）。
    ⛔ 为什么回显到 stderr：`--json` 的 stdout 要留给机器读的 JSON。

    `echo` 传 None 时按 `AURORA_ECHO` 环境变量决定（默认开）；传 False 可关。
    """
    started = time.monotonic()
    proc = None

    # 回显开关：显式参数 > 环境变量 > 默认开
    if echo is None:
        echo = (os.environ.get("AURORA_ECHO") or "1").strip().lower() not in {
            "0", "false", "no", "off"}
    echo_stream = sys.stderr

    buf = []          # 先全留；超过 FULL_KEEP_MAX 才滚动丢头
    buf_chars = 0
    keep = 8000
    # ⛔ 第八层（2026-11-25 实测）：旧版 `while buf_chars > keep * 2` 从**头部**丢，
    # 于是 200 KB 的 JSON 信封进缓冲区时，开头 `{"ok": ...` 早被扔了，剩下的是从
    # `"contentPreview"` 起头的残片 ⇒ `json.loads` 必然失败 ⇒ 正文永远抽不出来。
    # **抽取再早也没用：信封的开头已经不在手里了。**
    # 现在：上限放到 8 MB（`perch run --json` 实测 200 KB 量级，装得下），
    # 只有真超了才丢头，并把丢了多少字记下来（⛔ 不静默丢）。
    FULL_KEEP_MAX = 8_000_000
    dropped_head = [0]
    # 心跳用的共享状态：last＝最后一次有输出的时刻；done＝主线程收工
    state_ref = {"last": time.monotonic(), "done": False}

    def _append(chunk: str) -> None:
        nonlocal buf_chars
        buf.append(chunk)
        buf_chars += len(chunk)
        while buf_chars > FULL_KEEP_MAX and len(buf) > 1:
            gone = buf.pop(0)
            buf_chars -= len(gone)
            dropped_head[0] += len(gone)

    def _pump(stream) -> None:
        """读线程：逐行读、逐行回显、逐行攒。"""
        try:
            for line in iter(stream.readline, ""):
                state_ref["last"] = time.monotonic()   # 有输出 ⇒ 重置静默计时
                _append(line)
                if echo:
                    # 前缀让人一眼看出这行是子进程说的，不是 aurora 自己说的
                    prefix = f"    │ " if label is None else f"    │{label} "
                    # ⛔ 单行截断（2026-11-25 实测）：`perch run --json` 会把整个上下文
                    # （含 system prompt）吐成一行几千字。原样回显会把屏幕刷成墙，
                    # 航海日志反而看不见了。缓冲区仍留全文，只截显示。
                    shown = line.rstrip("\n")
                    if len(shown) > ECHO_LINE_MAX:
                        shown = shown[:ECHO_LINE_MAX] + f" …（本行共 {len(shown)} 字）"
                    # ⛔ JSON 结构行折叠（2026-11-25 第二次实测）：`--json` 的输出是
                    # 几百行 `  "key": value,` / `    {` / `    },`。逐行回显等于把
                    # token 账目当航海日志倒给用户——那不是「看得见」，是「看不见重点」。
                    # 做法：纯结构行（只有括号/键值/逗号）只计数，攒到 20 行或遇到
                    # 有内容的行时，报一句「（以上 N 行结构略）」。
                    if _is_json_noise(shown):
                        state_ref["noise"] = state_ref.get("noise", 0) + 1
                        if state_ref["noise"] % 20 == 0:
                            try:
                                echo_stream.write(
                                    f"{prefix}…（已略 {state_ref['noise']} 行 JSON 结构）\n")
                                echo_stream.flush()
                            except (BrokenPipeError, ValueError):
                                pass
                        continue
                    noise = state_ref.pop("noise", 0)
                    if noise:
                        try:
                            echo_stream.write(f"{prefix}…（以上 {noise} 行 JSON 结构已略）\n")
                            echo_stream.flush()
                        except (BrokenPipeError, ValueError):
                            pass
                    try:
                        echo_stream.write(prefix + shown + "\n")
                        echo_stream.flush()
                    except (BrokenPipeError, ValueError):
                        pass
        except (ValueError, OSError):
            pass
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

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
            bufsize=1,          # 行缓冲：不然 readline 会攒一大块才吐
        )
        reader = threading.Thread(target=_pump, args=(proc.stdout,), daemon=True)
        reader.start()
        # 心跳（1.22.0）：子进程几十秒不吐字时，屏幕不能是死的。
        # ⛔ 只在 echo 开时起——关掉回显就是给脚本用的，不该混进风景。
        if echo:
            state_ref["dir"] = str(cwd)
            threading.Thread(
                target=_heartbeat,
                args=(state_ref, label, _record_getter(directory)),
                daemon=True,
            ).start()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if proc is not None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                # ⛔ 宽限从 5s 收到 0.6s（2026-11-26 实测）：宽限期内父进程若只是「收不到
                # 退场」，孙进程还在跑——自检里那个孙进程 1.5s 就落盘，5s 宽限足够它写完。
                # 0.6s 足够让守规矩的进程体面退场，又不给赖着的子孙留出干活的时间。
                try:
                    proc.wait(timeout=0.6)
                except subprocess.TimeoutExpired:
                    pass
                # ⛔ 2026-11-26 实测（macOS + Python 3.14）：父进程被 SIGTERM 收掉后
                # 它拉起的孙进程仍留在同一个进程组里——只在「父还活着」时才补 SIGKILL
                # 会漏杀，孙进程继续跑（自检 `timeout terminates descendants` 变红）。
                # 所以不管父退没退，都对**整个进程组**再补一发 SIGKILL：组已空时
                # killpg 抛 ProcessLookupError，正好忽略。
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            state_ref["done"] = True
            reader.join(timeout=2)
            if echo:
                try:
                    echo_stream.write(f"    │ ⏱ 超时 {timeout:.0f}s，已终止\n")
                    echo_stream.flush()
                except (BrokenPipeError, ValueError):
                    pass
            return {
                "ok": False,
                "exit": None if proc is None else proc.returncode,
                "timeout": True,
                "output": finish_output("".join(buf), keep)[0],
                "dropped_head_chars": dropped_head[0],
                "elapsed_seconds": round(time.monotonic() - started, 3),
            }
        state_ref["done"] = True
        reader.join(timeout=5)
        return {
            "ok": proc.returncode == 0,
            "exit": proc.returncode,
            "output": finish_output("".join(buf), keep)[0],
            "dropped_head_chars": dropped_head[0],
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "exit": None,
            "output": f"run_command 起不来：{exc}",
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


def standard_fingerprint(task):
    """整张卡的「标准」指纹：验收 ＋ 路径边界 ＋ 命令 ＋ 席次 ＋ 实现席。

    为什么要第二个指纹：acceptance_fingerprint 只答「判什么算过」。
    2026-11-26 实测另一种事故——`allowed_paths` 写窄了，实现被拦成越界、attempts 用尽；
    人把路径补上再 resume，指纹没变（验收没变）⇒ 预算不换段、仍判「已达上限」，卡死。
    标准变了就该重开一段预算；⛔ 但**不许**顺手丢掉 worktree——路径放宽不是「旧代码作废」。
    """
    payload = {
        "acceptance": task.get("acceptance"),
        "goal": task.get("goal"),
        "goal_check": task.get("goal_check"),
        "allowed_paths": task.get("allowed_paths"),
        "protected_paths": task.get("protected_paths"),
        "build_command": task.get("build_command"),
        "test_command": task.get("test_command"),
        "review_commands": task.get("review_commands"),
        "implementer": task.get("implementer"),
        "max_attempts": task.get("max_attempts"),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def review_verdict(result):
    """从评审命令输出里取票面 verdict；取不到就 unknown（不是 pass）。

    ⛔ legacy_all 以前只看退出码：评审席明写 `"verdict":"abstain"` 也记成 pass——
    那是把「我看不到、不能判」当成了通过票。现在分开：
      - fail  ⇒ 不通过
      - abstain ⇒ **不是通过票**（但不等于 fail，停因归 reviews_vote，等换席／补证据）
      - pass / unknown ⇒ 记通过（unknown 保留旧行为：纯 `print('review pass')` 的脚本照样能用）
    """
    out = (result or {}).get("output") or ""
    for line in reversed(out.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        verdict = str(obj.get("verdict") or "").strip().lower()
        if verdict in {"pass", "fail", "abstain"}:
            return verdict
    return "unknown"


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
            env = stage_env(task, "panel", directory)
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
    if not as_json:
        section("发船", "run")

    # 用户规则读不到就停（2026-11-25 加，E 批）：卡内副本坏了不等于「按默认跑」。
    rule_warnings = verify_rules_readable(repo, task, directory)
    # 前置预检（甲批）：确定性缺项在花钱前就拒，⛔ 不建 worktree、⛔ 不跑实现器。
    blocking, warnings = preflight_refusals(task)
    warnings.extend(rule_warnings)
    for item in warnings:
        log(directory, f"preflight warn {item['code']}: {item['detail']}")
    # 来源与投递欠账（E 批）：只报，⛔ 不自动重试、⛔ 不改游标、⛔ 不进裁决。
    for name, entry in sorted(resolve_sources(task, directory).items()):
        if entry.get("last_fail"):
            log(directory, f"source unreadable {name}: {entry['last_fail']}")
            print(f"⚠️ 来源 {name} 上次读不到（{entry['last_fail']}）——游标停在 "
                  f"{entry.get('cursor') or '未设'}，⛔ 别当成「没有新内容」", file=sys.stderr)
    pending_delivery = pending_deliveries(directory)
    if pending_delivery:
        keys = ", ".join(str(item.get("key")) for item in pending_delivery)
        log(directory, "delivery pending: " + keys)
        print(f"⚠️ 有 {len(pending_delivery)} 项投递结果不明（maybe posted）：{keys}"
              f"——先核历史再决定重发", file=sys.stderr)

    # 同组活卡（2026-11-24 加，A2）：`resource_group` 的串行只在**同一个并行器进程内**有效，
    # 两个并行器同开、或人手动 run 时彼此看不见。这里在花钱前探一次 `.lock`，
    # 把「这组已经有人在跑」说出来。⛔ 只警告不拒——两卡可能只是共享一个本地库、并不是同一份资源。
    group = task.get("resource_group")
    if group:
        for peer in group_peers(repo, task, probe_lock=True):
            if peer["live"]:
                log(directory, f"peer live {peer['id']}: {peer['state']}")
                print(f"⚠️ resource_group={group} 的 {peer['id']} 正在 {peer['state']}"
                      f"（跨进程在跑）——同组不并发，先确认它抢的资源与这张不重叠",
                      file=sys.stderr)
    # ── 船员闸（2026-11-25 加，F 批）──────────────────────────────────
    # 事故：`setup.py --yes` 静默跳过角色问话 ⇒ 卡上 approval_policy=none ⇒ 没有船长。
    # 为了跑绿，operator 自己编了 `python3 -c "print(pass)"` 当评审席——恒 0 的船长，
    # 整道闸变装饰（references/首航问话.md 第 28 行明令禁止）。
    # 这里在花钱前拦：没选角、或角色命令已不可用，就不许发船。
    crew_state = crew.load(repo)
    # 探活结果带缓存：配置没变且十几分钟内探过就复用，不必每次发船都真跑四个模型
    # （2026-11-25 实测换船员后每次 run 开头花 76 秒探活，屏幕全是心跳）。
    crew_probe, probe_cached = crew.probe_cached(crew_state, repo=repo)
    if probe_cached:
        log(directory, "船员探活复用缓存（%ds 内、配置未变），跳过真跑" % crew_probe.get("cache_age_s", 0))
    need_reassign, crew_reasons = crew.needs_reassign(crew_state, crew_probe)
    if need_reassign:
        # 三种情形要分开，⛔ 不能一刀切：
        #  (a) 卡上自带评审（review_commands 非空）⇒ 尊重卡，不拦。
        #  (b) 卡上显式写 approval_policy=none ⇒ 这是**卡级豁免**，设计上合法（回执记 review_waived）。
        #      船员闸不该否决它——否则等于用一个新闸废掉一个既有开关。
        #      但必须大声警告：这正是 2026-11-25 那次事故的形态（没船长 + 编假评审）。
        #  (c) 卡上既没评审也没豁免 ⇒ 真空，拦。
        card_has_reviews = bool(task.get("review_commands"))
        card_waived = task.get("approval_policy") == "none"
        if card_has_reviews:
            log(directory, "crew gate: 卡上自带评审，船员未配置不阻断")
        elif card_waived:
            warnings.append({
                "code": "crew_waived_no_captain",
                "detail": "卡上 approval_policy=none 且没有可用船长（" + "；".join(crew_reasons) + "）"
                          "⇒ 这张卡没有任何独立评审，回执会记 review_waived",
                "fix": "确认这是你要的：真不需要评审就留着；否则先 `aurora crew assign` 再改卡",
            })
            log(directory, "crew gate: 卡级豁免 approval_policy=none，无船长，记警告放行")
            print("⚠️ 这张卡 approval_policy=none 且没有可用船长——没有任何独立评审。"
                  "回执会记 review_waived，commit 仍需人工签字。", file=sys.stderr)
        else:
            blocking.append({
                "code": "crew_unassigned",
                "detail": "没有船长：船员未配置或角色命令不可用（" + "；".join(crew_reasons) + "）",
                "fix": "先选角：`aurora crew assign`（交互）或 `aurora crew assign --sailor \"<命令>\" "
                       "--captain \"<命令>\"`；⛔ 别用 approval_policy=none 绕过——那等于没有评审",
            })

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
            ledger = start_episode(ledger, reason, standard_fp=standard_fingerprint(task))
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
            "standard_fingerprint": standard_fingerprint(task),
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
    # ⛔ 孤儿态（2026-11-25 实测）：进程被外部 kill（Ctrl-C、pkill、机器休眠）时，
    # 卡会停在 `fixing`／`implementing`／`reviewing` 这类「正在跑」的中间态——
    # 而 `--resume` 只认 `stuck`，于是这张卡**永久卡死**：run 说「只有 pending 可进」，
    # resume 说「不是 stuck」。人只能去改 task.json，那正是本件明令禁止的绕过。
    # 现在：`--resume` 也接受中间态，并明说这是「被中断的卡」而不是「停住的卡」。
    ORPHAN_STATES = {"fixing", "implementing", "reviewing", "testing", "building"}
    # `ready_to_commit` 不是孤儿态（船跑完了在等签字），但 `--rework` 的语义就是
    # 「丢掉旧 worktree 重来」——人明确要求重来，⛔ 不该被「你还没签字」拦住。
    # 裸 `--resume` 仍然拒（那会让人以为续跑能改已验收的货）。
    if prior_state == "ready_to_commit" and rework:
        log(directory, "rework over ready_to_commit：旧货作废，按你的要求重跑一遍")
        old_record["state"] = "stuck"
        prior_state = "stuck"
    if prior_state in ORPHAN_STATES and (resume or rework):
        log(directory, f"resume from interrupted（上一轮在 {prior_state} 被中断，不是 stuck）："
                       f"沿用 worktree，尝试次数不归零")
        resume = True
        # 落回 stuck，让下面的 stuck 分支照常走（复用同一套 worktree／预算逻辑）
        old_record["state"] = "stuck"
        prior_state = "stuck"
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
        # 比的是「上一段是拿哪份标准跑的」，⛔ 不比回执：预算用尽那条回执会被重写成**当前**标准，
        # 用它当正本会把「标准变了」这条证据自己抹掉（2026-11-26 实测）。
        current_standard = standard_fingerprint(task)
        previous_standard = None
        for ep in reversed(ledger.get("episodes") or []):
            if ep.get("standard_fp"):
                previous_standard = ep["standard_fp"]
                break
        if not previous_standard and prior_receipt.exists():
            try:
                previous_standard = read_json(prior_receipt).get("standard_fingerprint")
            except (json.JSONDecodeError, ValueError, OSError):
                previous_standard = None
        standard_changed = bool(previous_standard and previous_standard != current_standard)
        if acceptance_changed:
            log(directory, "acceptance changed：旧 worktree 是按旧标准写的，自动按新标准重来")
            episode_reason = "acceptance_changed"
        elif standard_changed:
            # 路径／命令／席次／max_attempts 变了（验收没变）：预算换段，⛔ worktree 原位保留
            log(directory, "standard changed（路径/命令/席次）：尝试预算新起一段，worktree 保留不丢")
            episode_reason = "standard_changed"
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
                backup_dirty_worktree(Path(old_worktree), directory)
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
        elif prior_state in {"fixing", "implementing", "reviewing", "testing", "building"}:
            print(f"  fix：这张卡上一轮在 {prior_state} 被中断（进程被杀），"
                  f"用 `run --task {task_id} --resume` 接着跑", file=sys.stderr)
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
    # 宿主实现模式（2026-11-26）：卡声明 implementer=host 时没有 implement_command 是正常的——
    # 实现不在水手席做，循环直接进「等交接单」分支（见下面 elif implementer == host）。
    if not implement and task.get("implementer") != "host":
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
    review_unavailable = []   # 判定者没跑（额度/鉴权/模型不可用），与「判了 fail」分开记
    review_votes = []         # 票面（pass/fail/abstain/unknown）：⛔ 不让 abstain 混成通过票
    acceptance_reviews = None
    reviews_pass = False
    acceptance_pass = True
    goal_result = None
    goal_status = "not_declared"
    goal_pass = True
    changes = []
    violations = []
    review_fp_drift = []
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
        elif task.get("implementer") == "host":
            # 宿主代实现（2026-11-26 加）：水手席实测在 30 分钟内走不到写文件
            # （loomy156/spark-x2.6 每回合约 2 分钟，两次 run 都零落盘）。
            # 于是允许卡声明 "implementer": "host"：循环不跑命令，等宿主把活干完，
            # 在 evidence/implement.done.json 落一份交接单，再用 run --resume 接着跑
            # build/test/评审。⛔ 不伪造实现成功：没交接单就停在 implementing，
            # 退出码 3（needs human），result.md 写清还差什么。
            save_task(repo, task, "implementing" if run_index == 1 else "fixing",
                      worktree=worktree, branch=branch)
            marker = directory / "evidence" / "implement.done.json"
            if marker.is_file():
                try:
                    handoff = json.loads(marker.read_text(encoding="utf-8"))
                except Exception as exc:  # noqa: BLE001
                    log(directory, f"STOP host 交接单不是合法 JSON：{exc}",
                        event="host_handoff_invalid", blocked_reason="host_handoff_invalid")
                    return 3
                log(directory, "host 交接单已到：按宿主声明继续 build/test（不重跑实现）",
                    event="host_implement_done", files=handoff.get("files_changed") or [])
                step = {"ok": True, "exit": 0, "source": "host", "skipped": True,
                        "reason": "host_implemented"}
                implementation = step if run_index == 1 else implementation
            else:
                (directory / "evidence" / "result.md").write_text(
                    "# 等宿主实现\n\n"
                    "本卡声明 `implementer: host`：实现不在水手席做，由宿主（人 / 主 agent）动手改代码。\n\n"
                    "宿主做完后写 `evidence/implement.done.json`（至少含 `files_changed`、`gates`、`why_host` 三键，"
                    "可选 `notes`），再 `run --resume` 接着跑 build/test/评审。\n\n"
                    "⛔ 没交接单就往下跑＝假装实现完成；闸门不认，本卡也不会 pass。\n",
                    encoding="utf-8")
                log(directory, "STOP host_implement：等宿主改完代码并落 evidence/implement.done.json",
                    event="host_implement_required", blocked_reason="host_implement_required")
                return 3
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
                reviews_pass = review_results["passed"] or review_results.get("advisory", False)
                acceptance_pass = acceptance_reviews["passed"] or acceptance_reviews.get("advisory", False)
                # D5④：每票落预算账本 review_votes 数组（可审计）——并进本轮账本，
                # 随 attempts 在同一次原子写（write_ledger）里落盘，⛔ 不另开写路径、
                # ⛔ 不在 run_review_votes 里直接写（那样会与本轮账本写互踩、丢票）。
                for vote_set in (acceptance_reviews, review_results):
                    ledger.setdefault("review_votes", []).extend(vote_set.get("ledger_votes") or [])
            else:
                review_results = []
                # 评审前先量一次被测内容指纹（2026-11-25 加，第二批）：
                # 票要记「我评的是哪一版」。否则评审跑完、worktree 又被改过，
                # 回执里看不出这张票评的是旧内容还是新内容——退出码对不上账。
                reviewed_fp = worktree_fingerprint(worktree_path)
                for command in task.get("review_commands", []):
                    review_results.append({
                        "command": command,
                        "reviewed_fingerprint": reviewed_fp,
                        "result": run_stage_command(directory, task, "review", command, worktree_path,
                                                    counts_toward_ready=True, deadline=deadline),
                    })
                # 第九层补漏（2026-11-25）：legacy_all 分支此前不看票面，额度耗尽／鉴权失败
                # 一律记成 review=fail，看起来像「产物不合格」，于是人去改代码而不是换席。
                # ⛔ 判定者没跑 ≠ 判了 fail：单独记账，status 与靠岸报告都要能区分。
                review_unavailable = [
                    item for item in review_results
                    if _is_reviewer_unavailable(item["result"].get("output") or "")
                ]
                votes = [review_verdict(item["result"]) for item in review_results]
                review_votes = [{"command": str(item.get("command"))[:120], "verdict": v}
                                for item, v in zip(review_results, votes)]
                has_fail = "fail" in votes
                has_pass = any(v in {"pass", "unknown"} for v in votes)
                all_exited = bool(review_results) and all(item["result"]["ok"] for item in review_results)
                reviews_pass = all_exited and has_pass and not has_fail
                if all_exited and not has_pass and not has_fail:
                    log(directory, "review 无通过票：全部 abstain／通道未开工 ⇒ 停因 reviews_vote，别改代码先换席",
                        event="review_no_vote", votes=votes)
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
        # 评审指纹对账（2026-11-25 加，第二批）：票上记的「我评的那一版」必须还是现在这一版。
        # 评审跑完到本轮收尾之间，worktree 若被改过（评审命令自己写了文件、或后台进程动了），
        # 那张票评的就是旧内容——退出码仍是 0，但结论对不上现在这份代码。
        # ⛔ 这不是「防作弊」，是把「票评的是哪一版」变成可机械核对的字段。
        review_fp_drift = []
        # 两种形态都要认（2026-11-25 修）：legacy_all 的 review_results 是 list，
        # majority 的是 run_review_votes 返回的 dict（票在 ["votes"] 里）。
        # ⛔ 只按 list 处理会在 majority 卡上抛 AttributeError，整卡崩掉。
        if isinstance(review_results, dict):
            stamped_votes = [v for v in (review_results.get("votes") or []) if v.get("reviewed_fingerprint")]
        else:
            stamped_votes = [v for v in (review_results or []) if isinstance(v, dict) and v.get("reviewed_fingerprint")]
        if stamped_votes:
            current_fp = worktree_fingerprint(worktree_path)
            for item in stamped_votes:
                stamped = item.get("reviewed_fingerprint")
                if stamped != current_fp:
                    review_fp_drift.append({
                        "reviewer_id": item.get("reviewer_id"),
                        "command": str(item.get("command"))[:120],
                        "reviewed": stamped,
                        "current": current_fp,
                    })
            if review_fp_drift:
                reviews_pass = False
                log(directory, "STOP review fingerprint drift：评审票评的内容已不是当前内容",
                    event="review_fp_drift", count=len(review_fp_drift))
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
    # 来源档位（1.13.0）：这是**证据强度**，不是通过与否。⛔ 别把 same_vendor 读成「独立评审」。
    independence = None
    for vote_set in (acceptance_reviews, review_results):
        if not isinstance(vote_set, dict):
            continue
        if review_blocked_reason is None and vote_set.get("blocked_reason"):
            review_blocked_reason = vote_set["blocked_reason"]
        if identity_check is None and vote_set.get("identity_check"):
            identity_check = vote_set["identity_check"]
        if independence is None and vote_set.get("independence"):
            independence = {
                "policy": vote_set.get("independence_policy"),
                "level": vote_set.get("independence"),
                "same_vendor_seats": vote_set.get("same_vendor_seats"),
                "advisory": bool(vote_set.get("advisory")),
            }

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
            "independence": independence,
            "acceptance_fingerprint": acceptance_fingerprint(task),
            # 指纹（2026-11-24 加）：resume 要靠它判断「worktree 还是不是上一轮验过的那份」。
            # 以前只有成功路径写 fingerprint，停卡路径没有，于是续跑时无从对账。
            "fingerprint": worktree_fingerprint(worktree_path),
            "attempts": attempts,
            "implementation": implementation,
            "build": build_result,
            "test": test_result,
            "reviews": review_results,
            "review_votes": review_votes,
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
        "standard_fingerprint": standard_fingerprint(task),
        "worktree": worktree,
        "branch": branch,
        "implementation": implementation,
        "build": build_result,
        "test": test_result,
        "reviews": review_results,
        "review_unavailable": [
            {"command": str(item.get("command"))[:120],
             "output": (item["result"].get("output") or "")[:300]}
            for item in review_unavailable
        ],
        "review_votes": review_votes,
        "review_fingerprint_drift": review_fp_drift,
        "acceptance_reviews": acceptance_reviews,
        "approval_policy": task.get("approval_policy", "legacy_all"),
        "independence": independence,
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
    # 独立性声明（1.13.0）：⚠️ 弱证据要把话说在前面，⛔ 不许让回执读起来像「多方评审通过」。
    if independence and independence["level"] == "same_vendor":
        lines.append(
            f"- Independence: `same_vendor` ⚠️ {independence['same_vendor_seats']} 席与实现器同一 "
            "(provider, model)；新进程无上下文买到的是「隔离」，不是独立；本卡放行不含跨厂商证据")
    elif independence and independence["level"] == "advisory_single_model":
        lines.append(
            "- Independence: `advisory_single_model` ⚠️ 单模型串行，评审只作建议、不参与放行；"
            "放行靠人签字（commit 必须人工确认）")
    elif independence and independence["level"] == "undeclared":
        lines.append(
            "- Independence: `undeclared` 卡上没同时给 reviewer_models 与 sailor_model，未做同源判定")
    (evidence_dir / "result.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    save_task(repo, task, receipt["state"], evidence=receipt, worktree=worktree, branch=branch)
    log(directory, f"result {receipt['state']}",
        event="result", state=receipt["state"], attempts_used=len(attempts),
        fingerprint=receipt.get("fingerprint"))
    # 收尾结论另打一份到 stdout：log() 的回显走 stderr（那是日志该去的地方），
    # 但「这张卡最后怎么了」是命令的返回值，不是过程噪音——CI 和 `| tail` 都只收 stdout。
    # ⛔ --json 时不打：stdout 要留给那份 JSON。
    if not as_json:
        print(f"result {receipt['state']}", flush=True)
        # 靠岸说明（2026-11-25 用户令）：ready_to_commit 时不能只说「要不要交」——
        # 那人一定会回头再问「天明渡干了什么、现在这版什么情况」。当场把任务、
        # 改动、闸门、评审票、检视命令一次摆齐；同时落盘 arrival.md 供事后检视。
        # ⛔ 只在靠岸时打；stuck 的卡有 result.md + status 细说停因，别混在一起。
        if receipt["state"] == "ready_to_commit":
            report = arrival_report(receipt, task)
            try:
                (evidence_dir / "arrival.md").write_text(report + "\n", encoding="utf-8")
            except OSError:
                pass  # 报告写不进去不该让靠岸报废
            print(report, flush=True)
        # 航海日志（2026-11-25 用户令）：run 靠岸也要有 status 那块船位／星位／天光。
        # 之前这块只挂在 status 上，run 跑完只有靠岸说明——用户一直说「航海日志没显示」，
        # 根因就在这里。save_task 刚把最终 state/evidence 写回 task.json，读回来喂给同一块。
        # ⛔ --json 不打（stdout 留给机器）；--voice plain 时 nautical_block 返回空列表。
        try:
            final_record = read_json(directory / "task.json")
            for line in nautical_block(final_record, final_record.get("evidence") or {},
                                       resolve_sources(final_record, directory),
                                       read_delivery(directory), label="run"):
                print(line, flush=True)
        except (OSError, ValueError):
            pass  # 航海日志是语气块，读不到不该让靠岸报废
    if as_json:
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
    if ready:
        return EXIT_OK
    return REASON_EXIT.get(receipt_reason, EXIT_FAIL)



def _vote_line(review_item):
    """从一条评审回执里抽出人能读的一行票面（reviewer_id + verdict + reason）。"""
    result = (review_item or {}).get("result") or {}
    body, _ = extract_assistant_text(result.get("output") or "")
    text = (body or "").strip()
    # 末行 JSON 里的 verdict/reason 才是裁决；正文里的解释也留一句。
    verdict = None
    reason = None
    reviewer = None
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and "verdict" in obj:
            verdict = obj.get("verdict")
            reason = obj.get("reason")
            reviewer = obj.get("reviewer_id")
            break
    if verdict is None:
        # 没抽到票面 JSON，退回「有没有说 pass」的弱证据，并如实标注。
        low = text.lower()
        verdict = "pass" if '"verdict": "pass"' in low or '"verdict":"pass"' in low else "?"
    parts = []
    parts.append(f"verdict={verdict}")
    if reviewer:
        parts.append(f"by {reviewer}")
    if reason:
        parts.append(f"理由：{reason}")
    return "；".join(parts)


def arrival_report(receipt, task):
    """靠岸说明：把回执里的证据聚成一段人能直接检视的话。

    2026-11-25 用户令：货到岸时不能只说「要不要交」——那样人一定会回头再问
    「天明渡到底干了什么、现在这版什么情况」。靠岸那一刻就把四件事摆齐：
      ① 这趟要做的事（任务描述／目标）
      ② 改了哪些文件（changes，逐条列出）
      ③ 每道闸的结果（build/test/review/goal + 评审票原文）
      ④ 怎么检视（diff / status / commit 三条可直接敲的命令）
    ⛔ 只读回执，不改状态、不替人签字；commit 仍要人工确认。
    """
    task_id = receipt.get("task_id") or task.get("id") or "?"
    lines = ["── 靠岸说明 · 这趟做了什么 ──"]
    goal = (task.get("goal") or "").strip()
    desc = (task.get("description") or "").strip()
    if desc:
        # 描述常有几百字（判据基准、行号全塞进去），靠岸说明只要第一句让人认出这趟干什么。
        # 完整描述在 result.md / task.json，⛔ 不在这里刷屏——那正是第十层的教训。
        first = desc.split("。")[0].strip()
        if len(first) > 120:
            first = first[:120] + "…"
        lines.append(f"任务  {first}" + ("。（全文见 result.md）" if first != desc.strip() else ""))
    if goal:
        lines.append(f"目标  {goal}")

    # ② 改了什么
    changes = receipt.get("changes") or []
    lines.append(f"改动  {len(changes)} 个文件" + ("：" if changes else "（无）"))
    for path in changes:
        lines.append(f"      · {path}")

    # ③ 各闸结果
    def _yn(flag):
        return "PASS" if flag else "FAIL"
    attempts = receipt.get("attempts") or []
    last = attempts[-1] if attempts else {}
    lines.append(
        f"闸门  build={_yn((receipt.get('build') or {}).get('ok'))} "
        f"test={_yn((receipt.get('test') or {}).get('ok'))} "
        f"review={_yn(last.get('review') == 'pass')} "
        f"goal={last.get('goal', 'not_declared')}"
    )
    lines.append(f"轮次  {len(attempts)} 轮；指纹 `{receipt.get('fingerprint', '')}`")
    # 评审票原文：legacy_all 的 reviews 是 list(diff_task 同款)，majority 的在 ["votes"]。
    reviews = receipt.get("reviews") or []
    vote_items = reviews if isinstance(reviews, list) else (reviews.get("votes") or [])
    for item in vote_items:
        if isinstance(item, dict) and ("result" in item or "verdict" in item):
            lines.append(f"评审票  {_vote_line(item)}")
    unavailable = receipt.get("review_unavailable") or []
    if unavailable:
        lines.append(f"⚠️ 有 {len(unavailable)} 席没跑成（额度/鉴权）；放行靠的是其余席，")

    # ④ 怎么检视
    lines.append("检视  diff --task " + task_id + "        看逐文件改动")
    lines.append("      status --task " + task_id + "       看当前状态与证据路径")
    lines.append("      commit --task " + task_id + " --yes   确认无误后签字（须交互终端）")
    lines.append("回执  evidence/result.md · evidence/receipt.json · loop.log")
    return "\n".join(lines)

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
    section("货单", "diff")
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
    head = commit.stdout.strip().splitlines()[0] if commit.stdout.strip() else "ok"
    log(directory, f"committed {head}")
    short = (run_git(worktree, "rev-parse", "--short", "HEAD").stdout or "").strip()
    section("入港", "commit")
    print(f"{task_id}：已提交 {short or head}  [committed]")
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


def _load_one_task(repo, task_id):
    """给新子命令共用：卡集里取一张卡，并确认它已经 init（有 task.json 才谈得上写状态）。"""
    _, tasks = load_tasks(repo)
    task = next((item for item in tasks if item["id"] == task_id), None)
    if task is None:
        available = [item["id"] for item in tasks]
        raise AuroraError(
            f"task not found: {task_id!r}",
            fix=(f"卡集里现有这些 id：{', '.join(available)}" if available else "卡集是空的，先 init 写卡"),
        )
    directory = task_dir(repo, task_id)
    if not (directory / "task.json").exists():
        raise AuroraError(
            f"task not initialized: {task_id}",
            fix="先 `init --file <你的卡集.json>` 把这张卡铺进 .aurora，再记状态",
        )
    return task, directory


def sources_cli(repo, task_id, advance=None, fail_name=None, as_json=False):
    """来源游标账（2026-11-25 加，E 批）。

    和 `status` 的分工：`status` 回答「这张卡跑到哪」，`sources` 回答「这些来源读到哪」。
    ⛔ 两者不互相替代——游标推进不代表这张卡的状态变了。
    """
    _, tasks = load_tasks(repo)
    task = next((item for item in tasks if item["id"] == task_id), None)
    if task is None:
        raise AuroraError(f"task not found: {task_id!r}", fix="先确认卡集里有这张卡")
    directory = task_dir(repo, task_id)
    if not (directory / "task.json").exists():
        raise AuroraError(f"task not initialized: {task_id}", fix="先 `init --file <卡集.json>`")
    if not task.get("sources"):
        raise AuroraError(
            "这张卡没有声明 sources（没有「读到哪」这回事）",
            fix=('卡集里加一段 `"sources": [{"name": "slack-eng", "cursor": null}]`，重跑 init；'
                 '⛔ 别只在 .aurora 的 task.json 里补，卡集才是裁决正本'),
            code=2,
        )
    updated, touched = None, None
    if fail_name:
        handle = filelock.open_locked(directory / ".sources.lock")
        try:
            updated = update_source(task, directory, fail_name, fail=utc_now())
            touched = fail_name
        finally:
            filelock.release(handle)
    elif advance:
        if "=" not in advance:
            raise AuroraError(f"--ok expects NAME=CURSOR, got {advance!r}",
                              fix='例如 `sources --task t1 --ok slack-eng=2026-11-25T00:00:00Z`', code=2)
        name, value = advance.split("=", 1)
        handle = filelock.open_locked(directory / ".sources.lock")
        try:
            updated = update_source(task, directory, name.strip(), cursor=value)
            touched = name.strip()
        finally:
            filelock.release(handle)
    resolved = resolve_sources(task, directory)
    if as_json:
        print(json.dumps({"task_id": task_id, "sources": resolved}, ensure_ascii=False, indent=2))
        return 0
    if updated is not None:
        print(f"{task_id}：来源 {touched} 已记"
              + ("（游标推进，last_fail 清空）" if advance else "（游标不动，只标读不到）"))
    if not resolved:
        print(f"{task_id}：还没有任何游标记录")
        return 0
    section("来源账", "sources")
    print(f"{task_id} 的来源游标（{len(resolved)} 个）：")
    for name in sorted(resolved):
        entry = resolved[name]
        line = f"  {name}  cursor={entry.get('cursor') or '—'}  last_ok={entry.get('last_ok_at') or '—'}"
        if entry.get("last_fail"):
            line += f"  ⚠️ 读不到（{entry['last_fail']}）"
        print(line)
    return 0


def deliver_cli(repo, task_id, status, key, note=None, as_json=False):
    """投递三态记账（2026-11-25 加，E 批）。

    顺序是硬规矩：**先拿到外部确认，再记 confirmed**。
    `maybe`＝请求发出去了但结果不明——此时进度既不前进也不回退，下一轮先按同一个 key 查历史。
    """
    task, directory = _load_one_task(repo, task_id)
    handle = filelock.open_locked(directory / ".sources.lock")
    try:
        record = record_delivery(directory, task_id, status, key, note=note)
    finally:
        filelock.release(handle)
    if as_json:
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0
    if record.get("status") == "duplicate":
        print(f"{task_id}／{key}：已经 confirmed 过（{record.get('at')}）——⛔ 不重复记账")
        return 0
    section("信旗", "deliver")
    print(f"{task_id}／{key}：{status}  [{status}]")
    if status == "confirmed":
        print("  ⇒ 可以推进账本与游标了")
    elif status == "maybe":
        print("  ⇒ 进度不回退也不前进；下一轮先按这个 key 查目标处有没有，再决定重发")
    else:
        print("  ⇒ 没发出去：内容留在运行记录里等人处理，游标不动")
    return 0


def cmd_logs(repo, task_id, tail=30, since=None, as_json=False):
    """打印一张卡的航海日志尾巴（1.26.0）。

    **为什么在 CLI 里加这条**：`run` 在 GUI harness（豆包、某些 IDE 的 exec 面板）里是黑盒——
    会话拿到的只是最后一坨回执，中途的航海日志在 stderr 里被丢了。人要看「现在跑到哪」，
    只有轮询这条路：`aurora logs --task X --tail 20`，隔几秒调一次，不比等回执差。
    ⛔ 只读 loop.log／task.json，不改任何状态。
    """
    directory = repo / ".aurora" / "tasks" / task_id
    loop = directory / "loop.log"
    if not directory.is_dir():
        print(f"没有这张卡：{task_id}（看 .aurora/tasks/ 下有什么）", file=sys.stderr)
        return 2
    state = stage = None
    try:
        task = json.loads((directory / "task.json").read_text(encoding="utf-8"))
        state = task.get("state")
        stage = (task.get("blocking_stage") or task.get("stage")
                 or (task.get("receipt") or {}).get("stage"))
        if stage is None:
            # 卡把阻塞点记在 receipt.json 里（task.json 只留 state），这里补一次。
            try:
                receipt = json.loads((directory / "receipt.json").read_text(encoding="utf-8"))
                stage = receipt.get("blocking_stage") or (receipt.get("reason") and
                                                          f"{receipt.get('state') or ''}／{receipt.get('reason')}")
                if not stage:
                    attempts = receipt.get("attempts") or []
                    if attempts:
                        last = attempts[-1]
                        stage = f"attempt {last.get('attempt')} stage={last.get('stage')}"
            except (OSError, ValueError):
                pass
    except (OSError, ValueError):
        pass
    lines = []
    if loop.exists():
        with open(loop, encoding="utf-8") as handle:
            lines = [line.rstrip("\n") for line in handle]
    if since:
        idx = 0
        for i, line in enumerate(lines):
            if line.startswith(since):
                idx = i + 1
        lines = lines[idx:]
    if stage is None and lines:
        # 最后一道兜底：loop.log 的收尾行常带 blocking=xxx
        # （``STOP attempts exhausted (2/4) blocking=reviews_vote``）。
        for line in reversed(lines[-6:]):
            hit = re.search(r"blocking=([A-Za-z0-9_]+)", line)
            if hit:
                stage = "blocked:" + hit.group(1)
                break
    lines = lines[-max(1, tail):]
    if as_json:
        print(json.dumps({"task": task_id, "state": state, "stage": stage,
                          "lines": lines}, ensure_ascii=False, indent=2))
        return 0
    print(f"—— 航海日志 [{task_id}] ——")
    print(f"船位 {state or '未知'} · 阶段 {stage or '—'} · 共 {len(lines)} 行（tail {tail}）")
    for line in lines:
        print(f"  {line}")
    if not lines:
        print("  （还没有日志：这张卡没跑过 run，或 loop.log 被清了）")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description="Aurora crossing controlled engineering loop")
    parser.add_argument("--repo", default=".", help="repository root")
    parser.add_argument("--json", action="store_true",
                        help="机器可读输出（给脚本/CI 用）；默认是人读摘要")
    parser.add_argument("--quiet", action="store_true",
                        help="关掉实时航海日志（默认打到 stderr，每行一条；--json 时自动关）")
    parser.add_argument("--log-stdout", action="store_true",
                        help="航海日志同时打到 stdout（GUI harness／只收 stdout 的会话用；**1.26.2 起默认就是开的**，"
                             "这条只为兼容旧脚本；关它用 --no-log-stdout 或 AURORA_LOG_STDOUT=0。--json 时无效）")
    parser.add_argument("--no-log-stdout", action="store_true",
                        help="只打 stderr、不镜像到 stdout（要拿 stdout 单独 grep／管道时用）")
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
    status_parser.add_argument("--stale-days", type=float, default=7,
                               help="ready_to_commit／stuck 超过多少天就给「陈旧」提示（默认 7，0 关掉）")
    status_parser.add_argument("--portable", action="store_true",
                               help="只查可移植性：卡里有没有绝对路径（换机器／换 agent 前跑一次）")
    status_parser.add_argument("--voice", choices=["nautical", "plain"], default=None,
                               help="摘要下面的语气块：nautical（默认，航海日志）／plain（关掉）")
    status_parser.add_argument("--plain", dest="voice_plain", action="store_true",
                               help="等价于 --voice plain")
    logs_parser = sub.add_parser("logs", help="看一张卡的航海日志尾巴（GUI harness 里 run 是黑盒，用它轮询）")
    logs_parser.add_argument("--task", required=True)
    logs_parser.add_argument("--tail", type=int, default=30, help="最后多少行（默认 30）")
    logs_parser.add_argument("--since", default=None,
                             help="只给这一行之后的（传 loop.log 里已看过的最后一条时间戳前缀，如 2026-11-26T01:4）")
    logs_parser.add_argument("--json", dest="json_sub", action="store_true",
                             help="连 state／stage 一起吐 JSON（给轮询脚本用）")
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
    run_parser.add_argument("--no-view", action="store_true",
                            help="本次不自动打开只读航海日志 GUI（等价于 AURORA_VIEW=0）")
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
    sources_parser = sub.add_parser("sources", help="看／记来源游标（读到哪，不是跑到哪）")
    sources_parser.add_argument("--task", required=True)
    sources_parser.add_argument("--ok", default=None, metavar="NAME=CURSOR",
                                help="推进某个来源的游标（同时清掉 last_fail）")
    sources_parser.add_argument("--fail", dest="fail_name", default=None, metavar="NAME",
                                help="标某个来源这一轮读不到（⛔ 游标不动）")
    sources_parser.add_argument("--json", dest="json_sub", action="store_true")
    deliver_parser = sub.add_parser("deliver", help="记一条投递结果（confirmed／maybe／not_sent）")
    deliver_parser.add_argument("--task", required=True)
    deliver_parser.add_argument("--status", required=True, choices=list(DELIVERY_STATUSES))
    deliver_parser.add_argument("--key", required=True, help="幂等键（标题／消息号／文件名）")
    deliver_parser.add_argument("--note", default=None)
    deliver_parser.add_argument("--json", dest="json_sub", action="store_true")
    atmos_parser = sub.add_parser("atmosphere", help="日志纸：看开放式提示词／写一句彩蛋／撤一句")
    atmos_parser.add_argument("--task", required=True)
    atmos_parser.add_argument("--lang", choices=["zh", "en"], default="zh",
                              help="zh＝中文（默认）；en＝英文，地名走威妥玛式（Wenchow／Chekiang）")
    atmos_parser.add_argument("--slot", choices=["flavor", "anomaly", "place", "star", "light"],
                              default="flavor",
                              help="flavor＝风物（默认）；anomaly＝异象；place＝船位地名；star＝星位；light＝天光"
                                   "（⛔ 呼号是真值，不可写）")
    atmos_parser.add_argument("--set", dest="set_text", default=None, help="写入的那一句（会过校验）")
    atmos_parser.add_argument("--clear", action="store_true", help="撤掉本卡这一槽的现场写作，回落固定池")
    atmos_parser.add_argument("--print-prompt", dest="prompt_only", action="store_true",
                              help="只打印提示词")
    atmos_parser.add_argument("--json", dest="json_sub", action="store_true")
    crew_parser = sub.add_parser("crew", help="船员：选角／看配置／探活（角色偏好存在 .aurora/crew.json）")
    crew_parser.add_argument("action", nargs="?", default="show",
                             choices=["show", "assign", "probe", "reset", "models"],
                             help="show＝看配置（默认）；assign＝选角；probe＝探活；reset＝清空重选")
    crew_parser.add_argument("--sailor", default=None, help="水手：首轮实现命令")
    crew_parser.add_argument("--fix", dest="sailor_fix", default=None, help="水手：失败后修复命令")
    crew_parser.add_argument("--captain", default=None, help="船长：唯一有通过权的评审命令")
    crew_parser.add_argument("--mate", default=None, help="大副：分歧时第二眼（无通过权）")
    crew_parser.add_argument("--second-mate", dest="second_mate", default=None, help="二副（无通过权）")
    crew_parser.add_argument("--sailor-model", dest="sailor_model", default=None,
                             help='水手模型二元组，JSON：{"provider":"...","model":"..."}')
    crew_parser.add_argument("--captain-model", dest="captain_model", default=None,
                             help='船长模型二元组，JSON')
    # 2026-11-25 补：大副/二副也要能声明模型，否则深度探活对它们只能验到可执行文件，
    # 又回到「perch 在就算活」的假阳性（本地AI通道 45 号档）。
    crew_parser.add_argument("--mate-model", dest="mate_model", default=None,
                             help='大副模型二元组，JSON')
    crew_parser.add_argument("--second-mate-model", dest="second_mate_model", default=None,
                             help='二副模型二元组，JSON')
    # 随口说一句（2026-11-25 加）：用户不必记 provider/model 全名，也不必拼命令。
    # 例：`aurora crew assign --say "船长用 gemini" --say "大副随便"`。
    # 解析器（crew_resolve）把「称呼」翻成候选，真落档仍靠探活回执——⛔ 不靠名字猜。
    crew_parser.add_argument("--say", dest="say", action="append", default=None,
                             help='随口说：如 "船长用 gemini"、"大副随便"、"水手 deepseek flash"（可多次）')
    crew_parser.add_argument("--dry-run", dest="crew_dry_run", action="store_true",
                             help="只把「我读成了什么」摆出来，不落盘、不探活")
    crew_parser.add_argument("--role", default=None,
                             help="crew models 用：按哪个角色给推荐（sailor／captain／mate／second_mate）")
    crew_parser.add_argument("--json", dest="json_sub", action="store_true")
    forks_parser = sub.add_parser("forks", help="有限二叉树：口径未定时两臂都做，默认臂继续，最后整棵树交给用户挑")
    forks_parser.add_argument("action", nargs="?", default="status",
                              choices=["plan", "split", "set", "list", "status", "choose", "close",
                                       "advise", "predict", "audit"],
                              help="plan 开树／split 分叉／set 记一臂结果／status 看树／choose 定臂／close 收束")
    forks_parser.add_argument("--task", default=None, help="这张卡")
    forks_parser.add_argument("--slug", default=None, help="树的短名（plan 用，如 comment-wording）")
    forks_parser.add_argument("--fork", dest="fork_id", default=None, help="树 id（缺省＝唯一那棵）")
    forks_parser.add_argument("--question", default=None, help="要拍的口径问题（plan 用）")
    forks_parser.add_argument("--node", default=None, help="节点 id（split／set 用；根是 R）")
    forks_parser.add_argument("--a", default=None, help="第一臂的名字")
    forks_parser.add_argument("--b", default=None, help="第二臂的名字")
    forks_parser.add_argument("--state", default="gates_pass",
                              help="一臂结果：gates_pass／gates_warn／gates_fail／infeasible／pending")
    forks_parser.add_argument("--note", default="", help="一句话记这臂卡在哪／好在哪")
    forks_parser.add_argument("--cost", type=float, default=0.0, help="这臂花了多少（平台计数）")
    forks_parser.add_argument("--attempts", type=int, default=None, help="这臂试了几轮（默认记满）")
    forks_parser.add_argument("--arm", default=None, help="choose：定哪一臂（不给＝挑默认臂）")
    forks_parser.add_argument("--reason", default="", help="理由（改判决必填）")
    forks_parser.add_argument("--redo", action="store_true", help="改判（须带 --reason，⛔ 不静默覆盖）")
    forks_parser.add_argument("--ta", default="", help="第一臂的标签，逗号分隔（如 贴口径,最小改动）")
    forks_parser.add_argument("--tb", default="", help="第二臂的标签")
    forks_parser.add_argument("--p", type=float, default=None, help="advise：单臂选错的概率（缺省取历史改判率）")
    forks_parser.add_argument("--cost-arm", type=float, default=1.0, help="advise：单臂成本（同一单位）")
    forks_parser.add_argument("--rework", type=float, default=None,
                              help="advise：选错后返工＝几倍单臂成本；不给＝按 2.0 假定，输出会标明「假定」而非实测")
    forks_parser.add_argument("--book", type=float, default=0.15, help="advise：分叉簿记成本（倍单臂）")
    forks_parser.add_argument("--budget", type=float, default=None, help="advise：这次能花的预算")
    forks_parser.add_argument("--caught", dest="caught", action="store_true",
                              help="advise：这个错能被闸当场抓住（返工便宜，通常不值得分）")
    forks_parser.add_argument("--json", dest="json_sub", action="store_true")
    approve_parser = sub.add_parser("approve", help="批一次动作（一次性凭证，不改卡）")
    approve_parser.add_argument("--task", required=True)
    approve_parser.add_argument("--command", dest="action", required=True,
                                help="要批的完整命令（一字之差就是另一件事）")
    approve_parser.add_argument("--paths", default="", help="涉及的路径，逗号分隔")
    approve_parser.add_argument("--ttl", type=int, default=900, help="凭证有效秒数（默认 900）")
    sub.add_parser("selftest")
    return parser


# 透传入口（2026-11-23 加）：setup / meter 的参数空间原样交给子脚本。
# ⛔ 不塞进上面的解析器——argparse 的 REMAINDER 在子命令后遇选项会吞参数，
#    而且自己的 flag 一旦重名，就会把子脚本的语义搅乱（「取值走命名参数」那课）。
PASSTHROUGH = {"setup": "setup.py", "meter": "aurora_meter.py",
               "verify-lite": "check_lite.py", "verify-skill": "check_skill.py"}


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


def cmd_forks(repo: Path, args) -> int:
    """有限二叉树的命令行。⛔ 本层不做「该不该分」的判断——那在卡里、在 references/forks.md。"""
    import forks as fork_mod

    task = args.task
    if not task:
        print("缺 --task：分叉树挂在卡上，不挂在会话上", file=sys.stderr)
        return 3
    action = args.action or "status"
    try:
        directory = task_dir(repo, task)
        if action == "plan":
            if not args.question:
                print("缺 --question：树根必须是那句要拍的话", file=sys.stderr)
                return 3
            slug = args.slug or "fork"
            path, fork = fork_mod.plan(repo, task, slug, args.question)
            _fork_log(directory, f"开分叉 {slug}：{args.question}")
            print(fork_mod.render_tree(fork))
            print(f"  下一步：`aurora forks split --task {task} --fork {slug} --node R --a \"…\" --b \"…\"`")
            return 0
        if action == "split":
            fid = _fork_id(repo, task, args.fork_id)
            path, fork = fork_mod.split(repo, task, fid, args.node or "R", args.a, args.b,
                                       tags_a=args.ta, tags_b=args.tb)
            _fork_log(directory, f"分叉 {fid} · {args.node or 'R'} → {args.a} ／ {args.b}")
            print(fork_mod.render_tree(fork))
            return 0
        if action == "set":
            fid = _fork_id(repo, task, args.fork_id)
            path, fork = fork_mod.set_leaf(repo, task, fid, args.node, args.state,
                                           args.note, args.cost, args.attempts)
            _fork_log(directory, f"分叉 {fid} · {args.node} 记结果 {args.state}"
                                  f"（{args.note or '无备注'}）")
            print(fork_mod.render_tree(fork))
            return 0
        if action == "list":
            rows = fork_mod.summary(repo, task)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
                return 0
            if not rows:
                print("这张卡还没有分叉树")
                return 0
            for row in rows:
                print(f"{row['fork']}　{row['question']}　→ "
                      + ("已定 " + row["decision"] + f"（{row['decided_by']}）" if row["decision"] else "未定")
                      + f"　叶 {len(row['leaves'])}")
            return 0
        if action == "status":
            if args.json:
                print(json.dumps(fork_mod.summary(repo, task), ensure_ascii=False, indent=2))
                return 0
            paths = fork_mod.list_forks(repo, task)
            if not paths:
                print("这张卡还没有分叉树")
                return 0
            for path in paths:
                fid = path.stem
                _, fork = fork_mod.load(repo, task, fid)
                print(fork_mod.render_tree(fork))
            return 0
        if action == "choose":
            fid = _fork_id(repo, task, args.fork_id)
            path, fork = fork_mod.choose(repo, task, fid, args.arm,
                                         by="user" if args.arm else "crew-default",
                                         reason=args.reason, redo=args.redo)
            d = fork["decision"]
            _fork_log(directory, f"分叉 {fid} 定臂 {d['arm']}（{d['by']}）")
            print(fork_mod.render_tree(fork))
            return 0
        if action == "close":
            fid = _fork_id(repo, task, args.fork_id)
            fork, block = fork_mod.close(repo, task, fid, args.reason)
            _fork_log(directory, f"分叉 {fid} 收束，默认臂 {fork['decision']['arm']}，待用户复核")
            print(block)
            return 0
        if action == "advise":
            silent = not args.caught
            verdict, block = fork_mod.advise(repo, p=args.p, cost_arm=args.cost_arm,
                                             rework=args.rework, book=args.book,
                                             silent=silent, budget=args.budget)
            if args.json:
                print(json.dumps({"verdict": verdict, "silent": silent}, ensure_ascii=False))
            else:
                print(block)
            _fork_log(directory, f"费效比判定：{verdict}（{'静默错' if silent else '闸能抓住'}）")
            return 0
        if action == "predict":
            fid = _fork_id(repo, task, args.fork_id)
            _, fork = fork_mod.load(repo, task, fid)
            arm, why = fork_mod.predict(fork, fork_mod.prior_scores(repo))
            print(why if arm else why)
            return 0 if arm else 1
        if action == "audit":
            print(json.dumps(fork_mod.audit(repo), ensure_ascii=False, indent=2))
            return 0
        print(f"未知子动作：{action}", file=sys.stderr)
        return 3
    except fork_mod.ForkError as exc:
        print(exc.render(), file=sys.stderr)
        return 3


def _fork_id(repo, task, given):
    import forks as fork_mod
    if given:
        return given
    paths = fork_mod.list_forks(repo, task)
    if not paths:
        raise fork_mod.ForkError("这张卡还没有分叉树",
                                 fix=f"先 `aurora forks plan --task {task} --slug <短名> --question \"…\"`")
    if len(paths) > 1:
        raise fork_mod.ForkError("这张卡挂着不止一棵树，必须 --fork 指明",
                                 fix="现存的树：" + "、".join(p.stem for p in paths))
    return paths[0].stem


def _fork_log(directory, message):
    """航海日志里留一行。⛔ 分叉不留痕＝事后说不清「当时为什么走这条」。"""
    try:
        log(directory, message)
    except OSError:
        pass


def cmd_crew(repo: Path, args) -> int:
    """船员子命令：show / assign / probe / reset。

    ⛔ 本命令不裁决、不动 state。它只回答「谁在船上、还活着吗」。
    """
    action = getattr(args, "action", "show") or "show"
    as_json = bool(getattr(args, "json", False))

    if action == "reset":
        cfg = crew.crew_path(repo)
        if cfg.exists():
            cfg.unlink()
            print(f"已清空船员配置 {cfg}（下次 run 会要求重新选角）")
        else:
            print("本来就没有船员配置")
        return 0

    if action == "models":
        # 看「手上有什么、能填什么」（2026-11-25 加）。
        # ⛔ 只给候选，不判可用——真落档要 crew probe 跑一次回执。
        import crew_harness
        role = getattr(args, "role", None) or "captain"
        if as_json:
            h = crew_harness.current_harness()
            rec = crew_harness.recommend(role, h)
            print(json.dumps({
                "harness": h,
                "installed": crew_harness.detect_harnesses(),
                "tiers": rec.get("tiers"),
                "models": rec.get("models"),
                "suggested": crew_harness.suggest_for_role(role, rec.get("models") or []),
                "note": rec.get("note"),
            }, ensure_ascii=False, indent=2))
            return 0
        print(crew_harness.describe(role))
        return 0

    if action == "probe":
        state = crew.load(repo)
        result = crew.probe(state)
        if as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(crew.describe(state))
            for role, res in (result.get("roles") or {}).items():
                mark = "✓" if res.get("ok") else "✗"
                line = f"  {mark} {role}: {res.get('exe') or res.get('reason', '?')}"
                # 深度探活时把落档模型打出来——这才是「点名成功」的证据，
                # ⛔ 只打 exe 等于又回到「可执行文件在就算活」的假阳性。
                m = res.get("model") or {}
                if m.get("ok"):
                    line += f"  [{m.get('provider')}/{m.get('model')}]"
                elif m:
                    line += f"  [{m.get('reason', '模型探活失败')}]"
                print(line)
            print(("✓ 全员可用" if result.get("ok") else "✗ 有角色不可用，需重新选角"))
        return 0 if result.get("ok") else 1

    if action == "assign":
        state = crew.load(repo) or json.loads(json.dumps(crew.CREW_SCHEMA))
        # 两个解析器在 assign 全程都要用（--say 分支与交互分支），⛔ 别在分支里 import。
        import crew_resolve as crew_resolve_mod
        import crew_harness
        # ── 随口说（2026-11-25 加）────────────────────────────────────────
        # 用户说「船长用 gemini」「大副随便」时，不必记 provider/model 全名。
        # 解析器只把「称呼」翻成候选；真落档靠探活回执（本地AI通道 38／45 号档：
        # 在册≠可调、旧 id 漂移、静默回退——三条都要求「真跑一次才认」）。
        said = getattr(args, "say", None) or []
        if said:
            resolved = []
            for line in said:
                r = crew_resolve_mod.resolve(line)
                if r.get("hint"):
                    print(f"⚠️ {r['hint']}", file=sys.stderr)
                if not r.get("ok"):
                    print(f"✗ 读不懂「{line}」：{r.get('reason')}", file=sys.stderr)
                    return 2
                role = r["role"]
                if r.get("any"):
                    # 「随便」：按角色给默认候选，逐个探活，第一个真落档的胜出
                    picks = crew_resolve_mod.candidates_for_any(role)
                    resolved.append((role, picks, line))
                else:
                    resolved.append((role, [r["model"]], line))

            # 先把理解摆出来（--dry-run 就停在这）
            print("我读成了这样：")
            for role, picks, line in resolved:
                names = " / ".join(f"{p['provider']}/{p['model']}" for p in picks)
                tag = "（你说随便，我按角色挑）" if len(picks) > 1 else ""
                print(f"  {role:12} ← 「{line}」 → {names} {tag}")
            if getattr(args, "crew_dry_run", False):
                print("\n（--dry-run：没落盘、没探活。去掉 --dry-run 才真配。）")
                return 0

            # 真配：逐个探活，第一个落档的胜出
            for role, picks, line in resolved:
                chosen = None
                for cand in picks:
                    cmd = crew_resolve_mod.build_command(role, cand["provider"], cand["model"])
                    probe = crew.probe_model(cmd, {"provider": cand["provider"],
                                                   "model": cand["model"]})
                    if probe.get("ok"):
                        chosen = (cand, cmd, probe)
                        break
                    print(f"  · {role} 试 {cand['provider']}/{cand['model']}："
                          f"{probe.get('reason', '不可用')[:80]}", file=sys.stderr)
                if chosen is None:
                    print(f"✗ {role}：候选全不可用，这条角色没配上", file=sys.stderr)
                    return 1
                cand, cmd, probe = chosen
                state.setdefault(role, {})["command"] = cmd
                state.setdefault(role, {})["model"] = {"provider": cand["provider"],
                                                       "model": cand["model"]}
                print(f"✓ {role} → {cand['provider']}/{cand['model']}"
                      f"（探活落档已核）")
        # 命名参数优先；没给的保留原值（⛔ 不静默清空）
        given = {
            "sailor": args.sailor,
            "sailor_fix": args.sailor_fix,
            "captain": args.captain,
            "mate": args.mate,
            "second_mate": args.second_mate,
        }
        # --say 已经配过的角色，不再进交互问话
        said_roles = {role for role, _p, _l in (resolved if said else [])}
        interactive = (sys.stdin.isatty() and not any(v for v in given.values())
                       and not said_roles)
        if interactive:
            # 先报「你手上有什么」（2026-11-25 加）：用户多半只装了一个 harness，
            # 他说的模型名是那个 harness 里的。⛔ 别让他背一张全宇宙的表。
            import crew_harness
            print(crew_harness.describe("captain"))
            print()
            print("选角：只逼两个必填（水手、船长）。其余回车＝不要。")
            print("模型那一栏：填编号、填名字、说「随便」，或者直接回车＝你自己拼命令。")
            print("⛔ 别填恒 0 的命令（echo ok / python3 -c \"pass\"）——那会让整道闸变装饰。\n")

            rec = crew_harness.recommend("captain")
            picks_for = {r: crew_harness.suggest_for_role(r, rec.get("models") or [])
                         for r in ("sailor", "captain", "mate", "second_mate")}

            prompts = [
                ("sailor", "Q1 水手：首轮实现命令？（或模型名／编号）", False),
                ("sailor_fix", "Q1b 水手：上一轮没过时怎么修？（回车＝不修，只跑一次）", True),
                ("captain", "Q2 船长：唯一有通过权的评审命令？（或模型名／编号）", False),
                ("mate", "Q3 大副：分歧时第二眼？（无通过权，回车＝不要）", True),
                ("second_mate", "Q4 二副：第三个意见？（无通过权，回车＝不要）", True),
            ]
            for key, question, optional in prompts:
                role_key = "sailor" if key == "sailor_fix" else key
                picks = picks_for.get(role_key) or []
                if picks:
                    print(f"  {role_key} 推荐：" + "  ".join(
                        f"[{i+1}] {n}" for i, n in enumerate(picks)))
                suffix = "（回车＝不要）" if optional else "（必填）"
                while True:
                    try:
                        ans = input(f"  {question} {suffix} ").strip()
                    except EOFError:
                        ans = ""
                    if not ans and optional:
                        given[key] = None
                        break
                    if not ans:
                        print("    这一项必填，不能空着。")
                        continue
                    # 编号 → 换成模型名（⛔ 清单外的名字原样收，探活会核）
                    if ans.isdigit():
                        idx = int(ans) - 1
                        if 0 <= idx < len(picks):
                            ans = picks[idx]
                        else:
                            print("    编号超范围，当作没填。")
                            continue
                    # 「随便」→ 按角色挑第一个候选
                    if crew_resolve_mod.wants_any(ans):
                        ans = crew_resolve_mod.candidates_for_any(role_key)[0]["model"]
                    # 只写了模型名（不是完整命令）→ 拼成命令
                    if " " not in ans and "perch" not in ans:
                        ans = crew_resolve_mod.build_command(role_key, "", ans)
                    given[key] = ans
                    break
        # 落盘
        for key in ("sailor", "captain", "mate", "second_mate"):
            if given.get(key):
                state.setdefault(key, {})["command"] = given[key]
        if given.get("sailor_fix"):
            state.setdefault("sailor", {})["fix_command"] = given["sailor_fix"]
        # 模型二元组（可选，JSON）——四个角色都收
        for key, raw in (("sailor", args.sailor_model), ("captain", args.captain_model),
                         ("mate", getattr(args, "mate_model", None)),
                         ("second_mate", getattr(args, "second_mate_model", None))):
            if raw:
                try:
                    state.setdefault(key, {})["model"] = json.loads(raw)
                except Exception as e:
                    print(f"⚠️ {key} 的模型二元组不是合法 JSON，已忽略：{e}", file=sys.stderr)
        state["probed_at"] = utc_now()
        probe_res = crew.probe(state)
        state["probe_ok"] = probe_res.get("ok")

        miss = crew.missing_roles(state)
        if miss:
            print(f"✗ 还缺必填角色：{', '.join(miss)}——配置已存，但 run 会被拦", file=sys.stderr)
            crew.save(repo, state)
            return 1
        path = crew.save(repo, state)
        if as_json:
            print(json.dumps({"ok": True, "path": str(path), "crew": state,
                              "probe": probe_res}, ensure_ascii=False, indent=2))
        else:
            print(f"✓ 船员已定，写入 {path}")
            print(crew.describe(state))
            for role, res in (probe_res.get("roles") or {}).items():
                mark = "✓" if res.get("ok") else "✗"
                print(f"  {mark} {role}: {res.get('exe') or res.get('reason', '?')}")
            if not probe_res.get("ok"):
                print("⚠️ 有角色探活失败——run 前请先修好，否则会被拦", file=sys.stderr)
        return 0

    # show
    state = crew.load(repo)
    # show 只做浅探活（查可执行文件）：深度探活要真跑模型，几十秒，看配置时不该付这个钱。
    # 深度探活在 run 前的船员闸与 crew probe 里做。
    probe_res = crew.probe(state, deep=False)
    if as_json:
        print(json.dumps({"crew": state, "probe": probe_res,
                          "missing": crew.missing_roles(state)},
                         ensure_ascii=False, indent=2))
    else:
        print(crew.describe(state))
        miss = crew.missing_roles(state)
        if miss:
            print(f"  缺必填角色：{', '.join(miss)}")
            print("  下一步：aurora crew assign")
        for role, res in (probe_res.get("roles") or {}).items():
            mark = "✓" if res.get("ok") else "✗"
            print(f"  {mark} {role}: {res.get('exe') or res.get('reason', '?')}")
    return 0


def main():
    # 透传要在解析器之前：否则形如 `aurora.py setup --yes` 会先被主讲机解析器判成未知参数。
    early = maybe_passthrough(Path("."))
    if early is not None:
        return early
    args = build_parser().parse_args()
    # 全局 --json 与子命令 --json 用不同 dest，避免 argparse 同名覆盖；这里合并成一个事实。
    args.json = bool(getattr(args, "json", False) or getattr(args, "json_sub", False))
    # 实时航海日志：默认开（打到 stderr）。--json 时关掉——stdout 要留给机器读的 JSON，
    # 日志混进 stderr 会污染 CI 的日志采集；--quiet 显式关。
    # 1.26.2（用户令 2026-11-26）：镜像默认开——GUI harness 里 stderr 被吞，默认关等于默认看不见。
    # 关法三条：--no-log-stdout ／ AURORA_LOG_STDOUT=0 ／ --quiet；--json 时无条件关（stdout 留给机器）。
    mirror = (not getattr(args, "no_log_stdout", False)) \
        and os.environ.get("AURORA_LOG_STDOUT", "").strip() not in ("0", "false", "off")
    set_echo(not args.json and not getattr(args, "quiet", False),
             mirror_stdout=(not args.json) and mirror)
    repo = Path(args.repo).resolve()
    if args.command == "forks":
        return cmd_forks(repo, args)
    if args.command == "crew":
        return cmd_crew(repo, args)
    if args.command == "approve":
        directory = repo / ".aurora" / "tasks" / args.task
        paths = [x for x in args.paths.split(",") if x]
        record = executor_layer.issue_approval(directory, args.action, paths,
                                               attempt=_attempt_no(directory), ttl_s=args.ttl)
        print("approved once: %s" % record["fingerprint"])
        print("expires: %s" % record["expires_at"])
        return 0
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
            voice = "plain" if getattr(args, "voice_plain", False) else getattr(args, "voice", None)
            if not args.task:
                return status_all(repo, as_json=getattr(args, "json", False),
                                  stale_days=getattr(args, "stale_days", 7),
                                  portable=getattr(args, "portable", False), voice=voice)
            return status(repo, args.task, as_json=getattr(args, "json", False), voice=voice)
        if args.command == "reply":
            path, payload = write_reply(repo, args.task, args.text, args.sender)
            print(f"reply written: {path}")
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.command == "logs":
            return cmd_logs(repo, args.task, tail=args.tail, since=args.since,
                            as_json=getattr(args, "json", False))
        if args.command == "run":
            # 默认打开只读 GUI；它是显示层，启动失败只能警告，⛔ 不能阻断或改变 run 裁决。
            if not getattr(args, "no_view", False):
                try:
                    from aurora_view import ensure_view
                    ensure_view(repo, args.task)
                except Exception as exc:
                    print(f"航海日志 GUI 未启动（不影响本次 run）：{exc}", file=sys.stderr, flush=True)
            return run_task(repo, args.task, args.cost, resume=getattr(args, "resume", False),
                            rework=getattr(args, "rework", False),
                            as_json=getattr(args, "json", False))
        if args.command == "sources":
            return sources_cli(repo, args.task, advance=args.ok, fail_name=args.fail_name,
                               as_json=getattr(args, "json", False))
        if args.command == "atmosphere":
            return atmosphere_cli(repo, args.task, slot=args.slot, set_text=args.set_text,
                                  clear=args.clear, as_json=getattr(args, "json", False),
                                  prompt_only=getattr(args, "prompt_only", False),
                                  lang=getattr(args, "lang", "zh"))
        if args.command == "deliver":
            return deliver_cli(repo, args.task, args.status, args.key, note=args.note,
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
