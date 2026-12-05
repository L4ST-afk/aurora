#!/usr/bin/env python3
"""评审席：借 review_bridge 拼证据包，再交给 opencode（有手的锁外通道）出票。

为什么要有它：review_bridge 只认 ide／gui／gui2／cli／snapshot 五条通道，带不走
opencode 这一类「本机 CLI ＋ 任意模型」的席。而二副／大副有时只在这个通道上够得着
（2026-12-04：loomy156/GLM-5.3-Flash、nemotron 3.5 lightning 均实测落盘可用）。

分工：
- 证据包仍由 review_bridge 拼（它知道 worktree、回执、闸门输出在哪）；
- 这一层只做三件桥接的事：取 prompt、派给 opencode、按末行 JSON 抽票。

判据不变：末行必须是 {"reviewer_id": ..., "verdict": "pass|fail|abstain|split", ...}；
抽不出票就原样打印回答并补一行 abstain ——「没判」和「判过」不能混。

用法（卡上／crew 里）：
    python3 oc_review.py --reviewer-id second-mate-oc-loomyglm \
        --model loomy156/GLM-5.3-Flash --evidence auto --timeout 300

提示词走文件（`--dry-prompt` 落在 /tmp），不经命令行参数：评审包动辄上万字，
塞进 argv 会被 shell 与长度两头咬。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRIDGE = HERE / "review_bridge.py"
OPENCODE = "/opt/homebrew/bin/opencode"

sys.path.insert(0, str(HERE))
import review_bridge  # noqa: E402


def _dry_prompt(args) -> tuple[str, dict]:
    cmd = [sys.executable, str(BRIDGE), "--provider", "cli", "--model", "relay-dry",
           "--reviewer-id", args.reviewer_id, "--dry-prompt"]
    if args.evidence:
        cmd += ["--evidence", args.evidence]
    if args.ref:
        cmd += ["--ref", args.ref]
    proc = subprocess.run(cmd, cwd=os.getcwd(), capture_output=True, text=True)
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and "prompt_path" in line:
            info = json.loads(line)
            path = info.get("prompt_path") or ""
            if path and Path(path).is_file():
                return Path(path).read_text(encoding="utf-8"), info
            break
    raise SystemExit("oc_review：拿不到证据包（review_bridge --dry-prompt 没落 prompt）" + (proc.stderr or ""))


def _ask(model: str, prompt_path: str, message: str, timeout: int) -> tuple[str, str]:
    cmd = [OPENCODE, "run", message, "-f", prompt_path, "--model", model, "--auto"]
    try:
        proc = subprocess.run(cmd, cwd=os.getcwd(), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "", "opencode 超时"
    out = (proc.stdout or "").strip()
    if not out:
        return "", (proc.stderr or "").strip()[:400] or f"opencode rc={proc.returncode}"
    return out, ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reviewer-id", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--evidence", default="")
    ap.add_argument("--ref", default="")
    ap.add_argument("--timeout", type=int, default=600)
    # crew 探活会往桥类命令末尾追加 --probe：这里必须真派一句最小问再打落档标记，
    # ⛔ 不能只打印一行「在的」——那证明不了通道通。
    ap.add_argument("--probe", action="store_true")
    args = ap.parse_args()

    if args.probe:
        content, why = _ask(args.model, "/dev/null", "只回两个字：在的", args.timeout)
        print("__AUR_LANDING__" + json.dumps({"provider": "opencode", "model": args.model},
                                             ensure_ascii=False))
        return 0 if content else 2

    prompt, info = _dry_prompt(args)
    staged = f"/tmp/review-prompt-{args.reviewer_id}.txt"
    Path(staged).write_text(prompt, encoding="utf-8")
    ask_msg = ("附件是一份已经拼好的评审包：证据、diff、验收条、闸门输出都在里面。"
               "只做判，不要改文件。末行只输出一行 JSON："
               '{"reviewer_id": "<你的 reviewer_id>", "verdict": "pass|fail|abstain|split", "reason": "<一句话>"}')
    content, why = _ask(args.model, staged, ask_msg, args.timeout)
    if not content:
        print(f"oc_review：通道无回话（{why}）")
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "reason": f"opencode 通道不可用：{why}"}, ensure_ascii=False))
        return 0

    obj = review_bridge.parse_verdict(content, args.reviewer_id)
    if obj is None:
        revised, why2 = _ask(args.model, staged,
                             review_bridge.repair_prompt(args.reviewer_id, content), args.timeout)
        if revised:
            obj = review_bridge.parse_verdict(revised, args.reviewer_id)
            content = content + "\n\n—— 重问后 ——\n" + revised
        if obj is None and not revised:
            print(f"oc_review：重问也无回话（{why2}）")

    print(content)
    if obj is not None:
        print(json.dumps(obj, ensure_ascii=False))
    else:
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "reason": "opencode 回答里没有可解析的票"}, ensure_ascii=False))
    print("__AUR_LANDING__" + json.dumps({"model": args.model}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
