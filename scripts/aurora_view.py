#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""天明渡Aurora · 网页端航海日志查看器（只读）。

为什么有它：GUI harness（豆包等）只把 stdout 当回执、且拿到完整输出才回，
`run` 中途的航海日志在会话里看不见（见 references/first-run.md「GUI harness 里的航海日志」）。
本件把 `.aurora/` 里已经落盘的事实搬到一个 1:1 的网页上，实时刷新：
必要信息（状态／轮次／票决／证据）＋航海日志（loop 实时尾巴＋语气层船位块）。

⛔ 只读：不写 `.aurora/` 任何文件、不改 state、不参与裁决、不 commit／push。
语气层（船位／星位／天光／旁白／异象）直接复用 `aurora.py status` 的输出，不另算数字。

用法：
    python3 scripts/aurora_view.py --repo <仓库根> [--port 8765]
    # 浏览器开 http://127.0.0.1:8765/
可选：--font <扇尾胄黑.ttf> --floor <蓝图.jpg> 覆盖本机默认素材路径。

视觉：来雪亭·广寒大道（月面暗色 Frutiger Aero）令牌；黑玻璃、硬水线、1px 光谱边。
背景为泳池焦散 shader，池底马赛克替换为蓝图地形图；全部字体＝扇尾胄黑。
摆放逻辑参考大航海时代港口界面：
右上状态条、右栏信息叠卡、左上事件横幅＋左主卡日志。
"""
from __future__ import annotations

import argparse
import hashlib
import html as _html
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode, urlparse, parse_qs
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
DEFAULT_FONT = SKILL_ROOT / "assets" / "fonts" / "ShanWeiZhouHei-16.ttf"
DEFAULT_FLOOR = Path("/Users/nath/Library/CloudStorage/坚果云-tsingford@qq.com/Ob/Natan/项目题图库/天明渡Aurora/蓝图地形图-handled2.jpg")

CFG = {"repo": None, "font": DEFAULT_FONT, "floor": DEFAULT_FLOOR, "aurora": HERE / "aurora.py"}
# 注意力窗口：GUI 航次胶囊只显示最近 N 个；旧航次不删，仍可从 API/磁盘取回。
ATTENTION_KEEP = 7
_VOICE_CACHE = {}
_VOICE_LOCK = threading.Lock()


def find_repo(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    cur = Path.cwd().resolve()
    for p in [cur, *cur.parents]:
        if (p / ".aurora").is_dir():
            return p
    guess = HERE.parents[2]  # scripts -> skill -> skills -> repo
    if (guess / ".aurora").is_dir():
        return guess
    return cur


def jread(path: Path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def jread_visible(path: Path, errors: list) -> dict:
    """证据坏了要显式报出；⛔ 不能把 JSON 损坏静默画成「尚无证据」。"""
    try:
        with open(path, encoding="utf-8") as fh:
            value = json.load(fh)
        return value if isinstance(value, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        errors.append(f"{path.name} 读取失败：{exc}")
        return {}


def mtime(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def task_dir(repo: Path, tid: str) -> Path:
    return repo / ".aurora" / "tasks" / tid


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def _votes(x) -> list:
    if isinstance(x, list):
        return x
    if isinstance(x, dict):
        if isinstance(x.get("votes"), list):
            return x["votes"]
        return [v for v in x.values() if isinstance(v, dict)]
    return []


def _rev_ok(r) -> bool:
    if not isinstance(r, dict):
        return False
    if r.get("verdict"):
        return r.get("verdict") == "pass" and r.get("valid", True)
    res = r.get("result")
    if isinstance(res, dict):
        return bool(res.get("ok"))
    if isinstance(res, str):
        return '"verdict": "pass"' in res or '"verdict":"pass"' in res
    return False


def _indep(rec, receipt) -> str:
    p = rec.get("independence_policy")
    if isinstance(p, str) and p:
        return p
    ind = receipt.get("independence")
    if isinstance(ind, str) and ind:
        return ind
    if isinstance(ind, dict):
        return ind.get("policy") or "—"
    return "—"


def collect_state(repo: Path) -> dict:
    cards = (jread(repo / ".aurora" / "tasks.json") or {}).get("tasks") or []
    out = []
    total_elapsed = 0.0
    for card in cards:
        tid = card.get("id")
        d = task_dir(repo, tid)
        read_errors = []
        rec = jread_visible(d / "task.json", read_errors)
        receipt = jread_visible(d / "evidence" / "receipt.json", read_errors)
        reviews = _votes(receipt.get("reviews"))
        acc = _votes(receipt.get("acceptance_reviews"))
        rv_pass = sum(1 for r in reviews if _rev_ok(r))
        ac_pass = sum(1 for r in acc if _rev_ok(r))
        attempts = receipt.get("attempts") or rec.get("attempts") or []
        elapsed = 0.0
        ledger = d / "evidence" / "ledger.jsonl"
        jl = d / "loop.jsonl"
        # ledger 记录所有外部命令（实现／构建／测试／评审／目标／多席等）的真实执行耗时；
        # loop.jsonl 的 attempt.elapsed 只含 step/build/test，只能作旧卡回退，不能混加两遍。
        if ledger.exists():
            try:
                for line in ledger.read_text(encoding="utf-8").splitlines():
                    try:
                        row = json.loads(line)
                        value = float(_dict(row).get("elapsed_seconds") or 0)
                        if value >= 0:
                            elapsed += value
                    except (ValueError, TypeError, AttributeError):
                        read_errors.append("ledger.jsonl 有无法识别的耗时行")
            except OSError as exc:
                read_errors.append(f"ledger.jsonl 读取失败：{exc}")
        elif jl.exists():
            try:
                for line in jl.read_text(encoding="utf-8").splitlines():
                    try:
                        e = _dict(json.loads(line)).get("elapsed") or {}
                        elapsed += float(e.get("step", 0)) + float(e.get("build", 0)) + float(e.get("test", 0))
                    except (ValueError, TypeError, AttributeError):
                        continue
            except OSError:
                pass
        total_elapsed += elapsed
        current_state = rec.get("state") or receipt.get("state") or "pending"
        receipt_state = receipt.get("state")
        evidence_stale = bool(receipt and receipt_state and current_state != "committed"
                              and receipt_state != current_state)
        out.append({
            "id": tid,
            "name": rec.get("name") or card.get("name") or tid,
            "state": current_state,
            "receipt_state": receipt_state,
            "evidence_stale": evidence_stale,
            "updated_at": rec.get("updated_at") or receipt.get("updated_at"),
            "branch": rec.get("branch"),
            "description": rec.get("description") or card.get("description") or "",
            "max_attempts": rec.get("max_attempts") or card.get("max_attempts"),
            "attempts_used": receipt.get("attempts_used") or len(attempts),
            "attempts": attempts,
            "reason": receipt.get("reason"),
            "blocking_stage": receipt.get("blocking_stage"),
            "resume_kind": receipt.get("resume_kind"),
            "waiting_on": receipt.get("waiting_on"),
            "build_ok": _dict(receipt.get("build")).get("ok"),
            "test_ok": _dict(receipt.get("test")).get("ok"),
            "goal_status": _dict(receipt.get("goal")).get("status"),
            "reviews_pass": rv_pass, "reviews_total": len(reviews),
            "acc_pass": ac_pass, "acc_total": len(acc),
            "cost_measured": receipt.get("cost_measured"),
            "cost_ceiling": rec.get("cost_ceiling") or card.get("cost_ceiling"),
            "cost_source": receipt.get("cost_source"),
            "independence": _indep(rec, receipt),
            "changes": len(receipt.get("changes") or []),
            "violations": len(receipt.get("violations") or []),
            "warnings": len(receipt.get("warnings") or []),
            "read_errors": read_errors,
            "fingerprint": (receipt.get("fingerprint") or "")[:19],
            "elapsed": round(elapsed, 1),
            "mtime": max(mtime(d / "task.json"), mtime(d / "evidence" / "receipt.json")),
        })
    # 航次按最近活动排序（注意力：GUI 只显示最近 N 个，旧卡仍留在磁盘与 API 里）。
    # 用 task.json / receipt.json 的最大 mtime 当「最近活动」，⛔ 不按 tasks.json 的声明顺序
    # （那顺序是配置顺序，不是航行先后）。
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return {"repo": str(repo), "now": time.time(), "tasks": out, "total_elapsed": round(total_elapsed, 1),
            "attention_keep": ATTENTION_KEEP, "crew": collect_crew(repo)}


# 船员席位的固定中文名与职责（语义来自 references/crew.md）。⛔ 只做展示映射，
# 不重新探活、不改 crew.json——GUI 只读红线。model 从配置读，取不到写「未指派」。
_CREW_SLOTS = (
    ("captain", "船长", "唯一通过权 · 逐条判验收"),
    ("mate", "大副", "第二评审 · 无通过权"),
    ("second_mate", "二副", "第三评审 · 无通过权"),
    ("sailor", "水手", "实现器 · 动手改文件"),
)


def collect_crew(repo: Path) -> list:
    """船员只读展示数据：谁在什么席位、当前模型、职责与备注。⛔ 不探活、不写盘。"""
    crew = None
    try:
        sys.path.insert(0, str(HERE))
        import crew as _crew
        crew = _crew.load(repo)
    except Exception:
        crew = None
    if not isinstance(crew, dict):
        return []
    # 已缓存的探活结论（只读，不重新探）
    cached = {}
    try:
        probe = crew.get("probe_cache") or {}
        cached = (probe.get("roles") if isinstance(probe, dict) else None) or {}
    except Exception:
        cached = {}
    out = []
    for key, cn, duty in _CREW_SLOTS:
        slot = crew.get(key)
        if not isinstance(slot, dict):
            continue
        model = slot.get("model") or {}
        provider = (model.get("provider") or "—") if isinstance(model, dict) else "—"
        model_id = (model.get("model") or "—") if isinstance(model, dict) else "—"
        probe_ok = None
        pr = cached.get(key) if isinstance(cached, dict) else None
        if isinstance(pr, dict):
            probe_ok = pr.get("ok")
        # 只取职责性文字；tier/session_label 是标识不是说明，不当 note 展示。
        note = slot.get("scope") or slot.get("note") or ""
        out.append({
            "key": key, "name": cn, "duty": duty,
            "provider": str(provider), "model": str(model_id),
            "probe_ok": probe_ok, "note": str(note),
        })
    return out


def _keeper_note_raw(rec: dict) -> str:
    """把一条机器日志改写成维护日志员的手记体（显示层，⛔ 不改数据）。

    句式确定性：同一条记录每次生成同一句，不掷骰。机器字段收进方括号真值锚点，
    照 aurora 的「修辞＋锚点」规矩——看不懂隐喻的人读锚点即可。⛔ 不制造数据里没有的数。
    """
    event = rec.get("event") or ""
    msg = str(rec.get("msg") or "").strip()
    stage = rec.get("stage")
    ok = rec.get("ok")
    # stage 已在行首徽章显示，⛔ 不在行尾 anchor 重复一遍（用户 2026-11-27 指出冗余）。
    anchor = "[{}]".format(event) if event else "[记]"

    if event == "attempt":
        n, m = rec.get("attempt"), rec.get("max_attempts")
        head = "第 {} 趟".format(n) if n else "又跑一趟"
        if m:
            head += "/{}".format(m)
        step, build, test = rec.get("step_exit"), rec.get("build_exit"), rec.get("test_exit")
        verdict = []
        if step is not None:
            verdict.append("走船{}".format("顺" if step == 0 else "卡"))
        if build is not None:
            verdict.append("造{}".format("成" if build == 0 else "坏"))
        if test is not None:
            verdict.append("试{}".format("过" if test == 0 else "败"))
        tail = "，".join(verdict) if verdict else "接着试"
        return "{}：{}，{}。{}".format(head, tail, "这趟记下了" if ok else "还没成，再记一笔", anchor)
    if event == "episode":
        reason = rec.get("reason") or "换段"
        return "翻到新的一页（{}）：前头的账都留着，没划掉。{}".format(reason, anchor)
    if event == "result":
        state = msg.split()[-1] if msg else "靠岸"
        return "到了一处港口：{}。{}".format(state, anchor)
    if event == "stop":
        reason = rec.get("reason") or "unknown"
        return "船停下不走了：{}。{}".format(reason, anchor)
    if event == "resume_decision":
        skip = rec.get("skip")
        if skip is True:
            return "接着上一回的桨，没重划。{}".format(anchor)
        return "没抄近路：上一回的凭据不在，只能老实重来。{}".format(anchor)
    if event == "host_implement_required":
        return "等岸上回话：那边改完、放下回执，我再往下走。{}".format(anchor)
    if event == "host_implement_done":
        return "岸上的回执到了，照它接着走，不重复造轮子。{}".format(anchor)
    if event == "review_no_vote":
        return "会审席上没人点头，先不忙改船，换个席位再议。{}".format(anchor)
    if event == "review_fp_drift":
        return "评审看的那页和眼下这页对不上，先停，免得评错。{}".format(anchor)
    # 无 event 的裸行（worktree 路径等）：保留原文，不臆造修辞，也不重复加锚点。
    return msg if msg else anchor


# 行首标记按日志行的语义取词（⛔ 不是统一的占位符）；无 event 的裸行记「记」。
_KEEPER_TAG = {
    "attempt": "趟", "episode": "新段", "result": "靠港", "stop": "停船",
    "resume_decision": "续航", "host_implement_required": "等岸",
    "host_implement_done": "岸信", "review_no_vote": "会审",
    "review_fp_drift": "对不上",
}


# 无 event 的裸行按开头词取语义标记（⛔ 不是统一占位符）。
_KEEPER_MSG_TAG = (
    ("worktree", "泊位"), ("preflight", "预检"), ("resume", "续跑"),
    ("output", "抄录"), ("rework", "返工"), ("escalation", "升级"),
    ("crew", "点名"), ("acceptance", "验收"), ("standard", "换尺"),
    ("船员探活", "点名"),
)


def keeper_note(rec: dict) -> str:
    """维护日志员的一条手记：行首语义标记 + 手记正文 + 行尾真值锚点。

    标记按事件语义取词（试航记「趟」、停船记「停船」、预检记「预检」……），⛔ 不套统一占位符。
    机器原文仍完整保留在 rec["msg"]，前端可切换查看，⛔ 核验不断。
    """
    event = rec.get("event") or ""
    if event:
        tag = _KEEPER_TAG.get(event, "记")
    else:
        msg = str(rec.get("msg") or "")
        tag = next((name for prefix, name in _KEEPER_MSG_TAG if msg.startswith(prefix)), "记")
    return "[{}] {}".format(tag, _keeper_note_raw(rec))


def collect_log(repo: Path, tid: str, offset: int) -> dict:
    d = task_dir(repo, tid)
    jl, ll = d / "loop.jsonl", d / "loop.log"
    lines = []
    if jl.exists():
        raw = jl.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(raw):
            if i < offset:
                continue
            try:
                rec = json.loads(line)
                if not isinstance(rec, dict):
                    rec = {"msg": line}
            except ValueError:
                rec = {"msg": line}
            rec["keeper"] = keeper_note(rec)
            lines.append(rec)
        return {"lines": lines, "next": len(raw), "total": len(raw)}
    if ll.exists():
        raw = ll.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(raw):
            if i < offset:
                continue
            ts, _, msg = line.partition(" ")
            rec = {"ts": ts, "msg": msg}
            rec["keeper"] = keeper_note(rec)
            lines.append(rec)
        return {"lines": lines, "next": len(raw), "total": len(raw)}
    return {"lines": [], "next": 0, "total": 0}


def collect_evidence(repo: Path, tid: str) -> dict:
    """列出某任务 evidence/ 下可跳转的文件（供横幅点击）。只读、限定目录内。"""
    d = task_dir(repo, tid) / "evidence"
    files = []
    if d.is_dir():
        for p in sorted(d.iterdir()):
            if p.is_file() and p.suffix.lower() in (".md", ".json", ".jsonl", ".txt"):
                files.append({"name": p.name, "url": "/evidence/" + tid + "/" + p.name})
    return {"task": tid, "files": files}


def report_data(repo: Path, tid: str) -> dict | None:
    """航次报告的唯一数据源：md 与 HTML 两个渲染器共用，⛔ 不各自重算数字。

    全部复用 collect_state / collect_voice / collect_log；船名/航次号复用 aurora.py
    的纯函数。取不到航次返回 None。⛔ 只读，不写盘。
    """
    state = collect_state(repo)
    card = next((t for t in state.get("tasks", []) if t.get("id") == tid), None)
    if card is None:
        return None

    def yn(v):
        if v is True:
            return "PASS"
        if v is False:
            return "FAIL"
        return "—"

    voice = collect_voice(repo, tid)
    drafts = [l.get("text", "") for l in voice.get("lines", [])
              if str(l.get("text", "")).startswith(("旁白", "异象"))]
    facts = [l.get("text", "") for l in voice.get("lines", [])
             if not str(l.get("text", "")).startswith(("旁白", "异象"))]
    log = collect_log(repo, tid, 0)
    tail = []
    for row in log.get("lines", [])[-12:]:
        msg = row.get("msg") or row.get("text") or row.get("event") or ""
        if msg:
            tail.append(str(msg).strip())
    if not tail:
        tail = ["（本航次暂无 loop 记录）"]

    indep = card.get("independence")
    indep_s = (indep.get("verdict") if isinstance(indep, dict) else indep) or "—"
    # 船名与航次号：复用 aurora.py 的纯函数，⛔ 不另算；取不到就写「不可考」，不编造。
    vessel_s, code_s = "—", "不可考"
    try:
        sys.path.insert(0, str(HERE))
        import aurora as _ar
        vessel_s = _ar.vessel_name()
        code_s = _ar.voyage_code(task_dir(repo, tid)) or "不可考"
    except Exception:
        pass
    return {
        "tid": tid,
        "name": card.get("name") or tid,
        "vessel": vessel_s,
        "code": code_s,
        "state": card.get("state") or "—",
        "branch": card.get("branch") or "—",
        "mtime": (time.strftime("%Y-%m-%d %H:%M", time.localtime(card["mtime"] / 1e9))
                  if card.get("mtime") else "—"),
        "fingerprint": card.get("fingerprint") or "—",
        "build": yn(card.get("build_ok")),
        "test": yn(card.get("test_ok")),
        "goal": card.get("goal_status") or "—",
        "reviews": "{} / {}".format(card.get("reviews_pass"), card.get("reviews_total")),
        "acc": "{} / {}".format(card.get("acc_pass"), card.get("acc_total")),
        "attempts": "{}/{}".format(card.get("attempts_used"), card.get("max_attempts") or "—"),
        "changes": card.get("changes"),
        "violations": card.get("violations"),
        "warnings": card.get("warnings"),
        "independence": indep_s,
        "drafts": drafts,
        "facts": facts,
        "tail": tail,
        "reason": card.get("reason"),
    }


def render_report(repo: Path, tid: str) -> str:
    """把某趟航次渲染成固定 schema 的 md 报告（给 agent / 存档用）。"""
    d = report_data(repo, tid)
    if d is None:
        return "# 航次报告\n\n未找到航次 `{}`。\n".format(tid)
    lines = [
        "# 航次报告 · {}".format(d["name"]),
        "",
        "- 执航船舶：⚓ {}号".format(d["vessel"]),
        "- 航次号：`{}`".format(d["code"]),
        "- 航次 ID（agent 定位用）：`{}`".format(d["tid"]),
        "- 状态：`{}`".format(d["state"]),
        "- 分支：`{}`".format(d["branch"]),
        "- 最近活动：`{}`".format(d["mtime"]),
        "- 指纹：`{}`".format(d["fingerprint"]),
        "",
        "## 闸门",
        "",
        "| 闸门 | 结果 |",
        "| --- | --- |",
        "| 构建 build | {} |".format(d["build"]),
        "| 测试 test | {} |".format(d["test"]),
        "| 目标 goal | {} |".format(d["goal"]),
        "",
        "## 票决与轮次",
        "",
        "- 评审票：{} 通过".format(d["reviews"]),
        "- 验收票：{} 通过".format(d["acc"]),
        "- 轮次：{}".format(d["attempts"]),
        "- 改动文件：{}".format(d["changes"]),
        "- 违规 / 告警：{} / {}".format(d["violations"], d["warnings"]),
        "- 独立性：{}".format(d["independence"]),
        "",
        "## 日志维护员撰稿",
        "",
    ]
    lines += ["- {}".format(x) for x in d["drafts"]] if d["drafts"] else ["- （本航次暂无撰稿）"]
    lines += ["", "## 事实行", ""]
    lines += ["- {}".format(x) for x in d["facts"]] if d["facts"] else ["- （暂无）"]
    lines += ["", "## 事实流摘要（loop 末 12 条）", ""]
    lines += ["- {}".format(x) for x in d["tail"]]
    if d["reason"]:
        lines += ["", "## 停因", "", str(d["reason"])]
    lines += ["", "---", "", "本报告由天明渡 GUI 实时渲染，未落盘。原始证据见 `evidence/`。", ""]
    return "\n".join(lines)


# 航次报告页 CSS：与主 GUI 共用同一套设计语言（月面暗色 Frutiger Aero / 玻璃卡片 /
# 光谱边 / ShanWeiZhouHei），但去掉 shader、轮询与动画，保持静态页轻量。
# 变量与 .card 定义刻意与主页面一致，改主页面配色时这里应同步。
REPORT_CSS = r"""
@font-face{font-family:'ShanWeiZhouHei';src:url('/assets/font.ttf') format('truetype');font-weight:100 900;font-display:swap}
:root{
  --font:'ShanWeiZhouHei','PingFang SC',sans-serif;
  --bg:#05060a;--surface:rgba(255,255,255,.055);
  --text-1:#f1f5f8;--text-2:#b6c2ce;--text-3:#8b98a6;
  --accent:#4a8ae8;--accent-2:#e8b15c;--accent-3:#a9cff5;--accent-ink:#03121a;
  --good:#7fe4bd;--warn:#ffc857;--bad:#f79a6d;
  --spectrum:linear-gradient(90deg,#ff6f91,#ffb968 20%,#f4ef8f 38%,#7fe4bd 56%,#6cc8ff 74%,#a98bff);
  --glass-veil:linear-gradient(rgba(0,0,0,.14),rgba(0,0,0,.14));
  --radius:18px;--radius-sm:12px;
  --shadow:0 18px 50px rgba(0,0,0,.55),0 2px 8px rgba(0,0,0,.45);
  --state:#4a8ae8;--state-hi:#a9e3fd;--state-ink:#000a0f;--state-soft:rgba(74,138,232,.14);--state-edge:rgba(120,170,255,.55);
}
body[data-state="ready"]{--state:#1aa977;--state-hi:#7fe4bd;--state-ink:#03291f;--state-soft:rgba(26,169,119,.16);--state-edge:rgba(8,150,102,.60)}
body[data-state="stuck"]{--state:#f2703f;--state-hi:#ffc6ac;--state-ink:#2a0f04;--state-soft:rgba(242,112,63,.16);--state-edge:rgba(201,63,21,.60)}
body[data-state="idle"]{--state:#8b98a6;--state-hi:#b6c2ce;--state-ink:#05060a;--state-soft:rgba(139,152,166,.14);--state-edge:rgba(139,152,166,.40)}
*{box-sizing:border-box;margin:0;padding:0;font-synthesis:none}
body{background:#05060a;color:var(--text-1);font-family:var(--font);font-weight:500;font-size:14px;line-height:1.6;padding:clamp(14px,3vmin,32px);min-height:100vh}
#wrap{max-width:860px;margin:0 auto;display:flex;flex-direction:column;gap:clamp(10px,1.8vmin,16px)}
.card{position:relative;overflow:hidden;background-image:var(--spectrum),var(--glass-veil),linear-gradient(180deg,rgba(255,255,255,.13) 0 1px,rgba(255,255,255,.035) 2px,rgba(7,11,17,.52) 38%,rgba(4,7,11,.60) 100%);background-size:100% 1px,auto,auto;background-repeat:no-repeat,repeat,repeat;border:1px solid rgba(226,244,255,.22);border-radius:var(--radius);clip-path:inset(0 round var(--radius));box-shadow:inset 0 1px 0 rgba(255,255,255,.55),inset 0 -1px 0 rgba(255,255,255,.10),0 0 0 1px rgba(0,0,0,.65),var(--shadow);padding:1.1em 1.3em}
h1{font-size:1.5em;font-weight:700;line-height:1.25;display:flex;align-items:center;gap:.5em;flex-wrap:wrap}
h1 .badge{font-size:.62em;padding:.15em .7em;border-radius:999px;font-weight:700;color:var(--state-ink);background:var(--state);border:1px solid var(--state-edge)}
h2{font-size:.85em;font-weight:700;color:var(--text-3);letter-spacing:.1em;margin-bottom:.6em}
.caps{display:flex;flex-wrap:wrap;gap:.45em;margin-top:.7em}
.cap{font-size:.82em;font-weight:700;padding:.2em .8em;border-radius:999px;border:1px solid rgba(226,244,255,.26);background:rgba(255,255,255,.05);color:var(--text-1)}
.cap.hi{background:var(--state);color:var(--state-ink);border-color:var(--state-edge)}
.cap .k{color:var(--text-3);font-weight:500;margin-right:.4em}
.cap.hi .k{color:var(--state-ink);opacity:.7}
.kv{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:.5em .9em}
.kv .row{display:flex;justify-content:space-between;align-items:baseline;gap:.7em;background:rgba(255,255,255,.055);border:1px solid rgba(214,236,255,.08);border-radius:var(--radius-sm);padding:.35em .7em}
.kv .k{font-size:.8em;color:var(--text-2);white-space:nowrap}
.kv .v{font-weight:700;overflow-wrap:anywhere;text-align:right}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.9em;color:var(--accent-3)}
.gates{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:.5em}
.gate{display:flex;align-items:center;gap:.5em;background:rgba(255,255,255,.055);border:1px solid rgba(214,236,255,.08);border-radius:var(--radius-sm);padding:.4em .7em}
.gate .ic{width:.6em;height:.6em;border-radius:2px;background:currentColor;box-shadow:inset 0 1px 0 rgba(255,255,255,.35);flex:0 0 auto}
.gate .lab{color:var(--text-2);font-size:.85em}
.gate .res{margin-left:auto;font-weight:700}
.gate.good{color:var(--good)}.gate.bad{color:var(--bad)}.gate.na{color:var(--text-3)}
.gate.good .res,.gate.bad .res,.gate.na .res{color:inherit}
ul{list-style:none;display:flex;flex-direction:column;gap:.3em}
li{position:relative;padding-left:1.1em;color:var(--text-1);overflow-wrap:anywhere}
li::before{content:"";position:absolute;left:.1em;top:.62em;width:.32em;height:.32em;border-radius:50%;background:var(--state)}
li.muted{color:var(--text-3)}li.muted::before{background:var(--text-3)}
li.draft::before{border-radius:1px;background:var(--accent-2)}
.reason{color:var(--warn);overflow-wrap:anywhere}
footer{color:var(--text-3);font-size:.8em;text-align:center;padding:.4em 0}
a{color:var(--accent-3);text-decoration:none}a:hover{text-decoration:underline}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
"""


def render_report_html(repo: Path, tid: str) -> str:
    """航次报告页：用主 GUI 的设计语言渲染 report_data，⛔ 只读，无 JS 无轮询。"""
    d = report_data(repo, tid)
    if d is None:
        return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"UTF-8\">"
                "<title>航次报告</title><style>" + REPORT_CSS + "</style></head><body>"
                "<div id=\"wrap\"><div class=\"card\"><h1>航次报告</h1>"
                "<p class=\"muted\">未找到航次 <code>" + _html.escape(tid) + "</code>。</p>"
                "</div></div></body></html>")

    e = _html.escape  # 磁盘数据一律转义，防注入
    st = str(d["state"]).lower()
    data_state = ("ready" if st in ("committed", "pass", "ready", "done")
                  else "stuck" if st in ("stuck", "blocked", "fail", "failed")
                  else "idle" if st in ("idle", "empty")
                  else "run")

    def gate(label, val):
        cls = "good" if val == "PASS" else "bad" if val == "FAIL" else "na"
        return ('<div class="gate {c}"><span class="ic"></span><span class="lab">{l}</span>'
                '<span class="res">{v}</span></div>').format(c=cls, l=e(label), v=e(val))

    def items(seq, cls="", empty="（暂无）"):
        if not seq:
            return '<li class="muted">' + e(empty) + "</li>"
        return "".join('<li class="{c}">{t}</li>'.format(c=cls, t=e(str(x))) for x in seq)

    caps = (
        '<span class="cap hi"><span class="k">执航</span>⚓ {vessel}号</span>'
        '<span class="cap"><span class="k">航次号</span>{code}</span>'
        '<span class="cap"><span class="k">状态</span>{state}</span>'
    ).format(vessel=e(d["vessel"]), code=e(d["code"]), state=e(d["state"]))

    kv = "".join(
        '<div class="row"><span class="k">{k}</span><span class="v">{v}</span></div>'.format(k=e(k), v=val)
        for k, val in (
            ("航次 ID", "<code>" + e(d["tid"]) + "</code>"),
            ("分支", "<code>" + e(d["branch"]) + "</code>"),
            ("最近活动", e(d["mtime"])),
            ("指纹", "<code>" + e(d["fingerprint"]) + "</code>"),
            ("评审票", e(d["reviews"]) + " 通过"),
            ("验收票", e(d["acc"]) + " 通过"),
            ("轮次", e(d["attempts"])),
            ("改动文件", e(str(d["changes"]))),
            ("违规 / 告警", e(str(d["violations"])) + " / " + e(str(d["warnings"]))),
            ("独立性", e(d["independence"])),
        )
    )

    gates = "".join((gate("构建 build", d["build"]), gate("测试 test", d["test"]),
                     gate("目标 goal", d["goal"])))

    reason_html = ""
    if d["reason"]:
        reason_html = ('<div class="card"><h2>停 因</h2>'
                       '<div class="reason">{t}</div></div>').format(t=e(str(d["reason"])))

    body = (
        '<div id="wrap">'
        '<div class="card"><h1>航次报告 · {name}<span class="badge">{state}</span></h1>'
        '<div class="caps">{caps}</div></div>'
        '<div class="card"><h2>概 览</h2><div class="kv">{kv}</div></div>'
        '<div class="card"><h2>闸 门</h2><div class="gates">{gates}</div></div>'
        '<div class="card"><h2>日志维护员撰稿</h2><ul>{drafts}</ul></div>'
        '<div class="card"><h2>事实行</h2><ul>{facts}</ul></div>'
        '<div class="card"><h2>事实流摘要 · loop 末 12 条</h2><ul>{tail}</ul></div>'
        '{reason}'
        '<footer>本报告由天明渡 GUI 实时渲染，未落盘 · <a href="/">返回航海日志</a></footer>'
        '</div>'
    ).format(name=e(d["name"]), state=e(d["state"]), caps=caps, kv=kv, gates=gates,
             drafts=items(d["drafts"], "draft", "（本航次暂无撰稿）"),
             facts=items(d["facts"], "", "（暂无）"),
             tail=items(d["tail"], "", "（本航次暂无 loop 记录）"),
             reason=reason_html)

    return ('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>航次报告 · {name}</title><style>{css}</style></head>'
            '<body data-state="{ds}">{body}</body></html>').format(
                name=e(d["name"]), css=REPORT_CSS, ds=data_state, body=body)


_DRAFT_KEYS = ("旁白", "异象")
_AURORA_MOD = None


def _supplement_draft(repo: Path, tid: str, lines: list) -> None:
    """status 输出没有撰稿行时，用 aurora.py 自己的文案池确定性补一条旁白。

    ⛔ 不另写文案、不复制池：import aurora 复用 atmosphere_line，seed 仍由 task_id 决定。
    只在「一条撰稿都没有」时补，避免把 aurora.py 原本掷骰出的真实现场稿冲掉。
    补的句子前面加「补记」标记，读的人知道这是日志维护员后补的，不是现场实录。
    传 directory=task_dir(...)：agent 若写过 flavor 槽（旁白），补记优先演绎那一句，
    没写或没过校验才回落固定池——与现场旁白同一口径，补记也开放给 agent。
    """
    global _AURORA_MOD
    if any(any(str(l.get("text", "")).startswith(k) for k in _DRAFT_KEYS) for l in lines):
        return
    try:
        if _AURORA_MOD is None:
            sys.path.insert(0, str(HERE))
            import aurora as _aurora
            _AURORA_MOD = _aurora
        mod = _AURORA_MOD
        # 强制出句：always 绕过掷骰；state 借 reviewing 让 atmosphere_line 不因 pending 早退。
        # seed 仍只由 task_id 拼成，确定性不变，同一张卡每次补的都是同一句。
        old = os.environ.get("AURORA_ATMOSPHERE")
        os.environ["AURORA_ATMOSPHERE"] = "always"
        try:
            got = mod.atmosphere_line({"id": tid, "state": "reviewing"}, {},
                                      directory=task_dir(repo, tid))
        finally:
            if old is None:
                os.environ.pop("AURORA_ATMOSPHERE", None)
            else:
                os.environ["AURORA_ATMOSPHERE"] = old
        if got and got[0]:
            lines.append({"text": "旁白  补记 · " + str(got[0]), "anchors": "atmosphere"})
    except Exception:
        pass  # 补记失败不影响正常日志显示


def collect_voice(repo: Path, tid: str) -> dict:
    d = task_dir(repo, tid)
    key = (
        tid, mtime(d / "task.json"), mtime(d / "evidence" / "receipt.json"),
        mtime(d / "evidence" / "atmosphere.txt"), mtime(d / "evidence" / "atmosphere.en.txt"),
        mtime(d / "evidence" / "anomaly.txt"), mtime(d / "evidence" / "anomaly.en.txt"),
        time.localtime().tm_hour,
    )
    with _VOICE_LOCK:
        hit = _VOICE_CACHE.get(key)
        if hit:
            return hit
    lines = []
    try:
        proc = subprocess.run(
            [sys.executable, str(CFG["aurora"]), "--repo", str(repo), "status", "--task", tid],
            capture_output=True, text=True, timeout=25,
        )
        text = proc.stdout or ""
        idx = text.find("—— 航海日志")
        if idx >= 0:
            for line in text[idx:].splitlines():
                line = line.rstrip()
                if not line or line.startswith("——"):
                    continue
                m = re.search(r"\s+\[([^\]]+)\]\s*$", line)
                anchors = m.group(1) if m else ""
                body = line[: m.start()] if m else line
                lines.append({"text": body.strip(), "anchors": anchors})
    except (OSError, subprocess.SubprocessError):
        lines = []
    _supplement_draft(repo, tid, lines)
    result = {"lines": lines}
    with _VOICE_LOCK:
        _VOICE_CACHE.clear()
        _VOICE_CACHE[key] = result
    return result


HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>天明渡 · 航海日志</title>
<style>
@font-face{font-family:'ShanWeiZhouHei';src:url('/assets/font.ttf') format('truetype');font-weight:100 900;font-display:swap}
:root{
  --font:'ShanWeiZhouHei','PingFang SC',sans-serif;
  /* 来雪亭·广寒大道：月面暗色 Frutiger Aero；颜色只留在人造物与 1px 光谱边 */
  --bg:#05060a;--surface:rgba(255,255,255,.055);
  --aero-ring:0 0 0 1px rgba(120,170,255,.30);
  --text-1:#f1f5f8;--text-2:#b6c2ce;--text-3:#8b98a6;
  --accent:#4a8ae8;--accent-2:#e8b15c;--accent-3:#a9cff5;--accent-ink:#03121a;
  --good:#7fe4bd;--warn:#ffc857;--bad:#f79a6d;
  --spectrum:linear-gradient(90deg,#ff6f91,#ffb968 20%,#f4ef8f 38%,#7fe4bd 56%,#6cc8ff 74%,#a98bff);
  --glass-veil:linear-gradient(rgba(0,0,0,.14),rgba(0,0,0,.14));
  --bar-track:linear-gradient(180deg,rgba(214,240,251,.20),rgba(214,240,251,.08) 44%,rgba(0,0,0,.42));
  --bar-fill:linear-gradient(180deg,rgba(198,222,255,.92),rgba(96,158,246,.90) 13%,rgba(52,110,210,.88) 46%,rgba(20,58,150,.92) 80%,rgba(10,32,96,.96));
  --bar-fill-gloss:linear-gradient(180deg,rgba(255,255,255,.94) 0,rgba(255,255,255,.80) 6px,rgba(255,255,255,.24) 7px 12px,rgba(255,255,255,.04) 13px 30%,rgba(255,255,255,0) 58%,rgba(255,255,255,.10) 100%);
  --radius:18px;--radius-sm:12px;
  --shadow:0 18px 50px rgba(0,0,0,.55),0 2px 8px rgba(0,0,0,.45);
  --fs:clamp(11px,1.55vmin,15px);
}
*{box-sizing:border-box;margin:0;padding:0;font-synthesis:none}
html,body{height:100%}
body{background:#05060a;display:grid;place-items:center;font-family:var(--font);font-weight:500;color:var(--text-1);font-size:var(--fs);line-height:1.55;overflow:hidden}
#stage{position:relative;width:min(100vw,100vh);aspect-ratio:1/1;overflow:hidden;background:#2a6f86;--state:#4a8ae8;--state-hi:#a9e3fd;--state-ink:#000a0f;--state-soft:rgba(74,138,232,.14);--state-edge:rgba(120,170,255,.55)}
#stage[data-state="ready"]{--state:#1aa977;--state-hi:#7fe4bd;--state-ink:#03291f;--state-soft:rgba(26,169,119,.16);--state-edge:rgba(8,150,102,.60);--bar-fill:linear-gradient(180deg,#d8ffe9,#54cf9d 18%,#1aa977 50%,#0b8459 82%,#075d40)}
#stage[data-state="stuck"]{--state:#f2703f;--state-hi:#ffc6ac;--state-ink:#2a0f04;--state-soft:rgba(242,112,63,.16);--state-edge:rgba(201,63,21,.60);--bar-fill:linear-gradient(180deg,#ffe2d1,#f79a6d 18%,#f2703f 50%,#c93f15 82%,#8e2e0c)}
#stage[data-state="idle"]{--state:#8b98a6;--state-hi:#b6c2ce;--state-ink:#05060a;--state-soft:rgba(139,152,166,.14);--state-edge:rgba(139,152,166,.40);--bar-fill:linear-gradient(180deg,#e7eaed,#8b98a6 50%,#5b636c)}
canvas,#still{position:absolute;inset:0;width:100%;height:100%}
#still{background:url('/assets/floor.jpg') center/cover}
#still .sway{position:absolute;inset:-20%;background:radial-gradient(22% 14% at 24% 30%,rgba(255,255,255,.35),transparent 70%),radial-gradient(18% 26% at 62% 44%,rgba(255,255,255,.28),transparent 70%);animation:sway 12.86s ease-in-out infinite}
@keyframes sway{0%,100%{transform:translate3d(-3%,2%,0)}50%{transform:translate3d(4%,-3%,0) scale(1.06)}}
#live{position:absolute;inset:0;opacity:0;transition:opacity .7s}
#live.on{opacity:1}
@media (prefers-reduced-motion:reduce){#still .sway{animation:none}}

#ui{position:absolute;inset:0;z-index:2;padding:clamp(12px,3vmin,28px);display:grid;grid-template-columns:1fr minmax(230px,34%);grid-template-rows:auto 1fr;gap:clamp(10px,1.8vmin,18px);grid-template-areas:"banner strip" "log side"}
.card{position:relative;overflow:hidden;background-image:var(--spectrum),var(--glass-veil),linear-gradient(180deg,rgba(255,255,255,.13) 0 1px,rgba(255,255,255,.035) 2px,rgba(7,11,17,.52) 38%,rgba(4,7,11,.60) 100%);background-size:100% 1px,auto,auto;background-repeat:no-repeat,repeat,repeat;border:1px solid rgba(226,244,255,.22);border-radius:var(--radius);clip-path:inset(0 round var(--radius));box-shadow:inset 0 1px 0 rgba(255,255,255,.55),inset 0 -1px 0 rgba(255,255,255,.10),0 0 0 1px rgba(0,0,0,.65),var(--shadow)}
/* 淡黑 veil 是叠加层，不替换原黑玻璃；外侧 #side 始终透明，不再出现整块垫底 */

#strip{grid-area:strip;align-self:start;justify-self:end;display:flex;align-items:center;gap:1.2em;padding:.5em 1.2em;border-radius:999px;clip-path:inset(0 round 999px);font-size:.92em}
#strip .seg{display:flex;align-items:center;gap:.45em;white-space:nowrap}
#strip .div{width:1px;height:1.1em;background:rgba(214,236,255,.18)}
#strip b{font-weight:700;color:var(--state-hi)}
.badge{padding:.1em .7em;border-radius:999px;font-weight:700;font-size:.85em;color:var(--state-ink);background:var(--state)}

#banner{grid-area:banner;align-self:start;justify-self:start;max-width:100%;padding:.55em 1.4em;border-radius:999px;font-weight:700;font-size:1.05em;color:var(--text-1);position:relative;overflow:hidden;border:1px solid rgba(226,244,255,.16);box-shadow:inset 0 1px 0 rgba(255,255,255,.50),inset 0 -2px 0 rgba(0,0,0,.45),0 8px 20px rgba(0,0,0,.45)}
#banner::before{content:"";position:absolute;left:7%;right:7%;top:3px;height:calc(50% - 4px);border-radius:999px;background:linear-gradient(180deg,rgba(255,255,255,.40),rgba(255,255,255,.16) 42%,rgba(255,255,255,0));pointer-events:none}
#banner::after{content:"";position:absolute;inset:0;border-radius:inherit;padding:1px;pointer-events:none;background:conic-gradient(from 200deg,#bfe0ff,#4a8ae8 30%,#e8b15c 66%,#fff 86%,#bfe0ff);-webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);-webkit-mask-composite:xor;mask-composite:exclude}
#banner.run{background:linear-gradient(180deg,#a9e3fd,#3aa6e0 20%,#1478b0 60%,#4aa8c8 90%,#b6e9f7);color:#000a0f;border-color:rgba(9,84,124,.55)}
#banner.ready{background:linear-gradient(180deg,#9fe9c6,#1aa977 20%,#0b8459 60%,#4fc394 90%,#b0ecd2);color:#03291f;border-color:rgba(8,96,66,.55)}
#banner.stuck{background:linear-gradient(180deg,#ffc6ac,#f2703f 20%,#c93f15 60%,#d7833f 90%,#ffd9bd);color:#2a0f04;border-color:rgba(150,52,14,.55)}
#banner.pop{animation:pop .28s ease}
@keyframes pop{0%{transform:scale(.96)}60%{transform:scale(1.02)}100%{transform:scale(1)}}

#log{grid-area:log;display:flex;flex-direction:column;min-height:0;padding:1.1em 1.3em}
#log h2{font-size:1.05em;font-weight:700;display:flex;align-items:center;gap:.6em;margin-bottom:.6em}
#log h2 .src{font-size:.75em;color:var(--text-3);font-weight:500;letter-spacing:.06em}
#logmode{display:flex;gap:.35em;margin-left:auto}
#logmode button{font-family:var(--font);font-size:.72em;font-weight:700;padding:.12em .6em;border-radius:999px;border:1px solid rgba(226,244,255,.24);background:rgba(255,255,255,.05);color:var(--text-2);cursor:pointer;white-space:nowrap}
#logmode button.on{background:rgba(232,177,92,.18);color:var(--accent-2);border-color:rgba(232,177,92,.5)}
.ln .m.keeper{color:var(--text-1)}
.ln .m .tag{color:var(--accent-2);font-weight:700}
#voice{border-bottom:1px solid rgba(214,236,255,.18);padding-bottom:.6em;margin-bottom:.6em;display:flex;flex-direction:column;gap:.28em}
.vline{display:flex;gap:.6em;align-items:baseline;font-size:.92em}
.vline .k{flex:0 0 3.2em;font-weight:700;color:var(--state-hi)}
.vline .t{color:var(--text-1)}
.vline .a{margin-left:auto;flex:0 0 auto;font-size:.72em;color:var(--text-3);background:var(--state-soft);border:1px solid var(--state-edge);border-radius:6px;padding:0 .5em;white-space:nowrap}
.vline.odd .k{color:var(--accent-2)}.vline.odd .t{color:var(--text-2)}
#stream{flex:1;min-height:0;overflow-y:auto;display:flex;flex-direction:column;gap:.3em;scrollbar-width:thin;scrollbar-color:rgba(139,152,166,.5) transparent;overflow-anchor:none}
.ln{display:flex;gap:.7em;align-items:baseline;font-size:.9em;animation:fade .2s ease}
/* 类选择器 display:flex 会压过 UA 的 [hidden]{display:none}；过滤切换必须显式钉死 */
.vline[hidden],.ln[hidden]{display:none}
@keyframes fade{from{opacity:0;transform:translateY(3px)}to{opacity:1}}
.ln .ts{flex:0 0 auto;color:var(--text-3);font-size:.8em}
.ln .m{color:var(--text-1);word-break:break-all}
.ln.ok .m{color:var(--good)}.ln.bad .m{color:var(--bad)}.ln.res .m{font-weight:700}
.ln.draft .m{color:var(--accent-2);font-style:italic}
.ln .st{color:var(--state-hi);font-weight:700;margin-right:.55em}
#idle{color:var(--text-3);font-size:.85em;padding:.4em 0}
.empty{color:var(--text-2);padding:1em 0}

#side{grid-area:side;display:flex;flex-direction:column;gap:clamp(8px,1.4vmin,14px);min-height:0;overflow-y:auto;scrollbar-width:thin;scrollbar-color:rgba(139,152,166,.5) transparent;background:none!important;border:0!important;box-shadow:none!important;filter:none!important}
#side::before,#side::after{content:none!important;display:none!important;background:none!important;box-shadow:none!important}
#side .card{padding:.9em 1.1em}
#head .name{font-size:1.15em;font-weight:700;line-height:1.25}
#head .coord{font-size:.8em;color:var(--text-3);margin-top:.2em}
#tasks{display:flex;flex-wrap:wrap;align-items:center;gap:.4em;margin-top:.6em}
.tasks-lab{flex:0 0 100%;font-size:.72em;color:var(--text-3);letter-spacing:.06em}
#tasks button{font-family:var(--font);font-size:.75em;font-weight:700;padding:.2em .8em;border-radius:999px;border:1px solid rgba(226,244,255,.26);background:rgba(255,255,255,.05);color:var(--text-1);cursor:pointer}
#tasks button.on{background:var(--state);color:var(--state-ink);border-color:var(--state-edge);box-shadow:0 0 0 2px var(--state-soft)}
#tasks button.more{border-style:dashed;color:var(--text-2)}
.tasks-more{display:flex;flex-wrap:wrap;gap:.4em;flex:0 0 100%}
.tasks-more[hidden]{display:none}
.tasks-more button{font-size:.7em}
.stats{display:grid;grid-template-columns:1fr 1fr;gap:.5em .9em}
.stat{display:flex;justify-content:space-between;align-items:baseline;gap:.5em;background:rgba(255,255,255,.055);border:1px solid rgba(214,236,255,.08);border-radius:var(--radius-sm);padding:.35em .7em}
.stat .k{font-size:.78em;color:var(--text-2);white-space:nowrap}
.stat .v{font-weight:700;font-size:.92em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sec{font-size:.8em;font-weight:700;color:var(--text-3);letter-spacing:.08em;text-align:center;margin-bottom:.5em}
.bar{margin-bottom:.55em}
.bar .lab{display:flex;justify-content:space-between;font-size:.78em;color:var(--text-2);margin-bottom:.2em}
.bar .track{height:.6em;border-radius:999px;background:var(--bar-track);box-shadow:inset 0 1px 2px rgba(0,0,0,.65);overflow:hidden}
.bar .fill{height:100%;border-radius:999px;background:var(--bar-fill-gloss),var(--bar-fill);box-shadow:inset 0 1px 0 rgba(255,255,255,.86),0 0 0 1px var(--state-edge),0 6px 16px rgba(0,0,0,.55);transition:width .4s ease}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:.45em}
.chip{display:flex;align-items:center;gap:.5em;background:rgba(255,255,255,.055);border:1px solid rgba(214,236,255,.08);border-radius:var(--radius-sm);padding:.35em .7em;font-size:.82em}
.chip .ic{display:inline-block;flex:0 0 .62em;width:.62em;height:.62em;border-radius:2px;background:currentColor;box-shadow:inset 0 1px 0 rgba(255,255,255,.35)}
.chip.good .ic{color:var(--good)}.chip.bad .ic{color:var(--bad)}.chip.na .ic{color:var(--text-3)}
.evid-error,.evid-history{grid-column:1/-1;border-radius:var(--radius-sm);padding:.45em .65em;font-size:.75em;overflow-wrap:anywhere}
.evid-error{color:#ffd9bd;background:rgba(120,32,20,.42);border:1px solid rgba(247,154,109,.45)}
.evid-history{color:var(--text-2);background:rgba(139,152,166,.10);border:1px solid rgba(139,152,166,.30)}
/* 航况：左侧窄进度条（离散小数字不需要长条），右侧证据 chip，两栏并列 */
.cond-body{display:grid;grid-template-columns:minmax(0,1fr) auto minmax(0,1.35fr);align-items:center;gap:.55em}
.cond-body #votes{min-width:0}
.cond-body #evid{min-width:0}
.cond-rule{width:1px;height:100%;min-height:3.2em;background:linear-gradient(180deg,transparent,rgba(214,236,255,.22),transparent);margin:0}
.cond-body .bar{margin-bottom:.5em}
.cond-body .bar:last-child{margin-bottom:0}
.cond-body .bar .lab{font-size:.72em}
.cond-body .grid{gap:.35em}
.cond-body .chip{padding:.28em .5em;font-size:.74em;gap:.4em}
.cond-body .chip .ic{width:.5em;height:.5em;flex-basis:.5em}
.cond-body .evid-error,.cond-body .evid-history{grid-column:1/-1}
.crew{display:flex;flex-direction:column;gap:.4em}
.crew .seat{display:grid;grid-template-columns:auto 1fr;gap:.1em .6em;align-items:baseline;background:rgba(255,255,255,.045);border:1px solid rgba(214,236,255,.08);border-radius:var(--radius-sm);padding:.35em .65em}
.crew .seat .who{font-weight:700;font-size:.85em;white-space:nowrap}
.crew .seat .who .dot{display:inline-block;width:.5em;height:.5em;border-radius:50%;margin-right:.4em;vertical-align:baseline;background:var(--text-3)}
.crew .seat.ok .who .dot{background:var(--good)}
.crew .seat.bad .who .dot{background:var(--bad)}
.crew .seat .model{font-size:.78em;color:var(--accent-3);overflow-wrap:anywhere;text-align:right}
.crew .seat .duty{grid-column:1/-1;font-size:.72em;color:var(--text-2)}
.crew .seat .note{grid-column:1/-1;font-size:.7em;color:var(--text-3);overflow-wrap:anywhere}
.crew .empty{font-size:.8em;color:var(--text-3)}
#err{position:absolute;z-index:3;left:50%;bottom:2%;transform:translateX(-50%);background:rgba(120,20,36,.88);color:#fff;border:1px solid rgba(255,122,138,.55);border-radius:999px;padding:.3em 1.2em;font-size:.8em;display:none}
/* 浏览器表面上主题：焦点环与选区（浮龟 craft-floor §7 / review-rubric §1） */
button:focus-visible{outline:2px solid var(--state-hi);outline-offset:2px}
::selection{background:var(--state);color:var(--state-ink)}
/* 窄屏：方形舞台 + 两栏 grid 会把日志压成竖排单字。改成纵向可滚单栏，视觉沿用原卡片。 */
@media (max-width:700px){
  html,body{height:auto;overflow:auto}
  body{display:block;padding:10px;font-size:14px}
  /* 窄屏不再让 vmin 把 em 子项拖到 8px 以下 */
  #stage{--fs:14px}
  /* 日志压在会动的焦散上：加深实底，把可读性从背景手里拿回来 */
  #log{background-image:var(--spectrum),linear-gradient(180deg,rgba(6,10,16,.90),rgba(4,7,11,.94))}
  #stage{width:100%;aspect-ratio:auto;min-height:calc(100vh - 20px);overflow:visible}
  #ui{position:relative;inset:auto;display:flex;flex-direction:column;gap:10px;padding:10px}
  #banner{align-self:flex-start}
  #strip{align-self:stretch;justify-self:auto;flex-wrap:wrap;gap:.6em 1em;justify-content:flex-start}
  #log,#side{overflow:visible}
  #log{min-height:280px}
  #log h2{flex-wrap:wrap;white-space:nowrap}
  #logmode{margin-left:0;flex:0 0 100%}
  #stream{max-height:46vh}
  #side{gap:10px}
  .cond-body{grid-template-columns:1fr}
  .cond-rule{width:100%;height:1px;min-height:0;background:linear-gradient(90deg,transparent,rgba(214,236,255,.22),transparent)}
}
</style>
</head>
<body>
<div id="stage">
  <div id="still"><div class="sway"></div></div>
  <div id="live"><canvas></canvas></div>
  <div id="ui">
    <div id="banner" class="run">…</div>
    <div id="strip" class="card">
      <span class="seg" id="clock">--</span><span class="div"></span>
      <span class="seg"><span class="badge idle" id="mode">--</span></span><span class="div"></span>
      <span class="seg"><b id="elapsed">0s</b></span><span class="div"></span>
      <span class="seg"><b id="cost">--</b></span>
    </div>
    <div id="log" class="card">
      <h2>航海日志 <span class="src">[loop + status]</span>
        <span id="logmode"><button data-m="keeper" class="on">维护员手记</button><button data-m="raw">机器原文</button></span>
      </h2>
      <div id="voice"></div>
      <div id="stream"></div>
      <div id="idle" hidden>… 静默 <span id="idleN">0</span>s（船在走，日志未落盘）</div>
    </div>
    <div id="side">
      <div class="card" id="head">
        <div class="name" id="tname">加载中…</div>
        <div class="coord" id="tcoord"></div>
        <div id="tasks"></div>
      </div>
      <div class="card"><div class="stats" id="stats"></div></div>
      <div class="card">
        <div class="sec" id="cond-title">航 况</div>
        <div class="cond-body">
          <div id="votes"></div>
          <div class="cond-rule"></div>
          <div class="grid" id="evid"></div>
        </div>
      </div>
      <div class="card"><div class="crew" id="crew"></div></div>
    </div>
  </div>
  <div id="err"></div>
</div>
<script>
"use strict";
/* ── 泳池焦散 shader（原 demo 逐字移植，池底马赛克换成蓝图贴图）── */
var pool={speed:0.7,depth:0.6,chop:1,bend:0.05,ripple:1,autoDrop:7.7,quality:0.9,maxPixels:1200000};
var RINGS=4;
var VERTEX="attribute vec2 position;void main(){gl_Position=vec4(position,0.,1.);}";
var FRAGMENT=`
precision highp float;
uniform vec2 uRes;uniform float uTime,uDepth,uChop,uBend;uniform vec4 uRings[4];uniform sampler2D uFloor;
float hash(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
float noise(vec2 p){vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);return mix(mix(hash(i),hash(i+vec2(1,0)),f.x),mix(hash(i+vec2(0,1)),hash(i+vec2(1,1)),f.x),f.y);}
vec2 wave(vec2 w,vec2 dir,float freq,float rate,float amp){return dir*(amp*freq*cos(dot(w,dir)*freq+uTime*rate));}
vec2 slope(vec2 p){
  vec2 w=p+0.5*vec2(noise(p*0.55+vec2(0,uTime*0.11)),noise(p*0.55+vec2(4.1,-uTime*0.09)));
  vec2 g=wave(w,vec2(0.92,0.39),1.9,1.05,0.2);
  g+=wave(w,vec2(-0.45,0.89),2.6,1.3,0.12);g+=wave(w,vec2(0.2,-0.98),3.7,1.6,0.065);
  g+=wave(w,vec2(-0.83,-0.56),5.3,2.0,0.036);g+=wave(w,vec2(0.71,0.7),7.1,2.5,0.022);
  g+=wave(w,vec2(-0.98,0.17),9.7,3.0,0.013);g+=wave(w,vec2(0.36,0.93),13.1,3.6,0.008);
  for(int i=0;i<4;i++){vec2 d=p-uRings[i].xy;float r=length(d)+0.0001;float age=uTime-uRings[i].z;float x=r-age*1.5;
    float env=uRings[i].w*exp(-age*1.1)*exp(-x*x*5.0)*smoothstep(0.0,0.25,age);g-=d/r*(env*0.85*sin(x*11.0));}
  return g*uChop;}
float focus(float d,float tr,float det){return 1.0/(abs(1.0+d*tr+d*d*det)+0.055);}
void main(){
  float unit=min(uRes.x,uRes.y);vec2 p=(gl_FragCoord.xy-0.5*uRes)/unit*4.0;
  float e=0.012;vec2 g=slope(p);
  vec2 gx=(slope(p+vec2(e,0))-g)/e,gy=(slope(p+vec2(0,e))-g)/e;
  float tr=gx.x+gy.y,det=gx.x*gy.y-gy.x*gx.y;
  vec3 gather=vec3(focus(uDepth*0.92,tr,det),focus(uDepth,tr,det),focus(uDepth*1.08,tr,det));
  vec3 light=0.8+0.17*(gather-0.95)/(1.0+0.035*gather);
  // 池底＝蓝图地形图，透过水面折射读取（替换原马赛克瓷砖）
  vec2 f0=p-g*uBend;vec2 uv=f0*0.25+0.5;
  vec3 floorCol=texture2D(uFloor,uv).rgb;
  floorCol*=0.95+0.10*noise(f0*3.1);
  vec3 col=floorCol*(0.8+(light-0.8)*vec3(1.0,0.97,0.88));
  col*=vec3(0.90,0.98,1.0);
  col=mix(col,vec3(0.3,0.78,0.88)*(0.75+0.25*light.g),0.05);
  vec3 ns=normalize(vec3(-g*0.42,1.0));
  float glint=pow(max(dot(ns,normalize(vec3(0.22,0.34,1.0))),0.0),2600.0);
  col+=vec3(1.0,0.99,0.94)*glint*0.75;
  vec2 c=gl_FragCoord.xy/uRes-0.5;col*=1.0-0.32*dot(c,c);
  col=mix(col,1.0-exp(-col*1.35),0.5);
  col+=(hash(gl_FragCoord.xy+fract(uTime)*13.0)-0.5)*0.012;
  gl_FragColor=vec4(col,1.0);}`;
(function(){
  var live=document.getElementById('live'),canvas=live.querySelector('canvas');
  var gl=canvas.getContext('webgl',{antialias:false,alpha:false});if(!gl)return;
  function compile(t,s){var sh=gl.createShader(t);gl.shaderSource(sh,s);gl.compileShader(sh);return sh;}
  var prog=gl.createProgram();gl.attachShader(prog,compile(gl.VERTEX_SHADER,VERTEX));gl.attachShader(prog,compile(gl.FRAGMENT_SHADER,FRAGMENT));gl.linkProgram(prog);
  if(!gl.getProgramParameter(prog,gl.LINK_STATUS)){console.error(gl.getProgramInfoLog(prog));return;}
  gl.useProgram(prog);gl.bindBuffer(gl.ARRAY_BUFFER,gl.createBuffer());gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),gl.STATIC_DRAW);
  var pos=gl.getAttribLocation(prog,'position');gl.enableVertexAttribArray(pos);gl.vertexAttribPointer(pos,2,gl.FLOAT,false,0,0);
  function at(n){return gl.getUniformLocation(prog,n);}
  var u={res:at('uRes'),time:at('uTime'),rings:at('uRings')};
  gl.uniform1f(at('uDepth'),pool.depth);gl.uniform1f(at('uChop'),pool.chop);gl.uniform1f(at('uBend'),pool.bend);
  var tex=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,tex);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
  gl.uniform1i(at('uFloor'),0);
  var img=new Image();img.onload=function(){gl.bindTexture(gl.TEXTURE_2D,tex);gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,true);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGB,gl.RGB,gl.UNSIGNED_BYTE,img);resize();start();};img.src='/assets/floor.jpg';
  var REDUCED=/[?&]reduce=1/.test(location.search)||matchMedia('(prefers-reduced-motion: reduce)').matches;
  var rings=new Float32Array(RINGS*4);for(var i=0;i<RINGS;i++)rings[i*4+2]=-100;
  var next=0,raf=0,time=30,before=0,w=1,h=1,lastDrop=0,touched=-1e9,last={x:0,y:0};
  // 自动涟漪间隔每次触发后重抽，落在 [7.7, 17.7) 秒（shader 时间，随 0.7x 一起放慢）。
  var autoGap=7.7+Math.random()*10;
  function drop(x,y,s){rings.set([x,y,time,s*pool.ripple],next*4);next=(next+1)%RINGS;lastDrop=time;autoGap=7.7+Math.random()*10;}
  function draw(){gl.uniform1f(u.time,time);gl.uniform4fv(u.rings,rings);gl.drawArrays(gl.TRIANGLES,0,3);}
  function resize(){w=canvas.clientWidth||1;h=canvas.clientHeight||1;var sc=Math.min(Math.min(Math.max(devicePixelRatio||1,1),2)*pool.quality,Math.sqrt(pool.maxPixels/(w*h)));canvas.width=Math.max(1,Math.round(w*sc));canvas.height=Math.max(1,Math.round(h*sc));gl.viewport(0,0,canvas.width,canvas.height);gl.uniform2f(u.res,canvas.width,canvas.height);draw();live.classList.add('on');}
  function loop(now){raf=requestAnimationFrame(loop);var dt=Math.min((now-(before||now))/1000,0.05);before=now;time+=dt*pool.speed;
    if(now-touched>2500&&time-lastDrop>autoGap){var wide=(w/Math.min(w,h))*2,tall=(h/Math.min(w,h))*2;drop(Math.sin(time*1.31)*wide*0.6,Math.cos(time*0.83)*tall*0.55,0.85);}draw();}
  function start(){cancelAnimationFrame(raf);before=0;if(REDUCED)draw();else if(!document.hidden)raf=requestAnimationFrame(loop);}
  function onPointer(e){if(e.target instanceof Element&&e.target.closest('#banner,#strip,#log,#side>.card'))return;var b=canvas.getBoundingClientRect();if(e.clientX<b.left||e.clientX>b.right||e.clientY<b.top||e.clientY>b.bottom)return;var s=Math.min(b.width,b.height);var x=((e.clientX-b.left-b.width/2)/s)*4,y=(-(e.clientY-b.top-b.height/2)/s)*4;touched=performance.now();if(Math.hypot(x-last.x,y-last.y)>0.45&&time-lastDrop>0.16){last.x=x;last.y=y;drop(x,y,1);}}
  drop(1.1,0.3,0.9);rings[2]=time-0.9;
  addEventListener('resize',resize);document.addEventListener('visibilitychange',start);
  if(!REDUCED)addEventListener('pointermove',onPointer,{passive:true});
})();

/* ── 数据层：只读轮询 ── */
var S={tasks:[],sel:new URLSearchParams(location.search).get('task'),offset:0,lastLine:Date.now(),voiceKey:'',lat:null,pin:true,logMode:'keeper',evidence:[],rawLog:[]};
var $=function(id){return document.getElementById(id);};
// 撰稿块（日志维护员写的）：旁白／异象；其余为事实行。
var DRAFT_KEYS={旁白:1,异象:1};
function isDraftKey(k){return !!DRAFT_KEYS[k];}
$('stream').addEventListener('scroll',function(){var st=this;S.pin=st.scrollHeight-st.scrollTop-st.clientHeight<40;});
// 维护员手记 / 机器原文：只换显示文本，数据不动。原文存 S.rawLog，切回时重渲染。
Array.prototype.forEach.call($('logmode').querySelectorAll('button'),function(b){
  b.onclick=function(){
    S.logMode=b.dataset.m;
    Array.prototype.forEach.call($('logmode').querySelectorAll('button'),function(x){x.className=x===b?'on':'';});
    var st=$('stream');st.innerHTML='';
    S.rawLog.forEach(function(l){appendLog([l],true);});
    if(S.pin)requestAnimationFrame(function(){st.scrollTop=st.scrollHeight;});
  };
});
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function fmtClock(t){var d=new Date(t);return d.toLocaleTimeString('zh-CN',{hour12:false});}
function fmtDur(s){s=Math.round(s||0);if(s<60)return s+'s';var m=Math.floor(s/60);if(m<60)return m+'m'+(s%60)+'s';return Math.floor(m/60)+'h'+(m%60)+'m';}
function stateClass(st){if(st==='ready_to_commit'||st==='committed')return 'ready';if(st==='stuck')return 'stuck';if(st==='pending'||st==='cancelled')return 'idle';return 'run';}
function bannerText(st){return {pending:'待命 pending',planning:'备航 planning',implementing:'发船 implementing',fixing:'抢修 fixing',testing:'试航 testing',reviewing:'会审 reviewing',ready_to_commit:'靠泊 ready_to_commit',committed:'已入港 committed',stuck:'搁浅 stuck',cancelled:'停航 cancelled'}[st]||st;}
function showErr(msg){var e=$('err');if(msg){e.textContent=msg;e.style.display='block';}else e.style.display='none';}

function renderCrew(crew){
  var el=$('crew');if(!el)return;
  if(!crew.length){el.innerHTML='<div class="empty">未选角 · aurora crew assign</div>';return;}
  el.innerHTML=crew.map(function(c){
    var cls=c.probe_ok===true?'ok':c.probe_ok===false?'bad':'';
    var model=esc(c.provider)+' / '+esc(c.model);
    var note=c.note?'<div class="note">'+esc(c.note)+'</div>':'';
    return '<div class="seat '+cls+'"><span class="who"><span class="dot"></span>'+esc(c.name)+'</span>'+
      '<span class="model">'+model+'</span>'+
      '<span class="duty">'+esc(c.duty)+'</span>'+note+'</div>';
  }).join('');
}
function renderState(d){
  S.tasks=d.tasks||[];
  renderCrew(d.crew||[]);
  if(d.attention_keep)S.attentionKeep=d.attention_keep;
  if(!S.sel||!S.tasks.some(function(t){return t.id===S.sel;}))S.sel=S.tasks.length?S.tasks[0].id:null;
  var t=S.tasks.find(function(x){return x.id===S.sel;});
  $('clock').textContent=fmtClock(Date.now());
  if(!t){$('tname').textContent='暂无任务卡';$('stream').innerHTML='<div class="empty">这个仓库还没有 .aurora 任务卡。先跑 aurora init。</div>';return;}
  $('mode').textContent=t.state;$('mode').className='badge '+stateClass(t.state);
  $('elapsed').textContent=fmtDur(t.elapsed);$('elapsed').title='ledger.jsonl 已记录的外部命令执行耗时，不含排队与人工等待';
  var currentAttempts=t.evidence_stale&&t.state==='pending'?0:(t.attempts_used||0);
  var currentCost=t.evidence_stale&&t.state==='pending'?null:t.cost_measured;
  $('cost').textContent=(currentCost!=null?currentCost:'—')+(t.cost_ceiling!=null?' / '+t.cost_ceiling:'');
  var cls=stateClass(t.state);$('stage').dataset.state=cls;
  var b=$('banner');var txt=bannerText(t.state)+(t.state==='stuck'&&t.reason?' · '+t.reason:'');
  if(b.textContent!==txt){b.textContent=txt;b.className=cls+' pop';setTimeout(function(){b.classList.remove('pop');},300);}else b.className=cls;
  updateBannerEvidence();
  $('tname').textContent=t.name;
  $('tcoord').textContent=(t.branch||'')+(S.lat?'  ·  北'+S.lat+'°':'');
  var tk=$('tasks');tk.innerHTML='';
  if(S.tasks.length>1){
    var lab=document.createElement('span');lab.className='tasks-lab';lab.textContent='航次 · 点选切换';tk.appendChild(lab);
    // 注意力窗口：只显示最近 ATTENTION_KEEP 个航次；当前选中的即便较旧也保留。
    var keep=S.attentionKeep||7;
    var recent=S.tasks.slice(0,keep);
    if(S.sel&&!recent.some(function(x){return x.id===S.sel;})){
      var cur=S.tasks.find(function(x){return x.id===S.sel;});if(cur)recent[recent.length-1]=cur;
    }
    function switchTo(id){S.sel=id;S.offset=0;$('stream').innerHTML='';S.voiceDraftSig='';S.voiceKey='';S.evidence=[];poll(true);}
    recent.forEach(function(x){var btn=document.createElement('button');btn.textContent=x.id;btn.title='切到航次 '+x.id;btn.className=x.id===S.sel?'on':'';btn.onclick=function(){switchTo(x.id);};tk.appendChild(btn);});
    if(S.tasks.length>recent.length){
      var more=document.createElement('button');more.className='more';more.textContent='更多 +'+(S.tasks.length-recent.length);
      var menu=document.createElement('span');menu.className='tasks-more';menu.hidden=true;
      S.tasks.filter(function(x){return !recent.some(function(r){return r.id===x.id;});}).forEach(function(x){
        var mb=document.createElement('button');mb.textContent=x.id;mb.title='切到航次 '+x.id;mb.onclick=function(){switchTo(x.id);};menu.appendChild(mb);
      });
      more.onclick=function(){menu.hidden=!menu.hidden;};
      tk.appendChild(more);tk.appendChild(menu);
    }
  }
  var shortState={pending:'待命',planning:'备航',implementing:'航行',fixing:'抢修',testing:'试航',reviewing:'会审',ready_to_commit:'靠泊',committed:'入港',stuck:'搁浅',cancelled:'停航'};
  $('stats').innerHTML=[['状态',shortState[t.state]||t.state],['轮次',currentAttempts+' / '+(t.max_attempts||'—')],['改动',t.changes+' 文件'],['独立',t.independence||'—']].map(function(kv){return '<div class="stat"><span class="k">'+esc(kv[0])+'</span><span class="v">'+esc(kv[1])+'</span></div>';}).join('');
  function bar(lab,pass,total){var pct=total?Math.round(pass/total*100):0;return '<div class="bar"><div class="lab"><span>'+lab+'</span><span>'+pass+' / '+total+'</span></div><div class="track"><div class="fill" style="width:'+pct+'%"></div></div></div>';}
  $('cond-title').textContent=t.evidence_stale?'航 况 · 历史回执':'航 况';
  $('votes').innerHTML=bar('验收票',t.acc_pass,t.acc_total)+bar('评审票',t.reviews_pass,t.reviews_total)+bar('尝试',t.attempts_used||0,t.max_attempts||0);
  function chip(lab,ok){var cls=ok===true?'good':ok===false?'bad':'na';var state=ok===true?'通过':ok===false?'未通过':'未读数';return '<div class="chip '+cls+'"><span class="ic" role="img" aria-label="'+state+'"></span>'+lab+'</div>';}
  var goalOk=t.goal_status==='pass'?true:t.goal_status==='fail'?false:null;
  $('evid').innerHTML=(t.evidence_stale?'<div class="evid-history">上一轮回执：'+esc(t.receipt_state)+'；不是当前 '+esc(t.state)+' 的新证据。</div>':'')+chip('构建',t.build_ok)+chip('测试',t.test_ok)+chip('评审',t.reviews_total?t.reviews_pass===t.reviews_total:null)+chip('目标',goalOk)+chip('越界',t.violations===0?true:false)+chip('指纹',t.fingerprint?true:null)+(t.read_errors||[]).map(function(x){return '<div class="evid-error">'+esc(x)+'</div>';}).join('');
  if(t.state==='stuck'&&t.waiting_on)$('idle').hidden=false,$('idleN').textContent='0';
}
function updateBannerEvidence(){
  var b=$('banner');
  // 横幅统一指向实时渲染的 md 航次报告（人和 agent 都好读），不再跳某个 json 证据文件。
  b.title='点击查看航次报告（md）';
  b.style.cursor='pointer';
  b.setAttribute('role','link');
}
function renderVoice(v){
  var el=$('voice');el.innerHTML='';
  var drafts=[];
  (v.lines||[]).forEach(function(l){
    var m=l.text.match(/^(\S+)\s+(.*)$/);var k=m?m[1]:'',txt=m?m[2]:l.text;
    var draft=isDraftKey(k);
    var lat=(l.anchors.match(/lat=([\d.]+)/)||[])[1];if(lat)S.lat=lat;
    var row=document.createElement('div');
    row.className='vline'+(draft?' odd':'');
    row.innerHTML='<span class="k">'+esc(k)+'</span><span class="t">'+esc(txt)+'</span>'+(l.anchors?'<span class="a">'+esc(l.anchors)+'</span>':'');
    el.appendChild(row);
    if(draft)drafts.push({draft:true,msg:k+'  '+txt,ts:Date.now()});
  });
  // 日志维护员撰稿（旁白/异象）同步进流式日志，带时间戳、随时间流动。
  // ⛔ 不按内容去重：旁白内容同一小时固定，按内容去重会只打一次就再也不流动。
  // 改为时间节流：距上一条 ≥25s 才再打，跟着 voice 的 30s 刷新节奏走。
  if(drafts.length){
    var now=Date.now();
    if(!S.lastDraftAt||now-S.lastDraftAt>=25000){
      S.lastDraftAt=now;
      appendLog(drafts);
    }
  }
}
function appendLog(lines,rebuilding){
  var st=$('stream');var nearBottom=st.scrollHeight-st.scrollTop-st.clientHeight<40;
  lines.forEach(function(l){
    if(!rebuilding)S.rawLog.push(l);
    var cls='ln';if(l.event==='result')cls+=' res';else if(l.ok===true)cls+=' ok';else if(l.ok===false)cls+=' bad';
    // 旁白/异象是维护员原文，本身无机器字段：给专属样式，⛔ 不套 keeper 模式。
    if(l.draft)cls+=' draft';
    var ts=l.ts?fmtClock(l.ts):'';var stage=l.stage?'<span class="st">'+esc(l.stage)+'</span> ':'';
    // 默认显示维护员手记（语义标记开头）；机器原文保留在 title，切「机器原文」时正文互换。
    var keeper=l.keeper||l.msg||'';var raw=l.msg||'';
    var shown=(S.logMode==='keeper'&&keeper)?keeper:(raw||keeper);
    var title=(S.logMode==='keeper'&&raw&&raw!==shown)?('机器原文：'+raw):(keeper&&keeper!==shown?('维护员手记：'+keeper):'');
    // 手记模式：把行首 [标记] 整块包进 tag span 着色（任意字数都染，⛔ 不用 ::first-letter）。
    var bodyHtml;
    if(S.logMode==='keeper'&&keeper&&!l.draft){
      var tm=shown.match(/^(\[[^\]]+\])\s*(.*)$/);
      bodyHtml=tm?('<span class="tag">'+esc(tm[1])+'</span> '+esc(tm[2])):esc(shown);
    }else{bodyHtml=esc(shown);}
    var row=document.createElement('div');
    row.className=cls;
    if(title)row.title=title;
    row.innerHTML='<span class="ts">'+esc(ts)+'</span><span class="m'+(S.logMode==='keeper'&&keeper&&!l.draft?' keeper':'')+'">'+stage+bodyHtml+'</span>';
    st.appendChild(row);
    if(!rebuilding)S.lastLine=Date.now();
  });
  while(st.children.length>400){st.removeChild(st.firstChild);if(!rebuilding)S.rawLog.shift();}
  if(nearBottom)requestAnimationFrame(function(){st.scrollTop=st.scrollHeight;});
}
function poll(force){
  fetch('/api/state').then(function(r){return r.json();}).then(function(d){
    showErr('');renderState(d);
    var t=S.tasks.find(function(x){return x.id===S.sel;});if(!t)return;
    var key=t.id+':'+t.mtime+':'+Math.floor(Date.now()/30000);
    if(force||key!==S.voiceKey){
      S.voiceKey=key;
      fetch('/api/voice?task='+encodeURIComponent(t.id)).then(function(r){return r.json();}).then(renderVoice).catch(function(){});
      fetch('/api/evidence?task='+encodeURIComponent(t.id)).then(function(r){return r.json();}).then(function(ev){
        // 证据按可读性排序：result.md > receipt.json > arrival.md > 其余。
        var rank={'result.md':0,'receipt.json':1,'arrival.md':2};
        S.evidence=(ev.files||[]).slice().sort(function(a,b){return (rank[a.name]||9)-(rank[b.name]||9);});
        updateBannerEvidence();
      }).catch(function(){});
    }
    fetch('/api/log?task='+encodeURIComponent(t.id)+'&offset='+S.offset).then(function(r){return r.json();}).then(function(dl){if(dl.next>S.offset||force){appendLog(dl.lines);S.offset=dl.next;if(force){var st=$('stream');requestAnimationFrame(function(){st.scrollTop=st.scrollHeight;});}}}).catch(function(){});
  }).catch(function(e){showErr('读取 .aurora 失败：'+e);});
}
// 横幅点击：打开当前航次的 md 报告（实时渲染，不落盘）。
$('banner').addEventListener('click',function(){
  if(!S.sel)return;
  window.open('/report/'+encodeURIComponent(S.sel),'_blank','noopener');
});
setInterval(function(){$('clock').textContent=fmtClock(Date.now());
  if(S.pin){var st=$('stream');st.scrollTop=st.scrollHeight;}
  var idle=Math.round((Date.now()-S.lastLine)/1000);var t=S.tasks.find(function(x){return x.id===S.sel;});
  var running=t&&stateClass(t.state)==='run';
  $('idle').hidden=!(running&&idle>45);if(running&&idle>45)$('idleN').textContent=idle;
},1000);
if(document.fonts&&document.fonts.ready)document.fonts.ready.then(function(){if(S.pin){var st=$('stream');st.scrollTop=st.scrollHeight;}});
// 页面隐藏时停轮询：后台标签页继续 fetch 是纯浪费（本机实测隐藏 6s 仍 8 次 API）。
// 回到前台立刻补一次，避免看到旧数据。
setInterval(function(){if(!document.hidden)poll(false);},1800);
document.addEventListener('visibilitychange',function(){if(!document.hidden)poll(true);});
poll(true);
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 静音访问日志
        pass

    def _send(self, code, body, ctype):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj):
        self._send(200, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        repo = CFG["repo"]
        if u.path in ("/", "/index.html"):
            self._send(200, HTML, "text/html; charset=utf-8")
        elif u.path == "/assets/font.ttf":
            data = None
            for cand in (CFG["font"], Path.home() / "Library" / "Fonts" / CFG["font"].name):
                try:
                    data = cand.read_bytes()
                    break
                except OSError:
                    continue  # 云盘占位文件可能读不动（EDEADLK），回落到本机已安装的同名字体
            if data:
                self._send(200, data, "font/ttf")
            else:
                self._send(404, "font missing", "text/plain")
        elif u.path == "/assets/floor.jpg":
            p = CFG["floor"]
            if p.exists():
                self._send(200, p.read_bytes(), "image/jpeg")
            else:
                self._send(404, "floor missing", "text/plain")
        elif u.path == "/api/state":
            self._json(collect_state(repo))
        elif u.path == "/api/log":
            tid = (q.get("task") or [""])[0]
            off = int((q.get("offset") or ["0"])[0])
            self._json(collect_log(repo, tid, off))
        elif u.path == "/api/voice":
            tid = (q.get("task") or [""])[0]
            self._json(collect_voice(repo, tid))
        elif u.path == "/api/evidence":
            tid = (q.get("task") or [""])[0]
            self._json(collect_evidence(repo, tid))
        elif u.path.startswith("/report/"):
            # /report/<task>：实时渲染的航次报告页，⛔ 只读不落盘。
            # 默认输出用主 GUI 设计语言渲染的 HTML；?format=md 给 agent / 存档用。
            tid = u.path[len("/report/"):]
            if tid and tid == Path(tid).name and task_dir(repo, tid).is_dir():
                if q.get("format") == ["md"]:
                    self._send(200, render_report(repo, tid), "text/markdown; charset=utf-8")
                else:
                    self._send(200, render_report_html(repo, tid), "text/html; charset=utf-8")
            else:
                self._send(404, "not found", "text/plain")
        elif u.path.startswith("/evidence/"):
            # /evidence/<task>/<file>：严格限定在 .aurora/tasks/<task>/evidence/ 内，
            # ⛔ 不接受 ..／绝对路径／子目录，防目录穿越。
            parts = u.path[len("/evidence/"):].split("/")
            if len(parts) == 2 and parts[0] and parts[1] and parts[1] == Path(parts[1]).name \
                    and parts[0] == Path(parts[0]).name:
                target = task_dir(repo, parts[0]) / "evidence" / parts[1]
                try:
                    resolved = target.resolve()
                    base = (task_dir(repo, parts[0]) / "evidence").resolve()
                    if base in resolved.parents and resolved.is_file() \
                            and resolved.suffix.lower() in (".md", ".json", ".jsonl", ".txt"):
                        ctype = "text/markdown; charset=utf-8" if resolved.suffix.lower() == ".md" else "text/plain; charset=utf-8"
                        self._send(200, resolved.read_bytes(), ctype)
                        return
                except OSError:
                    pass
            self._send(404, "not found", "text/plain")
        else:
            self._send(404, "not found", "text/plain")


def _view_url(port: int, tid: str | None = None) -> str:
    query = "?" + urlencode({"task": tid}) if tid else ""
    return f"http://127.0.0.1:{port}/{query}"


def _probe_view(repo: Path, port: int):
    try:
        with urlopen(_view_url(port).rstrip("/") + "/api/state", timeout=0.45) as response:
            data = json.load(response)
        return data if data.get("repo") == str(repo) else None
    except (OSError, ValueError):
        return None


def _port_listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.15):
            return True
    except OSError:
        return False


def ensure_view(repo, tid: str | None = None, enabled: bool = True, open_browser: bool = True):
    """随 run 起一只读页；复用同仓库实例，失败由调用方降级，绝不阻断裁决。"""
    if not enabled or os.environ.get("AURORA_VIEW", "").strip().lower() in ("0", "false", "off"):
        return None
    repo = Path(repo).expanduser().resolve()
    port = None
    for candidate in range(8765, 8775):
        if _probe_view(repo, candidate):
            port = candidate
            break
    if port is None:
        port = next((p for p in range(8765, 8775) if not _port_listening(p)), None)
        if port is None:
            raise RuntimeError("8765–8774 均被占用")
        digest = hashlib.sha1(str(repo).encode("utf-8")).hexdigest()[:10]
        log_path = Path(tempfile.gettempdir()) / f"aurora-view-{digest}.log"
        with open(log_path, "a", encoding="utf-8") as log:
            proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--repo", str(repo), "--port", str(port)],
                cwd=str(repo), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, close_fds=True,
            )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if _probe_view(repo, port):
                break
            if proc.poll() is not None:
                raise RuntimeError(f"查看器进程退出，详见 {log_path}")
            time.sleep(0.12)
        else:
            raise RuntimeError(f"查看器 5 秒内未就绪，详见 {log_path}")
    url = _view_url(port, tid)
    if open_browser:
        try:
            webbrowser.open(url, new=2)
        except Exception:
            pass  # 无浏览器／远程会话：仍把 URL 交给用户，不影响 run。
    print(f"航海日志 GUI（只读）→ {url}", file=sys.stderr, flush=True)
    return url


def main():
    ap = argparse.ArgumentParser(description="天明渡 网页航海日志（只读）")
    ap.add_argument("--repo", help="仓库根（含 .aurora）")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--font", type=Path, default=DEFAULT_FONT)
    ap.add_argument("--floor", type=Path, default=DEFAULT_FLOOR)
    args = ap.parse_args()
    CFG["repo"] = find_repo(args.repo)
    CFG["font"] = args.font.expanduser()
    CFG["floor"] = args.floor.expanduser()
    if not (CFG["repo"] / ".aurora").is_dir():
        print(f"警告：{CFG['repo']} 下没有 .aurora，页面将显示空态。", file=sys.stderr)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"天明渡航海日志 → http://{args.host}:{args.port}/  （repo={CFG['repo']}，只读）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()