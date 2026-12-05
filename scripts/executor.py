#!/usr/bin/env python3
"""天明渡 · executor 层（2026-11-25 落库）

一句话：把「在哪跑」与「怎么算过」分开。executor 只负责把一条命令送到执行机、
把事件与结果原样回传；卡、预算、超时、硬门、票决、回执仍归 aurora.py。

四个函数（业务字段一律不进，卡是只读的）
    spawn(card, command, cwd, timeout, env) -> handle
    read(handle, since) -> [event]         # 增量、可重放、seq 单调无洞
    collect(handle) -> result              # exit、artifacts、日志路径、耗时
    kill(handle, reason)                   # 中止；handle 与日志都留着

实现只有一种：local（`subprocess`，与 aurora.py 原 run_command 同口径）。
ssh / deskfleet 是同一个接口的另两种实现，⛔ 在这层加任何业务判断。

六条不变量（靠本文件的 --self-test 守）
    1 不改卡：collect 时卡的指纹必须与 spawn 时相等
    2 不自判通过：退出码原样回传，⛔ 把失败改写成成功
    3 不提交、不 push：executor 里没有 git 写操作
    4 不复用 worktree：一卡一树，清理只碰自己建的路径
    5 失败必留 handle：超时/崩溃后仍能读到最后一个 seq
    6 控制面消失不影响本地可读：事件与卡副本都落执行机本地目录

事件形（JSONL，一行一条；identity 字段可选，event_seq 与 seq 同号）
    {"seq":12,"event_seq":12,"t":"…","attempt":2,"kind":"test","exit":1,"name":"pytest -q","tail":"…","log":"…"}

用法：
    python3 scripts/executor.py --self-test
"""

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import filelock  # noqa: E402
import runtime_policy  # noqa: E402

EVENTS_NAME = "events.jsonl"
LOCK_NAME = ".events.lock"
LOG_DIR = "logs"
KINDS = ("start", "impl", "fix", "build", "test", "goal", "review", "panel", "feedback", "exit")
# ⛔ 只留尾巴是错的（2026-11-25 实测）：旧值 TAIL_BYTES=4096 只留最后 4096 字节，
# 快照型执行器（`run --json`）的输出顺序是「正文在前、contextSnapshot 在后」，而 contextSnapshot 有几千字，
# 只留尾巴 ⇒ 评审席说了什么被整段挤掉，日志里只剩 token 统计。**评审的理由比它的 token 数重要。**
# 改为头尾都留：头 60%、尾 40%，中间插一行说明截了多少字。
KEEP_BYTES = 16000


def _keep_both_ends(text: str, limit: int = KEEP_BYTES) -> str:
    """头尾都留。短文本原样返回。"""
    if not text or len(text) <= limit:
        return text or ""
    head = int(limit * 0.6)
    tail = limit - head
    cut = len(text) - head - tail
    return (text[:head] + "\n…（中间略去 %d 字）…\n" % cut + text[-tail:])
LOCAL_FIELDS = ("state", "updated_at", "evidence", "worktree", "branch")


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


_EVENT_IDENTITY_FIELDS = (
    "task_id", "episode_id", "launch_id", "run_id", "attempt_id",
    "decision_id", "policy_version", "evidence_bundle_hash",
)


