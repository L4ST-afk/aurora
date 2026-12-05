#!/usr/bin/env python3
"""测试编排器（test_groups）——卡上声明测试组，引擎负责并行、快慢分离与段内心跳。

为什么要有它（2026-11-27 用户令）：
「如果有其他用户也遇到这种浮龟超长阻塞情况，天明渡就这么干等着？有没有优化方案」

现场（航次 61127LC）：卡上 `test_command` 是一整串内联 `python3 -c "..."`，
用 `capture_output=True` 串跑四个项目的 `unittest discover`。vudgio 单独 545s，
四个串起来 10 分钟起，且 vudgio 内部进 `take_shots`（真浏览器）后 **9 分 04 秒零输出**，
看门狗（600s）判死、发 SIGTERM，日志记 `test=-15`——**不是测试失败，是闸把心跳饿死了**。

⛔ 这不是「某张卡写得不好」，是**引擎缺一条约定**：每个写卡的人都要自己重想一遍
「怎么并行、怎么分档、怎么保心跳」。本条把它变成引擎能力。

卡上写法（新增可选字段 `test_groups`，与 `test_command` 二选一）：

    "test_groups": [
      {"name": "rassarpa", "cmd": ["python3","-m","unittest","discover","-s","tests","-q"],
       "cwd": "~/gitty/rassarpa", "tier": "fast"},
      {"name": "vudgio-slow", "cmd": ["python3","-m","unittest","-q","test_take_shots"],
       "cwd": "~/gitty/vudgio", "tier": "slow"}
    ]

三条编排规则：
  ① **同档并行**：同 `tier` 的组同时起，总耗时＝最慢那个，不是各组之和。
  ② **快档先跑**：`fast` 全过才跑 `slow`；快档红就收工，⛔ 不为一条慢测试陪跑。
  ③ **段内心跳**：每组用 Popen 逐行转发；超过 `heartbeat_s`（默认 120s）没新行，
     自己打一行「仍在跑」——让看门狗永远有字可读。

判据：任一组 rc≠0 即整体 rc=1。⛔ 不做「多数通过」——测试是合取，不是投票。

用法：
    python3 test_orchestrator.py --card <task.json> [--heartbeat 120]
    python3 test_orchestrator.py --groups '<json>' [--heartbeat 120]

退出码：0 全过／1 有组红／2 参数错或卡里没有 test_groups
"""
import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

DEFAULT_HEARTBEAT_S = 120


# ── 选段降级（2026-12-05 加，现场：航次 61202QC 的 test 阶段 482s）────────────
# 实测账：天明渡自检 808 例／482s，平均 0.72s/例；逐条采样没有单点热点
# （最贵的探针 _land_probe 才 11.3s），时间散在几百条各起子进程的用例里。
# 也就是说：**单点优化没用，唯一的结构性提速是按改动选段**。
#
# 判据（与 selftest.py 的 SEGMENT_CORE 同源，⛔ 不另立一套）：
#   改动落在 SEGMENT_CORE（selftest.py／runtime_policy.py／review_policy.py／
#   crew_harness.py／crew_resolve.py／filelock.py）⇒ 改的是尺子本身 ⇒ 必须全量。
#   其余改动 ⇒ 按 SEGMENT_MAP 选段，省掉无关段。
# ⛔ 不猜：选不出来（算不出改动、或没有 git）就全量，宁可慢不可漏。
_SEGMENT_CORE_FILES = (
    "scripts/selftest.py", "scripts/runtime_policy.py", "scripts/review_policy.py",
    "scripts/crew_harness.py", "scripts/crew_resolve.py", "scripts/filelock.py",
)
_SEGMENT_MAP = {
    "aurora": ("scripts/aurora.py",),
    "capacity": ("scripts/aurora_capacity.py",),
    "parallel": ("scripts/aurora_parallel.py",),
    "view": ("scripts/aurora_view.py",),
    "review": ("scripts/review_bridge.py", "scripts/review_policy.py"),
    "crew": ("scripts/crew",),
    "host": ("scripts/host_seat.py",),
    "gate": ("scripts/pr_gate.py", "pr-policy.json"),
    "usage": ("scripts/usage_ledger.py", "scripts/fake_model.py"),
    "patrol": ("scripts/patrol.py",),
    "docs": (".md", "references/", "judgments/"),
}


def _changed_paths(cwd):
    """改动路径，一律**相对仓根**（含未跟踪）。拿不到返回 None。

    2026-12-05 修：`git status --porcelain` 在子目录里跑时，输出的路径是
    **相对仓根**的，不是相对 cwd（这台机器的 git 还不认 `--relative`）。
    原先拿 cwd 的名字去当路径前缀，于是每一条改动都判成「本组目录下没有改动」，
    选段恒不生效——五例实测全走全量，正是这个原因。
    """
    try:
        out = subprocess.run(["git", "status", "--porcelain"], cwd=str(cwd),
                             capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    paths = []
    for line in (out.stdout or "").splitlines():
        token = line[3:].strip()
        if not token:
            continue
        if " -> " in token:
            token = token.split(" -> ")[-1]
        paths.append(token)
    return paths or None


def _segments_for(paths, cwd):
    """按改动路径选段。返回 (段集合或 None, 原因)。None＝全量。

    `cwd` 是这一组的执行目录（绝对路径）。前缀取「cwd 相对仓根」那一段——
    ⛔ 不能用目录名硬拼：技能目录名可能与仓内路径不一致（副本、镜像、软链）。
    """
    cwd = Path(str(cwd)).resolve()
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=str(cwd),
                             capture_output=True, text=True, timeout=20)
        root = Path((top.stdout or "").strip()).resolve() if top.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        root = None
    if root is None:
        return None, "算不出仓根 ⇒ 全量（⛔ 不猜）"
    try:
        prefix = str(cwd.relative_to(root)) + "/"
    except ValueError:
        return None, "本组目录不在仓内 ⇒ 全量"
    rel = [p[len(prefix):] for p in paths if p.startswith(prefix)]
    if not rel:
        return None, "本组目录下没有改动 ⇒ 全量（⛔ 不猜）"
    for core in _SEGMENT_CORE_FILES:
        if core in rel:
            return None, "改了尺子本身（%s）⇒ 必须全量" % core
    picked = set()
    for seg, prefixes in _SEGMENT_MAP.items():
        for pre in prefixes:
            if any(r.startswith(pre) for r in rel):
                picked.add(seg)
                break
    if not picked:
        return None, "改动没落进任何段 ⇒ 全量"
    return picked, "按改动选中 %d 段" % len(picked)


