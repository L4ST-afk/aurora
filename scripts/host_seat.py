#!/usr/bin/env python3
"""宿主席（船长＝人）：机器只递票，判词由人签。

为什么要有它（1.30.41）：用户把船长席从外部模型换回宿主之后，「通过权在谁手里」
就变成一句必须落地的话——文献里写「船长是唯一有通过权的评审命令」，而宿主不是
一条命令。折衷只有一种诚实的写法：**命令只负责把宿主已经签下的判词递上去**，
没有签字就投 abstain，⛔ 不替人判、⛔ 不拿实现者的自评充船长。

签字文件（默认）：`<task-dir>/evidence/host-verdict.json`
    {"reviewer_id": "captain-host", "verdict": "pass|fail", "reason": "≤80字",
     "by": "宿主", "at": "2026-11-27T..."}

用法（作为 `review_commands` 里的一条）：
    python3 <skill>/scripts/host_seat.py --role captain --reviewer-id captain-host
用法（宿主自己签字）：
    python3 <skill>/scripts/host_seat.py --role captain --reviewer-id captain-host \
        --sign pass --reason "逐条核过 acceptance 七条，diff 与本机实跑一致"
探活（选角／`crew probe` 用）：
    python3 <skill>/scripts/host_seat.py --role captain --probe
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from itertools import islice
from pathlib import Path

VERDICT_NAME = "host-verdict.json"


def find_task_dir() -> Path | None:
    """找 `.aurora/tasks/<id>`：先按 AURORA_TASK_ID 逐级上溯，再退到 cwd 逐级上溯。

    评审命令的 cwd 是卡的 worktree，`.aurora/tasks/` 住在主仓 ⇒ 只能上溯，
    ⛔ 不能只看当前目录（那是 review_bridge 2026-11-26 踩过的同一个坑）。
    """
    task_id = os.environ.get("AURORA_TASK_ID", "").strip()
    starts = [Path.cwd()]
    repo = os.environ.get("AURORA_REPO", "").strip()
    if repo:
        starts.append(Path(repo))
    for start in starts:
        for base in [start, *islice(start.parents, 6)]:
            if task_id:
                d = base / ".aurora" / "tasks" / task_id
                if d.is_dir():
                    return d
            else:
                tasks = base / ".aurora" / "tasks"
                if tasks.is_dir():
                    return tasks  # 没有卡号时退到目录级，供 --file 指定
    return None


def verdict_path(explicit: str = "") -> Path | None:
    if explicit:
        return Path(explicit).expanduser()
    d = find_task_dir()
    if d is None:
        return None
    return d / "evidence" / VERDICT_NAME


def current_identity(path: Path) -> dict | None:
    record = path.parent.parent / "task.json"
    try:
        task = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    identity = task.get("current_run")
    if not isinstance(identity, dict) or not identity.get("run_id") or identity.get("episode") is None:
        return None
    return {"task_id": str(identity.get("task_id") or task.get("id") or ""),
            "run_id": str(identity["run_id"]), "episode": identity["episode"]}


def note(task_dir: Path, message: str, **fields) -> None:
    """把「岸上」的动作写进这张卡的航海日志（loop.log ＋ loop.jsonl 双写）。

    为什么要写（1.32.x 教师令 2026-11-30）：签字、收工都发生在 `run` 之外，
    以前一个字都不落盘 ⇒ GUI 在这一段是瞎的，人以为卡死在「等签字」。
    ⛔ 只记动作（签了什么、谁签的、一回合一回），⛔ 不动状态、⛔ 不参与裁决。
    ⛔ 也不打 stderr/stdout：宿主席的 stdout 末行要给评审解析。
    """
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        with open(Path(task_dir) / "loop.log", "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {message}\n")
    except OSError:
        pass
    record = {"ts": stamp, "msg": message}
    record.update(fields)
    try:
        with open(Path(task_dir) / "loop.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _worktree_of(task_dir: Path):
    """取本卡 worktree 及其内容指纹。取不到就返回 (None, None)，⛔ 不猜。

    为什么签字要钉指纹（2026-12-01）：run_id 每续一轮就换，票永远对不上，
    形成「签了也 invalid ⇒ 拒修 ⇒ 再停」的死锁（VA 61128VA 实测）。改钉**被测内容**：
    树没变，票就还算数；树变了，旧票自然失效——这比钉调度器分配的 run_id 更贴近「签的是什么东西」。
    """
    try:
        task = json.loads((Path(task_dir) / "task.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    worktree = str(task.get("worktree") or "").strip() or None
    if not worktree or not Path(worktree).is_dir():
        return worktree, None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import aurora  # 懒导入：只在签字/校验时才付这份成本
        return worktree, aurora.worktree_fingerprint(worktree)
    except Exception:
        return worktree, None


def sign(path: Path, reviewer_id: str, verdict: str, reason: str) -> int:
    identity = current_identity(path)
    if not identity or not identity["task_id"]:
        print("当前卡没有可签字的 task/run/episode；先 run --resume 生成本轮身份，再签字。")
        return 2
    path.parent.mkdir(parents=True, exist_ok=True)
    worktree, fingerprint = _worktree_of(Path(path).parent.parent)
    payload = {
        "reviewer_id": reviewer_id,
        "verdict": verdict,
        "reason": reason or "（宿主未写理由）",
        "by": "宿主（人 / 主 agent）",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        **identity,
        "worktree": worktree,
        "worktree_fingerprint": fingerprint,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    note(path.parent.parent, f"岸上签字：{verdict}（{reason or '未写理由'}）",
         event="host_sign", verdict=verdict, reviewer_id=reviewer_id)
    print(f"已签字：{path}")
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", default="captain")
    ap.add_argument("--reviewer-id", default="captain-host")
    ap.add_argument("--file", default="", help="签字文件路径（默认 .aurora/tasks/<id>/evidence/host-verdict.json）")
    ap.add_argument("--sign", choices=["pass", "fail"], help="宿主亲自签字")
    ap.add_argument("--reason", default="")
    ap.add_argument("--probe", action="store_true", help="只报落档，不发判断（选角探活）")
    # 2026-12-04 加：签字要钉本轮 run_id／episode，原先只能靠 AURORA_TASK_ID／
    # AURORA_RUN_ID／AURORA_EPISODE 三个环境变量手填。人手工签时极易填成上一轮的号
    # （引擎停后 run_id 就换），签完仍判 invalid_host_signature，白签一次。
    # `--task <id>` 直接从 `.aurora/tasks/<id>/task.json` 的 current_run 读身份，
    # ⛔ 不猜、⛔ 不拿「此刻的树」比，仍走 current_identity 的同一条路。
    ap.add_argument("--task", default="", help="卡号：从该卡 task.json 的 current_run 读本轮身份")
    args = ap.parse_args()
    if args.task:
        os.environ.setdefault("AURORA_TASK_ID", args.task)

    if args.probe:
        print("__AUR_LANDING__" + json.dumps(
            {"provider": "host", "model": "宿主", "role": args.role, "ok": True},
            ensure_ascii=False))
        return 0

    path = verdict_path(args.file)
    if path is None:
        print("找不到卡的运行目录（.aurora/tasks/<id>）：宿主无从签字。"
              "给 --file 指定签字文件，或在卡的 worktree 里跑。")
    if args.sign:
        if path is None:
            return 2
        return sign(path, args.reviewer_id, args.sign, args.reason)

    if path is None or not path.is_file():
        # 待签也落一行（同一轮只记一次）：否则 GUI 在「等签字」这段完全没有日志。
        try:
            tdir = path.parent.parent if path is not None else find_task_dir()
            ident = current_identity(path) if path is not None else None
            if tdir is not None:
                mark = Path(tdir) / "evidence" / ".host_wait_noted"
                token = (ident or {}).get("run_id", "") + ":" + str((ident or {}).get("episode", ""))
                if not mark.is_file() or mark.read_text(encoding="utf-8").strip() != token:
                    mark.parent.mkdir(parents=True, exist_ok=True)
                    mark.write_text(token, encoding="utf-8")
                    note(tdir, "岸上待签：这一席的通过权在人手里，逐条核完 acceptance 再签",
                         event="host_waiting")
        except OSError:
            pass
        # ⛔ 不替人判：没有签字就 abstain，并说清缺的是哪一份、谁来签。
        print(f"宿主席：没有找到签字文件 {path or '(未定位到卡目录)'}\n"
              f"→ 这一席的通过权在人手里。宿主逐条核完 acceptance 后签：\n"
              f"   python3 {Path(__file__).name} --role {args.role} "
              f"--reviewer-id {args.reviewer_id} --sign pass|fail --reason \"…\"")
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "status": "waiting_host_signature",
                          "reason": "宿主尚未签字（宿主席只递票，不替人判）"},
                         ensure_ascii=False))
        return 0

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"宿主席：签字文件读不出来：{type(exc).__name__}: {exc}")
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "status": "invalid_host_signature",
                          "reason": f"签字文件读不出来（{type(exc).__name__}）"},
                         ensure_ascii=False))
        return 0

    if not isinstance(payload, dict):
        print("宿主席：签字文件不是 JSON 对象")
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "status": "invalid_host_signature", "reason": "签字文件不是 JSON 对象"},
                         ensure_ascii=False))
        return 0
    expected = current_identity(path)
    if os.environ.get("AURORA_RUN_ID"):
        expected = {"task_id": os.environ.get("AURORA_TASK_ID", ""),
                    "run_id": os.environ["AURORA_RUN_ID"],
                    "episode": os.environ.get("AURORA_EPISODE", "")}
    if not expected or not expected.get("task_id") or not expected.get("run_id") or expected.get("episode") in (None, ""):
        print("宿主席：当前运行缺少 task/run/episode，无法确认签字归属")
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "status": "invalid_host_signature", "reason": "当前运行缺少 task/run/episode"},
                         ensure_ascii=False))
        return 0
    mismatched = [f for f in ("task_id", "run_id", "episode")
                  if str(payload.get(f) or "") != str(expected[f])]
    signed_on_same_tree = False
    if set(mismatched) <= {"run_id", "episode"}:
        # 2026-12-01：run_id 每续一轮就换，钉 run_id 等于让票必然过期（VA 实测死锁）。
        # 只要票上钉的**内容指纹**与当前 worktree 一致，就认这张票——episode/run_id 都是调度器发的号，
        # 每续一轮就换一次；把通过权钉在号上，等于让票必然过期（VA 61128VA 实测三轮死锁）。
        # 签的是同一棵树，不是同一次调度。⛔ 树变了仍判 invalid，旧票不许顺延。
        # 2026-12-01 二修：不拿「此刻的树」比，改拿**交接单钉的那棵树**比——
        # 交接单在发船时已被引擎校验过一次；比此刻的树会被跑测试产生的临时件误伤，
        # 出现「签名时对、评审时不对」的假失效（VA 第三轮实测）。
        task_dir = Path(path).parent.parent
        # 2026-12-01 三修：评审阶段引擎的 cwd 是 worktree，`--path` 也可能被指到
        # `<worktree>/evidence/host-verdict.json`——那种路径 parent.parent 是 worktree 本身，
        # 底下没有 task.json ⇒ 交接单读不到 ⇒ 指纹比不了 ⇒ 真票被判「签字不属于当前运行」
        # （VA 61128VA 第五轮实测，票与树指纹其实一致）。落不到卡目录就按 AURORA_TASK_ID 上溯。
        if not (task_dir / "task.json").is_file():
            found = find_task_dir()
            if found is not None:
                task_dir = Path(found)
        handoff_fp = ""
        try:
            handoff = json.loads((task_dir / "evidence" / "implement.done.json").read_text(encoding="utf-8"))
            handoff_fp = str(handoff.get("worktree_fingerprint") or "")
        except (OSError, ValueError):
            handoff_fp = ""
        worktree, current_fp = _worktree_of(task_dir)
        signed_fp = str(payload.get("worktree_fingerprint") or "")
        if signed_fp and handoff_fp and signed_fp == handoff_fp:
            signed_on_same_tree = True
        elif signed_fp and current_fp and signed_fp == current_fp:
            signed_on_same_tree = True
    if mismatched and not signed_on_same_tree:
        field = mismatched[0]
        print(f"宿主席：签字不属于当前运行（{field} 不符）")
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "status": "invalid_host_signature",
                          "reason": f"签字不属于当前运行（{field} 不符）"},
                         ensure_ascii=False))
        return 0

    signed_by = str(payload.get("reviewer_id") or "")
    verdict = str(payload.get("verdict") or "")
    if signed_by != args.reviewer_id:
        # 拿别人的票充自己的，是「同源自评」的另一种变体：⛔ 不认。
        print(f"宿主席：签字文件的 reviewer_id 是 {signed_by!r}，不是 {args.reviewer_id!r}")
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "status": "invalid_host_signature",
                          "reason": f"签字归属不符（{signed_by}）"},
                         ensure_ascii=False))
        return 0
    if verdict not in ("pass", "fail"):
        print(f"宿主席：签字文件里的 verdict={verdict!r} 不合规（只收 pass/fail）")
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "status": "invalid_host_signature",
                          "reason": f"签字 verdict 不合规（{verdict}）"},
                         ensure_ascii=False))
        return 0

    if signed_on_same_tree:
        print(f"宿主席：签字来自同一棵树的上一轮（run_id {payload.get('run_id')} ≠ 本轮 {expected['run_id']}）"
              f"，内容指纹一致 ⇒ 认这张票；树一变即失效")
    print(f"宿主席：读宿主签字 {path}（{payload.get('at', '?')}）")
    print(f"理由：{payload.get('reason', '')}")
    print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": verdict,
                      "status": "host_signed", "reason": str(payload.get("reason") or "")[:80]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