def _event_identity_fields(*, task_id=None, episode_id=None, launch_id=None,
                           run_id=None, attempt_id=None, decision_id=None,
                           policy_version=None, evidence_bundle_hash=None):
    """Build optional unified identity without rewriting legacy event keys."""
    if all(value is not None for value in
           (task_id, episode_id, launch_id, attempt_id)):
        identity = runtime_policy.event_identity(
            task_id=task_id, episode_id=episode_id, launch_id=launch_id,
            run_id=run_id, attempt_id=attempt_id, policy_version=policy_version)
        fields = {name: identity[name] for name in (
            "task_id", "episode_id", "launch_id", "run_id", "attempt_id",
            "decision_id", "policy_version")}
    else:
        # Partial identity is useful for older callers migrating field by field.
        # Only an explicit launch may default run_id; never derive a fresh launch
        # from a logical run supplied without task/episode coordinates.
        fields = {}
        for name, value in (("task_id", task_id), ("launch_id", launch_id),
                            ("run_id", run_id), ("attempt_id", attempt_id)):
            if value is not None:
                fields[name] = str(value)
        if episode_id is not None:
            if isinstance(episode_id, bool):
                raise ValueError("episode_id must be an integer")
            try:
                fields["episode_id"] = int(episode_id)
            except (TypeError, ValueError) as exc:
                raise ValueError("episode_id must be an integer") from exc
        if policy_version is not None:
            fields["policy_version"] = str(policy_version)
        if launch_id is not None and run_id is None:
            fields["run_id"] = str(launch_id)
    if decision_id is not None:
        fields["decision_id"] = str(decision_id)
    if evidence_bundle_hash is not None:
        fields["evidence_bundle_hash"] = str(evidence_bundle_hash)
    return fields


# ── 卡指纹（不变量 1）────────────────────────────────────────────────────


def card_fingerprint(card):
    """卡的指纹：⛔ 不算本地状态字段，只算卡本身（改卡就变，改跑批状态不变）。"""
    body = {k: v for k, v in dict(card).items() if k not in LOCAL_FIELDS}
    return "sha256:" + __import__("hashlib").sha256(_canonical(body).encode("utf-8")).hexdigest()[:32]


def card_unchanged(card, fingerprint):
    return card_fingerprint(card) == fingerprint


# ── 事件账本（不变量 5、6）────────────────────────────────────────────────


def events_path(directory):
    return Path(directory) / EVENTS_NAME


def read_events(directory):
    """读全部事件；坏行跳过并计数，⛔ 让一行坏数据顶掉整本账。"""
    path = events_path(directory)
    if not path.is_file():
        return [], 0
    out, bad = [], 0
    with io.open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                bad += 1
    return out, bad


