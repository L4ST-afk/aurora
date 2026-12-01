#!/usr/bin/env python3
"""Aurora runtime policy helpers.

This module is deliberately side-effect free: it does not import aurora.py, run
commands, touch the filesystem, or perform network access.  The caller owns
persistence and passes verified facts (fingerprints, receipts, and source
hashes) into the projections below.
"""

from __future__ import annotations

import copy
import os
import posixpath
import sys
import time
import uuid
from collections.abc import Mapping


POLICY_VERSION = "2026-11-30.1"

# Keep this list aligned with aurora._ENGINE_ARTIFACTS.  Classification is by
# basename only: evidence/ may also contain real implementation fixtures.
ENGINE_ARTIFACTS = frozenset({
    "loop.jsonl", "loop.log", "events.jsonl", "resume-brief.json",
    "ledger.json", "receipt.json", "result.md", "verdict.md", "gates.txt",
    "escalation.json", "escalation.md", "votes.json", "verdicts.json",
    "implement.done.json", "host-verdict.json", "optimization-list.md",
    "next-step.md", "host-notes.md", "test_gate.py",
    "deferred_test.json",
})
_ENGINE_ARTIFACTS = ENGINE_ARTIFACTS

# Tool/runtime directories are matched against every path segment, so a tool dir
# is recognized below skills/<name>/ too, not only at repo root.
# 具体有哪些「工具自建目录」由本机配置给（`tool_dirs`），仓里不点具体产品名。
def _configured_tool_dirs() -> list[str]:
    """本机配置里的工具自建目录（`channels.tool_dirs()`）；读不到就当没有。"""
    try:
        import channels  # noqa: PLC0415  （同目录模块，按需导入以免循环）
        return [str(d) for d in channels.tool_dirs()]
    except Exception:  # noqa: BLE001
        return []


_TOOL_RUNTIME_DIRS = frozenset({
    # 2026-12-01（61128VG 实测）：`.aurora/` 是引擎自己的运行时目录（`progress.md`／回执／
    # worktree 内的引擎状态），工具一开就写。旧版不认它 ⇒ `git status --ignored` 里出现
    # `.aurora/` ⇒ 提交闸报 `ignored_path_outside_allowlist: .aurora/` 直接卡死提交。
    # 判据与 2026-11-28 那批工具目录同款：**工具自建的运行时目录不是实现器的改动**。
    ".aurora",
    *[d.strip("/") for d in _configured_tool_dirs()],
    ".claude", ".cursor", ".idea", ".vscode",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache",
    ".ipynb_checkpoints", ".gradle", ".tox",
    "node_modules", ".venv", "venv", "env", "vendor",
    "dist", "build", "out", "target", ".next", ".nuxt", ".svelte-kit",
    ".turbo", ".parcel-cache", "coverage", "htmlcov",
})
_TOOL_RUNTIME_SUFFIXES = (
    ".pyc", ".pyo", ".pyd", ".so", ".o", ".obj", ".class",
    ".swp", ".swo", ".ds_store",
)
_TOOL_RUNTIME_NAMES = frozenset({".ds_store", "thumbs.db", ".python-version"})


def _utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _new_id():
    return uuid.uuid4().hex


def new_run_identity(task_id, episode, run_id=None, launch_id=None, attempt_id=None,
                     started_at=None, policy_version=POLICY_VERSION):
    """Create process-launch identity while preserving the logical review run.

    A same-episode resume keeps ``run_id`` and ``started_at`` but gets a fresh
    ``launch_id`` and ``attempt_id``.  A host signature is bound to the logical
    review round, not to the process that happened to collect it.
    """
    if task_id is None or not str(task_id).strip():
        raise ValueError("task_id is required")
    if isinstance(episode, bool):
        raise ValueError("episode must be an integer")
    try:
        episode_id = int(episode)
    except (TypeError, ValueError) as exc:
        raise ValueError("episode must be an integer") from exc
    launch = str(launch_id) if launch_id else _new_id()
    run = str(run_id) if run_id else launch
    return {
        "task_id": str(task_id),
        "episode_id": episode_id,
        "launch_id": launch,
        "run_id": run,
        "attempt_id": str(attempt_id) if attempt_id is not None else _new_id(),
        "started_at": str(started_at) if started_at else _utc_now(),
        "policy_version": str(policy_version or POLICY_VERSION),
    }


