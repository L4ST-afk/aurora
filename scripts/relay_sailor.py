#!/usr/bin/env python3
"""天明渡水手席 · MiniMax-M3.1-Flash 经 :8994 relay 直派。

为什么有这个脚本（2026-11-27）：
- `mcode` CLI 的 401 到 11-25 仍未定位（本地AI通道 43 号档 §七：login 认已登录、auth-state 未过期、
  三种改法全试过仍 401）。⛔ 别再试修 mcode。
- 但同一模型 `MiniMax-M3.1-Flash` 经 `:8994` relay 直派是通的（实测 1.4 s 回话、end_turn）。
- relay 是**纯补全端点**：没有工具能力。所以水手席在这里只能「提名/出稿」，不能改文件、不能 curl 自证。
  ⇒ 事实性清单的核实必须由宿主席做（见 host-notes.md 水手席补席段的判据）。

调用契约（对齐 crew.py 的 relay 范式）：
    提示词走环境变量 `AUR_PROMPT`（不是命令行参数，避免含空格/引号的长串被拆坏）。
    末行输出 `__AUR_LANDING__{"model":"MiniMax-M3.1-Flash"}` 供探活读落档字段。

用法：
    AUR_PROMPT="你的提示词" python3 relay_sailor.py [--max-tokens 12000]
    AUR_PROBE=1 AUR_PROMPT="只回两个字：在的" python3 relay_sailor.py   # 探活形态

退出码：
    0  出稿成功（stdout 是正文）
    2  relay 不可用 / token 快过期
    3  空正文（finish=length，预算被思考吃光 —— 见 43 号档 §三第三坑）
    4  其他错误
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

HEALTH = "http://127.0.0.1:8994/health"
ENDPOINT = "http://127.0.0.1:8994/mavis/api/v1/llm/v1/messages"
MODEL = "MiniMax-M3.1-Flash"


def check_health(min_minutes=5):
    """并发批跑前必做：token 余量不足就别开跑（43 号档 §一.5）。"""
    try:
        with urllib.request.urlopen(HEALTH, timeout=10) as r:
            d = json.loads(r.read())
    except Exception as e:
        print(f"relay /health 不可达：{type(e).__name__}: {e}", file=sys.stderr)
        return None
    if not d.get("ok"):
        print(f"relay /health 不 ok：{d}", file=sys.stderr)
        return None
    left = d.get("token_expires_in_min")
    if isinstance(left, (int, float)) and left < min_minutes:
        print(f"token 只剩 {left:.0f} 分钟，先打开 MiniMax Code 让它自己刷新", file=sys.stderr)
        return None
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt-file", help="可选：从文件读提示词（优先于 AUR_PROMPT）")
    ap.add_argument("--endpoint", default=ENDPOINT,
                    help="Anthropic Messages 端点；写全路径便于 crew.py 按命令内容识别 relay harness")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--max-tokens", type=int, default=12000,
                    help="必须给足：这是推理模型，思考 token 先吃预算（给 20 会空正文）")
    ap.add_argument("--timeout", type=int, default=900)
    args = ap.parse_args()

    if check_health() is None:
        return 2

    if args.prompt_file:
        try:
            prompt = open(args.prompt_file, encoding="utf-8").read()
        except OSError as e:
            print(f"读不到 prompt 文件：{e}", file=sys.stderr)
            return 4
    else:
        prompt = os.environ.get("AUR_PROMPT", "")
    if not prompt.strip():
        print("没有提示词：既没给 --prompt-file，也没有 AUR_PROMPT", file=sys.stderr)
        return 4

    body = json.dumps({
        "model": args.model,
        "max_tokens": args.max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }).encode()

    req = urllib.request.Request(
        args.endpoint, data=body, headers={"Content-Type": "application/json"})

    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code}：{e.read()[:500].decode('utf-8', 'replace')}", file=sys.stderr)
        return 4
    except Exception as e:
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 4

    # 响应里 content 是数组，先有 thinking 再有 text —— 直接取 [0] 会拿到思考块（43 号档 §三）
    text = "".join(c.get("text", "") for c in d.get("content", [])
                   if c.get("type") == "text")

    if not text.strip():
        u = d.get("usage") or {}
        think = (u.get("output_tokens_details") or {}).get("thinking_tokens")
        print(f"空正文：stop_reason={d.get('stop_reason')} thinking_tokens={think} "
              f"max_tokens={args.max_tokens}", file=sys.stderr)
        return 3

    print(text)
    # 落档标记：crew.py 只认这一行读 model 字段（正文里的 JSON 不算）
    print('__AUR_LANDING__' + json.dumps({"model": d.get("model") or args.model}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