def _maybe_narrow(group):
    """能选段就给这条组的命令加 --only-changed；不能就原样返回。

    ⛔ 只对**认这个参数**的自检脚本加：脚本不认时会把它当未知参数报错，
    那就从「慢」变成「红」。所以先问一句它认不认。
    """
    cmd = group.get("cmd") or []
    if not cmd or "--only-changed" in cmd:
        return group
    cwd = group.get("cwd")
    if not cwd:
        return group
    paths = _changed_paths(cwd)
    if not paths:
        return group
    picked, why = _segments_for(paths, cwd)
    if not picked:
        print("[test] %s 不选段：%s" % (group.get("name") or cwd, why), flush=True)
        return group
    # 脚本认不认 --only-changed？问一次，⛔ 不猜。
    probe = subprocess.run(list(cmd) + ["--only-changed"], cwd=str(cwd),
                           capture_output=True, text=True, timeout=60)
    if probe.returncode != 0 and "unrecognized" in (probe.stderr or "").lower():
        print("[test] %s 的自检不认 --only-changed ⇒ 全量" % (group.get("name") or cwd),
              flush=True)
        return group
    new = dict(group)
    new["cmd"] = list(cmd) + ["--only-changed"] + sorted(picked)
    print("[test] %s 选段：%s" % (group.get("name") or cwd, ",".join(sorted(picked))),
          flush=True)
    return new


def _run_group(g, heartbeat_s, results):
    """跑一组：逐行转发 + 段内心跳。⛔ 不 capture_output。"""
    name, cmd, cwd = g["name"], g["cmd"], g.get("cwd")
    print(f"[test] {name} 起跑", flush=True)
    started = time.monotonic()
    last = [time.monotonic()]
    stop = threading.Event()

    def beat():
        while not stop.wait(5):
            idle = time.monotonic() - last[0]
            if idle >= heartbeat_s:
                print(f"[test] {name} 仍在跑（已 {time.monotonic()-started:.0f}s，"
                      f"{idle:.0f}s 无新输出）", flush=True)
                last[0] = time.monotonic()

    th = threading.Thread(target=beat, daemon=True)
    th.start()
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", bufsize=1)
        for line in proc.stdout:
            last[0] = time.monotonic()
            sys.stdout.write(line if line.endswith("\n") else line + "\n")
            sys.stdout.flush()
        rc = proc.wait()
    except (OSError, ValueError) as exc:
        print(f"[test] {name} 起不来：{type(exc).__name__}: {exc}", flush=True)
        rc = 126
    finally:
        stop.set()
    print(f"[test] {name} rc={rc}（{time.monotonic()-started:.0f}s）", flush=True)
    results[name] = rc


def run_groups(groups, heartbeat_s=DEFAULT_HEARTBEAT_S):
    """按 tier 分档：fast 全过才跑 slow。返回失败组名列表。"""
    tiers = {}
    for g in groups:
        tiers.setdefault(g.get("tier") or "fast", []).append(g)

    bad = []
    for tier in ("fast", "slow"):
        batch = tiers.get(tier) or []
        # 2026-12-05：同档起组前，能选段的组先降级成选段（改尺子的组自动全量）。
        batch = [_maybe_narrow(g) for g in batch]
        if not batch:
            continue
        if bad:
            print(f"[test] {tier} 档跳过（前档已红：{', '.join(bad)}）", flush=True)
            continue
        print(f"[test] === {tier} 档：{len(batch)} 组并行 ===", flush=True)
        results = {}
        threads = [threading.Thread(target=_run_group, args=(g, heartbeat_s, results))
                   for g in batch]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for g in batch:
            if results.get(g["name"]) != 0:
                bad.append(g["name"])
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--card", help="task.json 路径（读里面的 test_groups）")
    ap.add_argument("--groups", help="直接给 test_groups 的 JSON")
    ap.add_argument("--heartbeat", type=int, default=DEFAULT_HEARTBEAT_S)
    args = ap.parse_args()

    if args.groups:
        try:
            groups = json.loads(args.groups)
        except json.JSONDecodeError as exc:
            print(f"--groups 不是合法 JSON：{exc}", file=sys.stderr)
            return 2
    elif args.card:
        try:
            card = json.load(open(args.card, encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"读不到卡：{exc}", file=sys.stderr)
            return 2
        groups = card.get("test_groups")
        if not groups:
            print("卡上没有 test_groups（用 test_command 那条路，或补 test_groups）",
                  file=sys.stderr)
            return 2
    else:
        print("要么给 --card，要么给 --groups", file=sys.stderr)
        return 2

    bad = run_groups(groups, args.heartbeat)
    print("闸失败:", bad or "无", flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