def resumed_run_identity(task_id, previous_run, episode, *, launch_id=None,
                         attempt_id=None):
    if not isinstance(previous_run, Mapping):
        return None
    prior_episode = previous_run.get("episode_id", previous_run.get("episode"))
    if prior_episode is None or str(prior_episode) != str(episode):
        return None
    if not previous_run.get("run_id"):
        return None
    identity = new_run_identity(
        task_id,
        episode,
        run_id=previous_run["run_id"],
        launch_id=launch_id,
        attempt_id=attempt_id,
        started_at=previous_run.get("started_at"),
        policy_version=previous_run.get("policy_version") or POLICY_VERSION,
    )
    identity["episode"] = identity["episode_id"]
    return identity


def new_decision_id():
    """Return a fresh decision/event correlation id."""
    return _new_id()


def event_identity(identity=None, episode_id=None, launch_id=None, attempt_id=None,
                   policy_version=None, *, task_id=None, run_id=None, **fields):
    """Attach a fresh decision id and canonical run coordinates to an event.

    ``identity`` is normally the dict returned by :func:`new_run_identity`.
    For convenience, ``event_identity(task_id, episode_id, launch_id,
    attempt_id)`` is also accepted.  Explicit coordinates take precedence;
    legacy ``episode``, ``run_id`` and ``attempt`` aliases are read from a
    mapping identity.
    """
    if isinstance(identity, Mapping):
        source = dict(identity)
    else:
        source = {}
        if identity is not None:
            if task_id is not None:
                raise ValueError("task_id supplied more than once")
            task_id = identity

    def coordinate(explicit, *names):
        if explicit is not None:
            return explicit
        for name in names:
            if source.get(name) is not None:
                return source[name]
        return None

    task = coordinate(task_id, "task_id", "task")
    episode = coordinate(episode_id, "episode_id", "episode")
    launch = coordinate(launch_id, "launch_id", "run_id")
    attempt = coordinate(attempt_id, "attempt_id", "attempt")
    policy = (policy_version if policy_version is not None
              else source.get("policy_version") or POLICY_VERSION)
    missing = [name for name, value in
               (("task_id", task), ("episode_id", episode),
                ("launch_id", launch), ("attempt_id", attempt))
               if value is None or value == ""]
    if missing:
        raise ValueError("event identity missing: " + ", ".join(missing))
    if isinstance(episode, bool):
        raise ValueError("episode_id must be an integer")
    try:
        episode = int(episode)
    except (TypeError, ValueError) as exc:
        raise ValueError("episode_id must be an integer") from exc

    run = coordinate(run_id, "run_id")
    if run is None:
        run = launch

    event = dict(fields)
    event.update({
        "decision_id": new_decision_id(),
        "task_id": str(task),
        "episode_id": episode,
        "episode": episode,
        "launch_id": str(launch),
        "run_id": str(run),
        "attempt_id": str(attempt),
        "attempt": str(attempt),
        "policy_version": str(policy),
    })
    return event


def _normalize_path(path):
    raw = os.fsdecode(os.fspath(path)).replace("\\", "/")
    if not raw:
        return ""
    return posixpath.normpath(raw)


def _roots(value):
    if value is None:
        return ()
    if isinstance(value, (str, bytes, os.PathLike)):
        return (value,)
    return value


def _path_variants(path):
    yield path
    # Match aurora.is_within's macOS /var <-> /private/var compatibility
    # without resolving symlinks or consulting the filesystem.
    if path == "/private/var" or path.startswith("/private/var/"):
        yield path[len("/private"):]
    elif path == "/var" or path.startswith("/var/"):
        yield "/private" + path


def _within_probe(probe, root):
    for candidate in _path_variants(probe):
        for base in _path_variants(root):
            base = base.rstrip("/")
            if candidate == base or candidate.startswith(base + "/"):
                return True
    return False