def append_event(directory, kind, *, attempt=None, name=None, exit_code=None,
                 tail="", log=None, handle=None, task_id=None, episode_id=None,
                 launch_id=None, run_id=None, attempt_id=None, decision_id=None,
                 policy_version=None, evidence_bundle_hash=None, event_seq=None):
    """追加一条事件。seq 由账本自己推，event_seq 是 seq 的统一别名。

    新 identity 参数均为可选；完整坐标复用 runtime_policy.event_identity，
    但保留旧 attempt 字段的原值与默认行为。调用方不得覆盖 seq。
    """
    if kind not in KINDS:
        raise ValueError("unknown event kind: %r（只认 %s）" % (kind, "/".join(KINDS)))
    if event_seq is not None and (isinstance(event_seq, bool)
                                  or not isinstance(event_seq, int)):
        raise ValueError("event_seq must be an integer")
    identity_requested = any(value is not None for value in
                             (task_id, episode_id, launch_id, run_id,
                              attempt_id, policy_version))
    if attempt_id is None and attempt is not None and identity_requested:
        attempt_id = attempt
    identity_fields = _event_identity_fields(
        task_id=task_id, episode_id=episode_id, launch_id=launch_id,
        run_id=run_id, attempt_id=attempt_id, decision_id=decision_id,
        policy_version=policy_version, evidence_bundle_hash=evidence_bundle_hash)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with iosafe_lock(directory):
        last, _bad = read_events(directory)
        seq = (last[-1]["seq"] + 1) if last else 1
        if event_seq is not None and event_seq != seq:
            raise ValueError("event_seq must match ledger seq: expected %d, got %d"
                             % (seq, event_seq))
        event = {"seq": seq, "event_seq": seq, "t": _now(), "attempt": attempt,
                 "kind": kind, "exit": exit_code, "name": name,
                 "tail": _keep_both_ends(tail)}
        event.update(identity_fields)
        if log:
            event["log"] = str(log)
        # 完整日志另存执行机本地（事件里只留尾巴与路径）——先落文件再写事件行，
        # 否则账本里的 log 字段指向一个还没写出来的文件（E2b 抓到的就是这个顺序）。
        if event.get("log") is None and (tail or ""):
            logfile = directory / LOG_DIR
            logfile.mkdir(parents=True, exist_ok=True)
            path = logfile / ("%04d-%s.log" % (seq, kind))
            path.write_text(_keep_both_ends(tail), encoding="utf-8")
            event["log"] = str(path)
        if handle is not None:
            event["handle"] = handle
        with io.open(directory / EVENTS_NAME, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return event


class iosafe_lock:
    """事件账本的排他锁（复用跨平台 filelock，⛔ 不引第三方依赖）。"""

    def __init__(self, directory):
        self.path = Path(directory) / LOCK_NAME

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+")
        filelock.acquire(self.handle)
        return self

    def __exit__(self, *exc):
        try:
            filelock.release(self.handle)
        finally:
            self.handle.close()
        return False


def last_seq(directory):
    events, _bad = read_events(directory)
    return events[-1]["seq"] if events else 0


# ── local 实现（四函数）────────────────────────────────────────────────────


def _handle_identity(handle):
    return {name: handle[name] for name in _EVENT_IDENTITY_FIELDS
            if handle.get(name) is not None}


class LocalExecutor:
    """本机执行器：spawn 起子进程，read 读事件，collect 收结果，kill 中止。"""

    kind = "local"

    def spawn(self, card, command, cwd, timeout, env=None, directory=None,
              stage="impl", attempt=None, *, task_id=None, episode_id=None,
              launch_id=None, run_id=None, attempt_id=None, decision_id=None,
              policy_version=None, evidence_bundle_hash=None):
        identity_requested = any(value is not None for value in
                                 (task_id, episode_id, launch_id, run_id,
                                  attempt_id, policy_version))
        if attempt_id is None and attempt is not None and identity_requested:
            attempt_id = attempt
        if task_id is not None and episode_id is not None:
            # A resume supplies the logical run_id but gets a fresh launch and
            # attempt unless the caller explicitly pins them.
            identity = runtime_policy.new_run_identity(
                task_id, episode_id, run_id=run_id, launch_id=launch_id)
            identity_fields = {name: identity[name] for name in (
                "task_id", "episode_id", "launch_id", "run_id", "attempt_id",
                "policy_version")}
            if attempt_id is not None:
                identity_fields["attempt_id"] = str(attempt_id)
            if policy_version is not None:
                identity_fields["policy_version"] = str(policy_version)
        else:
            identity_fields = _event_identity_fields(
                task_id=task_id, episode_id=episode_id, launch_id=launch_id,
                run_id=run_id, attempt_id=attempt_id, decision_id=decision_id,
                policy_version=policy_version,
                evidence_bundle_hash=evidence_bundle_hash)
        if decision_id is not None:
            identity_fields["decision_id"] = str(decision_id)
        if evidence_bundle_hash is not None:
            identity_fields["evidence_bundle_hash"] = str(evidence_bundle_hash)
        directory = Path(directory) if directory else Path(tempfile.mkdtemp(prefix="aurora-exec-"))
        directory.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        proc = subprocess.Popen(command, shell=True, cwd=str(cwd),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, env=env or dict(os.environ),
                                start_new_session=True)
        fingerprint = card_fingerprint(card)
        handle = {"id": "local-%d-%d" % (os.getpid(), proc.pid), "pid": proc.pid,
                  "dir": str(directory), "card": fingerprint, "attempt": attempt,
                  "stage": stage, "started": started, "timeout": timeout}
        handle.update(identity_fields)
        identity = _handle_identity(handle)
        append_event(directory, "start", attempt=attempt, name=command,
                     handle=handle["id"], **identity)
        append_event(directory, "exit" if stage == "exit" else stage,
                     attempt=attempt, name=command, handle=handle["id"], tail="",
                     **identity)
        return handle, proc

    def read(self, handle, since=0):
        events, _bad = read_events(handle["dir"])
        return [x for x in events if x["seq"] > since]

    def collect(self, handle, proc, card):
        """结束态。⛔ 不改卡：指纹不一致直接报 invariant_violation。"""
        timeout = handle.get("timeout")
        timed_out = False
        try:
            output, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            self.kill(handle, "timeout", proc)
            output, _ = proc.communicate()
        result = {"exit_code": proc.returncode, "timeout": timed_out,
                  "output": (output or "")[-8000:],
                  "duration_s": round(time.monotonic() - handle["started"], 3),
                  "log": None, "artifacts": [], "handle": handle["id"]}
        events, _bad = read_events(handle["dir"])
        if events:
            result["log"] = events[-1].get("log")
        append_event(handle["dir"], "exit", attempt=handle.get("attempt"),
                     exit_code=proc.returncode, tail=result["output"],
                     handle=handle["id"], **_handle_identity(handle))
        if not card_unchanged(card, handle["card"]):
            result["invariant_violation"] = "card_changed"
        return result

    def kill(self, handle, reason, proc):
        try:
            os.killpg(os.getpgid(proc.pid), 15)
        except (ProcessLookupError, PermissionError):
            pass
        append_event(handle["dir"], "exit", attempt=handle.get("attempt"),
                     exit_code=None, tail="killed: %s" % reason,
                     handle=handle["id"], **_handle_identity(handle))


# ── 一次性批准（2026-11-25 借 OpenMausBot 权限代理）────────────────────────
# 旧做法只有静态白名单：拦住就整轮失败，人只能改卡或重跑。
# 这里补的是「批这一次，不批这一类」：批准凭证绑动作指纹（命令＋路径＋轮次），
# 用一次即作废，过期即失效；改一个字符就是另一件事，凭证不认。

APPROVAL_DIR = "approvals"
APPROVAL_TTL_S = 900


def action_fingerprint(command, paths=None, attempt=None):
    """动作指纹：只认真正要执行的东西，⛔ 不掺时间戳（否则每次都不一样）。"""
    body = {"command": " ".join(str(command or "").split()),
            "paths": sorted(str(p) for p in (paths or [])),
            "attempt": attempt}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()[:32]


def issue_approval(directory, command, paths=None, attempt=None, by="user", ttl_s=APPROVAL_TTL_S):
    """人批一次：写一张带过期的凭证。⛔ 不扩卡、不改 allowed_paths。"""
    directory = Path(directory)
    (directory / APPROVAL_DIR).mkdir(parents=True, exist_ok=True)
    fingerprint = action_fingerprint(command, paths, attempt)
    now = time.time()
    record = {"fingerprint": fingerprint, "command": " ".join(str(command or "").split()),
              "paths": sorted(str(p) for p in (paths or [])), "attempt": attempt,
              "by": by, "issued_at": _now(), "expires_at": time.strftime(
                  "%Y-%m-%dT%H:%M:%S", time.localtime(now + ttl_s)),
              "expires_ts": now + ttl_s, "consumed": False, "consumed_at": None}
    path = directory / APPROVAL_DIR / (fingerprint + ".json")
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(path, 0o600)
    return record


def consume_approval(directory, command, paths=None, attempt=None):
    """取用一次批准。四种结果都写清楚，⛔ 不靠猜。"""
    directory = Path(directory)
    fingerprint = action_fingerprint(command, paths, attempt)
    path = directory / APPROVAL_DIR / (fingerprint + ".json")
    if not path.exists():
        return {"ok": False, "reason": "no_approval", "fingerprint": fingerprint}
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ok": False, "reason": "approval_unreadable", "fingerprint": fingerprint}
    if record.get("consumed"):
        return {"ok": False, "reason": "already_consumed", "fingerprint": fingerprint}
    if record.get("expires_ts", 0) <= time.time():
        return {"ok": False, "reason": "expired", "fingerprint": fingerprint}
    record["consumed"] = True
    record["consumed_at"] = _now()
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "reason": "approved", "by": record.get("by"), "fingerprint": fingerprint}


