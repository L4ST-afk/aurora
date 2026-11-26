#!/usr/bin/env python3
"""评审桥：把 worktree 里的真实证据拼进提示，再点一个**无手的**外部模型判票。

为什么要有它：`review_commands` 里若只写「读 $PWD 下被改的文件…」，纯 API 模型
（qoder 桥、Loomy 直连）根本读不到文件——它只能凭这句话猜，票是空的。
2026-11-26 实测发现 crew.json 里 mate 的命令正犯此病：提示词叫模型去读，
而模型一侧没有文件系统。这个桥把 diff／验收条／回执自己读出来塞进去，
模型只做「判」，不假装「读」。

用法（在卡上）：
    python3 <skill>/scripts/review_bridge.py --provider qoder --model qwen4-max \
        --reviewer-id mate-qwen4max

约定：末行必须是 {"reviewer_id": ..., "verdict": "pass|fail|abstain", "reason": ...}；
天明渡按末行 JSON 抽票，⛔ 不看退出码。模型没给出合规末行时，本脚本原样打印它的
回答并补一行 abstain——把「没判」与「判过」分开。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
import sys
import urllib.error
import urllib.request
from pathlib import Path

MAX_DIFF = 24000
MAX_FILE = 6000

ENDPOINTS = {
    "qoder": ("http://127.0.0.1:8993/v1/chat/completions", None),
    "loomy": ("https://loomyad.xunfei.cn/api/v1/chat/completions", "loomy_session"),
}


def run(cmd: list[str], cwd: Path) -> str:
    try:
        p = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=60)
        return p.stdout or p.stderr or ""
    except Exception as exc:  # noqa: BLE001
        return f"（取不到：{exc}）"


def task_dir(repo: Path, work: Path, task_id: str) -> Path | None:
    """找这张卡的运行目录（`.aurora/tasks/<id>`）。

    ⛔ 为什么不能只看 `repo`：评审命令的 cwd 是**卡的 worktree**，而 `.aurora/tasks/` 住在主仓；
    `AURORA_REPO` 也未必指到主仓。只看一处就会「找不到验收条款、找不到 evidence」——
    评审席于是只能判 abstain（2026-11-26 两席都这样，白花两票钱）。
    """
    # 卡的 worktree 在 `<主仓>/.aurora/worktrees/<id>`，于是主仓在 work 的「上两三层」。
    # 逐级上溯（限 5 层，⛔ 不扫到根），别写死层数——换布局就失效。
    for start in (work, repo):
        for base in [start, *start.parents[:5]]:
            d = base / ".aurora" / "tasks" / task_id
            if d.is_dir():
                return d
    return None


def main_root(work: Path) -> Path | None:
    """主工作树根：评审常在卡的 worktree 里跑，那里的 `.aurora/` 是空的——
    而验收条款正本在主工作树的 `.aurora/tasks.json`。用 git 的 common-dir 反查，
    不猜目录层级。"""
    out = run(["git", "rev-parse", "--git-common-dir"], work).strip()
    if not out:
        return None
    p = Path(out)
    if not p.is_absolute():
        p = (work / p)
    p = p.resolve()
    return p.parent if p.name == ".git" else p


def acceptance_of(repo: Path, task_id: str, work: Path | None = None) -> list[str]:
    """验收条款：先读主仓卡集，读不到再读卡的 task.json（aurora 落盘时会把条款抄进去）。"""
    work = work or repo
    roots = [repo]
    mr = main_root(work)
    if mr and mr != repo:
        roots.append(mr)
    for root in roots:
      try:
        data = json.loads((root / ".aurora" / "tasks.json").read_text())
        for card in data.get("tasks") or []:
            if card.get("id") == task_id:
                acc = [str(a) for a in (card.get("acceptance") or [])]
                if acc:
                    return acc
      except Exception:  # noqa: BLE001
        continue
    td = task_dir(repo, work, task_id)
    if td and (td / "task.json").is_file():
        try:
            card = json.loads((td / "task.json").read_text())
            return [str(a) for a in (card.get("acceptance") or [])]
        except Exception:  # noqa: BLE001
            pass
    return []


def git_root(work: Path) -> Path:
    """仓库根。评审 cwd 常在卡 worktree 的子目录（skills/<skill>），
    `git diff -- <repo 相对路径>` 在那里跑会因 pathspec 相对 cwd 而**静默返回空**——
    2026-11-26 一张已提交的卡因此被读成「无 diff：实现器可能没落盘」。"""
    out = run(["git", "rev-parse", "--show-toplevel"], work)
    return Path(out.strip() or work)


def changed_paths(work: Path, ref: str = "") -> list[str]:
    """改动清单。默认看工作区（`git status`）；给了 `ref` 就看「该提交相对父提交」——
    已 commit 之后工作区是干净的，不这样指就一张票也评不到东西（2026-11-26 加）。"""
    if ref:
        out = run(["git", "-C", str(git_root(work)), "diff", "--name-only", f"{ref}^", ref], work)
        return [x for x in out.splitlines() if x.strip()]
    out = run(["git", "-C", str(git_root(work)), "status", "--porcelain"], work)
    paths = []
    for line in out.splitlines():
        line = line.rstrip()
        if len(line) > 3:
            paths.append(line[3:])
    return paths


def loomy_token() -> str:
    p = Path.home() / "Library" / "Application Support" / "loomy" / "auth-session.json"
    return json.loads(p.read_text()).get("session", "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["qoder", "loomy", "perch"], default="qoder")
    ap.add_argument("--model", default="qwen4-max")
    ap.add_argument("--reviewer-id", default="bridge")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--evidence", help="运行证据文件（闸门实跑输出）；不给我就只能看代码")
    ap.add_argument("--ref", default="", help="已 commit 的卡用：评这个提交相对父提交（如 e3f844e2）")
    ap.add_argument("--probe", action="store_true",
                    help="只核通道与模型落档：发一句最小问，打印 __AUR_LANDING__ 后退出（选角探活用）")
    args = ap.parse_args()

    if args.probe:
        import urllib.request as _u
        url0, auth0 = ENDPOINTS[args.provider]
        body0 = json.dumps({"model": args.model,
                            "messages": [{"role": "user", "content": "只回两个字：在听"}],
                            "max_tokens": 300}).encode()
        headers0 = {"Content-Type": "application/json"}
        if auth0 == "loomy_session":
            headers0["Authorization"] = "Bearer " + loomy_token()
        req0 = _u.Request(url0, data=body0, headers=headers0)
        try:
            d0 = json.loads(_u.urlopen(req0, timeout=args.timeout).read())
        except Exception as exc:  # noqa: BLE001
            print("probe 起不来：%s: %s" % (type(exc).__name__, exc))
            print(json.dumps({"ok": False}, ensure_ascii=False))
            return 0
        reported = str(d0.get("model") or "")
        print("__AUR_LANDING__" + json.dumps({"provider": args.provider, "model": reported},
                                            ensure_ascii=False))
        return 0

    work = Path(os.getcwd())
    task_id = os.environ.get("AURORA_TASK_ID", "")
    repo = Path(os.environ.get("AURORA_REPO", str(work)))

    top = git_root(work)
    paths = changed_paths(work, args.ref)
    # ⛔ 一刀切 `git diff HEAD | head -24000` 会把排在后面的脚本整段切掉——2026-11-26 两席
    # 都因此说「四个脚本零 diff」（它们确实在改，只是看不见）。改成逐文件各给一份预算。
    # 未跟踪的新文件不进 `git diff HEAD`，这里点名并把正文放到下面的「文件正文」里。
    diff_parts = []
    for rel in paths[:20]:
        base = f"{args.ref}^ {args.ref}" if args.ref else "HEAD"
        d = run(["git", "-C", str(top), "diff", *base.split(), "--", rel], work).strip()
        if d:
            diff_parts.append(d[:MAX_FILE])
        elif (top / rel).is_file():
            diff_parts.append(f"（新增文件（未跟踪）：{rel} —— 正文见下方「文件正文」）")
    diff_blocks = diff_parts          # 逐文件块：配額按文件平分，避免头两个文件吃掉全部预算
    diff = "\n\n".join(diff_parts)[:MAX_DIFF]
    files_block = []
    for rel in paths[:12]:
        f = top / rel
        if not f.is_file():
            f = work / rel
        if f.is_file() and not rel.endswith((".pptx", ".png", ".jpg", ".woff2")):
            try:
                files_block.append(f"### {rel}\n{f.read_text()[:MAX_FILE]}")
            except Exception:  # noqa: BLE001
                pass

    accept = acceptance_of(repo, task_id, work) if task_id else []
    evidence = ""
    if args.evidence == "auto":
        # auto：把任务目录里已有的实跑记录拼起来（ledger.jsonl 的每条 stage 记录 + result.md）。
        # 为什么要自动：评审席 abstain 的大头是「没有运行证据」，靠人手贴文件总会漏。
        td = task_dir(repo, work, task_id) if task_id else None
        evdir = (td / "evidence") if td else None
        if evdir and evdir.is_dir():
            chunks = []
            for name in ("result.md", "ledger.jsonl", "implement.done.json", "verdicts.json"):
                f = evdir / name
                if f.is_file():
                    chunks.append(f"### {name}\n{f.read_text(encoding='utf-8')}")
            # 手跑的 live 产物（如 c-degrade.txt）也要带：⛔ 只认四个固定文件名，
            # 宿主就算把实跑输出写进 evidence/，评审席也看不见 ⇒ 白 abstain（2026-11-26 第五次）。
            for f in sorted(evdir.glob("*")):
                if not f.is_file() or f.name in ("result.md", "ledger.jsonl",
                                                "implement.done.json", "verdicts.json"):
                    continue
                if f.suffix.lower() in (".txt", ".md", ".json", ".log") and f.stat().st_size < 200_000:
                    try:
                        chunks.append(f"### {f.name}\n{f.read_text(encoding='utf-8')}")
                    except Exception:  # noqa: BLE001
                        pass
            evidence = "\n\n".join(chunks)
            # 账本里同一行常被打印两遍（run 阶段 tee + 落盘），去重后才腾得出预算给 diff
            seen, uniq = set(), []
            for line in evidence.splitlines():
                if line in seen and line.strip():
                    continue
                seen.add(line); uniq.append(line)
            keep_words = ('命中', '无解', '误配', '分歧', 'PASS', 'FAIL', 'exit', '族', '式',
                          '↓', '降级', '梁架', '成稿闸', 'manifest', 'versions')
            slim = [ln for ln in uniq
                    if any(w in ln for w in keep_words) or ln.lstrip().startswith('{')]
            evidence = "\n".join(slim) if len(slim) >= 10 else "\n".join(uniq)
    elif args.evidence and os.path.isfile(args.evidence):
        with open(args.evidence, encoding="utf-8") as fh:
            evidence = fh.read()[:MAX_DIFF]
    final_line = (f'末行只输出 JSON：{{"reviewer_id":"{args.reviewer_id}",'
                  '"verdict":"pass|fail|abstain","reason":"≤80字"}')

    def compose(budget: int) -> str:
        """按段分配预算拼提示（1.29.3）。

        为什么不再「整段拼好再切"：perch 走 CLI 传参，超长会挂死，只能截；
        而整段切是**从头往下切**，同一份改动每次都切在同一个字——2026-11-26 三连 abstain
        全是「text.html／_families.json／layouts.css 原文全缺」，因为 diff 段排在证据之后被整体吃掉。
        改成分段配额：头部/验收/改动清单/证据/diff/文件正文 各有一份，谁超谁自己截并留标记，
        这样每一段都能露头，评审席至少能看见「哪些文件改了、改了哪几行」。
        """
        head = [
            f"你是评审席 {args.reviewer_id}（无通过权）。任务卡：{task_id}。",
            "下面是本地脚本读给你的**真实证据**（diff 与文件正文已在下面，你无需也无法读盘）。",
            "逐条判验收是否成立；证据不足就判 abstain，⛔ 不要凭印象给 pass。",
        ]
        accept_block = ["## 验收条款", *[f"- {a}" for a in accept]]
        paths_block = ["## 改动文件", *[f"- {p}" for p in paths[:20]]]
        ev_block = ["## 闸门运行证据（本地实跑输出，不是模型自述）",
                    evidence or "（本轮未附运行证据：凡「必红/必绿」的声明只能判 abstain）"]
        diff_block = ["## diff（git diff HEAD，可能截断）", diff or "（无 diff：实现器可能没落盘）"]

        def split_blocks(blocks, room):
            """验收条点名的文件优先给足，其余只点名。

            为什么不再平分：平分到 13 个文件每个只剩 200 字符，评审席看到的是 13 个「本文件截断」，
            等于什么也没看见（2026-11-26 第四次 abstain 原话：「diff 正文全截断」）。
            评审要判的是条款，条款点名了哪几个文件，就把预算压在那几个文件上。
            """
            if not blocks:
                return ""
            order = sorted(range(len(blocks)),
                           key=lambda i: 0 if any(p in blocks[i].splitlines()[0] for p in paths[:6]) else 1)
            primary = order[:6]
            share = max(room // max(len(primary), 1), 600)
            out, extra = [], []
            for i in order:
                b = blocks[i]
                if i in primary:
                    out.append(b if len(b) <= share else b[:share - 16] + "\n…（本文件 diff 截断）")
                else:
                    extra.append(b.splitlines()[0] if b.splitlines() else "")
            tail = (f"（其余 {len(extra)} 个文件的 diff 未附：只看开头行）\n" + "\n".join(extra)) if extra else ""
            return ("\n\n".join(out) + ("\n\n" + tail if tail else ""))[:room]
        files_block_lines = []
        for block in files_block:
            files_block_lines += ["## 文件正文", block]

        def cap(lines, room):
            text = "\n".join(lines)
            if len(text) <= room:
                return text
            return text[:max(room - 24, 64)] + "\n…（本段因预算截断，上面是开头部分）"

        # 配额（字符）：证据与 diff 各占大头，文件正文压到最小但保命
        q_head, q_accept, q_paths = 420, 1400, 500
        rest = max(budget - q_head - q_accept - q_paths - len(final_line) - 60, 1200)
        q_ev = int(rest * 0.30)
        q_diff = int(rest * 0.55)
        q_files = rest - q_ev - q_diff
        parts = [
            "\n".join(head),
            cap(accept_block, q_accept),
            cap(paths_block, q_paths),
            cap(ev_block, q_ev),
            "## diff（git diff HEAD，可能截断）\n" + split_blocks(diff_blocks, q_diff)
            if diff_blocks else "## diff（git diff HEAD，可能截断）\n（无 diff：实现器可能没落盘）",
            cap(files_block_lines, q_files) if files_block_lines else "",
            final_line,
        ]
        return "\n\n".join([x for x in parts if x])

    prompt = compose(200000)  # HTTP 通道（qoder/loomy）给足；真正受限的是下面 perch 的 CLI 传参

    if args.provider == "perch":
        # perch 是命令行参数传提示：整段 prompt 超长会把进程卡死（600s 实测超时）。
        # 截到 14000 字符：验收条 + 证据 + diff 头部都在，先保住判断所需的部分。
        # ⛔ 截断会砍掉**末尾那句「末行只输出 JSON」**——第一版就踩了：perch 给了大段分析，
        # 桥却说「模型未给出合规末行」⇒ abstain，票白花。截完把末行要求再接回去。
        prompt = compose(26000)  # 分段配额，⛔ 不再整段切片（1.29.3）
        prompt = ("⛔ 不要执行任何命令、不要调用任何工具：你拿不到本机文件系统，"
                  "证据已随提示给全；凭空跑命令只会把评审卡死。\n" + prompt)
        # perch 是 CLI 不是 HTTP：把同一个提示交给它跑，取 stdout 当回答。
        # 为什么要多这一路：评审席要跨公司（qoder=阿里、perch=跨厂池），
        # 同一家两票等于自审。
        cmd = ["perch", "run", prompt, "--model", args.model, "--json"]
        # perch 常有「模型忙」：信封 ok=false、status=failed、error=…busy…。
        # ⛔ 早先把它当成「模型没给合规末行」⇒ abstain，看着像评审席不表态，其实是通道没开工。
        # 对策：识别 busy／status failed 就退避重试（默认 2 次、每次 45s），仍拿不到才 abstain。
        raw, obj, content = "", {}, ""
        for attempt in range(3):
            try:
                # stdin 必须关：perch 会读 stdin 当额外上下文，非交互下会「等待标准输入结束」挂死。
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout,
                                   stdin=subprocess.DEVNULL)
                raw = r.stdout.strip()
                try:
                    obj = json.loads(raw)
                except Exception:
                    obj = {}
                if obj.get("ok") is False or str(obj.get("status")) == "failed":
                    why = str(obj.get("error") or "")
                    if ("busy" in why.lower() or "wait a moment" in why.lower()) and attempt < 2:
                        print(f"评审桥等待：perch 报模型忙，{45 * (attempt + 1)}s 后重试（第 {attempt + 1} 次）")
                        time.sleep(45 * (attempt + 1))
                        continue
                # perch 的信封把正文放在 assistantText（2026-11-26 实测）；早先只认
                # text/content/output，取不到就回落成整个信封 ⇒ 末行永远不是 JSON ⇒ 白判 abstain。
                content = (obj.get("assistantText") or obj.get("text") or obj.get("content")
                           or obj.get("output") or raw)
                break
            except Exception as exc:  # noqa: BLE001
                print(f"评审桥起不来：{type(exc).__name__}: {exc}")
                break
        if not content:
            print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                              "reason": "perch 通道不可用，未形成判断"}, ensure_ascii=False))
            return 0
        return emit(content if isinstance(content, str) else json.dumps(content),
                    args.reviewer_id)

    url, auth = ENDPOINTS[args.provider]
    # ⛔ 1200 对 reasoning 模型不够：qwen3.8-flash 这类会先写 reasoning_content，
    # 预算不够时 content 直接是空串，桥只看到「没给合规末行」⇒ 白判 abstain。
    # 3000 留够「推理 + 末行 JSON」；真超了也还有 reasoning_content 兜底（见下）。
    body = json.dumps({"model": args.model, "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": 3000}).encode()
    headers = {"Content-Type": "application/json"}
    if auth == "loomy_session":
        headers["Authorization"] = "Bearer " + loomy_token()
    # HTTP 通道也会「忙」：loomy 常回 429/502/504。⛔ 早先一律 abstain，
    # 看着像评审席不表态，其实是通道没开工（2026-11-26 一张卡两席都栽在这）。
    # 对策：429/5xx 退避重试（30s、60s），仍失败才 abstain 并写明状态码。
    content = ""
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=body, headers=headers)
            data = json.loads(urllib.request.urlopen(req, timeout=args.timeout).read())
            msg = data["choices"][0]["message"]
            # reasoning 模型（qwen3.8-flash 等）把话写在 reasoning_content 里；
            # content 为空不等于没表态，先回落再判。
            content = (msg.get("content") or msg.get("reasoning_content") or "").strip()
            break
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                print(f"评审桥等待：HTTP {exc.code}，{30 * (attempt + 1)}s 后重试（第 {attempt + 1} 次）")
                time.sleep(30 * (attempt + 1))
                continue
            print(f"评审桥起不来：HTTPError: HTTP Error {exc.code}: {exc.reason}")
            print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                              "reason": f"通道不可用（HTTP {exc.code}），未形成判断"}, ensure_ascii=False))
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"评审桥起不来：{type(exc).__name__}: {exc}")
            print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                              "reason": "通道不可用，未形成判断"}, ensure_ascii=False))
            return 0
    if not content:
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "reason": "通道空回，未形成判断"}, ensure_ascii=False))
        return 0

    return emit(content, args.reviewer_id)


def emit(content: str, reviewer_id: str) -> int:
    if os.environ.get("AUR_BRIDGE_DUMP"):
        # 排障用：模型原话落盘。⛔ 只在显式给了 env 时写，平时不落。
        Path(os.environ["AUR_BRIDGE_DUMP"]).write_text(content, encoding="utf-8")
    print(content)
    last = ""
    for line in reversed(content.splitlines()):
        if line.strip().startswith("{"):
            last = line.strip()
            break
    try:
        obj = json.loads(last)
        if obj.get("verdict") not in ("pass", "fail", "abstain"):
            raise ValueError("verdict 非法")
        obj.setdefault("reviewer_id", reviewer_id)
    except Exception:  # noqa: BLE001
        print(json.dumps({"reviewer_id": reviewer_id, "verdict": "abstain",
                          "reason": "模型未给出合规末行，票作 abstain"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