def _matches_roots(probe, roots, repo_base):
    for root in _roots(roots):
        if root is None:
            continue
        normalized_root = _normalize_path(root)
        if not normalized_root:
            continue
        root_probe = (normalized_root if posixpath.isabs(normalized_root)
                      else posixpath.normpath(posixpath.join(repo_base, normalized_root)))
        if _within_probe(probe, root_probe):
            return True
    return False


def _tool_runtime_reason(normalized):
    parts = [part for part in normalized.split("/") if part and part != "."]
    if not parts:
        return None
    for part in parts:
        if part in _TOOL_RUNTIME_DIRS:
            return "tool_dir:" + part
    basename = parts[-1]
    lowered = basename.lower()
    if lowered in _TOOL_RUNTIME_NAMES:
        return "tool_name:" + lowered
    for suffix in _TOOL_RUNTIME_SUFFIXES:
        if lowered.endswith(suffix):
            return "tool_suffix:" + suffix
    return None


def _engine_artifact_reason(normalized):
    basename = normalized.replace("\\", "/").rsplit("/", 1)[-1]
    if basename in _ENGINE_ARTIFACTS:
        return "engine_artifact:" + basename
    return None


def classify_path(path, allowed_paths=(), protected_paths=(), repo_base=None):
    """Classify one path using the single runtime/business policy.

    Precedence is protected > tool runtime > engine artifact > allowlisted
    business > unknown.  ``absolute_probe`` is lexical only (no ``realpath``);
    relative paths and relative roots are based at ``repo_base`` when supplied.
    """
    normalized = _normalize_path(path)
    if repo_base is None:
        repo_base = posixpath.normpath(posixpath.abspath("."))
    else:
        repo_base = _normalize_path(repo_base)
        if not posixpath.isabs(repo_base):
            repo_base = posixpath.normpath(posixpath.abspath(repo_base))
    if normalized and not posixpath.isabs(normalized):
        probe = posixpath.normpath(posixpath.join(repo_base, normalized))
    else:
        probe = normalized

    allowed = bool(normalized) and _matches_roots(probe, allowed_paths, repo_base)
    protected = bool(normalized) and _matches_roots(probe, protected_paths, repo_base)
    runtime_reason = None
    if protected:
        category = "protected"
    else:
        runtime_reason = _tool_runtime_reason(normalized)
        if runtime_reason:
            category = "tool_runtime"
        else:
            runtime_reason = _engine_artifact_reason(normalized)
            if runtime_reason:
                category = "engine_artifact"
            elif allowed:
                category = "business"
            else:
                category = "unknown"
    return {
        "category": category,
        "normalized_path": normalized,
        "absolute_probe": probe,
        "allowed": allowed,
        "protected": protected,
        "runtime_reason": runtime_reason,
    }


def is_tool_runtime(path):
    """Compatibility wrapper for the old tool-cache predicate."""
    return classify_path(path)["category"] == "tool_runtime"


def is_engine_artifact(path):
    """Compatibility wrapper for the old engine-artifact predicate."""
    return classify_path(path)["category"] == "engine_artifact"


# Drop-in names for callers migrating the two existing aurora predicates.
_is_tool_cache = is_tool_runtime
_is_engine_artifact = is_engine_artifact


def parse_porcelain_z(raw):
    """Parse ``git status --porcelain -z`` without line/quote splitting.

    Ordinary records contribute one path.  In ``-z`` rename/copy records Git
    puts the destination first and the source second; both are returned in that
    raw order.  Paths are otherwise unchanged (UTF-8 bytes are decoded with
    surrogateescape).  Malformed or truncated records raise ``ValueError``
    rather than silently losing a path.
    """
    if raw is None:
        return []
    text = os.fsdecode(raw) if isinstance(raw, (bytes, bytearray)) else str(raw)
    if not text:
        return []
    records = text.split("\0")
    if records and records[-1] == "":
        records.pop()
    paths = []
    index = 0
    while index < len(records):
        record = records[index]
        if len(record) < 3 or record[2] != " " or not record[3:]:
            raise ValueError("malformed porcelain -z record at %d" % index)
        code = record[:2]
        paths.append(record[3:])
        if "R" in code or "C" in code:
            index += 1
            if index >= len(records) or not records[index]:
                raise ValueError("truncated rename/copy record at %d" % index)
            paths.append(records[index])
        index += 1
    return paths


