#!/usr/bin/env python3
"""天明渡 · opt-in 计量器（2026-11-23）。

只做一件事：把**网关侧**的用量日志读进来，算出本卡的可观测成本，写进 `evidence/meter.json`，
并在 `receipt.json` 上追加 `cost_observed`（观测来源写在 `meter.json.cost_source` 里）。

⛔ 硬边：不改 `state`、不改 `ready`、不改 `cost`，也不改 `receipt.cost_source`——
    `receipt.cost_source` 说的是「裁决用成本从哪来」（caller / unknown），
    不该被一次旁证观测改写；观测来源另存，两者不混。观测成本永远只是旁证——
    一旦让它改判，裁决权就从「固定代码路径」跑到了一个外部服务的数字上。
"""
import argparse
import json
import sys
from pathlib import Path

STORE = ".aurora"
ADVISORY = "advisory: 只进证据，不进裁决（不改 state/ready/cost）"


def read_log(path):
    """容忍两种形状：JSONL（每行一个对象）与顶层数组。"""
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            data = json.loads(text)
            return [item for item in data if isinstance(item, dict)]
        except json.JSONDecodeError:
            pass
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def dig(node, dotted):
    for key in dotted.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def candidate_costs(row, cost_key):
    """允许 cost 是数字，或 usage 里常见字段的组合推出来的数字。"""
    value = dig(row, cost_key)
    if isinstance(value, (int, float)):
        return float(value)
    for key in ("cost", "cost_usd", "amount", "spend", "price",
                "usage.cost", "usage.cost_usd", "usage.total_cost", "total_cost"):
        found = dig(row, key)
        if isinstance(found, (int, float)):
            return float(found)
    return None


def main():
    parser = argparse.ArgumentParser(description="Aurora opt-in meter (gateway usage log → evidence)")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--task", required=True)
    parser.add_argument("--log", required=True, help="网关用量日志：JSONL 或 JSON 数组")
    parser.add_argument("--cost-key", default="cost", help="每行里表示成本的字段（支持 a.b 取嵌套）")
    parser.add_argument("--id-key", default="task_id", help="每行里表示卡 id 的字段")
    parser.add_argument("--stage-key", default="stage", help="每行里表示阶段的字段（可缺）")
    parser.add_argument("--include-untagged", action="store_true",
                        help="把没有 id 字段的行也计入（只在你确认日志整份属于这张卡时用）")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    args = parser.parse_args()

    repo = Path(args.repo).resolve()
    directory = repo / STORE / "tasks" / args.task
    task_json = directory / "task.json"
    if not task_json.exists():
        print(f"task not initialized: {args.task}", file=sys.stderr)
        return 2
    log_path = Path(args.log)
    if not log_path.is_absolute():
        log_path = (repo / log_path).resolve()
    if not log_path.exists():
        print(f"log not found: {log_path}", file=sys.stderr)
        return 2

    rows = read_log(log_path)
    task = json.loads(task_json.read_text(encoding="utf-8"))

    matched, skipped, unpriced = [], 0, 0
    for row in rows:
        rid = dig(row, args.id_key)
        if rid is None:
            if not args.include_untagged:
                skipped += 1
                continue
        elif rid != args.task:
            skipped += 1
            continue
        cost = candidate_costs(row, args.cost_key)
        if cost is None:
            unpriced += 1
            continue
        matched.append({"stage": dig(row, args.stage_key), "cost": cost})

    total = round(sum(item["cost"] for item in matched), 6)
    costs_by_stage = {}
    for item in matched:
        key = item["stage"] or "unknown"
        costs_by_stage.setdefault(key, []).append(item["cost"])
    by_stage = {stage: round(sum(costs), 6) for stage, costs in costs_by_stage.items()}

    ceiling = task.get("cost_ceiling")
    over = isinstance(ceiling, (int, float)) and total > ceiling

    meter = {
        "task_id": args.task,
        "log": str(log_path),
        "cost_observed": total,
        "entries": len(matched),
        "skipped": skipped,
        "unpriced": unpriced,
        "by_stage": by_stage,
        "cost_source": "gateway-log",
        "ceiling": ceiling,
        "over_ceiling": over,
        "note": ADVISORY,
    }

    print(f"cost_observed {total}（{len(matched)} 条命中，{skipped} 条跳过，{unpriced} 条无成本字段）")
    if by_stage:
        print("by_stage " + ", ".join(f"{k}={v}" for k, v in sorted(by_stage.items())))
    if over:
        print(f"⚠️ 观测成本 {total} 已超卡上限 {ceiling}；本件不据此改判，请人工定夺")

    if args.dry_run:
        print("(dry-run: 什么都没写)")
        return 0

    evidence = directory / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "meter.json").write_text(json.dumps(meter, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    receipt_path = evidence / "receipt.json"
    if receipt_path.exists():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        state_before = receipt.get("state")
        cost_before = receipt.get("cost")
        snapshot = {k: v for k, v in receipt.items() if k != "cost_observed"}
        receipt["cost_observed"] = total
        after = {k: v for k, v in receipt.items() if k != "cost_observed"}
        if snapshot != after:
            raise SystemExit("refusing: meter mutated receipt fields it must not touch")
        receipt_path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"已回填 receipt.cost_observed（state 仍为 {state_before}，cost 仍为 {cost_before}）")
    else:
        print("receipt.json 还不存在：只写了 evidence/meter.json（等跑完再来一次即可回填）")

    note_path = directory / "loop.log"
    with open(note_path, "a", encoding="utf-8") as handle:
        handle.write(f"meter cost_observed={total} entries={len(matched)} over_ceiling={over}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
