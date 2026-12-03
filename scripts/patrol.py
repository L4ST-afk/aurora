#!/usr/bin/env python3
"""天明渡内置轻巡狩：零第三方依赖、默认可安全执行、可开源携带。

它回答并处理「这艘船自己的运行环境与航道账现在怎样」。执行只限可证明安全的
自家资源：死占位、终态且干净的 worktree、已满足的依赖唤醒。⛔ 不杀进程、
不卸载服务、不改系统设置、不碰脏 worktree、不删 evidence、不依赖 agent-preflight。

采样分两层：
- 即时读数：CPU 核数／load、内存、磁盘、进程快照、航道占位；
- 历史读数：`.aurora/patrol-samples.jsonl` 中由调用方显式记录的样本。
  单次 inspect 默认不落盘；持续调度器负责采样，避免「只读 GUI 也写库」。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCHEMA = 1
SAMPLE_FILE = "patrol-samples.jsonl"
STALE_RESERVATION_S = 15 * 60
SUSPECT_NO_PROGRESS_S = 30 * 60


def _run(cmd, timeout=5):
    try:
        done = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout


def process_snapshot():
    """一次全表快照，供资源报告与所有卡的判活共用；失败返回 None，不冒充空表。"""
    if os.name == "nt":
        # Windows 没有 POSIX ps；显式 unknown，调用方不得把它读成「没有进程」。
        return None
    raw = _run(["ps", "-axo", "pid=,ppid=,etime=,time=,stat=,command="])
    if raw is None:
        return None
    rows = []
    for line in raw.splitlines():
        parts = line.strip().split(None, 5)
        if len(parts) != 6 or not parts[0].isdigit():
            continue
        rows.append({"pid": int(parts[0]), "ppid": int(parts[1]),
                     "elapsed": parts[2], "cpu_time": parts[3],
                     "stat": parts[4], "command": parts[5]})
    return rows


def _seconds(value):
    """ps etime：[[dd-]hh:]mm:ss；坏值返回 None。"""
    try:
        days, _, rest = str(value).partition("-")
        if not rest:
            days, rest = "0", days
        bits = [int(x) for x in rest.split(":")]
        if len(bits) == 2:
            hours, minutes, seconds = 0, bits[0], bits[1]
        elif len(bits) == 3:
            hours, minutes, seconds = bits
        else:
            return None
        return int(days) * 86400 + hours * 3600 + minutes * 60 + seconds
    except (TypeError, ValueError):
        return None


def _cpu_seconds(value):
    bits = str(value).split(":")
    try:
        if len(bits) == 2:
            # ps TIME 的 mm:ss 可带百分秒（00:01.00）；float 兼容两种。
            return int(bits[0]) * 60 + float(bits[1])
        if len(bits) == 3:
            return int(bits[0]) * 3600 + int(bits[1]) * 60 + float(bits[2])
    except (TypeError, ValueError):
        pass
    return None


def _memory_mb():
    """返回 (available_mb, source)；不可读就是 None，不补零。"""
    if sys.platform == "darwin":
        lines = (_run(["vm_stat"]) or "").splitlines()
        if not lines:
            return None, "unreadable"
        # vm_stat already reports the page size used for its counters. Some
        # sandboxes permit vm_stat while denying the separate sysctl query.
        page_match = re.fullmatch(r"Mach Virtual Memory Statistics: \(page size of ([1-9][0-9]*) bytes\)",
                                  lines[0].strip())
        page_raw = page_match[1] if page_match else _run(["sysctl", "-n", "hw.pagesize"])
        try:
            page = int((page_raw or "").strip())
            pages = {}
            for line in lines:
                key, sep, value = line.partition(":")
                if sep and value.strip().rstrip(".").isdigit():
                    pages[key.strip()] = int(value.strip().rstrip("."))
            count = sum(pages.get(k, 0) for k in
                        ("Pages free", "Pages inactive", "Pages speculative"))
            if page > 0 and count > 0:
                return count * page / 1048576, "vm_stat"
        except (TypeError, ValueError):
            pass
    if sys.platform.startswith("linux"):
        try:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024, "/proc/meminfo"
        except (OSError, ValueError, IndexError):
            pass
    if os.name == "nt":
        # GlobalMemoryStatusEx 是系统 API，不是第三方依赖。
        try:
            import ctypes
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("memory_load", ctypes.c_ulong),
                            ("total_phys", ctypes.c_ulonglong), ("avail_phys", ctypes.c_ulonglong),
                            ("total_pagefile", ctypes.c_ulonglong), ("avail_pagefile", ctypes.c_ulonglong),
                            ("total_virtual", ctypes.c_ulonglong), ("avail_virtual", ctypes.c_ulonglong),
                            ("avail_extended_virtual", ctypes.c_ulonglong)]
            stat = MEMORYSTATUSEX()
            stat.length = ctypes.sizeof(stat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return stat.avail_phys / 1048576, "GlobalMemoryStatusEx"
        except (OSError, AttributeError, ValueError):
            pass
    return None, "unreadable"


def interaction_activity():
    """尽力探测用户交互；不能可靠探测时返回 unknown，⛔ 不谎称无人使用。

    macOS 用 CGEventSource.secondsSinceLastEventType 读系统输入空闲秒数；
    其它平台首版不猜。只有明确读到空闲时长才给 active／idle。
    """
    if sys.platform == "darwin":
        try:
            import ctypes
            import ctypes.util
            path = ctypes.util.find_library("ApplicationServices")
            if not path:
                raise OSError("ApplicationServices unavailable")
            core = ctypes.CDLL(path)
            core.CGEventSourceSecondsSinceLastEventType.argtypes = [ctypes.c_int, ctypes.c_int]
            core.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double
            # kCGEventSourceStateCombinedSessionState=0；kCGAnyInputEventType=~0（无符号）。
            idle = float(core.CGEventSourceSecondsSinceLastEventType(0, ctypes.c_uint(-1).value))
            if idle < 0:
                raise ValueError("negative idle")
            return {"state": "active" if idle < 120 else "idle",
                    "idle_seconds": idle, "source": "CGEventSource"}
        except (OSError, AttributeError, TypeError, ValueError):
            pass
    return {"state": "unknown", "idle_seconds": None, "source": "unavailable",
            "note": "本平台无法可靠识别用户活动；不据此升档或降档"}


def system_sample(repo, processes=None):
    repo = Path(repo)
    try:
        cores = os.cpu_count()
    except Exception:
        cores = None
    try:
        _la = os.getloadavg()
        load1, load5 = _la[0], _la[1]
    except (OSError, AttributeError):
        load1 = load5 = None
    memory, memory_src = _memory_mb()
    try:
        disk = shutil.disk_usage(str(repo))
        free_mb, total_mb = disk.free / 1048576, disk.total / 1048576
    except OSError:
        free_mb = total_mb = None
    if processes is None:
        processes = process_snapshot()
    unknown = []
    for present, label in ((cores, "核数"), (load1, "负载"), (memory, "可用内存"),
                           (free_mb, "空闲盘")):
        if present is None:
            unknown.append(label)
    if processes is None:
        unknown.append("进程表")
    return {"schema": SCHEMA, "at": time.time(), "cores": cores, "load1": load1, "load5": load5,
            "mem_avail_mb": memory, "mem_avail_src": memory_src,
            "disk_free_mb": free_mb, "disk_total_mb": total_mb,
            "interaction": interaction_activity(),
            "processes": processes, "unknown": unknown}


def read_samples(repo, limit=120):
    path = Path(repo) / ".aurora" / SAMPLE_FILE
    try:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return []
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("at"), (int, float))][-limit:]


def append_sample(repo, sample):
    """持续调度器的显式采样入口；只存天明渡进程的匿名游标，不存命令正文。

    pid＋启动时长＋CPU 累计时间足以识别同一进程是否无进度；命令行可能含密钥，⛔ 不落盘。
    """
    path = Path(repo) / ".aurora" / SAMPLE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {k: v for k, v in sample.items() if k != "processes"}
    cursors = []
    for proc in sample.get("processes") or []:
        if "aurora" not in proc.get("command", ""):
            continue
        cursors.append({"pid": proc.get("pid"), "elapsed": proc.get("elapsed"),
                        "cpu_time": proc.get("cpu_time", proc.get("time"))})
    body["process_cursors"] = cursors
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(body, ensure_ascii=False) + "\n")


def reservation_report(repo, processes):
    """报陈旧／死占位；execute 可清死占位，⛔ 不杀 pid。"""
    path = Path(repo) / ".aurora" / "lane-reservations.json"
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        body = {}
    except (OSError, ValueError) as exc:
        return [{"kind": "reservation_unreadable", "detail": str(exc)}]
    by_pid = {row["pid"]: row for row in processes or []}
    findings = []
    for item in body.get("reservations") or []:
        if not isinstance(item, dict):
            continue
        pid = item.get("pid")
        alive = pid in by_pid if processes is not None else None
        age = max(0, time.time() - float(item.get("created_at") or time.time()))
        if alive is False:
            findings.append({"kind": "dead_reservation", "task_id": item.get("task_id"),
                             "pid": pid, "detail": "占位 pid 不在进程表；安全执行可只清这条账"})
        elif alive is None:
            findings.append({"kind": "reservation_unknown", "task_id": item.get("task_id"),
                             "pid": pid, "detail": "进程表不可读，不能判占位死活"})
        elif age >= STALE_RESERVATION_S:
            proc = by_pid[pid]
            findings.append({"kind": "old_reservation", "task_id": item.get("task_id"),
                             "pid": pid, "age_s": round(age),
                             "cpu_time": proc.get("cpu_time"),
                             "detail": "占位存活较久；需跨样本核 CPU 进度，不据此判死"})
    return findings


def no_progress_candidates(samples, processes, now=None):
    """跨样本找「同 pid 长时间 CPU 计数不涨」；只报疑似，不称泄漏、不清理。"""
    # 当前进程快照本身是一个样本；历史里另有一份旧样本即可比较。
    if processes is None or len(samples) < 1:
        return []
    now = time.time() if now is None else now
    current = {row["pid"]: row for row in processes}
    out = []
    for pid, proc in current.items():
        if "aurora" not in proc.get("command", ""):
            continue
        cpu_now = _cpu_seconds(proc.get("cpu_time", proc.get("time")))
        if cpu_now is None:
            continue
        earlier = None
        for sample in samples:
            if sample.get("at", now) > now - SUSPECT_NO_PROGRESS_S:
                continue
            old_rows = sample.get("processes")
            if old_rows is None:
                # 持久样本不存命令正文；用 pid＋启动时长防止 pid 复用误判。
                old_rows = [dict(x, command=proc.get("command"))
                            for x in sample.get("process_cursors") or []
                            if x.get("elapsed") == proc.get("elapsed")]
            for old in old_rows:
                if old.get("pid") == pid and old.get("command") == proc.get("command"):
                    earlier = (sample, old)
                    break
            if earlier:
                break
        if not earlier:
            continue
        cpu_before = _cpu_seconds(earlier[1].get("cpu_time", earlier[1].get("time")))
        if cpu_before is not None and cpu_now == cpu_before:
            out.append({"kind": "suspect_no_progress", "pid": pid,
                        "command": proc.get("command"), "cpu_time": proc.get("cpu_time"),
                        "detail": "同 pid 跨样本 CPU 计数未涨；只报疑似，不自动处置"})
    return out


def inspect(repo, samples=None, processes=None, execute=False):
    """巡狩报告；execute=True 才执行白名单动作，默认仍只读。"""
    sample = system_sample(repo, processes=processes)
    history = read_samples(repo) if samples is None else list(samples)
    procs = sample.get("processes")
    findings = reservation_report(repo, procs)
    findings.extend(no_progress_candidates(history, procs, now=sample["at"]))
    executed = widen(repo, findings) if execute else []
    actions = []
    if any(x["kind"] == "dead_reservation" for x in findings):
        actions.append("死占位可由 `patrol --execute` 只清账；不会杀进程")
    if any(x["kind"] == "suspect_no_progress" for x in findings):
        actions.append("查看疑似无进度任务的 loop.log；不要按内存大小杀进程")
    if sample.get("unknown"):
        actions.append("未知读数走保守档，不把它当成空闲")
    if not actions:
        actions.append("本轮未见需人工处置的航道异常")
    return {"schema": SCHEMA, "read_only": not execute, "external_patrol_required": False,
            "executed": executed,
            "system": {k: v for k, v in sample.items() if k != "processes"},
            "process_count": len(procs) if procs is not None else None,
            "history_samples": len(history), "findings": findings,
            "suggested_actions": actions,
            "note": "轻巡狩只动可证明安全的自家资源；不杀进程、不卸载服务、不改系统设置"}


def widen(repo, findings):
    """自动拓宽航道：只执行有确定性证据的动作，逐项留结果。

    1. 死占位：进程表可读且 pid 确不在表中 ⇒ 仅删该条占位账。
    2. 终态干净 worktree：复用 aurora.autoclean_task 的脏保护与 evidence 边界。
    3. 已满足依赖：把 waiting 卡恢复 pending 并写 wake 消息；⛔ 不直接 run。
    """
    done = []
    dead = {x.get("task_id") for x in findings if x.get("kind") == "dead_reservation"}
    if dead:
        path = Path(repo) / ".aurora" / "lane-reservations.json"
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
            kept = [x for x in body.get("reservations") or [] if x.get("task_id") not in dead]
            tmp = path.with_name(path.name + ".tmp-{}".format(os.getpid()))
            tmp.write_text(json.dumps({"reservations": kept}, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            os.replace(tmp, path)
            done.append({"action": "clear_dead_reservations", "tasks": sorted(dead)})
        except (OSError, ValueError) as exc:
            done.append({"action": "clear_dead_reservations", "ok": False, "error": str(exc)})
    try:
        import aurora
        for record_path in sorted((Path(repo) / ".aurora" / "tasks").glob("*/task.json")):
            try:
                record = json.loads(record_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if record.get("state") not in {"committed", "cancelled"} or not record.get("worktree"):
                continue
            cleaned, freed = aurora.autoclean_task(repo, record["id"])
            if cleaned:
                done.append({"action": "reclaim_terminal_worktree", "task_id": record["id"],
                             "freed_bytes": freed})
    except Exception as exc:  # 执行失败要留账，⛔ 不把整轮巡狩变红
        done.append({"action": "reclaim_terminal_worktree", "ok": False, "error": str(exc)})
    try:
        import coordination
        records = []
        for path in sorted((Path(repo) / ".aurora" / "tasks").glob("*/task.json")):
            item = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(item, dict) and item.get("id"):
                records.append(item)
        report = coordination.waiting_report(repo, records)
        blocked_dependents = {x["dependent"] for x in report["waiting"] + report["unresolved"]}
        ready_dependents = {x["dependent"] for x in report["wake"]} - blocked_dependents
        for record in records:
            if record["id"] not in ready_dependents or record.get("state") != "waiting":
                continue
            aurora.save_task(Path(repo), record, "pending")
            coordination.post(repo, "patrol", [record["id"]], "wake",
                              "依赖已满足，恢复 pending；由调度器重新算资源后发船",
                              task_id=record["id"])
            done.append({"action": "wake_dependency", "task_id": record["id"]})
    except Exception as exc:
        done.append({"action": "wake_dependency", "ok": False, "error": str(exc)})
    return done


def render(report):
    system = report.get("system") or {}
    lines = ["—— 内置轻巡狩（{}）——".format("安全执行" if report.get("executed") else "只读"),
             "  核 {} · 负载 {} · 可用内存 {} · 空闲盘 {}".format(
                 system.get("cores") or "?",
                 "{:.1f}".format(system["load1"]) if system.get("load1") is not None else "未知",
                 "{:.1f} GB".format(system["mem_avail_mb"] / 1024)
                 if system.get("mem_avail_mb") is not None else "未知",
                 "{:.1f} GB".format(system["disk_free_mb"] / 1024)
                 if system.get("disk_free_mb") is not None else "未知"),
             "  进程 {} · 历史样本 {} · 外部巡狩：不需要".format(
                 report.get("process_count") if report.get("process_count") is not None else "未知",
                 report.get("history_samples", 0))]
    findings = report.get("findings") or []
    lines.append("  异常 {} 项".format(len(findings)))
    for item in findings[:12]:
        lines.append("   · {}：{}".format(item.get("kind"), item.get("detail")))
    for item in report.get("executed") or []:
        lines.append("  ✓ " + item.get("action", "action") + " " + str(item.get("task_id") or item.get("tasks") or ""))
    for action in report.get("suggested_actions") or []:
        lines.append("  → " + action)
    if system.get("unknown"):
        lines.append("  未知：" + "、".join(system["unknown"]) + "（不冒充空闲）")
    return "\n".join(lines)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="天明渡内置轻巡狩（默认只读，--execute 安全拓宽）")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--execute", action="store_true",
                        help="只清死占位、回收终态干净 worktree、唤醒已满足依赖；不杀进程")
    args = parser.parse_args(argv)
    report = inspect(Path(args.repo).resolve(), execute=args.execute)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