def _entry_path(entry):
    if isinstance(entry, Mapping):
        for key in ("normalized_path", "path", "absolute_probe"):
            if entry.get(key) is not None:
                return entry[key]
        raise ValueError("fingerprint entry has no path")
    return entry


def _entries(value):
    if value is None:
        return ()
    if isinstance(value, (str, bytes, os.PathLike, Mapping)):
        return (value,)
    return value


def normalize_fingerprint_entries(entries, allowed_paths=(), protected_paths=(),
                                  repo_base=None):
    """Normalize paths and drop only tool-runtime/engine-artifact entries.

    Protected and unknown paths remain: they can still change the tested tree
    and must therefore remain visible to fingerprint drift detection.  Input
    order is preserved and duplicates are removed.
    """
    normalized = []
    seen = set()
    for entry in _entries(entries):
        info = classify_path(_entry_path(entry), allowed_paths=allowed_paths,
                             protected_paths=protected_paths, repo_base=repo_base)
        if info["category"] in {"tool_runtime", "engine_artifact"}:
            continue
        path = info["normalized_path"]
        if path and path not in seen:
            seen.add(path)
            normalized.append(path)
    return normalized


def _list_value(value):
    if value is None:
        return []
    if isinstance(value, (str, bytes, os.PathLike)):
        return [value]
    return list(value)


def build_resume_plan(task_id, episode_id, prior_launch_id, current_fp,
                      implementation, build, test, blockers, evidence_refs,
                      launch_id=None, attempt_id=None, run_id=None,
                      started_at=None, policy_version=POLICY_VERSION):
    """Build an explicit recovery plan, never a normal success receipt."""
    if prior_launch_id is None or not str(prior_launch_id):
        raise ValueError("prior_launch_id is required")
    if current_fp is None or not str(current_fp):
        raise ValueError("current_fp is required")
    identity = new_run_identity(
        task_id, episode_id, run_id=run_id, launch_id=launch_id,
        attempt_id=attempt_id, started_at=started_at,
        policy_version=policy_version,
    )
    must_rerun = ["build", "test", "goal", "review", "host_signature"]
    return {
        "state": "stuck",
        "kind": "resume_plan",
        "task_id": identity["task_id"],
        "episode_id": identity["episode_id"],
        "launch_id": identity["launch_id"],
        "run_id": identity["run_id"],
        "attempt_id": identity["attempt_id"],
        "started_at": identity["started_at"],
        "policy_version": identity["policy_version"],
        "source_launch_id": str(prior_launch_id),
        "fingerprint": str(current_fp),
        "reusable_implementation": copy.deepcopy(implementation),
        "prior_build": copy.deepcopy(build),
        "prior_test": copy.deepcopy(test),
        "must_rerun": list(must_rerun),
        "never_skip": list(must_rerun),
        "blockers": copy.deepcopy(_list_value(blockers)),
        "evidence_refs": copy.deepcopy(_list_value(evidence_refs)),
    }


