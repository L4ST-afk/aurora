#!/usr/bin/env python3
"""确定性假模型：同一输入给同一输出与同一工具调用序列。

为什么要有它（2026-12-02，aurora-cost-proof-p1）：
回归用例里调真模型的那几条，慢（每回合约 2 分钟）、贵、还看机器与供应商脸色
（detach 收尾 5 秒超时那类误判就出在这条线上）。有了它，回归不调真模型也能跑完。

⛔ 三条硬边界：
  1. 产物、日志、回执**必须标明「假模型」**——`fake: true` 与 `model.fake` 双写。
  2. ⛔ 让假模型结果进真实卡产物、证据或 `--json` 真值块冒充真读数。
  3. 真操作照旧真跑：依赖真 git、真子进程、真文件系统的用例不被替换。

用法：
    python3 fake_model.py --prompt "..." --model X          # 打印一回合的 JSON
    python3 fake_model.py --prompt "..." --model X --check  # 自检确定性

确定性来自：输出只由 (prompt, model) 的 sha256 派生，不读时间、不读随机源。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys

FAKE_MARK = "假模型"
FAKE_VERSION = 1

# 固定工具调用序列：同一 prompt 永远给同一串，便于断言
TOOL_SEQUENCE = ("read", "grep", "write")


def _digest(prompt: str, model: str) -> str:
    return hashlib.sha256(f"{FAKE_VERSION}\x00{model}\x00{prompt}".encode("utf-8")).hexdigest()


def respond(prompt: str, model: str) -> dict:
    """一回合的确定性回执。⛔ 不读时钟、不读随机源。"""
    d = _digest(prompt, model)
    # 用摘要前 8 位派生一个稳定但可区分的小整数，避免「所有输入同一输出」
    n = int(d[:8], 16)
    text = "假模型回执 #{}（输入摘要 {}）".format(n % 1000, d[:12])
    return {
        "fake": True,
        "model": {"provider": "fake", "model": model, "fake": True},
        "text": text,
        "tool_calls": [
            {"name": name, "args": {"digest": d[:8], "seq": i}}
            for i, name in enumerate(TOOL_SEQUENCE)
        ],
        "usage": {
            "input_tokens": len(prompt),
            "output_tokens": len(text),
        },
        "finish": "stop",
        "note": FAKE_MARK + "：本回执不来自真实模型，⛔ 不得进真实卡产物或证据",
    }


def validate(reply) -> list:
    """校验一份回执的结构。返回缺什么（空列表＝合格）。

    反向用例的判据就在这里：把回执造坏（缺字段／超长／不返回工具调用），
    依赖它的用例必须红，且是「假模型坏了」而不是「真模型不稳」。
    """
    problems = []
    if not isinstance(reply, dict):
        return ["不是对象"]
    for key in ("fake", "model", "text", "tool_calls", "usage", "finish"):
        if key not in reply:
            problems.append("缺字段 %s" % key)
    if reply.get("fake") is not True:
        problems.append("未标假模型")
    text = reply.get("text")
    if not isinstance(text, str) or not text.strip():
        problems.append("正文为空")
    elif len(text) > 4000:
        problems.append("正文超长 %d" % len(text))
    tools = reply.get("tool_calls")
    if not isinstance(tools, list) or not tools:
        problems.append("不返回工具调用")
    else:
        for i, call in enumerate(tools):
            if not isinstance(call, dict) or not call.get("name"):
                problems.append("工具调用 %d 缺 name" % i)
    usage = reply.get("usage")
    if not isinstance(usage, dict) or "input_tokens" not in usage or "output_tokens" not in usage:
        problems.append("usage 不齐")
    return problems


def check() -> int:
    """自检：同输入同输出、异输入异输出、标明假模型、坏结构必红。"""
    a1 = respond("同一个问题", "m1")
    a2 = respond("同一个问题", "m1")
    b = respond("另一个问题", "m1")
    c = respond("同一个问题", "m2")
    ok_same = a1 == a2
    ok_diff_prompt = a1["text"] != b["text"]
    ok_diff_model = a1["text"] != c["text"]
    ok_marked = a1.get("fake") is True and FAKE_MARK in a1["note"]
    ok_tools = [t["name"] for t in a1["tool_calls"]] == list(TOOL_SEQUENCE)
    ok_valid = validate(a1) == []
    # 反向用例：三种坏结构都必须被抓住（缺字段／超长／不返回工具调用）
    bad_missing = dict(a1); bad_missing.pop("usage", None)
    bad_long = dict(a1); bad_long["text"] = "x" * 5000
    bad_tools = dict(a1); bad_tools["tool_calls"] = []
    ok_bad_missing = bool(validate(bad_missing))
    ok_bad_long = bool(validate(bad_long))
    ok_bad_tools = bool(validate(bad_tools))
    print(json.dumps({
        "same_input_same_output": ok_same,
        "diff_prompt_diff_output": ok_diff_prompt,
        "diff_model_diff_output": ok_diff_model,
        "marked_fake": ok_marked,
        "tool_sequence_stable": ok_tools,
        "valid_ok": ok_valid,
        "bad_missing_caught": ok_bad_missing,
        "bad_long_caught": ok_bad_long,
        "bad_tools_caught": ok_bad_tools,
    }, ensure_ascii=False))
    return 0 if all((ok_same, ok_diff_prompt, ok_diff_model, ok_marked, ok_tools,
                     ok_valid, ok_bad_missing, ok_bad_long, ok_bad_tools)) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="确定性假模型（回归用，⛔ 不冒充真读数）")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--model", default="fake-1")
    ap.add_argument("--check", action="store_true", help="自检确定性")
    args = ap.parse_args()
    if args.check:
        return check()
    print(json.dumps(respond(args.prompt, args.model), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
