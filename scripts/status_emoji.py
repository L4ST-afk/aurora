#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""开行情况 · 纯文字 + emoji 的打印板（2026-12-04 加；同一轮接上 i18n）。

用途：用户问「天明渡现在开行情况／跑到哪了／船队怎么样」时，**原样打印**这一块，
不转成 Markdown 表格、不加 ANSI 颜色、不二次排版。

文案全部走 `i18n.tr()`：`AURORA_LANG=en` 出英文板，缺列回落中文。
状态码／停因 code 是协议字段，⛔ 不翻，只翻它们旁边的人话标签。

数据只读：`.aurora/tasks/*/task.json`、`evidence/receipt.json`、`~/.config/aurora/crew.json`、
以及 `ps` 里的 `aurora.py run --task <id>`。⛔ 不改任何状态、不发船。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import i18n  # noqa: E402

# 停因 code → 表情。code 本身是协议字段（禁译），人话标签在 i18n 表里。
REASON_ICONS = OrderedDict([
    ("attempts_exhausted", "🔥"),
    ("waiting_host_signature", "🧾"),
    ("lane_unavailable", "🛣"),
    ("channel_fault_persistent", "📡"),
    ("host_handoff_invalid", "📦"),
    ("review_identity_mismatch", "🪪"),
    ("preflight_refused", "🚧"),
    ("tests_fail", "🧪"),
    ("reviews_vote", "🗳"),
    ("acceptance_vote", "⚖️"),
    ("goal", "🎯"),
])

# 状态 → (表情, i18n 键)
STATE_VIEW = OrderedDict([
    ("committed", ("✅", "state.committed")),
    ("pending", ("⏳", "state.pending")),
    ("testing", ("🟡", "state.running")),
    ("reviewing", ("🟡", "state.running")),
    ("implementing", ("🟡", "state.running")),
    ("fixing", ("🟡", "state.running")),
    ("waiting", ("🕐", "state.external")),
    ("stuck", ("🔴", "state.stuck")),
    ("cancelled", ("⬜", "state.cancelled")),
    ("ready_to_commit", ("🖊", "state.sign")),
])

ACTIVE = {"testing", "reviewing", "implementing", "fixing"}


def reason_label(code: str) -> str:
    key = f"reason.{code}"
    return i18n.tr(key) if key in i18n.CATALOG else code


def task_rows(repo: Path):
    rows = []
    for path in sorted((repo / ".aurora" / "tasks").glob("*/task.json")):
        try:
            task = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        receipt = {}
        rpath = path.parent / "evidence" / "receipt.json"
        if rpath.is_file():
            try:
                receipt = json.loads(rpath.read_text(encoding="utf-8")) or {}
            except (OSError, ValueError):
                receipt = {}
        rows.append({
            "id": task.get("id") or path.parent.name,
            "state": task.get("state") or "?",
            "reason": receipt.get("reason") or task.get("reason") or "",
            "waiting": (task.get("waiting_on") or receipt.get("waiting_on") or "").strip(),
            "run": (task.get("current_run") or {}).get("started_at") or "",
        })
    return rows


def crew_rows():
    home = Path(os.environ.get("AURORA_CREW_HOME") or (Path.home() / ".config" / "aurora"))
    path = home / "crew.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    seats = []
    for role, icon in (("captain", "🧭"), ("sailor", "⛵"),
                       ("mate", "🧮"), ("second_mate", "🔭")):
        seat = data.get(role) or {}
        model = seat.get("model") or {}
        name = model.get("model") or ""
        provider = model.get("provider") or ""
        host = i18n.tr("crew.host")
        if not name:
            name = host if "host_seat" in str(seat.get("command") or "") else "—"
            provider = ""
        # 宿主席既没 provider 也可能把模型名写成「宿主」：两种都只显示一个词，
        # ⛔ 别输出 `host/宿主` 这种半翻不翻的混写。
        if name in (host, "宿主", "host"):
            shown = host
        else:
            shown = f"{provider}/{name}" if provider and provider != "host" else name
        seats.append((icon, i18n.tr(f"role.{role}"), shown))
    return {"seats": seats, "probed_at": data.get("probed_at"), "probe_ok": data.get("probe_ok")}


