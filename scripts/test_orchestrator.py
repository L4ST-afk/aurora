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
       "cwd": "/Users/nath/gitty/rassarpa", "tier": "fast"},
      {"name": "vudgio-slow", "cmd": ["python3","-m","unittest","-q","test_take_shots"],
       "cwd": "/Users/nath/gitty/vudgio", "tier": "slow"}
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

DEFAULT_HEARTBEAT_S = 120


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