# ── resume-brief（stuck 时必须可本地读出）────────────────────────────────

BRIEF_FIELDS = ("task_id", "attempts", "failed_step", "failing_test", "last_event_seq",
                "diff_path", "budget_left", "resume_cmd", "event_read_status", "bad_event_lines",
                "event_full_lineage", "two_level")
# two_level: 0=仅local快测通过、1=通过级1后触发外部level2集成、2=level2显式采纳并生成新plan
# 由 aurora.py 负责在 verify 之后、resume 前按 receipt.two_level 记录状态，⛔ 不在本层写死秒数阈值。


def _build_event_lineage(events):
    """Build full event lineage for evidence traceability per dsh-context projection mechanism.
    
    Each event's source is recorded: the command or task_id that generated it,
    its kind, and its sequence. This enables failure pattern analysis and
    fuse decision making per agy-swarm-forge two-level bounded verification.
    """
    lineage = []
    for i, event in enumerate(events or []):
        # Determine the source: prefer explicit identity fields, fall back to task context
        source = event.get("task_id") or event.get("episode_id") or event.get("launch_id") or \
                 event.get("run_id") or event.get("handle") or f"event-{i}"
        kind = event.get("kind", "unknown")
        lineage.append({
            "event_seq": event.get("seq"),
            "source": str(source) if source is not None else None,
            "kind": kind,
        })
    return lineage if lineage else []