def _zero_code(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        return int(value) == 0
    except (TypeError, ValueError):
        return None


def _commit_status(result):
    if result is None:
        return "skipped"
    if isinstance(result, bool):
        return "success" if result else "failed"
    if isinstance(result, Mapping):
        if not result:
            return "skipped"
        if result.get("ok") is False or result.get("success") is False:
            return "failed"
        for key in ("returncode", "exit_code", "exit"):
            if key in result:
                zero = _zero_code(result.get(key))
                if zero is not None:
                    return "success" if zero else "failed"
        for key in ("status", "result", "state"):
            if result.get(key) is not None:
                return _commit_status(result[key])
        if any(result.get(key) for key in ("commit", "commits", "sha")):
            return "success"
        return "failed"
    if isinstance(result, int):
        return "success" if result == 0 else "failed"
    token = str(result).strip().lower()
    if token in {"", "none", "skip", "skipped", "not_run", "not-run"}:
        return "skipped"
    if token in {"0", "ok", "success", "succeeded", "committed", "complete", "completed"}:
        return "success"
    return "failed"


def _land_status(result):
    if result is None:
        return "skipped"
    if isinstance(result, bool):
        return "landed" if result else "blocked"
    if isinstance(result, Mapping):
        if not result:
            return "skipped"
        if result.get("ok") is False or result.get("success") is False:
            return "blocked"
        for key in ("returncode", "exit_code", "exit"):
            if key in result:
                zero = _zero_code(result.get(key))
                if zero is not None and not zero:
                    return "blocked"
        for key in ("status", "result", "state"):
            if result.get(key) is not None:
                return _land_status(result[key])
        return "blocked"
    if isinstance(result, int):
        return "landed" if result == 0 else "blocked"
    token = str(result).strip().lower()
    if token in {"", "none", "skip", "skipped", "not_run", "not-run"}:
        return "skipped"
    if token in {"landed", "already", "not_applicable", "not-applicable"}:
        return token.replace("-", "_")
    if token in {"0", "ok", "success", "succeeded", "complete", "completed"}:
        return "landed"
    return "blocked"


def delivery_projection(commit_result, land_result, external_repo=False):
    """Project raw commit/land outcomes without inventing complete delivery."""
    commit = _commit_status(commit_result)
    land = "not_applicable" if external_repo else _land_status(land_result)
    if commit == "failed":
        delivery = "failed"
        next_action = "retry_commit"
    elif land in {"landed", "already", "not_applicable"}:
        delivery = "complete"
        next_action = "none"
    else:
        delivery = "partial"
        next_action = "retry_land" if land == "blocked" else "land"
    return {
        "commit": commit,
        "land": land,
        "delivery": delivery,
        "next_action": next_action,
    }


def _count(value):
    if value is None:
        return 0
    if isinstance(value, bool):
        raise ValueError("boolean is not a test count")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("negative test count")
        return value
    if isinstance(value, (str, bytes)):
        return 1 if value else 0
    if isinstance(value, Mapping):
        return len(value)
    return len(list(value))


def normalize_selftest_counts(total, passed, known=(), skipped=(), inconclusive=(),
                              variant="full", source_hash=None):
    """Normalize one full/sparse selftest ledger without hiding known failures.

    ``total``/``passed`` are raw core counters.  ``known``, ``skipped`` and
    ``inconclusive`` are disjoint non-passing core-test collections (counts are
    also accepted).  Known failures stay in the effective denominator; skipped
    and inconclusive tests are removed from that denominator but never added to
    ``effective_passed``.  Call this once per variant and retain both results.
    """
    if variant not in {"full", "sparse"}:
        raise ValueError("variant must be 'full' or 'sparse'")
    if isinstance(total, bool) or isinstance(passed, bool):
        raise ValueError("total and passed must be integers")
    try:
        total = int(total)
        passed = int(passed)
        known_count = _count(known)
        skipped_count = _count(skipped)
        inconclusive_count = _count(inconclusive)
    except (TypeError, ValueError) as exc:
        raise ValueError("selftest counts must be non-negative integers") from exc
    if total < 0 or passed < 0 or passed > total:
        raise ValueError("selftest counts require 0 <= passed <= total")

    non_passed = total - passed
    categorized = known_count + skipped_count + inconclusive_count
    invalid = categorized > non_passed
    effective_total = total - skipped_count - inconclusive_count
    effective_passed = passed
    unknown_failed = non_passed - categorized
    if invalid or inconclusive_count:
        status = "INCONCLUSIVE"
    elif unknown_failed > 0:
        status = "FAIL"
    elif known_count:
        status = "KNOWN_ONLY"
    else:
        status = "PASS"
    return {
        "source_hash": source_hash,
        "core_total": total,
        "core_passed": passed,
        "variant": variant,
        "known": known_count,
        "skipped": skipped_count,
        "inconclusive": inconclusive_count,
        "effective_total": effective_total,
        "effective_passed": effective_passed,
        "status": status,
    }


def _self_test():
    checks = []

    def check(name, condition):
        checks.append((name, bool(condition)))

    first = new_run_identity("task-1", 3)
    second = new_run_identity("task-1", 3)
    resumed = resumed_run_identity("task-1", first, 3)
    check("fresh launches get fresh ids",
          first["launch_id"] != second["launch_id"]
          and first["attempt_id"] != second["attempt_id"])
    check("same-episode resume preserves logical run and start",
          first["episode_id"] == second["episode_id"] == resumed["episode_id"] == 3
          and first["run_id"] == first["launch_id"]
          and resumed["run_id"] == first["run_id"]
          and resumed["started_at"] == first["started_at"]
          and resumed["launch_id"] != first["launch_id"]
          and resumed["attempt_id"] != first["attempt_id"])
    check("resume identity rejects another episode or missing logical run",
          resumed_run_identity("task-1", first, 4) is None
          and resumed_run_identity("task-1", dict(first, run_id=None), 3) is None)
    event = event_identity(first, kind="stage", stage="build")
    check("event identity carries canonical coordinates",
          event["decision_id"] and event["task_id"] == "task-1"
          and event["episode_id"] == 3 and event["launch_id"] == first["launch_id"]
          and event["attempt_id"] == first["attempt_id"]
          and event["policy_version"] == POLICY_VERSION)
    check("decision ids are fresh", event["decision_id"] != new_decision_id())
    resumed_event = event_identity(resumed, kind="host_signature")
    check("event keeps logical run distinct from process launch",
          resumed_event["run_id"] == resumed["run_id"]
          and resumed_event["launch_id"] == resumed["launch_id"]
          and resumed_event["run_id"] != resumed_event["launch_id"])

    nested = classify_path("skills/天明渡Aurora/.claude/mcp.json",
                           allowed_paths=("skills/天明渡Aurora/",),
                           repo_base="/repo")
    check("nested tool dir is tool runtime", nested["category"] == "tool_runtime")
    check("nested .aurora is not blanket-ignored",
          classify_path("skills/天明渡Aurora/.aurora/tasks/x/task.json",
                        allowed_paths=("skills/天明渡Aurora/",),
                        repo_base="/repo")["category"] == "business")
    protected = classify_path("skills/天明渡Aurora/.claude/mcp.json",
                              allowed_paths=("skills/天明渡Aurora/",),
                              protected_paths=("skills/天明渡Aurora/.claude/",),
                              repo_base="/repo")
    check("protected outranks runtime", protected["category"] == "protected")
    check("unknown is not default-allowed",
          classify_path("src/new.py", allowed_paths=("lib/",),
                        repo_base="/repo")["category"] == "unknown")
    check("compatibility wrappers agree",
          is_tool_runtime("a/node_modules/x.js") and is_engine_artifact("a/receipt.json"))

    raw = (b"?? space name\n.txt\0"
           b"R  new name\n.py\0old name\n.py\0"
           b"C  copy new.py\0copy old.py\0")
    parsed = parse_porcelain_z(raw)
    check("porcelain -z preserves names and rename/copy paths",
          parsed == ["space name\n.txt", "new name\n.py", "old name\n.py",
                     "copy new.py", "copy old.py"])
    filtered = normalize_fingerprint_entries(
        [*parsed, "skills/X/.claude/state.json", "evidence/receipt.json",
         "evidence/fixture.json", "protected/keep.py"],
        allowed_paths=("evidence/", "protected/"),
        protected_paths=("protected/",), repo_base="/repo")
    check("fingerprint normalization filters runtime and engine artifacts",
          filtered == ["space name\n.txt", "new name\n.py", "old name\n.py",
                       "copy new.py", "copy old.py", "evidence/fixture.json",
                       "protected/keep.py"])

    plan = build_resume_plan("task-1", 3, "launch-old", "sha256:abc",
                             {"source": "recovered_checkpoint"},
                             {"ok": True}, {"ok": True}, ["host_signature"],
                             ["ledger.jsonl#1"], launch_id="launch-new")
    check("resume plan is stuck recovery, not a receipt",
          plan["state"] == "stuck" and plan["kind"] == "resume_plan"
          and plan["source_launch_id"] == "launch-old"
          and plan["launch_id"] == "launch-new"
          and plan["fingerprint"] == "sha256:abc")
    check("resume never skips gates",
          plan["must_rerun"] == ["build", "test", "goal", "review", "host_signature"]
          and plan["never_skip"] == plan["must_rerun"])
    generated_plan = build_resume_plan("task-1", 3, "launch-old", "sha256:abc",
                                       {}, {}, {}, [], [])
    check("resume launch is generated when omitted",
          generated_plan["launch_id"] not in {"", "launch-old"})
    bound_plan = build_resume_plan(
        "task-1", 3, "launch-old", "sha256:abc", {}, {}, {}, [], [],
        launch_id="launch-new", attempt_id="attempt-new", run_id="run-logical",
        started_at="2026-11-30T01:02:03Z", policy_version="policy-test",
    )
    check("resume plan preserves logical run and binds the new launch attempt",
          bound_plan["run_id"] == "run-logical"
          and bound_plan["launch_id"] == "launch-new"
          and bound_plan["attempt_id"] == "attempt-new"
          and bound_plan["started_at"] == "2026-11-30T01:02:03Z"
          and bound_plan["policy_version"] == "policy-test")

    check("commit plus blocked land is partial",
          delivery_projection(0, "blocked") == {
              "commit": "success", "land": "blocked",
              "delivery": "partial", "next_action": "retry_land"})
    check("landed delivery is complete",
          delivery_projection({"returncode": 0}, {"result": "already"})["delivery"]
          == "complete")
    check("standalone land keeps prior commit and reports blocked delivery as partial",
          delivery_projection("skipped", "blocked") == {
              "commit": "skipped", "land": "blocked",
              "delivery": "partial", "next_action": "retry_land"})
    check("standalone landed delivery is complete",
          delivery_projection("skipped", "landed")["delivery"] == "complete")
    check("unknown non-empty land result fails closed as partial",
          delivery_projection({"returncode": 0}, {"returncode": 0}) == {
              "commit": "success", "land": "blocked",
              "delivery": "partial", "next_action": "retry_land"})
    check("external repo land is not applicable",
          delivery_projection("committed", "blocked", external_repo=True)["land"]
          == "not_applicable")

    known = normalize_selftest_counts(4, 2, known=["known-red"], skipped=["skip"],
                                      variant="full", source_hash="src-a")
    check("known failures remain visible in core and effective totals",
          known["core_total"] == 4 and known["core_passed"] == 2
          and known["effective_total"] == 3 and known["effective_passed"] == 2
          and known["known"] == 1 and known["status"] == "KNOWN_ONLY")
    skipped = normalize_selftest_counts(3, 2, skipped=["skip"], variant="sparse",
                                        source_hash="src-b")
    check("skipped is separate and never counted as pass",
          skipped["skipped"] == 1 and skipped["effective_total"] == 2
          and skipped["effective_passed"] == 2 and skipped["status"] == "PASS")
    inconclusive = normalize_selftest_counts(5, 2, known=["known-red"],
                                             skipped=["skip"], inconclusive=["unknown"],
                                             variant="full", source_hash="src-c")
    check("inconclusive is not pass", inconclusive["inconclusive"] == 1
          and inconclusive["effective_passed"] == 2
          and inconclusive["status"] == "INCONCLUSIVE")
    check("full and sparse variant ledgers stay separate",
          known["variant"] == "full" and skipped["variant"] == "sparse"
          and known["source_hash"] != skipped["source_hash"])

    passed = sum(1 for _name, ok in checks if ok)
    for name, ok in checks:
        print(("PASS " if ok else "FAIL ") + name)
    print("SUMMARY %d/%d" % (passed, len(checks)))
    return 0 if passed == len(checks) else 1


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--self-test"]:
        return _self_test()
    print("usage: runtime_policy.py --self-test", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