def running_ids():
    """从进程表里认出「谁真的在跑」。只读；没有就返回空集。"""
    try:
        proc = subprocess.run(["ps", "-Ao", "command="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return set()
    ids = set()
    for line in (proc.stdout or "").splitlines():
        if "aurora.py" not in line or " run " not in line or "--task" not in line:
            continue
        parts = line.split()
        for i, token in enumerate(parts):
            if token == "--task" and i + 1 < len(parts):
                ids.add(parts[i + 1].strip("\"'"))
    return ids


def join_ids(ids, limit, full):
    if not ids:
        return "—"
    sep = "、" if i18n.lang() == "zh" else ", "
    if full or len(ids) <= limit:
        return sep.join(ids)
    head = sep.join(ids[:limit])
    # ⛔ 这里报的是「还有几张没点出来」，不是总数——报总数会和前面的枚举重复计一遍。
    return f"{head} {i18n.tr('board.and_more', n=len(ids) - limit)}"


def human_age(stamp: str) -> str:
    if not stamp:
        return ""
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return ""
    mins = int((datetime.now(timezone.utc) - when).total_seconds() // 60)
    if mins < 1:
        return "now" if i18n.lang() == "en" else "刚刚"
    if mins < 60:
        return f"{mins}m"
    return f"{mins // 60}h{mins % 60:02d}m"


def signature_buckets(rows, live=()):
    """把「能签字」「还没投票」「在等外部」分开，⛔ 拿停因冒充可放行。

    只有 ready_to_commit 表示机器闸与评审已经放行、可以进入提交签字。
    waiting_host_signature 只表示宿主席尚未投票；goal 红、越界或其他席弃权时，
    它仍然会出现在回执里，所以单列为「待宿主复核」，不承诺签完就过。
    waiting 则是依赖或外部条件未满足，与签字无关。在航卡可能还留着上一轮
    waiting_host_signature 回执，必须按当前状态与进程表排除，⛔ 把旧停因当现状。
    """
    buckets = {"commit": [], "host_review": [], "external": []}
    live = set(live)
    for row in rows:
        if row["state"] in ACTIVE or row["id"] in live:
            continue
        if row["state"] == "ready_to_commit":
            buckets["commit"].append(row)
        elif row["reason"] == "waiting_host_signature":
            buckets["host_review"].append(row)
        elif row["state"] == "waiting":
            buckets["external"].append(row)
    return buckets


def locate_repo(explicit) -> Path | None:
    """找「真正有 .aurora 的那一层」。显式 `--repo` 就只认它，⛔ 不偷偷换地方。"""
    if explicit:
        cand = Path(explicit).expanduser().resolve()
        return cand if (cand / ".aurora").is_dir() else None
    seeds = []
    env = (os.environ.get("AURORA_REPO") or "").strip()
    if env:
        seeds.append(Path(env).expanduser().resolve())
    seeds.append(Path.cwd().resolve())
    seeds.append(Path(__file__).resolve().parent)          # scripts/ → 逐级往上
    # 两道：先找**真有卡**的那一层，再退一步找空仓。
    # ⛔ 只看 `.aurora` 或只看 `.aurora/tasks` 都不够：skill 自己的 `.aurora/tasks`
    # （自检留下的空目录）会把 skill 目录认成一个空仓，于是打出「还没有任务卡」——
    # 看起来像「没卡」，实际是认错了仓（2026-12-04 另一会话踩的就是这个假象）。
    for want_cards in (True, False):
        for seed in seeds:
            for cand in (seed, *seed.parents):
                tasks = cand / ".aurora" / "tasks"
                if not tasks.is_dir():
                    continue
                if want_cards and not any(tasks.glob("*/task.json")):
                    continue
                return cand
    return None


def render(repo: Path, limit: int = 3, full: bool = False) -> str:
    rows = task_rows(repo)
    if not rows:
        return i18n.tr("board.empty")

    counts = Counter(row["state"] for row in rows)
    live = running_ids()
    lines = [i18n.tr("board.title", stamp=datetime.now().strftime("%m-%d %H:%M")), ""]
    lines.append(i18n.tr("board.fleet", n=len(rows)))
    bucket = []
    for state, (icon, key) in STATE_VIEW.items():
        if counts.get(state):
            bucket.append(f"{icon} {i18n.tr(key)} {counts[state]}")
    lines.append("   " + "   ".join(bucket))

    active = [r for r in rows if r["state"] in ACTIVE or r["id"] in live]
    lines.append("")
    lines.append(i18n.tr("board.sailing"))
    if active:
        for row in active[:6]:
            age = human_age(row["run"])
            mark = "🌊" if row["id"] in live else "💤"
            tail = f" · {row['state']}"
            if age:
                tail += f" · {age}"
            lines.append(f"   {mark} {row['id']}{tail}")
        if len(active) > 6:
            lines.append(i18n.tr("board.more_running", n=len(active) - 6))
    else:
        lines.append(i18n.tr("board.idle"))

    signature = signature_buckets(rows, live)
    lines.append("")
    lines.append(i18n.tr("board.awaiting", n=len(signature["commit"])))
    if signature["commit"]:
        lines.append("   " + join_ids([r["id"] for r in signature["commit"]], limit + 2, full))
    if signature["host_review"]:
        lines.append("")
        lines.append(i18n.tr("board.host_review", n=len(signature["host_review"])))
        lines.append("   " + join_ids([r["id"] for r in signature["host_review"]], limit + 2, full))
    if signature["external"]:
        lines.append("")
        lines.append(i18n.tr("board.external_wait", n=len(signature["external"])))
        lines.append("   " + join_ids([r["id"] for r in signature["external"]], limit + 2, full))

    stuck = [r for r in rows if r["state"] == "stuck"]
    if stuck:
        grouped = OrderedDict()
        for row in stuck:
            grouped.setdefault(row["reason"] or "unknown", []).append(row["id"])
        lines.append("")
        lines.append(i18n.tr("board.stuck", n=len(stuck)))
        for code, ids in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
            icon = REASON_ICONS.get(code, "•")
            lines.append(f"   {icon} {reason_label(code)} {len(ids)} · {join_ids(ids, limit, full)}")

    crew = crew_rows()
    if crew:
        lines.append("")
        lines.append(i18n.tr("board.crew"))
        for icon, label, name in crew["seats"]:
            lines.append(f"   {icon} {label} {name}")
        key = "board.probe_ok" if crew.get("probe_ok") else "board.probe_fail"
        line = i18n.tr(key)
        age = human_age(crew.get("probed_at") or "")
        if age:
            line += i18n.tr("board.probe_age", age=age)
        lines.append(line)
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="天明渡开行情况（纯文字＋emoji，只读）")
    parser.add_argument("--repo", default=None,
                        help="仓根（缺省自己找：AURORA_REPO → 当前目录往上 → 本脚本往上）")
    parser.add_argument("--limit", type=int, default=3, help="每类最多点几张卡（默认 3）")
    parser.add_argument("--full", action="store_true", help="不省略，把卡名全列出来")
    parser.add_argument("--lang", choices=list(i18n.SUPPORTED), default=None,
                        help="临时指定语言（等价于 AURORA_LANG，缺省读环境）")
    args = parser.parse_args()
    if args.lang:
        os.environ[i18n.LANG_ENV] = args.lang
    repo = locate_repo(args.repo)
    if repo is None:
        # 报错必须把「该传什么」说全：写 `<repository>` 占位符、或 cwd 是 skill 目录时
        # `--repo .` 都会找不到 .aurora，而旧版只会打一句「还没有任务卡」——
        # 那看起来像「船队空」，实际是走错门（2026-12-04 另一会话踩的就是这个）。
        print(i18n.tr("cli.no_aurora", path=Path(args.repo or ".").resolve()), flush=True)
        print(i18n.tr("cli.no_aurora_hint", script=Path(__file__).resolve()), flush=True)
        return 2
    print(render(repo, max(1, args.limit), args.full), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