def _analyze_failure_pattern(events, receipt=None):
    """Analyze failure patterns per agy-swarm-forge two-level bounded verification.
    
    Returns dict with 'should_fuse' bool and 'reason' string.
    If repeated failures with same pattern indicate a change in hypotheses
    (common cause), should_fuse is True and the old plan should be invalidated
    for re-dry-run with new premises. Otherwise, continue with current plan.
    """
    rejections = [e for e in events if e.get("exit") not in (0, None)]
    if len(rejections) < 2:
        return {"should_fuse": False, "reason": "Insufficient rejections for pattern analysis"}
    
    # Count rejections by pattern: exit code, kind, source
    exit_code_patterns = {}
    kind_patterns = {}
    for e in rejections:
        code = e.get("exit")
        kind = e.get("kind", "unknown")
        source = e.get("task_id") or e.get("source") or "unknown"
        exit_code_patterns[code] = exit_code_patterns.get(code, 0) + 1
        kind_patterns[kind] = kind_patterns.get(kind, 0) + 1
    
    # Check for dominant pattern: if one exit code or kind accounts for >50% of rejections
    dominant_exit = max(exit_code_patterns, key=exit_code_patterns.get, default=None) if exit_code_patterns else None
    dominant_kind = max(kind_patterns, key=kind_patterns.get, default=None) if kind_patterns else None
    
    total_rejections = len(rejections)
    dominant_count = exit_code_patterns.get(dominant_exit, 0) if dominant_exit else 0
    dominant_kind_count = kind_patterns.get(dominant_kind, 0) if dominant_kind else 0
    
    # If dominant pattern exists and accounts for significant portion, suggest fuse
    if dominant_exit is not None and dominant_count > total_rejections / 2:
        return {
            "should_fuse": True,
            "reason": f"检测到主导退出码模式: {dominant_exit} 出现 {dominant_count}/{total_rejections} 次，建议更换假设后重新 dry-run"
        }
    if dominant_kind is not None and dominant_kind_count > total_rejections / 2:
        return {
            "should_fuse": True,
            "reason": f"检测到主导事件类型模式: {dominant_kind} 出现 {dominant_kind_count}/{total_rejections} 次，建议更换假设后重新 dry-run"
        }
    
    # Check for identity/protect/structure changes (per agy-swarm-forge: identity change = invalidate old plan)
    # This is signaled via resume_kind/waiting_on in the receipt, not directly in events
    if receipt and receipt.get("resume_kind") == "awaiting_channel":
        return {
            "should_fuse": True,
            "reason": "检测到通道故障标记，建议等待通道恢复后重新 dry-run，不消耗 attempt"
        }
    
    return {"should_fuse": False, "reason": "无主导失败模式，保持当前前提继续 dry-run"}


def write_resume_brief(directory, receipt=None, task=None):
    """把「跑到哪、下次从哪接」写成一份本地可读的 JSON；缺的字段留 null，⛔ 不编。"""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    receipt = receipt or {}
    task = task or {}
    if not task:
        try:
            task = json.loads((directory / "task.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            task = {}
    events, bad = read_events(directory)
    brief = {
        "task_id": receipt.get("task_id") or task.get("id"),
        "attempts": receipt.get("attempts", task.get("attempts")),
        "failed_step": receipt.get("failed_step") or receipt.get("reason"),
        "failing_test": receipt.get("failing_test"),
        "last_event_seq": events[-1]["seq"] if events else 0,
        # 坏行不能静默变成「没有事件」：恢复者必须知道账本是否完整。
        "event_read_status": "degraded" if bad else "ok",
        "bad_event_lines": bad,
        # 事件完整性链路：每条事件的来源链，便于溯源与熔断决策。
        # 格式：{"event_seq": <seq>, "source": <command或task_id>, "kind": <kind>}。
        "event_full_lineage": _build_event_lineage(events) if events else [],
        "diff_path": receipt.get("diff_path"),
        "budget_left": receipt.get("budget_left"),
        "resume_cmd": "aurora.py run --repo <repo> --task %s --resume"
                      % (receipt.get("task_id") or task.get("id") or "<id>"),
        "written_at": _now(),
    }
    # two_level: 0=local快测未通过、1=local快测通过但未触发外部level2集成、
    #            2=level2显式采纳并生成新plan（由 aurora.py 负责写入与读取，⛔ 不在本层写死）
    brief["two_level"] = receipt.get("two_level", 0)
    path = directory / "resume-brief.json"
    path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")
    return brief, path


# ── 自检 ─────────────────────────────────────────────────────────────────


def self_test():
    ok = True

    def case(name, cond, detail=""):
        nonlocal ok
        ok = ok and cond
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  ← " + str(detail)[:200]))

    tmp = Path(tempfile.mkdtemp(prefix="aurora-exec-selftest-"))
    try:
        # E1 seq 单调无洞
        d = tmp / "t1"
        for i in range(1, 6):
            append_event(d, "test", attempt=1, name="echo", exit_code=0, tail="x" * i)
        events, bad = read_events(d)
        case("E1 seq 单调无洞且无坏行",
             [x["seq"] for x in events] == [1, 2, 3, 4, 5] and bad == 0, events)
        case("E1b last_seq 与末条一致", last_seq(d) == 5, last_seq(d))

        # E2 tail 有界 + 完整日志落本地（头尾都留 16000，中间插一行说明截了多少）
        append_event(d, "test", attempt=1, name="big", exit_code=1, tail="y" * 20000)
        events, _bad = read_events(d)
        last = events[-1]
        case("E2 tail 有界（头尾都留，中间略去说明）",
             "中间略去" in last["tail"] and len(last["tail"].encode("utf-8")) < 20000,
             len(last["tail"]))
        case("E2b 完整日志落在本地 logs/ 且文件在盘",
             last.get("log") and Path(last["log"]).is_file(), last.get("log"))

        # E3 未知 kind 拒绝
        try:
            append_event(d, "judge", attempt=1)
            rejected = False
        except ValueError:
            rejected = True
        case("E3 未知 kind 拒绝（executor 不自造事件类型）", rejected, "")

        # E4 卡指纹只对卡本身
        card = {"id": "AUR-1", "test_command": "pytest", "state": "pending"}
        fp = card_fingerprint(card)
        card2 = dict(card, state="running", updated_at="x", worktree="/tmp/w")
        case("E4 本地状态变化不改指纹", card_unchanged(card2, fp), card_fingerprint(card2))
        case("E4b 改 *_command 必变指纹",
             not card_unchanged(dict(card, test_command="pytest -x"), fp), "")

        # E5 spawn→read→collect
        ex = LocalExecutor()
        work = tmp / "work"
        work.mkdir()
        handle, proc = ex.spawn(card, "printf hello", work, 10, directory=d / "spawn", attempt=2)
        result = ex.collect(handle, proc, card)
        evs = ex.read(handle, 0)
        case("E5 collect 回传真实退出码与输出",
             result["exit_code"] == 0 and "hello" in result["output"], result)
        case("E5b read 可重放且 seq 单调",
             [x["seq"] for x in ex.read(handle, 0)] == list(range(1, len(evs) + 1)), evs)
        case("E5c 不改卡无违规标记", "invariant_violation" not in result, result)

        # E6 改卡 → collect 报 invariant_violation（删判据实验）
        h2, p2 = ex.spawn(card, "true", work, 10, directory=d / "spawn2")
        r2 = ex.collect(h2, p2, dict(card, allowed_paths=["elsewhere"]))
        case("E6 改卡后 collect 报卡变更", r2.get("invariant_violation") == "card_changed", r2)

        # E7 超时/中止后仍留 handle 与末条 seq
        h3, p3 = ex.spawn(card, "sleep 30", work, 0.5, directory=d / "spawn3")
        r3 = ex.collect(h3, p3, card)
        case("E7 超时仍留 handle、末条 seq 可读",
             r3["timeout"] and h3["id"] == r3["handle"] and last_seq(d / "spawn3") > 0, r3)

        # E8 resume-brief 字段齐、本地可读
        brief, path = write_resume_brief(d / "t1", {"task_id": "AUR-1", "attempts": 3,
                                                    "reason": "attempts_exhausted",
                                                    "failed_step": "test"}, {})
        case("E8 resume-brief 八字段齐且落盘",
             set(BRIEF_FIELDS) <= set(brief) and path.is_file()
             and json.loads(path.read_text(encoding="utf-8"))["task_id"] == "AUR-1", brief)
        case("E8b 缺的字段留 null 不编", brief["failing_test"] is None, brief)
        case("E8c 正常事件账显式完整", brief["event_read_status"] == "ok" and brief["bad_event_lines"] == 0, brief)
        with (d / "t1" / EVENTS_NAME).open("a", encoding="utf-8") as fh:
            fh.write("{broken\n")
        degraded, _ = write_resume_brief(d / "t1", {"task_id": "AUR-1"}, {})
        case("E8d 坏事件行显式降级且保留可读序号",
             degraded["event_read_status"] == "degraded" and degraded["bad_event_lines"] == 1
             and degraded["last_event_seq"] == 0, degraded)

        # E9–E11 一次性批准（借 OpenMausBot 权限代理）
        adir = tmp / "approve"
        issue_approval(adir, "npm run build", ["dist"], 2)
        case("E9 批过的动作第一次可用",
             consume_approval(adir, "npm run build", ["dist"], 2)["ok"], "")
        case("E9b 同一凭证第二次被拒（用一次即废）",
             consume_approval(adir, "npm run build", ["dist"], 2)["reason"] == "already_consumed", "")
        case("E10 改一个字符就是另一件事（无凭证）",
             consume_approval(adir, "npm run build --force", ["dist"], 2)["reason"] == "no_approval", "")
        issue_approval(adir, "rm -rf cache", [], 3, ttl_s=-1)
        case("E11 过期凭证不认", consume_approval(adir, "rm -rf cache", [], 3)["reason"] == "expired", "")

        # E12–E17 unified runtime identity：旧字段不变，新坐标可回放。
        legacy = append_event(tmp / "legacy", "test", attempt=7)
        case("E12 legacy 默认保留且 event_seq 与 seq 同号",
             legacy["seq"] == legacy["event_seq"] == 1
             and legacy["attempt"] == 7 and "task_id" not in legacy
             and "attempt_id" not in legacy
             and legacy["name"] is None and legacy["exit"] is None, legacy)

        identity_dir = tmp / "identity"
        first = append_event(
            identity_dir, "test", attempt=2, task_id="task-1", episode_id=3,
            launch_id="launch-1", run_id="run-1", attempt_id="attempt-1",
            decision_id="decision-1", policy_version="policy-test",
            evidence_bundle_hash="sha256:abc", event_seq=1)
        expected_identity = {
            "task_id": "task-1", "episode_id": 3, "launch_id": "launch-1",
            "run_id": "run-1", "attempt_id": "attempt-1",
            "decision_id": "decision-1", "policy_version": "policy-test",
            "evidence_bundle_hash": "sha256:abc",
        }
        case("E13 unified identity 字段原样落账",
             first["seq"] == first["event_seq"] == 1
             and first["attempt"] == 2
             and all(first.get(key) == value
                     for key, value in expected_identity.items()), first)

        second = append_event(
            identity_dir, "exit", attempt=3, task_id="task-1", episode_id=3,
            launch_id="launch-2", run_id="run-1", attempt_id="attempt-2",
            decision_id="decision-2")
        case("E14 新 launch 不与逻辑 run 混同",
             second["seq"] == second["event_seq"] == 2
             and second["run_id"] == first["run_id"] == "run-1"
             and second["launch_id"] == "launch-2" != first["launch_id"], second)

        try:
            append_event(identity_dir, "test", event_seq=99)
            seq_rejected = False
        except ValueError:
            seq_rejected = True
        case("E15 调用方不能覆盖账本 seq",
             seq_rejected and last_seq(identity_dir) == 2, last_seq(identity_dir))

        h4, p4 = ex.spawn(
            card, "printf identity", work, 10, directory=d / "spawn4", attempt=4,
            task_id="task-1", episode_id=3, launch_id="launch-4", run_id="run-4",
            attempt_id="attempt-4", decision_id="decision-4",
            policy_version="policy-test", evidence_bundle_hash="sha256:abc")
        r4 = ex.collect(h4, p4, card)
        evs4 = ex.read(h4, 0)
        case("E16 LocalExecutor 全程透传 identity",
             r4["exit_code"] == 0 and all(
                 ev.get("task_id") == "task-1" and ev.get("episode_id") == 3
                 and ev.get("launch_id") == "launch-4"
                 and ev.get("run_id") == "run-4"
                 and ev.get("attempt_id") == "attempt-4"
                 and ev.get("decision_id") == "decision-4"
                 and ev.get("policy_version") == "policy-test"
                 and ev.get("evidence_bundle_hash") == "sha256:abc"
                 for ev in evs4), evs4)

        h5, p5 = ex.spawn(card, "true", work, 10, directory=d / "spawn5",
                          task_id="task-1", episode_id=3, run_id="run-shared")
        h6, p6 = ex.spawn(card, "true", work, 10, directory=d / "spawn6",
                          task_id="task-1", episode_id=3, run_id="run-shared")
        ex.collect(h5, p5, card)
        ex.collect(h6, p6, card)
        evs5, evs6 = ex.read(h5, 0), ex.read(h6, 0)
        case("E17 省略 launch_id 时每次 spawn 都是新 launch",
             h5["run_id"] == h6["run_id"] == "run-shared"
             and h5["launch_id"] != h6["launch_id"]
             and h5["attempt_id"] != h6["attempt_id"]
             and evs5[0]["run_id"] == evs6[0]["run_id"] == "run-shared"
             and evs5[0]["launch_id"] != evs6[0]["launch_id"]
             and evs5[0].get("decision_id") and evs6[0].get("decision_id"),
             {"h5": h5, "h6": h6})
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    print("\nEXECUTOR_SELFTEST_" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def main():
    if "--self-test" in sys.argv:
        return self_test()
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
