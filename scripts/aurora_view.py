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
    python3 scripts/aurora_view.py --repo <仓库根> [--port 8870]
    # 浏览器开 http://127.0.0.1:8870/
可选：--font <扇尾胄黑.ttf> --floor <蓝图.jpg> 换掉仓内默认素材（默认读 assets/，⛔ 不指云盘）。

视觉：来雪亭·广寒大道（月面暗色 Frutiger Aero）令牌；黑玻璃、硬水线、1px 光谱边。
背景为泳池焦散 shader，池底马赛克替换为蓝图地形图；全部字体＝扇尾胄黑。
摆放逻辑参考大航海时代港口界面：
右上状态条、右栏信息叠卡、左上事件横幅＋左主卡日志。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import html as _html
import json
import os
import channels
import re
import shlex
import signal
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
# 底图内化进技能（1.30.13）：原先是云盘里的外部文件，被回收成占位／锁住就整片背景没了。
# 现在默认读仓内 assets/floor.jpg，⛔ 不再依赖任何云盘路径。
DEFAULT_FLOOR = SKILL_ROOT / "assets" / "floor.jpg"
# 网页应用图标：正本放仓内 assets/favicon.jpg，⛔ 不依赖附件缓存或云盘路径。
# 未放图时路由明确 404，⛔ 拿 floor.jpg 或别的图冒充用户给的 favicon。
DEFAULT_FAVICON = SKILL_ROOT / "assets" / "favicon.jpg"

CFG = {"repo": None, "font": DEFAULT_FONT, "floor": DEFAULT_FLOOR,
       "favicon": DEFAULT_FAVICON, "aurora": HERE / "aurora.py",
       # 空闲自关（2026-12-03）：临时仓的页没人看就别常驻；0＝不限。
       "idle_timeout": 0, "last_hit": time.time()}
# 临时仓（自检、回归夹具、自指优化）页面的默认寿命：无人访问这么久就自己退出。
# ⛔ 正本仓不设这个——人收藏的地址不该自己消失。
SCRATCH_IDLE_TIMEOUT = int(os.environ.get("AURORA_VIEW_IDLE") or 900)
# 注意力窗口：GUI 航次胶囊只显示最近 N 个；旧航次不删，仍可从 API/磁盘取回。
ATTENTION_KEEP = 7
_VOICE_CACHE = {}
_VOICE_LOCK = threading.Lock()
# /api/state 是全局聚合，不是「某张卡变了就整份作废」的实时账。
# 2026-11-29 实测：30 张卡各起一次 ps，单次聚合 1.7–4.0s；前端每 1.8s 拉一次，
# 于是请求永远排队、首屏与切换都慢。短 TTL 让并发与轮询共享一份快照；
# 单飞锁保证过期时也只有一个人重算，⛔ 不做缓存击穿。
_STATE_CACHE = {}
_STATE_LOCK = threading.Lock()
_STATE_DIRTY = threading.Condition(_STATE_LOCK)
_STATE_TTL_S = 2.0
_STATE_CACHE_LIMIT = 8  # 只读快照按仓有界；旧仓可回收，⛔ 不随查看过的仓数无限增长。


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


_RECEIPT_STOP_FIELDS = (
    "reason", "blocking_stage", "blocked_reason", "resume_kind", "waiting_for", "waiting_on",
)


def _receipt_matches_current_run(receipt: dict, rec: dict, tid: str) -> bool:
    """回执只认当前 task/run/episode 三元组；缺身份一律按历史处理。

    started_at 仅供写入侧留痕，⛔ 不参与展示判据；旧回执没有 run 身份时不能
    因为 state 相同就冒充当前证据。
    """
    current_run = rec.get("current_run")
    if not isinstance(current_run, dict):
        return False
    if not current_run.get("run_id") or current_run.get("episode") is None:
        return False
    if current_run.get("task_id", tid) != tid:
        return False
    expected = {"task_id": tid, "run_id": current_run["run_id"],
                "episode": current_run["episode"]}
    return all(key in receipt and receipt[key] == value for key, value in expected.items())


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


def _occurrences(rec: dict, receipt: dict, directory: Path):
    """异象／风物出现记录（A·#3）：日期＋槽位＋触发状态＋一句触发条件。

    复用 `aurora.occurrence_record` 的判据，⛔ 不在 JS 里另算一份。
    取不到就返回空列表——GUI 只读红线，⛔ 不因为彩蛋算不出来就让整页报错。
    """
    try:
        sys.path.insert(0, str(HERE))
        import aurora as _ar
        merged = dict(rec or {})
        if not merged.get("state") and receipt:
            merged["state"] = receipt.get("state")
        return _ar.occurrence_record(merged, receipt or {}, directory=directory)
    except Exception:
        return []


def collect_state(repo: Path) -> dict:
    """聚合 GUI 状态；2 秒内复用同一仓快照，过期时单飞重算。

    ⛔ 缓存只在只读展示层，不写 task/receipt、不参与裁决。调用方要逐字节最新
    文件时仍可读原文件；GUI 的状态新鲜度本来就有 1.8s 轮询间隔。
    """
    key = str(Path(repo).resolve())
    with _STATE_DIRTY:
        while True:
            now = time.monotonic()
            hit = _STATE_CACHE.get(key)
            if hit and now - hit[0] < _STATE_TTL_S:
                return hit[1]
            if hit and hit[2]:
                # 另一个请求正在重算：等它完成，⛔ 不返回 None、不重复起 30 次子进程。
                _STATE_DIRTY.wait(timeout=_STATE_TTL_S)
                continue
            _STATE_CACHE[key] = (now, hit[1] if hit else None, True)
            break
    try:
        value = _collect_state_uncached(repo)
        value["snapshot"] = {"source": "task.json+receipt.json+ledger.jsonl",
                              "cache": "memory", "ttl_seconds": _STATE_TTL_S,
                              "generated_at": time.time(), "stale": False}
    except Exception:
        with _STATE_DIRTY:
            _STATE_CACHE.pop(key, None)
            _STATE_DIRTY.notify_all()
        raise
    with _STATE_DIRTY:
        if len(_STATE_CACHE) >= _STATE_CACHE_LIMIT:
            oldest = min(_STATE_CACHE, key=lambda k: _STATE_CACHE[k][0])
            _STATE_CACHE.pop(oldest, None)
        _STATE_CACHE[key] = (time.monotonic(), value, False)
        _STATE_DIRTY.notify_all()
    return value


def _clear_state_cache():
    """清展示快照；供隔离测试与显式刷新用，⛔ 不写业务文件。"""
    with _STATE_DIRTY:
        _STATE_CACHE.clear()
        _STATE_DIRTY.notify_all()


def inbox_unread(repo: Path) -> dict:
    """未读取件单读数（2026-12-01，aurora-notify-p1）。

    只读 `.aurora/inbox/*.json`，⛔ 不写盘、⛔ 不改 read 状态（清读走 `aurora inbox --read`）。
    GUI 是展示层：它只负责把「有几件货没取」画出来，不替人取件。
    """
    directory = Path(repo) / ".aurora" / "inbox"
    records = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            item = jread(path)
            if isinstance(item, dict) and item.get("task_id"):
                records.append(item)
    unread = [item for item in records if not item.get("read")]
    unread.sort(key=lambda item: str(item.get("ts") or ""), reverse=True)
    return {"count": len(unread), "total": len(records),
            "tasks": [str(item.get("task_id")) for item in unread],
            "latest": unread[0] if unread else None}


def _collect_state_uncached(repo: Path) -> dict:
    # 索引 ∪ 盘上：索引是声明入口，但单卡 init／半途重写可能让它少卡。
    # 盘上 tasks/<id>/task.json 是完整定义；两边并集，⛔ 不让航次标签因索引漂移消失。
    cards_by_id = {}
    for card in (jread(repo / ".aurora" / "tasks.json") or {}).get("tasks") or []:
        if isinstance(card, dict) and card.get("id"):
            cards_by_id[str(card["id"])] = card
    for path in sorted((repo / ".aurora" / "tasks").glob("*/task.json")):
        card = jread(path) or {}
        if isinstance(card, dict) and card.get("id"):
            # 盘上 per-task 是状态与后续修复的真源；索引只补声明，⛔ 旧索引盖新记录。
            cards_by_id[str(card["id"])] = card
    cards = [cards_by_id[key] for key in sorted(cards_by_id)]
    crew = collect_crew(repo)
    out = []
    total_elapsed = 0.0
    # 执航船舶号（全局一份）与航次号（按 task 目录）：复用 aurora.py 纯函数，⛔ 不另算。
    # 取不到写「不可考」，⛔ 不编造。惰性 import + try 保护，GUI 只读红线不碰。
    vessel_s, vessel_full, code_fn = "—", "—", None
    vessel_choices = []
    vessel_weight_map = {}
    try:
        sys.path.insert(0, str(HERE))
        import aurora as _ar
        vessel_s = _ar.vessel_name()
        vessel_full = _ar.vessel_full_name()
        vessel_choices = _ar.vessel_pool()
        vessel_weight_map = _ar.vessel_weights()
        code_fn = _ar.voyage_code
    except Exception:
        pass
    # 一次进程快照供全部航次判活：旧版每张卡各起一次 ps（30 卡 = 30 次），
    # 占聚合耗时约 89%。判据不变，只把同一份系统读数复用给所有卡。
    process_lines = _process_snapshot()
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
        # 本埭净执行：只算 ledger 里 episode_id 等于 current_run 的那批行。
        # 为什么必须分：船位那句「开跑 M 分钟」量的是**本埭墙钟**（含排队与人工等待），
        # 而累计 elapsed 跨所有埭次——两个数并排会被读成「差值＝等待」，跨埭时那是错的。
        # ⛔ 不分时不硬分：ledger 缺 episode_id 就留 0，前端退回只显示累计那一段。
        _cr = rec.get("current_run")
        episode_now = (_cr.get("episode_id") or _cr.get("episode")) if isinstance(_cr, dict) else None
        # ⛔ 没有 current_run 就不给「本埭」这个数：给 0 会被读成「这埭一秒没跑」，
        # 而真相是卡已靠岸、埭次记在别处。None 让前端退回只显示累计那一段。
        elapsed_run = 0.0 if episode_now is not None else None
        run_stamps = []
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
                            if episode_now is not None and row.get("episode_id") == episode_now:
                                elapsed_run += value
                                _at = row.get("at")
                                if _at:
                                    run_stamps.append(str(_at))
                    except (ValueError, TypeError, AttributeError):
                        read_errors.append("ledger.jsonl 有无法识别的耗时行")
            except OSError as exc:
                read_errors.append(f"ledger.jsonl 读取失败：{exc}")
        elif jl.exists():
            try:
                for line in jl.read_text(encoding="utf-8").splitlines():
                    try:
                        e = _dict(json.loads(line)).get("elapsed") or {}
                        value = float(e.get("step", 0)) + float(e.get("build", 0)) + float(e.get("test", 0))
                        elapsed += value
                        if elapsed_run is not None:
                            elapsed_run += value  # 回退源没有埭次字段：能分就分，分不了留给前端收成一段
                    except (ValueError, TypeError, AttributeError):
                        continue
            except OSError:
                pass
        # 本埭跨度：本航次首末 ledger 行的时间差。空档 = 跨度 − 净执行，是**已发生的事实**，
        # ⛔ 不用墙钟减：页面开两小时也会被算成等待（2026-12-04 用户令）。
        elapsed_span = None
        if len(run_stamps) >= 2:
            _ss = []
            for _s in run_stamps:
                try:
                    _ss.append(datetime.datetime.strptime(
                        _s[:19], "%Y-%m-%dT%H:%M:%S").replace(
                            tzinfo=datetime.timezone.utc).timestamp())
                except (ValueError, TypeError):
                    continue
            if len(_ss) >= 2:
                elapsed_span = max(_ss) - min(_ss)
        total_elapsed += elapsed
        current_state = rec.get("state") or receipt.get("state") or "pending"
        # 当前全局席位 ≠ 本航次实际执行者。卡内 implement_command 优先；
        # ledger 记录真跑过的命令，含 fallback／接管，⛔ 不拿 crew.json 冒充历史。
        declared_command = rec.get("implement_command") or card.get("implement_command")
        declared_model = rec.get("sailor_model") or card.get("sailor_model") or {}
        actual_command = declared_command
        actual_stage = None
        actual_at = None
        if ledger.exists():
            try:
                for line in ledger.read_text(encoding="utf-8").splitlines():
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("stage") in {"implement", "fix"} and row.get("command"):
                        actual_command = row["command"]
                        actual_stage = row.get("stage")
                        actual_at = row.get("at")
            except OSError as exc:
                read_errors.append("执行者账本读取失败：{}".format(exc))
        def _command_identity(command):
            text = str(command or "")
            match = re.search(r"(?:^|\s)--model(?:=|\s+)(?:\"([^\"]+)\"|'([^']+)'|(\S+))", text)
            model_id = next((x for x in (match.groups() if match else ()) if x), None)
            harness = "host" if rec.get("implementer") == "host" else (
                "card_command" if text else "unknown")
            # 执行器名只从本机通道表认（仓里不写厂商名）
            for _exe in (channels.harness_table() or {}):
                if re.search(r"(?:^|\s)%s\s+run(?:\s|$)" % re.escape(_exe), text):
                    harness = _exe
                    break
            return harness, model_id
        actual_harness, actual_model_id = _command_identity(actual_command)
        declared_harness, declared_model_id = _command_identity(declared_command)
        if not declared_model_id and isinstance(declared_model, dict):
            declared_model_id = declared_model.get("model")
        current_sailor = next((x for x in crew if x.get("key") == "sailor"), {})
        current_identity = "{}/{}".format(current_sailor.get("provider") or "—",
                                           current_sailor.get("model") or "—")
        actual_identity = "{}/{}".format(actual_harness, actual_model_id or "未声明")
        card_error = rec.get("_card_error") or card.get("_card_error")
        receipt_state = receipt.get("state")
        receipt_current = _receipt_matches_current_run(receipt, rec, tid)
        evidence_stale = bool(receipt) and (
            not receipt_current
            or (receipt_state and current_state != "committed" and receipt_state != current_state)
        )
        stop_fields = {field: None if evidence_stale else receipt.get(field)
                       for field in _RECEIPT_STOP_FIELDS}
        # 整轮只读一次 ps：run 进程存活（等用户回答时进程挂着，状态却仍是 implementing）
        _alive = _run_alive(repo, tid, process_lines=process_lines)
        # 无证渔获 a/b 各数一次（2026-12-05 用户令）：⛔ 不重复读 manifest；坏行由 quarantine_catches 跳过
        try:
            import aurora as _qar
            _catches = _qar.quarantine_catches(task_dir(repo, tid))
        except Exception:
            _catches = []
        _q_a = sum(1 for c in _catches if c.get("kind", "a") == "a")
        _q_b = sum(1 for c in _catches if c.get("kind") == "b")
        out.append({
            "id": tid,
            "name": rec.get("name") or card.get("name") or tid,
            "vessel": card.get("vessel") or vessel_s,
            "vessel_full": vessel_full,
            "code": rec.get("voyage_code") or card.get("voyage_code") or (code_fn(d) if code_fn else None) or "不可考",
            "state": current_state,
            "card_error": card_error,
            "receipt_state": receipt_state,
            "evidence_stale": evidence_stale,
            # 2026-11-27 加（用户令）：这张卡现在有没有 run 进程在跑。
            # 用途只有一个——「静默」行不许对着一条没在走的船写「船在走」。
            # ⛔ 不进回执、不参与裁决；None＝ps 查不到，前端据此不下结论。
            "run_alive": _alive[0],
            "run_alive_why": _alive[1],
            "updated_at": rec.get("updated_at") or receipt.get("updated_at"),
            "branch": rec.get("branch"),
            "description": rec.get("description") or card.get("description") or "",
            # 验收标准（用户令 2026-11-28）：报告要能回答「做到什么算完」。
            # 只读卡上声明，⛔ 不从回执反推、不编造。
            "acceptance": [str(x).strip() for x in
                           (rec.get("acceptance") or card.get("acceptance") or [])
                           if str(x).strip()],
            "max_attempts": rec.get("max_attempts") or card.get("max_attempts"),
            "attempts_used": receipt.get("attempts_used") or len(attempts),
            "attempts": attempts,
            **stop_fields,
            "build_ok": _dict(receipt.get("build")).get("ok"),
            "test_ok": _dict(receipt.get("test")).get("ok"),
            "goal_status": _dict(receipt.get("goal")).get("status"),
            "reviews_pass": rv_pass, "reviews_total": len(reviews),
            "acc_pass": ac_pass, "acc_total": len(acc),
            "cost_measured": receipt.get("cost_measured"),
            "cost_observed": receipt.get("cost_observed"),
            "cost_ceiling": rec.get("cost_ceiling") or card.get("cost_ceiling"),
            "cost_source": receipt.get("cost_source"),
            # 网关观测的来源是 meter 写的 gateway-log，⛔ 不是 receipt.cost_source（那份说的是裁决用成本）。
            "cost_observed_source": ("gateway-log" if receipt.get("cost_observed") is not None else None),
            "independence": _indep(rec, receipt),
            "current_sailor": current_identity,
            "declared_sailor": "{}/{}".format(declared_harness, declared_model_id or "未声明"),
            "actual_sailor": actual_identity if actual_command else None,
            "actual_sailor_stage": actual_stage,
            "actual_sailor_at": actual_at,
            "actual_sailor_source": "ledger" if actual_at else ("card" if actual_command else "none"),
            "sailor_differs_from_current": bool(actual_command and actual_identity != current_identity),
            "changes": len(receipt.get("changes") or []),
            "violations": len(receipt.get("violations") or []),
            "warnings": len(receipt.get("warnings") or []),
            # 无证渔获 a/b（2026-12-05 用户令）：GUI 横幅与右栏要看得见「有几件、哪类」。
            # 判据在 Python（quarantine_catches 只读 manifest），前端只上色不下结论。
            "quarantine_a": _q_a, "quarantine_b": _q_b,
            "read_errors": read_errors,
            "fingerprint": (receipt.get("fingerprint") or "")[:19],
            "elapsed": round(elapsed, 1),
            "elapsed_run": round(elapsed_run, 1) if elapsed_run is not None else None,
            "elapsed_span": round(elapsed_span, 1) if elapsed_span is not None else None,
            "dots": attempt_dots(attempts, rec.get("max_attempts") or card.get("max_attempts")),
            "mtime": max(mtime(d / "task.json"), mtime(d / "evidence" / "receipt.json")),
            # 异象／风物出现记录（A·#3）：只读显示层。
            # ⛔ 不进回执、不进 --json、不进 task.json、不参与裁决。
            "occurrences": _occurrences(rec, receipt, d),
        })
    # 航次按最近活动排序（注意力：GUI 只显示最近 N 个，旧卡仍留在磁盘与 API 里）。
    # 用 task.json / receipt.json 的最大 mtime 当「最近活动」，⛔ 不按 tasks.json 的声明顺序
    # （那顺序是配置顺序，不是航行先后）。
    out.sort(key=lambda x: x["mtime"], reverse=True)
    try:
        import aurora_capacity as _capacity
        lanes = _capacity.lane_board(repo)
        adaptive = _capacity.adaptive_decision(repo, _capacity.probe(repo))
        lanes["adaptive"] = adaptive
    except Exception as exc:
        lanes = {"dots": [], "pending": [], "unknown": ["容量账读不出"],
                 "note": "容量未知：{}".format(exc)}
        adaptive = None
    try:
        import patrol as _patrol
        patrol_report = _patrol.inspect(repo, processes=process_lines)
    except Exception as exc:
        patrol_report = {"read_only": True, "findings": [],
                         "suggested_actions": [], "error": str(exc)}
    try:
        import coordination as _coordination
        coordination_report = _coordination.coordination_state(repo, cards)
    except Exception as exc:
        coordination_report = {"schema": 1, "authority": "coordination_only",
                               "plans": [], "board": [], "dependencies": {}, "error": str(exc)}
    return {"repo": str(repo), "now": time.time(), "tasks": out, "total_elapsed": round(total_elapsed, 1),
            "attention_keep": ATTENTION_KEEP, "crew": crew, "vessel_pool": vessel_choices,
            "vessel_weights": vessel_weight_map, "coordination": coordination_report,
            "lanes": lanes, "patrol": patrol_report, "inbox": inbox_unread(repo),
            "notices": collect_notices(repo, out, crew), "notice_ttl_s": NOTICE_TTL_S}


# 船员席位的固定中文名与职责（语义来自 references/crew.md）。⛔ 只做展示映射，
# 不重新探活、不改 crew.json——GUI 只读红线。model 从配置读，取不到写「未指派」。
_CREW_SLOTS = (
    ("captain", "船长", "唯一通过权 · 逐条判验收"),
    ("mate", "大副", "第二评审 · 无通过权"),
    ("second_mate", "二副", "第三评审 · 无通过权"),
    ("sailor", "水手", "实现器 · 动手改文件"),
)

# ── 读数件（1.30.5）：航迹点 / 探活句 / 告警条 ─────────────────────────────
# 三件都做成纯函数，前端只负责上色与摆位。⛔ 判据不在 JS 里另抄一份：
# 同一个「这算不算撞坞／这算不算探过」若两处各算，必有一天对不上。
# 形状借自 DeskFleet 的三处读数习惯（⛔ 未取它的代码与配色，判据自拟）：
#   一埭一个点 → attempt_dots；空着要说为什么空 → probe_line 的三态；
#   可关的告警条 → collect_notices。

PROBE_STALE_S = 900  # 与 crew.probe_cached 默认 TTL 同值：过了这个点，结论不该再当「刚探过」
NOTICE_TTL_S = 1800  # 告警关掉后多久重说一遍（前端记，见 renderNotices）


def _ago(seconds):
    """秒数说成人话。⛔ 不四舍五入掉「刚刚」与「没过期」的区别。"""
    if seconds is None:
        return None
    s = int(max(0, seconds))
    if s < 10:
        return "刚刚"
    if s < 60:
        return "{} 秒前".format(s)
    if s < 3600:
        return "{} 分钟前".format(s // 60)
    if s < 86400:
        return "{} 小时前".format(s // 3600)
    return "{} 天前".format(s // 86400)


def _iso_age(at, now=None):
    """ISO 时间戳 → 距现在多少秒；读不出返回 None（⛔ 不拿 0 冒充「刚刚」）。"""
    if not isinstance(at, str) or not at:
        return None
    try:
        from datetime import datetime, timezone
        then = datetime.fromisoformat(at.replace("Z", "+00:00"))
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        return (now if now is not None else time.time()) - then.timestamp()
    except (ValueError, TypeError, OSError):
        return None


def probe_state(ok, at, now=None):
    """一席探活的三态：never（没探过）／fresh（探过且在 TTL 内）／stale（探过但过期了）。

    ⛔ `ok is None` 不等于「未通过」：没探过与探挂了是两件事（禅院塔 §2.341
    缺席式断言在空域上恒真——空着不能用「失败」去填）。ok 只在 never 之外才有读数。
    """
    age = _iso_age(at, now)
    if age is None:
        return "never"
    # 时间戳落在未来（本机与写入方时钟差）不当「过期」：差值在一个 TTL 内仍算刚探过，
    # 否则会出现「刚刚 · 已过期」这种自相矛盾的句子。⛔ 差得离谱才判坏。
    #
    # 2026-12-05 改：差得离谱时不再静默归成 stale——那是「过期」和「时钟被改」共用一个词，
    # 人看不出该重探还是该查钟。超出 TTL 的未来时间戳单列 `clock_skew` 态：
    # 判据本身没错，是它的时间输入不可信（巡狩 references/02 卷六同源判据）。
    if age < 0:
        if age > -PROBE_STALE_S:
            return "fresh"
        return "clock_skew"
    return "fresh" if age <= PROBE_STALE_S else "stale"


def probe_line(ok, at, now=None, reason="", pending=False):
    """一席探活的一句话＋状态（前端照状态上色，照句子读）。

    `pending=True`（豆包 GUI 席）：档位只能由宿主读界面核，子进程核不到。
    ⛔ 这不是「未通过」——`references/doubao-mode.md` 的三态表把这一态定成
    「放行并标待核」，界面照 ok=False 涂红就与台账自相矛盾（2026-11-27 修）。
    """
    if pending:
        ago = _ago(_iso_age(at, now)) or "时间戳坏了"
        return {"state": "pending",
                "text": "探活 {} · 待宿主核（档位只认界面落档）".format(ago)}
    state = probe_state(ok, at, now)
    if state == "never":
        return {"state": "never", "text": "未探过活 · 配置不是证据"}
    ago = _ago(_iso_age(at, now)) or "时间戳坏了"
    # 原因只取头一段：探活失败的理由有时是一整段操作指令，塞进一行会把卡片撑破。
    short = (reason or "").strip()
    if len(short) > 36:
        short = short[:36].rstrip("，,。；; ") + "…"
    if ok is True:
        text = "探活 {} · 通过".format(ago)
    elif ok is False:
        text = "探活 {} · 未通过".format(ago) + ("（{}）".format(short) if short else "")
    else:
        text = "探活 {} · 无结论".format(ago)  # 探过但没落 ok：只报事实，⛔ 不替它判
    if state == "stale":
        text += " · 已过期，发船前会重探"
    elif state == "clock_skew":
        # 2026-12-05 加：时间戳落在未来且超出 TTL ⇒ 不是「过期」，是两端时钟对不上。
        # ⛔ 不许归成 stale：那会让人去重探，而真正该查的是钟。
        text += " · 时间戳在未来且超出容差，时钟可疑（⛔ 别当过期重探，先核本机时钟）"
    return {"state": "bad" if ok is False else (("fresh" if state == "fresh" else state)), "text": text}


def attempt_dots(attempts, max_attempts=None):
    """一埭一个点：第 N 轮成没成。

    只读 attempts 里已落的字段，⛔ 不复算裁决。返回:
      {"used": 已记录的埭数, "max": 上限或 None, "slots": [{n, tone, why}]}
    ⛔ 0 埭也要返回 used=0 与空 slots，由前端印空槽——空白会被读成「没问题」
    （§2.386 零条目不算通过）。
    """
    slots = []
    for item in attempts or []:
        if not isinstance(item, dict):
            continue
        why = []
        if "ok" not in item:
            tone = "na"
            why.append("这埭没落成/败读数")
        else:
            ok = item.get("ok") is True
            tone = "ok" if ok else "bad"
            if not ok:
                if item.get("step"):
                    why.append("实现器非零退出")
                if item.get("build"):
                    why.append("构建红")
                if item.get("test"):
                    why.append("试航红")
                if item.get("review") == "fail":
                    why.append("会审未过")
                if item.get("goal") == "fail":
                    why.append("目标未达")
                if not why:
                    why.append("本轮未过（读数没说是哪一段）")
        slots.append({"n": item.get("attempt"), "tone": tone, "stage": item.get("stage"),
                      "why": "，".join(why)})
    return {"used": len(slots), "max": max_attempts, "slots": slots}


def _berth_scan(repo: Path, alive_ids=None):
    """只读扫一遍坞位（复用并行器里那一条判据，⛔ 不在这里另写一份）。

    返回 (clusters, unknown, scanned, pairs, error)。error 非空＝这轮没扫成，
    调用方必须把它报成一条告警，⛔ 不许静默当「没冲突」。
    1.30.7：按「处」聚簇后再给页面（12 张卡撞同一文件时，两两清单是 66 行，报一次就够）。

    2026-12-05 两处收窄（用户令：撞坞提醒已被 tide 与预检兜住，GUI 上可静默）：
      ① 只扫**未终结**的卡（committed／cancelled 不再动文件，扫它们只会把历史噪音算进来）；
      ② 用 `file_level_only=True`：目录级坞位会把「都写 skills/天明渡Aurora/」的 96 张卡聚成一簇，
         读数看着吓人其实无意义；文件级才是真会互踩的那几处。
    """
    try:
        sys.path.insert(0, str(HERE))
        import aurora_parallel as _par
    except Exception as exc:  # 并行器不在＝本件不该装作扫过
        return [], [], 0, 0, "并行器读不进来：{}".format(exc)
    try:
        cards = _par.load_store(repo)
        if alive_ids is not None:
            cards = [c for c in cards if str(c.get("id")) in alive_ids]
    except Exception as exc:
        return [], [], 0, 0, "任务卡读不出来：{}".format(exc)
    try:
        hit = _par.berth_clusters(cards, file_level_only=True)
    except Exception as exc:
        return [], [], 0, 0, "坞位扫描抛错：{}".format(exc)
    return (hit.get("clusters") or [], hit.get("unknown") or [], int(hit.get("scanned") or 0),
            int(hit.get("pairs") or 0), "")


# 撞坞出声阈值：一处涉及多少张卡才算「拆分可能有问题」。低于此值一律静默。
BERTH_LOUD_CLUSTER = 10


def _notice(kind, severity, title, desc):
    """告警条：id 由「种类＋正文」定，正文一变就是新的一条（关掉的旧条不会挡住新事实）。"""
    raw = "{}|{}|{}".format(kind, title, desc)
    return {"id": hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10],
            "kind": kind, "severity": severity, "title": title, "desc": desc}


def collect_notices(repo: Path, tasks, crew, now=None):
    """顶部告警条：撞坞／成本闸／船员探活三件事，各按各的判据出声。

    ⛔ 只读、只提示：这里的任何一条都不改批次、不改 state、不进 ready。
    空手返回 [] 的意思是「这三件事都读到了且都没事」，⛔ 不是「没扫」——
    没扫成会单独出一条 info（见 _berth_scan 的 error 分支）。
    """
    now = time.time() if now is None else now
    out = []
    # 在航集：committed／cancelled 已不动文件，不进撞坞扫描。
    alive = None
    if tasks:
        alive = set()
        for task in tasks:
            if not isinstance(task, dict):
                continue
            if str(task.get("state") or "") in ("committed", "cancelled"):
                continue
            alive.add(str(task.get("id")))
    clusters, unknown, scanned, pairs, error = _berth_scan(repo, alive)
    if error:
        out.append(_notice("berth", "info", "同坞 · 这轮没扫",
                           "{}。⛔ 没扫 ≠ 没冲突：别拿这一栏空白当放行依据。".format(error)))
    else:
        # 2026-12-05 用户令：tide 排批 + 航卡预检已接管并发，撞坞日常不吭声；
        # 只有「一处 ≥ BERTH_LOUD_CLUSTER 张卡在排队改同一份文件」（拆分可能有问题的信号）
        # 或显式 AURORA_BERTH_NOTICE=1 时才出声。
        loud_env = str(os.environ.get("AURORA_BERTH_NOTICE", "")).strip().lower() in ("1", "on", "true")
        big = [c for c in clusters if len(c["cards"]) >= BERTH_LOUD_CLUSTER]
        show = clusters if loud_env else big
        if show:
            lines = []
            for cluster in show[:4]:
                lines.append("{} 被 {} 张卡声明（{}、…）：并行会撞同一处。".format(
                    cluster["berth"], len(cluster["cards"]), "、".join(cluster["cards"][:4])))
                lines.append("要串行：各写一段相同的 resource_group=\"{}\"。".format(cluster["group"]))
                for group in cluster["merges"][:2]:
                    shown = "、".join(group[:3]) + ("等 {} 张".format(len(group)) if len(group) > 3 else "")
                    lines.append("疑似同一件事（acceptance 指纹同）：{}，要不要并卡由人定。".format(shown))
            if len(show) > 4:
                lines.append("还有 {} 处没列出来。".format(len(show) - 4))
            caught = sum(len(cluster["cards"]) for cluster in show)
            out.append(_notice(
                "berth", "warning",
                "同坞 · {} 处撞坞（{} 张卡，{} 对；扫了 {} 张）".format(
                    len(show), caught, pairs, scanned),
                " ".join(lines) + " ⛔ 只提醒：并行器不改批次；本处不代改卡，也不并卡。"))
        if unknown:
            out.append(_notice(
                "berth-unknown", "info", "同坞 · {} 张卡说不清".format(len(unknown)),
                "这些卡没写 allowed_paths，本轮没扫到：{}。⛔ 不计入「无冲突」。".format("、".join(map(str, unknown)))))

    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        ceiling = task.get("cost_ceiling")
        spent = task.get("cost_measured")
        if ceiling in (None, 0) or spent is None:
            continue  # 没声明上限／没读数：成本闸对这张卡本就不成立，⛔ 不编一条告警
        try:
            if float(spent) < float(ceiling):
                continue
        except (TypeError, ValueError):
            continue
        out.append(_notice(
            "cost", "warning",
            "成本闸 · {} 已到上限".format(task.get("vessel") or task.get("id")),
            "已花 {} / 上限 {}，下一轮会被挡（blocked_reason=cost_ceiling）。".format(spent, ceiling)))

    seats = [s for s in (crew or []) if isinstance(s, dict)]
    # 用量账人话（2026-12-02，aurora-cost-proof-p1）：回答三件——哪条卡最贵、这一轮几笔、有没有未定价。
    # ⛔ 只读派生：不改任何既有键语义、不进裁决语境。
    _usage_rows = [t for t in (tasks or []) if isinstance(t, dict) and t.get("usage")]
    if _usage_rows:
        _ranked = sorted(_usage_rows, key=lambda t: -(float((t.get("usage") or {}).get("cost") or 0)))
        _top = _ranked[0]
        _top_usage = _top.get("usage") or {}
        _calls = sum(int((t.get("usage") or {}).get("count") or 0) for t in _usage_rows)
        _unpriced = sum(int((t.get("usage") or {}).get("unpriced") or 0) for t in _usage_rows)
        _bits = ["最贵：{}（{} 笔，花 {}）".format(
            _top.get("vessel") or _top.get("id"),
            int(_top_usage.get("count") or 0),
            _top_usage.get("cost"))]
        _bits.append("本轮共 {} 笔模型调用".format(_calls))
        if _unpriced:
            _bits.append("其中 {} 笔未定价（当时没价目，⛔ 没拿 0 充数）".format(_unpriced))
        else:
            _bits.append("全部已定价")
        out.append(_notice("usage", "info", "用量账 · 钱花在哪", "；".join(_bits) + "。"))
    states = [s.get("probe_state") for s in seats]
    if seats and all(st == "never" for st in states):
        out.append(_notice("crew", "info", "船员 · 还没探过活",
                           "席位上写的模型只是配置，不是证据；跑一次 aurora crew probe 才有结论。"))
    elif any(st == "stale" for st in states):
        oldest = max((_iso_age(s.get("probe_at"), now) or 0) for s in seats if s.get("probe_at"))
        out.append(_notice("crew", "info", "船员 · 探活过期",
                           "最近一次探活是 {}，超过 {} 分钟就不该当「刚探过」；发船前会自动重探。".format(
                               _ago(oldest), PROBE_STALE_S // 60)))
    # 豆包席位两条起手须知（2026-11-27 实测三次复现；2026-11-28 补两条边界）。
    # 2026-12-05 用户令（告警疲劳）：原为两条 warning，只要配了豆包席就常驻——
    # 常驻 warning 会被当背景，等于告警失效。合并为一条 info，措辞压到一段。
    if any(str(s.get("provider") or "") == "doubao" for s in seats):
        out.append(_notice("crew", "info", "船员 · 豆包席两条起手须知",
                           "① 起手必须停在「工作」首页：CLI 一上手就点「新工作任务」，App 不在这一页会直接 EXIT=2，"
                           "不会自己导航（三次实测）；在航期间别切走。"
                           "② 进「本地电脑」只有一句话的门道：先开会话的「云电脑」，再在对话里明写"
                           "「切到本地电脑，然后<要做的事>」，才会触发自带切换（作者口径，已实测）。"))
    return out



def _is_host_slot(slot) -> bool:
    """这一席是不是「宿主代做」态。与 crew.is_host 同口径，但视图层不依赖 crew 模块已导入。"""
    return str((slot or {}).get("kind") or "").strip().lower() == "host"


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
        # 宿主态（水手＝宿主，2026-12-02）：没有命令是正常的，⛔ 不显示成「待定」。
        # 这一席的「模型」就是谁在动手：host/宿主。
        if isinstance(slot, dict) and _is_host_slot(slot):
            model = slot.get("model") if isinstance(slot.get("model"), dict) else {}
            pr = cached.get(key) if isinstance(cached, dict) else None
            out.append({
                "key": key, "name": cn, "duty": duty,
                "provider": str(model.get("provider") or "host"),
                "model": str(model.get("model") or "宿主"),
                "probe_ok": (pr or {}).get("ok") if isinstance(pr, dict) else True,
                "probe_reason": "宿主代实现：不跑命令，等 evidence/implement.done.json",
                "note": str(slot.get("scope") or slot.get("note") or ""),
                "probe_pending": False, "unassigned": False, "host": True,
            })
            continue
        if not isinstance(slot, dict) or not (slot.get("command") or "").strip():
            # 2026-11-28 改（用户令）：**没配的席位也要显示「待定」**，⛔ 直接跳过。
            # 跳过等于「这席不存在」，用户看不出「还有三个角色要指定」。
            # 现场：界面上只剩一个「未选角 · aurora crew assign」的 div，
            # 没人知道到底缺哪几席、缺几个。
            out.append({
                "key": key, "name": cn, "duty": duty,
                "provider": "—", "model": "待定",
                "probe_ok": None, "probe_reason": "", "note": "",
                "probe_pending": False, "unassigned": True,
            })
            continue
        model = slot.get("model") or {}
        provider = (model.get("provider") or "—") if isinstance(model, dict) else "—"
        model_id = (model.get("model") or "—") if isinstance(model, dict) else "—"
        probe_ok = None
        probe_reason = ""
        probe_pending = False
        pr = cached.get(key) if isinstance(cached, dict) else None
        if isinstance(pr, dict):
            probe_ok = pr.get("ok")
            probe_reason = str(pr.get("reason") or "")
            probe_pending = bool(pr.get("pending_host"))
        # 只取职责性文字；tier/session_label 是标识不是说明，不当 note 展示。
        note = slot.get("scope") or slot.get("note") or ""
        out.append({
            "key": key, "name": cn, "duty": duty,
            "provider": str(provider), "model": str(model_id),
            "probe_ok": probe_ok, "probe_reason": probe_reason, "note": str(note),
            "probe_pending": probe_pending, "unassigned": False,
        })
    # 探活结论是整批一笔记的（crew.json 的 probe_cache.at），不是每席各记一次——
    # 所以每席都带同一个时刻，⛔ 不按席编造「刚探过」。
    probe_at = None
    try:
        cache = crew.get("probe_cache") or {}
        probe_at = cache.get("at") if isinstance(cache, dict) else None
    except Exception:
        probe_at = None
    now = time.time()
    for seat in out:
        seat["probe_at"] = probe_at if isinstance(probe_at, str) else None
        line = probe_line(seat["probe_ok"], seat["probe_at"], now, seat["probe_reason"],
                          pending=seat.get("probe_pending"))
        seat["probe_state"] = line["state"]
        seat["probe_line"] = line["text"]
    return out


def _keeper_note_raw(rec: dict, seed: str = "", index: int = 0) -> str:
    """把一条机器日志改写成维护日志员的手记体（显示层，⛔ 不改数据）。

    句式确定性：同一条记录每次生成同一句，不掷骰。机器字段收进方括号真值锚点，
    照 aurora 的「修辞＋锚点」规矩——看不懂隐喻的人读锚点即可。⛔ 不制造数据里没有的数。

    2026-11-27 改（C 组）：每类 event 备 2–3 个句式变体，按 `seed＋event＋index`
    确定性抽（⛔ 不用真随机）；连续同类 event 靠 `index` 递增轮换，不重样。
    字数闸（C 组）：手记正文硬上限 `KEEPER_MAX`（中文 ≤40 字，标记与锚点另计），
    超了回落短句式——生动靠「换个说法」，不靠「多说几句」。
    """
    event = rec.get("event") or ""
    msg = str(rec.get("msg") or "").strip()
    # stage 已在行首徽章显示，⛔ 不在行尾 anchor 重复一遍（用户 2026-11-27 指出冗余）。
    anchor = "[{}]".format(event) if event else "[记]"
    body = _keeper_body(rec, seed=seed, index=index)
    return _keeper_clamp(body) + anchor if body else (msg if msg else anchor)


# 手记正文硬上限（C 组，2026-11-27）：标记与真值锚点另计。
KEEPER_MAX = 40


def _keeper_clamp(body: str) -> str:
    """字数闸：超 KEEPER_MAX 就回落短句式（C 组）。⛔ 不截断造半句。"""
    text = str(body or "").strip()
    if len(text) <= KEEPER_MAX:
        return text
    # 回落：只留第一句（到第一个句号／分号），仍超就再收。
    for mark in ("。", "；", "，"):
        head = text.split(mark)[0].strip()
        if head and len(head) <= KEEPER_MAX:
            return head + "。"
    return text[:KEEPER_MAX - 1].rstrip("、，；") + "…"


def _pick_variant(variants, seed: str, event: str, index: int):
    """确定性抽一个变体（C 组）：seed＋event＋index 哈希取模。

    ⛔ 不用 random：同一张卡反复看日志必须是同一句。
    `index` 是该 event 在本屏的第几次出现——连续同类靠它轮换，不重样。
    """
    if not variants:
        return None
    if len(variants) == 1:
        return variants[0]
    key = "keeper|{}|{}|{}".format(seed or "", event or "", index)
    digest = int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16)
    return variants[digest % len(variants)]


def _keeper_body(rec: dict, seed: str = "", index: int = 0) -> str:
    """手记正文（不带锚点）。每类 event 2–3 个句式变体，确定性抽。"""
    event = rec.get("event") or ""
    n, m = rec.get("attempt"), rec.get("max_attempts")

    if event == "attempt":
        head = "第 {} 埭".format(n) if n else "又跑一埭"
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
        ok = rec.get("ok")
        variants = [
            "{}：{}，{}。".format(head, tail, "这埭记下了" if ok else "还没成，再记一笔"),
            "{}，{}。{}。".format(head, tail, "笔没停" if ok else "笔停了停又写"),
            "{}——{}。{}".format(head, tail, "记完接着走" if ok else "划掉重写"),
        ]
        return _pick_variant(variants, seed, event, index)

    if event == "episode":
        reason = rec.get("reason") or "换段"
        variants = [
            "翻到新的一页（{}）：前头的账都留着，没划掉。".format(reason),
            "换页了（{}）。旧页没撕，还在。".format(reason),
            "新的一页（{}）——上一页原样留着。".format(reason),
        ]
        return _pick_variant(variants, seed, event, index)

    if event == "result":
        # 2026-11-28 修（GUI 起不来实测）：这里原写 `msg.split()[-1]`，而 `msg` 从未定义
        # ⇒ `NameError: name 'msg' is not defined`，整只 GUI 的 /api/log 500。
        # 正确的字段是 `state`（aurora.py:5741 写 result 事件时带的就是它）。
        state = str(rec.get("state") or "靠岸")
        variants = [
            "到了一处港口：{}。".format(state),
            "靠岸了，{}。".format(state),
            "船停在港里：{}。".format(state),
        ]
        return _pick_variant(variants, seed, event, index)

    if event == "stop":
        reason = rec.get("reason") or "unknown"
        variants = [
            "船停下不走了：{}。".format(reason),
            "停船。{}。".format(reason),
            "不走了，{}。".format(reason),
        ]
        return _pick_variant(variants, seed, event, index)

    if event == "resume_decision":
        skip = rec.get("skip")
        if skip is True:
            variants = ["接着上一回的桨，没重划。", "续上回，桨没换。", "从断处接上，没从头来。"]
        else:
            variants = ["没抄近路：上一回的凭据不在，只能老实重来。",
                        "凭据没了，重来一遍。",
                        "找不着上回的底，只能从头写。"]
        return _pick_variant(variants, seed, event, index)

    if event == "host_implement_required":
        variants = ["等岸上回话：那边改完、放下回执，我再往下走。",
                    "岸上还没回。等着。",
                    "笔搁下了，等岸上的回执。"]
        return _pick_variant(variants, seed, event, index)

    if event == "host_implement_done":
        variants = ["岸上的回执到了，照它接着走，不重复造轮子。",
                    "回执到了。接着走。",
                    "岸上给了话，照办，不重做。"]
        return _pick_variant(variants, seed, event, index)

    if event == "review_no_vote":
        variants = ["会审席上没人点头，先不忙改船，换个席位再议。",
                    "没人点头。先停，换席。",
                    "会审空着，船不动。"]
        return _pick_variant(variants, seed, event, index)

    if event == "review_fp_drift":
        variants = ["评审看的那页和眼下这页对不上，先停，免得评错。",
                    "两页对不上。停。",
                    "看的不是同一页，先别评。"]
        return _pick_variant(variants, seed, event, index)

    if event == "clean_skipped":
        files = rec.get("files")
        variants = [
            "泊位上还有东西没搬完（{} 处），没动。".format(files if files is not None else "?"),
            "没清：{} 处改动还在。".format(files if files is not None else "?"),
            "东西没搬完，泊位留着。",
        ]
        return _pick_variant(variants, seed, event, index)

    if event == "autoclean":
        freed = rec.get("freed_bytes")
        variants = [
            "泊位腾空了，让出 {} 字节。".format(freed if freed is not None else "?"),
            "收工，腾出 {} 字节。".format(freed if freed is not None else "?"),
            "泊位清了。",
        ]
        return _pick_variant(variants, seed, event, index)

    # 无 event 的裸行（worktree 路径等）：保留原文，不臆造修辞，也不重复加锚点。
    # 这里返回空串，由调用方（_keeper_note_raw）回退到 msg；⛔ 本函数没有 msg 这个名字——
    # 写 return msg 会让 /api/log 与 /report/<id> 每次请求都 NameError 断连（2026-11-28 排障）。
    return ""


# 行首标记按日志行的语义取词（⛔ 不是统一的占位符）；无 event 的裸行记「记」。
_KEEPER_TAG = {
    "attempt": "埭", "episode": "新段", "result": "靠港", "stop": "停船",
    "resume_decision": "续航", "host_implement_required": "等岸",
    "host_implement_done": "岸信", "review_no_vote": "会审",
    "review_fp_drift": "对不上",
    # 岸上动作（1.32.x）：签字/待签/收工发生在 run 之外，以前这几步 GUI 无字可看。
    "host_sign": "签字", "host_waiting": "待签", "host_land": "收工",
}


# 无 event 的裸行按开头词取语义标记（⛔ 不是统一占位符）。
_KEEPER_MSG_TAG = (
    ("worktree", "泊位"), ("preflight", "预检"), ("resume", "续跑"),
    ("output", "抄录"), ("rework", "返工"), ("escalation", "升级"),
    ("crew", "点名"), ("acceptance", "验收"), ("standard", "换尺"),
    ("船员探活", "点名"),
)


# 裸行的人话映射（1.32.x 教师令 2026-11-30）：loop.log 里大量行没有 event，
# 以前一律落到 tag「记」＋机器原文——「人话味不多」主要出在这里。
# ⛔ 纯本地匹配，不调模型、不掷骰：同一条日志每次看到的是同一句，零 token、零网络。
# 括号里给的是「这条在说哪件事」，具体数字、路径、退出码仍留在原文（title 与切换可见）。
_PLAIN_RULES = (
    ("preflight warn ", "预检", "出发前看了一眼，有句话先搁这儿。"),
    ("preflight ", "预检", "出发前先把手过一遍。"),
    ("attempt budget 新起一段", "记段", "新起一段账，旧的一条没撕。"),
    ("standard changed", "换尺", "尺子换了，从这页重新记。"),
    ("worktree sparse:", "泊位", "只搬了这埭要用的几间舱。"),
    ("worktree cleaned", "收泊", "泊位收了，账留着。"),
    ("worktree ", "泊位", "泊位备好了，路写在原文。"),
    ("silence_timeout:", "静默", "半天没动静，先把船停住看看。"),
    ("stall_timeout:", "空转", "桨在空划：不落盘也不出声，换人。"),
    ("静默看门狗：", "看表", "立了看表的规矩：多久没声算卡住。"),
    ("轻巡狩提醒：", "巡看", "顺手巡了一圈，机器有点吃紧。"),
    ("crew gate:", "点名", "点过名了，该到的都到。"),
    ("船员探活复用缓存", "点名", "刚问过，不重复问。"),
    ("船员 fallback", "换人", "头一个没应声，换了个顶班的。"),
    ("resume from stuck", "续航", "从搁浅处接着走，账不重记。"),
    ("resume without reply", "续航", "接着上回走，岸上没留话。"),
    ("no skip：", "续航", "没抄近路，老实重跑。"),
    ("reply from host", "岸信", "岸上回话了。"),
    ("build 命令里的主仓路径", "换尺", "造东西用的尺子，换成这埭的。"),
    ("test 命令里的主仓路径", "换尺", "试东西用的尺子，换成这埭的。"),
    ("实现器有流式输出", "水手", "水手有动静，收工却收岔了。"),
    ("实现器零输出", "水手", "一句话没说就收工，像没干活。"),
    ("改动为空", "空手", "这埭没留下改动。"),
    ("output ", "抄录", "抄了一段回来，原文在。"),
    ("committed ", "入港", "这一埭入港了，号在原文。"),
    ("岸上签字", "签字", "岸上逐条核过，落了字。"),
    ("岸上待签", "待签", "岸上还没落字，这席在等人。"),
    ("岸上收工", "收工", "岸上把这一埭收了尾。"),
    ("岸上开单", "派单", "岸上把话写成了单子。"),
)


def _leader(text: str, limit: int = 40) -> str:
    """把长句收到 `limit` 字以内，只收在标点处，⛔ 不截半句。"""
    text = str(text or "").strip()
    if len(text) <= limit:
        return text
    for mark in ("。", "；", "，"):
        head = text.split(mark)[0].strip()
        if head and len(head) <= limit:
            return head + "。"
    return text[:limit - 1].rstrip("、，；") + "…"


def _keeper_plain(msg: str):
    """给无 event 的裸行配一句人话：返回 (标记, 正文) 或 None。

    只认前缀，不做语义猜测；认不出就返回 None，交回原文——⛔ 不硬造一句像人话的假话。
    """
    text = str(msg or "").strip()
    if not text:
        return None
    reason_map = (
        ("lane_unavailable", "泊位不够，等让出来再走。"),
        ("attempts exhausted", "够埭数了，先停。"),
        ("review fingerprint drift", "评审看的那页对不上了，先停。"),
        ("cost", "钱到线了，先停。"),
        ("timeout", "等太久了，先停。"),
    )
    if text.startswith("STOP "):
        body = "船停了，缘故在原文。"
        for key, line in reason_map:
            if key in text:
                body = line
                break
        return ("停船", body)
    if text.startswith("计划第"):
        m = re.match(r"计划第\s*(\d+)\s*版", text)
        return ("定计", "这埭怎么走，写成第 {} 版了。".format(m.group(1) if m else "几"))
    if text.startswith("航道占位"):
        m = re.search(r"(\d+)\s*条", text)
        return ("占道", "占了 {} 条航道。".format(m.group(1) if m else "几"))
    for prefix, tag, body in _PLAIN_RULES:
        if text.startswith(prefix):
            return (tag, body)
    return None


def keeper_note(rec: dict, seed: str = "", index: int = 0) -> str:
    """维护日志员的一条手记：行首语义标记 + 手记正文 + 行尾真值锚点。

    标记按事件语义取词（试航记「埭」、停船记「停船」、预检记「预检」……），⛔ 不套统一占位符。
    机器原文仍完整保留在 rec["msg"]，前端可切换查看，⛔ 核验不断。

    `seed`／`index`（C 组，2026-11-27）：句式变体的确定性掷骰输入。
    `index` 是该 event 在本屏的第几次出现——连续同类事件靠它轮换，不重样。
    """
    event = rec.get("event") or ""
    if event:
        tag = _KEEPER_TAG.get(event, "记")
    else:
        msg = str(rec.get("msg") or "")
        plain = _keeper_plain(msg)
        if plain:
            # 人话行不再叠一个空锚点：具体数字/路径/退出码仍在 rec["msg"]，切「原文」可见。
            return "[{}] {}".format(plain[0], _leader(plain[1]))
        tag = next((name for prefix, name in _KEEPER_MSG_TAG if msg.startswith(prefix)), "记")
    return "[{}] {}".format(tag, _keeper_note_raw(rec, seed=seed, index=index))


_LOG_CACHE: dict = {}          # (repo, tid) -> {mtime, size, byte_pos, records}
_LOG_LOCK = threading.Lock()   # 增量读的临界区：判增减、追加解析一把过


def _log_keeper(rec: dict, seen: dict, seed: str) -> str:
    """同类事件计数（C 组续）：增量追加时序号续着全文件数，⛔ 不重置。"""
    event = rec.get("event") or ""
    idx = seen.get(event, 0)
    seen[event] = idx + 1
    return keeper_note(rec, seed=seed, index=idx)


def _collect_log_incremental(path: Path, source: str) -> dict:
    """按字节偏移增量读日志文件，只解析新增尾巴（2026-11-29 教师令）。

    旧版每次请求都全量 read_text + splitlines——loop.jsonl 在引擎跑长任务时
    能到几千行，局域网多客户端每 1.8s 轮一次，读盘与逐行 JSON 解析按客户端数
    线性放大。判据：
      - 文件 mtime+size 都没变 ⇒ 直接切片返回，零读盘；
      - 变大了 ⇒ 从上次字节位 seek 追读，只解析新增行；
      - 变小了（截断/重写）⇒ 缓存作废重读；
      - jsonl 逐行 parse，解析过的 records 连同 keeper 注留缓存——keeper 的
        event 序号是跨全文件的，增量追加时序号续着数。
    ⛔ 只读展示层：缓存只在内存，不写盘、不碰业务文件。
    """
    try:
        st = path.stat()
        mtime, size = st.st_mtime_ns, st.st_size
    except OSError:
        return {"records": [], "total": 0}
    key = str(path)
    with _LOG_LOCK:
        hit = _LOG_CACHE.get(key)
        if hit and hit["mtime"] == mtime and hit["size"] == size:
            return hit
        if hit and size < hit["size"]:
            hit = None  # 截断/重写：增量失效，从头来
        records = hit["records"] if hit else []
        seen = hit["seen"] if hit else {}
        byte_pos = hit["byte_pos"] if hit else 0
        new_bytes = b""
        try:
            with open(path, "rb") as fh:
                fh.seek(byte_pos)
                new_bytes = fh.read()
        except OSError:
            new_bytes = b""
        if new_bytes:
            # 半行保护：末尾没换行可能是正在写的一半——⛔ 不解析，留在下轮
            if not new_bytes.endswith(b"\n"):
                new_bytes = new_bytes[: new_bytes.rfind(b"\n") + 1]
            chunk = new_bytes.decode("utf-8", errors="replace")
            for line in chunk.splitlines():
                if source == "jsonl":
                    try:
                        rec = json.loads(line)
                        if not isinstance(rec, dict):
                            rec = {"msg": line}
                    except ValueError:
                        rec = {"msg": line}
                else:
                    ts, _, msg = line.partition(" ")
                    rec = {"ts": ts, "msg": msg}
                rec["keeper"] = _log_keeper(rec, seen, path.parent.name)
                records.append(rec)
            byte_pos += len(new_bytes)
        entry = {"mtime": mtime, "size": size, "byte_pos": byte_pos,
                 "records": records, "total": len(records), "seen": seen}
        _LOG_CACHE[key] = entry
        return entry


def collect_log(repo: Path, tid: str, offset: int, tail: int = 0, limit: int = 0) -> dict:
    """增量版：优先走字节偏移缓存，⛔ 不再每次全量读文件。

    `tail>0` 时只回最后 tail 条（首屏用）：跑了很多轮的卡 loop.log 能到 MB 级，
    一次全量回给浏览器就是几万行 DOM，切卡会卡好几秒（2026-12-05 排障：
    61202QC 那张卡 offset=0 回了 7.4 MB）。`omitted` 是省略条数，前端据此提示。

    `limit>0` 时只回 offset 起的前 limit 条（往前翻页用）：`next` 是这一段的终点，
    不是 total——翻页不能把游标一次推到尾，否则增量会跳掉中间没看的部分。
    """
    d = task_dir(repo, tid)
    jl, ll = d / "loop.jsonl", d / "loop.log"
    src, kind = (jl, "jsonl") if jl.exists() else (ll, "text")
    if not src.exists():
        return {"lines": [], "next": 0, "total": 0, "omitted": 0}
    entry = _collect_log_incremental(src, kind)
    total = entry["total"]
    if tail > 0 and offset <= 0:
        lines = entry["records"][max(0, total - tail):]
        return {"lines": lines, "next": total, "total": total,
                "omitted": max(0, total - len(lines))}
    start = max(0, offset)
    if limit > 0:
        lines = entry["records"][start:start + limit]
        return {"lines": lines, "next": start + len(lines), "total": total, "omitted": 0}
    lines = entry["records"][start:]
    return {"lines": lines, "next": total, "total": total, "omitted": 0}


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
    # 船名取全局配置；航次号沿用状态快照里已固化的卡字段，⛔ 不按文件创建时间重算。
    vessel_s, vessel_full, code_s = "—", "—", "不可考"
    try:
        sys.path.insert(0, str(HERE))
        import aurora as _ar
        vessel_s = _ar.vessel_name()
        vessel_full = _ar.vessel_full_name()
        code_s = card.get("code") or "不可考"
    except Exception:
        pass
    # 任务内容（用户令 2026-11-28）：报告要能回答「这埭在干什么」。
    # 只取卡上已有的 description／acceptance，⛔ 不从日志里猜、不编造。
    description = str(card.get("description") or "").strip()
    acceptance = card.get("acceptance") or []
    if not isinstance(acceptance, list):
        acceptance = []
    acceptance = [str(x).strip() for x in acceptance if str(x).strip()]
    return {
        "tid": tid,
        "name": card.get("name") or tid,
        "description": description,
        "acceptance": acceptance,
        "vessel": card.get("vessel") or vessel_s,
        "vessel_full": vessel_full,
        "code": code_s,
        "state": card.get("state") or "—",
        "receipt_state": card.get("receipt_state"),
        "evidence_stale": card.get("evidence_stale", False),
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
        "blocking_stage": card.get("blocking_stage"),
        "blocked_reason": card.get("blocked_reason"),
        "resume_kind": card.get("resume_kind"),
        "waiting_for": card.get("waiting_for"),
        "waiting_on": card.get("waiting_on"),
    }


POINT_LIMIT = 6      # 任务／验收最多几条要点
POINT_WIDTH = 46     # 任务要点最多几个字（超了截短加省略号）
ACC_WIDTH = 72       # 验收要点放宽：它本身是判据，截太短会读成断句


# 用户令 2026-11-28：要点要有层级关系，⛔ 全部平铺。
# 规则：带编号的条目（A 组／底线一／1.）是**子项**，缩进一层；
# 但**同一前缀的连续编号是平级的**（底线一／二／三 是兄弟，⛔ 不是父子），
# 所以只有前缀变化时才降一级。
# 编号「族」：A 组／B 组同属「组」族，底线一／二同属「底线」族。
# 同族全部同级（⛔ 不让 A 组当顶层、B 组缩进），族与族之间才分父子。
_SUB_POINT = re.compile(r"^(?:[A-Za-z]\s*组|底线[一二三四五六七八九十\d]+|[（(]?\d+[）).、])")
_SUB_FAMILY = re.compile(r"^(?:[A-Za-z]\s*(组)|(底线)[一二三四五六七八九十\d]+|[（(]?(\d+)[）).、])")


def report_points(d):
    """把卡上的任务／验收提炼成要点（md 与 HTML 共用）。

    只做切分与截短，⛔ 不生成新内容、⛔ 不改写措辞——每个字都来自卡上原文。
    验收本身已是逐条声明，每条就是一点，⛔ 不再二次切分。
    返回 [(层级, 文本)]：层级 0＝顶层，1＝子项（带编号的条目）。
    """
    def clip(text):
        text = " ".join(str(text or "").split())
        return (text[:POINT_WIDTH].rstrip(" ，,、") + "…") if len(text) > POINT_WIDTH else text

    def sub_family(text):
        """编号族：A 组／B 组→'组'，底线二→'底线'，3.→'num'；无编号返回 None。"""
        m = _SUB_FAMILY.match(text or "")
        if not m:
            return None
        return m.group(1) or m.group(2) or "num"

    def level_of(text, state):
        """决定这条要点是顶层还是子项。

        实测踩到的坑：A 组先出现时它前面没有父项 ⇒ 判顶层，B/C/D 同族却被判子项，
        一组兄弟越缩越乱。现在按**族**统一：同族全部同级，族首次出现时定下层级——
        前面已有非编号的父项 ⇒ 子项，否则本族就是顶层。
        `state` 是 {'families': {族: 层级}, 'saw_plain': bool}。"""
        family = sub_family(text)
        if family is None:
            state["saw_plain"] = True
            return 0
        if family not in state["families"]:
            state["families"][family] = 1 if state["saw_plain"] else 0
        return state["families"][family]

    task_points = []
    task_state = {"families": {}, "saw_plain": False}
    flat = " ".join(str(d.get("description") or "").split())
    for part in re.split(r"[；;。]|：", flat):
        part = part.strip(" ，,、")
        if not part:
            continue
        # 「A 组＝xxx（细节…）」⇒ 只留主干，括号里的枚举不进要点
        main = clip(re.split(r"[（(]", part, 1)[0].strip(" ，,、"))
        if main and main not in [t for _, t in task_points]:
            task_points.append((level_of(main, task_state), main))
        if len(task_points) >= POINT_LIMIT:
            break

    def clip_acc(text):
        text = " ".join(str(text or "").split())
        return (text[:ACC_WIDTH].rstrip(" ，,、") + "…") if len(text) > ACC_WIDTH else text

    acc_points = []
    acc_state = {"families": {}, "saw_plain": False}
    for item in d.get("acceptance") or []:
        point = clip_acc(item)
        if point:
            acc_points.append((level_of(point, acc_state), point))
        if len(acc_points) >= POINT_LIMIT:
            break
    return task_points, acc_points


def render_report(repo: Path, tid: str) -> str:
    """把某埭航次渲染成固定 schema 的 md 报告（给 agent / 存档用）。"""
    d = report_data(repo, tid)
    if d is None:
        return "# 航次报告\n\n未找到航次 `{}`。\n".format(tid)
    lines = [
        "# 航次报告 · {}".format(d["name"]),
        "",
        "- 执航船舶：{}".format(d["vessel"]),
    ]
    if d["vessel_full"] and d["vessel_full"] != d["vessel"]:
        lines += ["- 完整身份（短名已缩略）：{}".format(d["vessel_full"])]
    # 任务与验收提炼成要点（用户令 2026-11-28）：md 与 HTML 共用同一份提炼，
    # ⛔ 不一个照搬长段、一个提炼（两份报告会读起来不一样）。
    task_points, acc_points = report_points(d)
    if task_points:
        lines += ["- 任务："] + [
            ("    - {}" if level else "  - {}").format(text) for level, text in task_points]
    if acc_points:
        lines += ["- 验收："] + [
            ("    - {}" if level else "  - {}").format(text) for level, text in acc_points]
    lines += [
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
        "## 事实流摘要（loop 末 12 条）",
        "",
    ]
    lines += ["- {}".format(x) for x in d["tail"]]
    if d["reason"]:
        lines += ["", "## 停因", "", str(d["reason"])]
    # 进度读完之后才是航海札记：航海读数（状态真值）在前，日志维护员撰稿（趣味）在后。
    lines += ["", "## 航海札记", "", "### 航海读数", ""]
    lines += ["- {}".format(x) for x in d["facts"]] if d["facts"] else ["- （暂无）"]
    lines += ["", "### 日志维护员撰稿", ""]
    lines += ["- {}".format(x) for x in d["drafts"]] if d["drafts"] else ["- （本航次暂无撰稿）"]
    lines += ["", "---", "", "本报告由天明渡 GUI 实时渲染，未落盘。原始证据见 `evidence/`。", ""]
    return "\n".join(lines)


# 航次报告页 CSS：与主 GUI 共用同一套设计语言（月面暗色 Frutiger Aero / 玻璃卡片 /
# 光谱边 / ShanWeiZhouHei），但去掉 shader、轮询与动画，保持静态页轻量。
# 变量与 .card 定义刻意与主页面一致，改主页面配色时这里应同步。
REPORT_CSS = r"""
@font-face{font-family:'ShanWeiZhouHei';src:url('/assets/font.ttf') format('truetype');font-weight:100 900;font-display:swap}
:root{
  /* 2026-11-28 用户令（修订）：**全局仍用 ShanWeiZhouHei**（扇尾胄黑），
     只有翻字牌的字符用 Helvetica Neue——见 .flap-card 的 font-family。 */
  --font:'ShanWeiZhouHei','PingFang SC',sans-serif;
  /* 翻字牌专用（2026-11-28 用户令修订）：**必须等宽**——Helvetica Neue 是非等宽，
     'W'/'M' 会超出格子。改用系统自带的等宽黑体：SF Mono（macOS）→ Menlo → Consolas（Windows）
     → DejaVu Sans Mono（Linux）；CJK 仍回退系统黑体。 */
  --font-flap:ui-monospace,'SF Mono',SFMono-Regular,Menlo,Consolas,
    'DejaVu Sans Mono','Liberation Mono','PingFang SC','Hiragino Sans GB',
    'Microsoft YaHei',monospace;
  --bg:#05060a;--surface:rgba(255,255,255,.055);
  --text-1:#f1f5f8;--text-2:#b6c2ce;--text-3:#8b98a6;
  --accent:#4a8ae8;--accent-2:#e8b15c;--accent-3:#a9cff5;--accent-ink:#03121a;
  --good:#7fe4bd;--warn:#ffc857;--bad:#f79a6d;
  --spectrum:linear-gradient(90deg,#ff6f91,#ffb968 20%,#f4ef8f 38%,#7fe4bd 56%,#6cc8ff 74%,#a98bff);
  --glass-veil:linear-gradient(rgba(0,0,0,.14),rgba(0,0,0,.14));
  --radius:18px;--radius-sm:12px;
  --shadow:0 18px 50px rgba(0,0,0,.55),0 2px 8px rgba(0,0,0,.45);
  --state:#4a8ae8;--state-hi:#a9e3fd;--state-ink:#000a0f;--state-soft:rgba(74,138,232,.14);--state-halo:rgba(74,138,232,.40);--state-edge:rgba(120,170,255,.55);
  --state-glow:0 0 3px rgba(190,225,255,.55),0 0 10px rgba(110,170,245,.28);
}
body[data-state="ready"]{--state:#1aa977;--state-hi:#7fe4bd;--state-ink:#03291f;--state-soft:rgba(26,169,119,.16);--state-halo:rgba(26,169,119,.42);--state-edge:rgba(8,150,102,.60);
  --state-glow:0 0 3px rgba(190,255,232,.50),0 0 10px rgba(46,196,150,.26)}
body[data-state="stuck"]{--state:#f2703f;--state-hi:#ffc6ac;--state-ink:#2a0f04;--state-soft:rgba(242,112,63,.16);--state-halo:rgba(242,112,63,.44);--state-edge:rgba(201,63,21,.60);
  --state-glow:0 0 3px rgba(255,214,196,.55),0 0 10px rgba(242,120,72,.28)}
body[data-state="idle"]{--state:#8b98a6;--state-hi:#b6c2ce;--state-ink:#05060a;--state-soft:rgba(139,152,166,.14);--state-halo:rgba(139,152,166,.30);--state-edge:rgba(139,152,166,.40);
  --state-glow:0 0 3px rgba(214,224,236,.32),0 0 9px rgba(150,170,190,.14)}
*{box-sizing:border-box;margin:0;padding:0;font-synthesis:none}
body{background:#05060a;color:var(--text-1);font-family:var(--font);font-weight:500;font-size:14px;line-height:1.6;padding:clamp(14px,3vmin,32px);min-height:100vh}
#wrap{max-width:860px;margin:0 auto;display:flex;flex-direction:column;gap:clamp(10px,1.8vmin,16px)}
.card{position:relative;overflow:hidden;background-image:var(--spectrum),var(--glass-veil),linear-gradient(180deg,rgba(255,255,255,.13) 0 1px,rgba(255,255,255,.035) 2px,rgba(7,11,17,.52) 38%,rgba(4,7,11,.60) 100%);background-size:100% 1px,auto,auto;background-repeat:no-repeat,repeat,repeat;border:1px solid rgba(226,244,255,.22);border-radius:var(--radius);clip-path:inset(0 round var(--radius));box-shadow:inset 0 1px 0 rgba(255,255,255,.55),inset 0 -1px 0 rgba(255,255,255,.10),0 0 0 1px rgba(0,0,0,.65),var(--shadow);padding:1.1em 1.3em}
h1{font-size:1.5em;font-weight:700;line-height:1.25;display:flex;align-items:center;gap:.5em;flex-wrap:wrap}
h1 .badge{font-size:.62em;padding:.15em .7em;border-radius:999px;font-weight:700;color:var(--state-ink);background:var(--state);border:1px solid var(--state-edge)}
h2{font-size:.85em;font-weight:700;color:var(--text-3);letter-spacing:.1em;margin-bottom:.6em}
/* 任务内容（用户令 2026-11-28）：标题下先给「这埭在干什么」，再给身份胶囊。
   正文用可读字号与行高，⛔ 不塞进胶囊（长句会被裁）。 */
/* 任务／验收提炼成要点（用户令 2026-11-28）：给人看的摘要，⛔ 不照搬长段。 */
.task{display:flex;flex-direction:column;gap:.35em;margin-top:.75em}
.task-line{display:flex;gap:.6em;align-items:flex-start;font-size:.9em;line-height:1.65}
.task-line .k{flex:0 0 2.6em;padding-top:.1em;font-weight:700;color:var(--text-3);letter-spacing:.06em}
.pts{flex:1;min-width:0;margin:0;padding:0;list-style:none;display:flex;flex-direction:column;gap:.1em}
/* 用户令 2026-11-28：每行只能有一个点，且要点要有层级。
   全局 `li::before` 画的是实心圆点，这里必须显式盖掉（content:none），
   ⛔ 否则会与下面的「·」叠成两个点。 */
.pts li{position:relative;padding-left:.85em;color:var(--text-1);overflow-wrap:anywhere}
/* ⚠️ 必须把全局 li::before 的**整个盒子**重置掉：它画的是 .32em 橙色实心圆
   （width/height/background/border-radius/top 全都有）。只改 content 和 display 的话，
   橙色圆点还在，新加的「·」会叠在它上面——实测就是「一行两个点」。 */
/* ⚠️ 优先级：全局 `li::before` 是 (0,0,1,1)，`.pts li::before` 也是 (0,0,1,1)，
   而全局那条写在后面 ⇒ 它会赢，橙色圆点照样画出来。
   所以这里用 `.pts li.top::before`（(0,0,2,1)）显式压过它，并把整个盒子重置掉。 */
.pts li.top::before,.pts li.sub::before{content:"·";display:block;position:absolute;
  left:.15em;top:0;width:auto;height:auto;background:none;border-radius:0;
  color:var(--text-3);font-size:1em;line-height:inherit}
/* 子项：缩进一层，点换成更小的空心点，层级一眼看得出 */
.pts li.sub{padding-left:1.9em;color:var(--text-2);font-size:.9em}
.pts li.sub::before{content:"◦";left:1.15em}
.caps{display:flex;flex-wrap:wrap;gap:.45em;margin-top:.7em}
.cap{font-size:.85em;font-weight:700;padding:.2em .8em;border-radius:999px;border:1px solid rgba(226,244,255,.26);background:rgba(255,255,255,.05);color:var(--text-1)}
/* 用户令 2026-11-28：执航船只不是重要信息，⛔ 不用状态色块。
   与航次号同一种普通胶囊，颜色不抢状态 badge。 */
.cap .k{color:var(--text-3);font-weight:500;margin-right:.4em}
.kv{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:.5em .9em}
.kv .row{display:flex;justify-content:space-between;align-items:baseline;gap:.7em;background:rgba(255,255,255,.055);border:1px solid rgba(214,236,255,.08);border-radius:var(--radius-sm);padding:.35em .7em}
.kv .k{font-size:.85em;color:var(--text-2);white-space:nowrap}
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
/* 航海札记：进度读数之后的可展开区。summary 像 h2，点开有反馈，⛔ 不用 JS。 */
details.notes summary,details.subnote summary{cursor:pointer;list-style:none;font-size:.85em;font-weight:700;color:var(--text-3);letter-spacing:.1em;display:flex;align-items:center;gap:.5em}
details.notes summary::-webkit-details-marker,details.subnote summary::-webkit-details-marker{display:none}
details.notes summary::before,details.subnote summary::before{content:"▸";color:var(--state);transition:transform .18s ease;display:inline-block;font-size:.9em}
details[open]>summary::before{transform:rotate(90deg)}
details.notes summary:hover,details.subnote summary:hover{color:var(--text-1)}
details.subnote{margin-top:.8em;padding-top:.7em;border-top:1px solid rgba(226,244,255,.14)}
/* 2026-12-05 用户令：.78/.82/.85 三档近邻合并为一档 .85em，与协图元信息同值。 */
details.notes ul,details.subnote ul{margin-top:.6em}
footer{color:var(--text-3);font-size:.85em;text-align:center;padding:.4em 0}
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
    # 状态 → 配色档。必须与主 GUI 的 `stateClass()` 逐字一致：
    # `ready_to_commit` 是「跑完了等签字」，与 committed 同属 ready（绿）。
    # ⚠️ 实测踩过：这里漏了 ready_to_commit，它落到默认 run（蓝），
    # 与主 GUI 的绿色不一致——同一状态两个颜色，读的人会以为不是一回事。
    data_state = ("ready" if st in ("ready_to_commit", "committed", "pass", "ready", "done")
                  else "stuck" if st in ("stuck", "blocked", "fail", "failed")
                  else "idle" if st in ("idle", "empty", "pending", "cancelled")
                  else "run")

    def gate(label, val):
        cls = "good" if val == "PASS" else "bad" if val == "FAIL" else "na"
        return ('<div class="gate {c}"><span class="ic"></span><span class="lab">{l}</span>'
                '<span class="res">{v}</span></div>').format(c=cls, l=e(label), v=e(val))

    def items(seq, cls="", empty="（暂无）"):
        if not seq:
            return '<li class="muted">' + e(empty) + "</li>"
        return "".join('<li class="{c}">{t}</li>'.format(c=cls, t=e(str(x))) for x in seq)

    # 状态只在标题 badge 出现一次（用户令 2026-11-28：报告里状态信息冗余）。
    # 胶囊只留身份与航次号；⛔ 不再重复一枚「状态 xxx」。
    caps = (
        '<span class="cap" title="完整身份：{vfull}"><span class="k">执航</span>{vessel}</span>'
        '<span class="cap"><span class="k">航次号</span>{code}</span>'
    ).format(vessel=e(d["vessel"]), vfull=e(d["vessel_full"]), code=e(d["code"]))
    # 任务内容（用户令 2026-11-28）：标题下给出「这埭在干什么」，**提炼成若干要点**。
    # 提炼逻辑在 report_points（md 与 HTML 共用），⛔ 不在这里再写一份。
    def point_block(label, points):
        if not points:
            return ""
        # 层级：子项（A 组／底线一…）缩进一层，⛔ 与顶层平铺
        lis = "".join('<li class="{c}">{t}</li>'.format(
            c="sub" if level else "top", t=e(text)) for level, text in points)
        return ('<div class="task-line"><span class="k">{k}</span>'
                '<ul class="pts">{v}</ul></div>').format(k=e(label), v=lis)

    task_html = ""
    if d.get("description") or d.get("acceptance"):
        task_points, acc_points = report_points(d)
        body_rows = "".join(x for x in (point_block("任务", task_points),
                                        point_block("验收", acc_points)) if x)
        if body_rows:
            task_html = '<div class="task">' + body_rows + "</div>"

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

    # 章节顺序按「用户点开报告先看进度」排：概览→闸门→票决→事实流摘要→停因。
    # 航海读数（船位/星位/天光/呼号，状态真值）与日志维护员撰稿（纯趣味）后移，
    # 收进末尾「航海札记」：读数默认展开（是真值），撰稿默认折叠（是点缀）。
    # ⛔ 不隐去：呼号挂投递真值，船位挂 [lat=] 锚点，隐了等于抹掉可核对的状态。
    body = (
        '<div id="wrap">'
        '<div class="card"><h1>航次报告 · {name}<span class="badge">{state}</span></h1>'
        '{task}<div class="caps">{caps}</div></div>'
        '<div class="card"><h2>概 览</h2><div class="kv">{kv}</div></div>'
        '<div class="card"><h2>闸 门</h2><div class="gates">{gates}</div></div>'
        '<div class="card"><h2>事实流摘要 · loop 末 12 条</h2><ul>{tail}</ul></div>'
        '{reason}'
        '<details class="card notes" open><summary>航海札记 · 读数与撰稿</summary>'
        '<h2>航海读数</h2><ul>{facts}</ul>'
        '<details class="subnote"><summary>日志维护员撰稿（趣味，可展开）</summary>'
        '<ul>{drafts}</ul></details>'
        '</details>'
        '<footer>本报告由天明渡 GUI 实时渲染，未落盘 · <a href="/">返回航海日志</a></footer>'
        '</div>'
    ).format(name=e(d["name"]), state=e(d["state"]), task=task_html, caps=caps, kv=kv, gates=gates,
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
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="application-name" content="天明渡">
<meta name="theme-color" content="#05060a">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="天明渡">
<link rel="icon" href="/favicon-32.png" type="image/png" sizes="32x32">
<link rel="icon" href="/favicon.jpg" type="image/jpeg" sizes="512x512">
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">
<link rel="manifest" href="/manifest.webmanifest">
<title>天明渡 · 航海日志</title>
<style>
@font-face{font-family:'ShanWeiZhouHei';src:url('/assets/font.ttf') format('truetype');font-weight:100 900;font-display:swap}
:root{
  --p:1.25px;--a:.42;   /* 荧屏层：扫描线周期与暗部不透明度，#crt 与 #report 共用一份 */
  --cardhalo:0 0 0 0 rgba(0,0,0,0);   /* 骨架辉光缺省为零，html.crt-on 时换成真光晕 */
  /* 2026-11-28 用户令（修订）：**全局仍用 ShanWeiZhouHei**（扇尾胄黑），
     只有翻字牌的字符用 Helvetica Neue——见 .flap-card 的 font-family。 */
  /* 2026-12-05 用户令 · 荧屏↔字体：两套字体分开命名，--font 由开关在下面改写 */
  --font-pixel:'ShanWeiZhouHei','PingFang SC',sans-serif;
  --font-sys:-apple-system,BlinkMacSystemFont,'PingFang SC','Helvetica Neue','Hiragino Sans GB',sans-serif;
  --font:var(--font-pixel);
  /* 翻字牌专用（2026-11-28 修订）：**必须等宽**——Helvetica Neue 是非等宽，
     'W'/'M' 会超出格子。系统自带等宽黑体：SF Mono → Menlo → Consolas → DejaVu。 */
  --font-flap:ui-monospace,'SF Mono',SFMono-Regular,Menlo,Consolas,
    'DejaVu Sans Mono','Liberation Mono','PingFang SC','Hiragino Sans GB',
    'Microsoft YaHei',monospace;
  /* 来雪亭·广寒大道：月面暗色 Frutiger Aero；颜色只留在人造物与 1px 光谱边 */
  --bg:#05060a;--surface:rgba(255,255,255,.055);
  --aero-ring:0 0 0 1px rgba(120,170,255,.30);
  --text-1:#f1f5f8;--text-2:#b6c2ce;--text-3:#8b98a6;
  --accent:#4a8ae8;--accent-2:#e8b15c;--accent-3:#a9cff5;--accent-ink:#03121a;
  --good:#7fe4bd;--warn:#ffc857;--bad:#f79a6d;
  --spectrum:linear-gradient(90deg,#ff6f91,#ffb968 20%,#f4ef8f 38%,#7fe4bd 56%,#6cc8ff 74%,#a98bff);
  --glass-veil:linear-gradient(rgba(0,0,0,.14),rgba(0,0,0,.14));
  --radius:18px;--radius-sm:12px;
  --shadow:0 18px 50px rgba(0,0,0,.55),0 2px 8px rgba(0,0,0,.45);
  --fs:clamp(11px,1.55vmin,15px);
}
*{box-sizing:border-box;margin:0;padding:0;font-synthesis:none}
html,body{height:100%}
/* 2026-12-01 用户报（手机）：页面能左右滑。横向不该有滚动条——所有「填满窗口」的层都锁在 100% 里，
   任何一处超宽都按溢出处理（裁掉），而不是把整页撑开。 */
html,body{max-width:100%;overflow-x:hidden;overscroll-behavior-x:none}
body{background:#05060a;display:grid;place-items:center;font-family:var(--font);font-weight:500;color:var(--text-1);font-size:var(--fs);line-height:1.55;overflow:hidden}
#stage,#ui{max-width:100%}
/* 舞台不再钉成 1:1 方块（1.30.12）：方块在宽屏留两条黑边、在窄屏把整页缩成一小块，
   两种情况都是「机械缩放」。改成填满视口——布局按真实宽高排，水面本来就按 uv 铺，不需要正方构图。
   ⛔ 别用 body 的 grid 行高去撑它：`height:100%` 挂在 `place-items:center` 的 auto 行上，
   百分比会退化成内容高——ego lite 实测 #stage 只有 395px，下半屏整片黑；桌面 Chrome 同码撑满，
   换浏览器就露馅。钉成 position:fixed 直接对 视口 结算，与祖先盒模型无关。 */
#stage{position:fixed;inset:0;width:100%;height:100%;aspect-ratio:auto;overflow:hidden;background:#2a6f86;--state:#4a8ae8;--state-hi:#a9e3fd;--state-ink:#000a0f;--state-soft:rgba(74,138,232,.14);--state-halo:rgba(74,138,232,.40);--state-edge:rgba(120,170,255,.55);--state-glow:0 0 3px rgba(190,225,255,.55),0 0 10px rgba(110,170,245,.28)}
#stage[data-state="ready"]{--state:#1aa977;--state-hi:#7fe4bd;--state-ink:#03291f;--state-soft:rgba(26,169,119,.16);--state-halo:rgba(26,169,119,.42);--state-edge:rgba(8,150,102,.60);--state-glow:0 0 3px rgba(190,255,232,.50),0 0 10px rgba(46,196,150,.26);--bar-fill:linear-gradient(180deg,#d8ffe9,#54cf9d 18%,#1aa977 50%,#0b8459 82%,#075d40)}
#stage[data-state="stuck"]{--state:#f2703f;--state-hi:#ffc6ac;--state-ink:#2a0f04;--state-soft:rgba(242,112,63,.16);--state-halo:rgba(242,112,63,.44);--state-edge:rgba(201,63,21,.60);--state-glow:0 0 3px rgba(255,214,196,.55),0 0 10px rgba(242,120,72,.28);--bar-fill:linear-gradient(180deg,#ffe2d1,#f79a6d 18%,#f2703f 50%,#c93f15 82%,#8e2e0c)}
#stage[data-state="idle"]{--state:#8b98a6;--state-hi:#b6c2ce;--state-ink:#05060a;--state-soft:rgba(139,152,166,.14);--state-halo:rgba(139,152,166,.30);--state-edge:rgba(139,152,166,.40);--state-glow:0 0 3px rgba(214,224,236,.32),0 0 9px rgba(150,170,190,.14);--bar-fill:linear-gradient(180deg,#e7eaed,#8b98a6 50%,#5b636c)}
canvas,#still{position:absolute;inset:0;width:100%;height:100%}
/* 兜底色写在同一行：底图是云盘里的外部素材，可能被回收成「占位文件」而读不出来（EDEADLK）；
   ⛔ 不许把「素材缺了」翻译成「整片黑」——底色先铺上，图能来就盖住它。 */
#still{background:var(--floor-edge,#0e2f3d) url('/assets/floor.jpg') center/contain no-repeat}
#still .sway{position:absolute;inset:-20%;background:radial-gradient(22% 14% at 24% 30%,rgba(255,255,255,.35),transparent 70%),radial-gradient(18% 26% at 62% 44%,rgba(255,255,255,.28),transparent 70%);animation:sway 18s ease-in-out infinite}
@keyframes sway{0%,100%{transform:translate3d(-3%,2%,0)}50%{transform:translate3d(4%,-3%,0) scale(1.06)}}
#live{position:absolute;inset:0;opacity:0;transition:opacity .7s}
#live.on{opacity:1}
/* 加载态转圈：只在首次取数期间出现，读屏与减动效环境一律静止 */
.spin{display:inline-block;width:.85em;height:.85em;margin-right:.55em;border-radius:50%;border:2px solid rgba(178,206,232,.30);border-top-color:var(--accent-3);animation:spin .9s linear infinite;vertical-align:-.08em}
@keyframes spin{to{transform:rotate(360deg)}}
@media (prefers-reduced-motion:reduce){#still .sway,.spin{animation:none}}

/* 网格/弹性两套布局里，子项的 min-width 默认是 auto（=min-content）。告警正文是 nowrap，
   min-content 能到 900px 以上，于是整页被一条告警撑宽。统一钉成 0，窄屏才压得下去。 */
#ui>*{min-width:0}
#ui{position:absolute;inset:0;z-index:2;padding:clamp(12px,3vmin,28px);display:grid;grid-template-columns:1fr clamp(300px,26vw,460px);   /* 侧栏封顶 460：超宽屏按 34% 长会被拉到 870px，卡片里一半是空 */grid-template-rows:auto auto 1fr;gap:clamp(10px,1.8vmin,18px);grid-template-areas:"banner strip" "tabs tabs" "log side"}
/* 荧屏图层（1.30.37）：扫描线＋暗角两层静态叠加，参数同 docs/crt-sample.html。
   ⛔ 这里刻意不用 GLSL 后处理：本页 UI 是 DOM，真要整屏过着色器得先把整页栅格化，
   那是每帧几十毫秒的事；合成层则静止时零重绘。档位口径见 references/crt-shader.md。 */
#crt{position:absolute;inset:0;z-index:3;pointer-events:none;display:none}
#crt.on{display:block}
#crt::before{content:"";position:absolute;inset:0;background:repeating-linear-gradient(to bottom,rgba(0,0,0,var(--a)) 0,rgba(0,0,0,var(--a)) calc(var(--p)*.45),rgba(0,0,0,0) calc(var(--p)*.55),rgba(0,0,0,0) var(--p))}
#crt::after{content:"";position:absolute;inset:0;background:radial-gradient(118% 96% at 50% 50%,rgba(0,0,0,0) 56%,rgba(0,0,0,.30) 100%)}
/* 骨架辉光（1.30.40）：⛔ 不再另起一层、不量框、不做观察器——那是上一版的错。
   光直接长在 .card 自己的 box-shadow 上：同一帧跟卡片一起画，切换、增删、伸缩都零延迟。
   前提是删掉 .card 的 clip-path：外阴影会被它整体裁掉；改用已有的 overflow:hidden＋
   border-radius 裁内容（观感不变，见 references/crt-shader.md 第九条）。
   静态 box-shadow 不触发重绘，是 Chrome 里最便宜的一档（::after 只改 opacity 的老办法同理）。 */
/* 2026-12-05 用户令 · 荧屏↔字体（2026-12-05 定稿，用户确认）：
   带 crt-on（有扫描线/荧光）＝画面主体 #ui 扇尾胄黑、body 直挂文字（告警条等）黑体；
   不带 crt-on（清爽）      ＝画面主体 #ui 系统黑体、body 直挂文字扇尾。
   ⚠ 验收只看 #ui：body 直挂的文字几乎不露脸，拿 body 的 computed style 描述画面会得出相反结论（踩过）。
   ⚠ 变量覆盖而非逐元素改：#ui 子树几十处写 var(--font)，在 #ui 上重定义即整棵换。
   ⛔ 翻字牌 .flap-card 用 --font-flap，不受影响。 */
html:not(.crt-on){--font:var(--font-pixel)}
/* ⚠ #ui 必须同时重写 font-family：只换 --font 变量不够——font-family 是从 body 继承来的
   已计算值，不是在 #ui 上重新求值的；不写这一行，#ui 会跟着 body 走（实测算过）。 */
/* 报告／协调视图弹窗（#report）与 #ui 同档：它承载的是正文，不是 body 边的零碎字样，
   所以跟着画面主体走（2026-12-05 用户令：航次报告与协调视图联动）。
   iframe 内是另一份文档，这里管不到——由 openFrame 的 syncFrameFont() 注入。 */
html:not(.crt-on) #ui,html:not(.crt-on) #report{--font:var(--font-sys);font-family:var(--font)}
html.crt-on{--font:var(--font-sys)}
html.crt-on #ui,html.crt-on #report{--font:var(--font-pixel);font-family:var(--font)}

html.crt-on:not(.glow-off){--cardhalo:0 0 12px rgba(120,180,255,.32),0 0 4px rgba(190,225,255,.18)}
/* 字光（2026-11-30）：DOM 取不到样，bloom 打不到字——字要亮只能靠 text-shadow。
   三层叠：贴笔画的一层给锐度（3px）、外扩一层给弥散（10px）、再远一层给空气感（22px）。
   ⛔ 别指望用 bloom 给字加光；也别把整页抓成位图（预烘 340–555ms 错位已否决）。
   小字（≤10px）单列一档更弱的光：三层大晕在 9–10px 上会把笔画粘成一片。 */
/* ⚠ 字光只在荧屏模式下出现（教师 2026-11-30 令）：与卡片辉光同一个开关关系——
   关荧屏＝扫描线、暗角、卡光、字光一起退，整页回到干净版式。?glow=0 是「荧屏开着但不要光」的旁路。 */
html.crt-on:not(.glow-off){--textglow:0 0 3px rgba(190,225,255,.55),0 0 10px rgba(110,170,245,.30),0 0 22px rgba(70,120,210,.16);
  --textglow-sm:0 0 3px rgba(190,225,255,.35),0 0 7px rgba(110,170,245,.16)}
html.crt-on:not(.glow-off) #log,html.crt-on:not(.glow-off) #side,html.crt-on:not(.glow-off) #banner,
html.crt-on:not(.glow-off) #strip,
html.crt-on:not(.glow-off) #report .rp-bar,html.crt-on:not(.glow-off) #report #rp-title{text-shadow:var(--textglow)}
html.crt-on:not(.glow-off) :is(.k,.probe,.lab,.none,.cnt,.dots,.meta,.sub,.tiny,small,code,#idle,#elapsed-pill),
html.crt-on:not(.glow-off) #report .rp-links{text-shadow:var(--textglow-sm)}
/* 2026-12-01 用户令：「荧屏开着，橙色的字却有冷色调的辉光」——字光没跟字的色走。
   text-shadow 是外晕，RGB 写死就永远冷蓝；暖字（琥珀／橙／稻黄）被冷晕一围，颜色被拉灰，看着像「发蓝的橙」。
   判据：**光的色相必须跟着字的色相**。冷字走原三档；暖字走下面这档；状态字（船名／航线）随状态换档。 */
html.crt-on:not(.glow-off){--textglow-warm:0 0 3px rgba(255,228,182,.55),0 0 10px rgba(242,176,92,.30),0 0 22px rgba(198,126,40,.16);
  --textglow-warm-sm:0 0 3px rgba(255,228,182,.35),0 0 7px rgba(242,176,92,.16)}
html.crt-on:not(.glow-off) :is(#logmode button.on,.ln .m .tag,.vline.odd .k,.ln.draft .m,
  .lane-note.warn,.crew .seat .probe.never,.crew .seat.unassigned .model .todo,.warn){text-shadow:var(--textglow-warm)}
html.crt-on:not(.glow-off) :is(#logmode button.on,.lane-note.warn,.crew .seat .probe.never,
  .crew .seat.unassigned .model .todo,.ln.draft .m){text-shadow:var(--textglow-warm-sm)}
/* 翻字牌的字是暖白（#f3f1e8），也⛔ 配冷光——牌子本身是金属暖调，冷晕会把它照成蓝。 */
html.crt-on:not(.glow-off) .flap-card{text-shadow:0 0 3px rgba(255,232,196,.30),0 0 8px rgba(230,180,110,.14)}
/* 状态字（执航／航次，以及日志里的状态键）随状态换光：绿态配绿光、橙态配暖光、灰态配中性光。 */
html.crt-on:not(.glow-off) :is(#strip b,.vline .k){text-shadow:var(--state-glow,var(--textglow))}
/* 按钮填色也要有光（2026-12-01 用户令：「标题按钮的颜色部分没有辉光差了很多感觉」）。
   ⛔ 字光（text-shadow）只亮笔画，亮不了那块填色；填色的光得用 box-shadow 画在自己身上。
   两处：荧屏开时的「荧屏」钮（蓝填）、「气象／原文／协图」的选中态（琥珀填）。 */
html.crt-on:not(.glow-off) #crt-toggle[aria-pressed="true"]{box-shadow:inset 0 0 0 1px rgba(150,195,255,.65),inset 0 0 20px rgba(74,138,232,.42),0 0 22px rgba(74,138,232,.34);
  text-shadow:0 0 4px rgba(226,240,255,.55),0 0 12px rgba(120,175,255,.30)}
html.crt-on:not(.glow-off) #logmode button.on{box-shadow:inset 0 0 10px rgba(232,177,92,.18),0 0 14px rgba(232,177,92,.32)}
html.crt-on:not(.glow-off) #logmode #coord-open:hover{box-shadow:0 0 14px rgba(169,207,245,.28)}
/* 状态胶囊（2026-12-01 用户令：「#banner 内部的填色也能有荧光感吗」）。
   这块是顶栏唯一一块**实心亮色**——字光罩不住它，原来只有一道黑投影把它压在背景上。
   同一个开关下给它两层光：外圈用本状态色（--state-halo）在深底上晕开，内圈抬一下高光面，
   看上去是「一块发亮的金属牌」而不是「一张贴纸」。⛔ 不改渐变与文字对比度：亮填色上仍是深字。 */
html.crt-on:not(.glow-off) #banner{box-shadow:inset 0 1px 0 rgba(255,255,255,.55),inset 0 -2px 0 rgba(0,0,0,.38),
  0 8px 22px rgba(0,0,0,.45),0 0 16px var(--state-halo),0 0 34px var(--state-halo)}
html.crt-on:not(.glow-off) #banner::before{background:linear-gradient(180deg,rgba(255,255,255,.60),rgba(255,255,255,.22) 42%,rgba(255,255,255,0));
  box-shadow:inset 0 0 14px rgba(255,255,255,.30)}
/* 骨架辉光（1.30.45 定稿：外晕自然衰减，不再有裁剪断口）。
   ⛔ 之前两种失败都不是「参数没调好」：
   ① 26px 糊成一整块亮板——blur 比卡间距 10.92px 宽一倍多，几张卡的光在缝里连成一片；
   ② 10px 仍留一道竖边——**#side 是 overflow-y:auto 的滚动视口，另一轴按规范也算 auto**，
      贴边卡片的晕被裁剪边齐刷刷切断，断口就是那条「竖着的边界」（不是元素，F12 选不中）。
   改法不是把光缩回盒子里（内发光能躲开断口，但丢了外泄的劲），而是**给裁剪边让路**：
   #side 垫 22/24px 内边距（≈blur 的 1.5 倍），再用等量负外边距把外框还原，
   卡片位置与宽度一像素不变，只是光有地方衰减。实测裁剪边上的亮度增量 0——光在到达边界前
   已经透明，没有断口。blur 12px 时衰减带约 18px，故垫 22px。
   ⛔ 以后再调大 blur，必须同步加大这圈内边距，否则断口立刻回来。 */
/* 1.30.42 用户报「荧屏模式下多一个发亮的矩形」：加载中／空数据时 #side 里有只剩内边距的空卡
   （#stats、#crew 那种 342×24 的空条），卡本身没字，26px 光晕反而成了主角——看上去就是一块
   悬空的亮矩形。空卡本来就不是内容，⛔ 不给它光。判据：卡内没有任何非空元素子节点。 */
.card:not(:has(*:not(:empty))){--cardhalo:0 0 0 0 rgba(0,0,0,0)}
#crt-toggle{flex:0 0 auto;align-self:stretch;display:flex;align-items:center;justify-content:center;font-family:var(--font);font-size:.92em;font-weight:700;line-height:1.5;padding:.5em 1em;border-radius:999px;color:var(--text-3);cursor:pointer;
  /* ⛔ 必须显式抹掉底色：.card 的玻璃层是半透明的，<button> 自带 UA 底色（buttonface 浅灰）会从缝里透上来，
     关态就成了「一颗浅灰塑料钮」。待命胶囊是纯 div，底下直接是深色舞台，所以钮也得是透明的才同底。 */
  background:transparent;
  /* 1.30.48：裁圆。高光面故意画得比钮大、顶部探出去（见 ::before），靠这一行让上缘沿圆角弧被裁掉——
     ⛔ 不裁的话，钮缩到接近圆形时，高光面会留下一道水平直边横在圆顶上，像扣了块盖板。 */
  overflow:hidden}
/* 2026-12-01 用户令：「荧屏」缩成「荧」；关态要和「待命」胶囊同一副骨头。
   待命态（#banner 无状态类）的观感 = 1px 冷白描边 ＋ 顶部高光面 ＋ 锥形亮边 ＋ 一道黑投影，
   全是 #banner 自己的伪元素；荧屏钮只有 .card 的玻璃底和一圈 --cardhalo 外晕，并排就不像一个体系。
   关态照抄那三样（伪元素重画一份，⛔ 不能 @extend，纯 CSS 没这玩意儿）；
   ⛔ 同时掐掉 .card 自带的外晕——两个胶囊并排，一个散光一个硬边，看着是两家的按钮。 */
#crt-toggle[aria-pressed="false"]{border-color:rgba(226,244,255,.16);--cardhalo:0 0 0 0 rgba(0,0,0,0);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.50),inset 0 -2px 0 rgba(0,0,0,.45),0 8px 20px rgba(0,0,0,.45)}
/* 1.30.48（2026-12-03 用户报）：钮缩到接近圆形时，顶部高光是一条横贯的胶囊、两端顶到肩上，像一块盖板。
   改成「玻璃球顶部弧光」（参照 Aqua 钮）：圆形面比钮大一圈、上探 20%，由 overflow:hidden 裁出上弧；
   它不再是均匀的横条，宽度由圆的曲率决定，越往两端越窄、越淡。
   核＋晕两层：核心 30%×26% 给球顶一小片高光，外晕 58%×46% 铺开，两层分别到 72%／82% 处归零。
   ⛔ 别再退回 linear-gradient 的定宽胶囊——那是把这颗钮当条状按钮画的。 */
#crt-toggle[aria-pressed="false"]::before{content:"";position:absolute;left:5%;right:5%;top:-20%;height:58%;border-radius:50%;
  background:radial-gradient(ellipse 30% 26% at 50% 30%,rgba(255,255,255,.92),rgba(255,255,255,0) 72%),
             radial-gradient(ellipse 58% 46% at 50% 34%,rgba(255,255,255,.40),rgba(255,255,255,0) 82%);
  pointer-events:none}
#crt-toggle[aria-pressed="false"]::after{content:"";position:absolute;inset:0;border-radius:inherit;padding:1px;pointer-events:none;background:conic-gradient(from 200deg,#bfe0ff,#4a8ae8 30%,#e8b15c 66%,#fff 86%,#bfe0ff);-webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);-webkit-mask-composite:xor;mask-composite:exclude}
#crt-toggle[aria-pressed="true"]{color:#eaf5ff;background:rgba(74,138,232,.30);box-shadow:inset 0 0 0 1px rgba(150,195,255,.65),inset 0 0 18px rgba(74,138,232,.35),0 0 14px rgba(74,138,232,.30)}
#crt-toggle:hover{filter:brightness(1.22)}
#crt-toggle:focus-visible{outline:1px solid rgba(120,170,255,.75);outline-offset:2px}
/* 弹窗（航次报告／协调视图）在 top layer，天然压过 #crt，得单独盖一层。
   ⛔ 不是复制一套参数：--p/--a 挂在 :root 上，#crt 与 #report 都读同一份。 */
html.crt-on #report::after{content:"";position:absolute;inset:0;z-index:9;pointer-events:none;border-radius:inherit;
  background:repeating-linear-gradient(to bottom,rgba(0,0,0,var(--a)) 0,rgba(0,0,0,var(--a)) calc(var(--p)*.45),rgba(0,0,0,0) calc(var(--p)*.55),rgba(0,0,0,0) var(--p)),radial-gradient(118% 96% at 50% 50%,rgba(0,0,0,0) 56%,rgba(0,0,0,.26) 100%)}
.card{position:relative;overflow:hidden;background-image:var(--spectrum),var(--glass-veil),linear-gradient(180deg,rgba(255,255,255,.13) 0 1px,rgba(255,255,255,.035) 2px,rgba(7,11,17,.52) 38%,rgba(4,7,11,.60) 100%);background-size:100% 1px,auto,auto;background-repeat:no-repeat,repeat,repeat;border:1px solid rgba(226,244,255,.22);border-radius:var(--radius);box-shadow:inset 0 1px 0 rgba(255,255,255,.55),inset 0 -1px 0 rgba(255,255,255,.10),var(--cardhalo)}
/* 淡黑 veil 是叠加层，不替换原黑玻璃；外侧 #side 始终透明，不再出现整块垫底 */
/* 1.30.41 用户报「多了一个暗色透明的正方形框」：删掉 clip-path 后，原来被它整条裁掉的
   **外向**阴影露了出来——`0 0 0 1px rgba(0,0,0,.65)` 与 `var(--shadow)`（0 18px 50px 黑 .55）。
   小卡（如 #elapsed-pill 那种 43×42）被这两道黑晕一围就成了暗色方框。
   ⛔ 不补 clip-path（会把新辉光一起裁掉）：外向阴影本就没渲染过，直接删干净，
   只留 inset 高光 + var(--cardhalo)。观感与 1.30.39 一致。 */

/* 2026-11-29：strip-wrap 跨整行靠右（原来只占第 2 列 355px，塞不下 船名+航次+耗时胶囊，
   航次号被 overflow:hidden 裁到只剩一位）。跨行后拿到整行宽度；padding-left 给左侧 banner
   让位。⛔ 船名牌与航次号都不缩。窄屏 media 里改走 flex，这两条对窄屏无效。 */
#strip-wrap{grid-column:1 / -1;grid-row:1;align-self:start;justify-self:end;display:flex;align-items:center;gap:.55em;max-width:100%;min-width:0;padding-left:clamp(4px,22vw,320px)}
/* 协图（2026-12-01 用户令）：从顶栏降级到日志标题栏，与「气象／原文」同一档。
   理由：协图是少数人要看的附页，不是每次都要按的钮；顶栏那个胶囊比荧屏还醒目。
   样式跟着 #logmode button 走，只多一条水蓝描边作区分（它是「另开一页」，不是「本页换看法」）。 */
#logmode #coord-open{color:var(--accent-3);border-color:rgba(169,207,245,.34)}
#coord-open:hover{filter:brightness(1.18)}
#coord-open:focus-visible{outline:1px solid rgba(120,170,255,.75);outline-offset:2px}
#strip{display:flex;align-items:center;gap:1.2em;min-width:0;max-width:100%;padding:.5em 1.2em;border-radius:999px;clip-path:inset(0 round 999px);font-size:.92em;flex-wrap:nowrap;white-space:nowrap}
#strip .seg{display:flex;align-items:center;gap:.45em;white-space:nowrap;flex:0 0 auto}
#strip .seg.ident{flex:0 1 auto;min-width:0;cursor:pointer;border-radius:999px}
#strip .seg.ident:focus-visible{outline:1px solid rgba(120,170,255,.75);outline-offset:2px}
/* 耗时保留且不可收缩；时钟按用户令移除，身份段在窄空间内收缩，整条不换行。 */
/* 耗时牌独立胶囊（2026-11-29 修 iPad 叠字）：不再是 #strip 内的一条 seg，
   与航次翻页牌分层，航次号再长也压不到它。flex:0 0 auto 保证不被挤。 */
/* 耗时（2026-12-01）：从顶栏胶囊降为航况标题行的右端读数——同 .lane-count 一档，字距等宽不跳格。 */
#elapsed-pill{flex:0 0 auto;font-size:.72em;color:var(--text-2);font-variant-numeric:tabular-nums;white-space:nowrap}
#elapsed-pill b{font-weight:700;color:var(--text-1)}
/* 未读取件牌（2026-12-01，aurora-notify-p1）：靠岸后不靠人手动刷新——它跟 /api/state 一起回来。
   未读为 0 时整块 hidden（⛔ 不画一个「0」占位）；有未读才亮。
   ⛔ 不做点击清读：GUI 是只读展示层（红线），清读走 `aurora inbox --read`。 */
#strip #elapsed,#elapsed-pill #elapsed{white-space:nowrap;font-variant-numeric:tabular-nums}
#strip .div{width:1px;height:1.1em;background:rgba(214,236,255,.18);flex:0 0 auto}
#strip b{font-weight:700;color:var(--state-hi)}
#strip .seg.ident .k{font-size:.78em;color:var(--text-3);font-weight:500}
/* 2026-11-28 用户令：执航/航次两个牌子要**上下对齐、居中于容器**。
   b 用 inline-flex + align-items:center，两个牌子同高（1.5em）自然对齐。 */
#strip .seg.ident b{color:var(--text-1);font-weight:700;letter-spacing:.02em;
  display:inline-flex;align-items:center;line-height:1;vertical-align:middle}
#strip .seg.ident b#voyage{color:var(--accent-3)}
/* 航次整牌点击复制（2026-11-28 用户令）：⛔ 不再叠透明文本框。
   牌仍是动画本体；点击复制「执航／航次号／状态」完整三字段。 */
#voyage{position:relative;isolation:isolate;cursor:pointer;border-radius:3px}
#voyage .flap-inline{position:relative;z-index:1;pointer-events:none;user-select:none}
#voyage:focus-visible{outline:1px solid rgba(120,170,255,.65);outline-offset:3px}
/* 浮龟式短提示：结果本身一句话，2.4s 主动隐去；⛔ 不用模态弹窗打断。 */
#copy-toast{position:fixed;left:50%;bottom:24px;z-index:40;display:flex;align-items:center;
  max-width:calc(100vw - 32px);padding:10px 16px;border-radius:12px;
  background:#15191e;color:#f3f1e8;box-shadow:0 18px 44px rgba(0,0,0,.35);
  font-family:var(--font);font-size:13px;line-height:1.5;opacity:0;
  transform:translate(-50%,14px) scale(.96);pointer-events:none;
  transition:opacity .16s ease,transform .2s ease}
#copy-toast.show{opacity:1;transform:translate(-50%,0)}
#copy-toast.fail{border:1px solid #c2462e}
@media (prefers-reduced-motion:reduce){#copy-toast{transition:none}}
/* 2026-11-28 用户令：翻页牌字号大一点，航次可读性优先。
   只放大牌子（1em → 1.25em），⛔ 不改 #strip 整体字号与容器布局。 */
#strip .seg.ident .flap-card{font-size:1.25em}
.badge{padding:.1em .7em;border-radius:999px;font-weight:700;font-size:.85em;color:var(--state-ink);background:var(--state)}

#banner{grid-area:banner;align-self:start;justify-self:start;max-width:100%;padding:.55em 1.4em;border-radius:999px;font-weight:700;font-size:1.05em;color:var(--text-1);position:relative;overflow:hidden;border:1px solid rgba(226,244,255,.16);box-shadow:inset 0 1px 0 rgba(255,255,255,.50),inset 0 -2px 0 rgba(0,0,0,.45),0 8px 20px rgba(0,0,0,.45)}
#banner::before{content:"";position:absolute;left:7%;right:7%;top:3px;height:calc(50% - 4px);border-radius:999px;background:linear-gradient(180deg,rgba(255,255,255,.40),rgba(255,255,255,.16) 42%,rgba(255,255,255,0));pointer-events:none}
#banner::after{content:"";position:absolute;inset:0;border-radius:inherit;padding:1px;pointer-events:none;background:conic-gradient(from 200deg,#bfe0ff,#4a8ae8 30%,#e8b15c 66%,#fff 86%,#bfe0ff);-webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);-webkit-mask-composite:xor;mask-composite:exclude}
#banner.run{background:linear-gradient(180deg,#a9e3fd,#3aa6e0 20%,#1478b0 60%,#4aa8c8 90%,#b6e9f7);color:#000a0f;border-color:rgba(9,84,124,.55)}
#banner.ready{background:linear-gradient(180deg,#9fe9c6,#1aa977 20%,#0b8459 60%,#4fc394 90%,#b0ecd2);color:#03291f;border-color:rgba(8,96,66,.55)}
#banner.stuck{background:linear-gradient(180deg,#ffc6ac,#f2703f 20%,#c93f15 60%,#d7833f 90%,#ffd9bd);color:#2a0f04;border-color:rgba(150,52,14,.55)}
#banner.pop{animation:pop .28s ease}
@keyframes pop{0%{transform:scale(.96)}60%{transform:scale(1.02)}100%{transform:scale(1)}}

/* 告警条（1.30.5）：撞坞／成本闸／探活三件事。
   只提示不裁决——⛔ 这里没有按钮能改批次；能做的只有「读」与「关」。

   2026-11-27 改（用户令「这个横幅提示不需要站这么重要的位置，请移到页面右下角的一个容器中，
   轻微滚动播放就可以」）：以前占 grid 的 `notices notices` 整行，紧贴横幅下方，
   视觉权重跟「船位」一样高——但它是**背景信息**，不该抢主视线。
   现在改成右下角浮层：固定定位、限宽、限高、内部轻微滚动；不占 grid 行。
   ⛔ 移动端（<960）不浮：小屏浮层会盖住日志，那条路上仍走流内。 */
#notices{position:fixed;right:clamp(10px,2vmin,22px);bottom:clamp(10px,2vmin,22px);z-index:6;
  width:clamp(260px,24vw,380px);max-height:min(38vh,320px);overflow-y:auto;overscroll-behavior:contain;
  display:flex;flex-direction:column;gap:.4em;padding:.2em;
  /* 轻量滚动条：不抢眼，但滚得动 */
  scrollbar-width:thin;scrollbar-color:rgba(226,244,255,.28) transparent}
#notices::-webkit-scrollbar{width:6px}
#notices::-webkit-scrollbar-thumb{background:rgba(226,244,255,.24);border-radius:3px}
#notices::-webkit-scrollbar-track{background:transparent}
#notices:empty{display:none}
/* 浮层里的告警条压暗一档：它是背景信息，⛔ 不与主读数争亮度 */
#notices .notice{font-size:.8em;background:rgba(8,12,18,.82);backdrop-filter:blur(6px)}
.notice{display:grid;grid-template-columns:auto minmax(0,1fr) auto;min-width:0;align-items:start;gap:.6em;padding:.5em .8em;border-radius:var(--radius-sm);border:1px solid rgba(226,244,255,.20);background:rgba(8,12,18,.72);font-size:.86em;box-shadow:inset 0 1px 0 rgba(255,255,255,.16)}
.notice .ic{width:.6em;height:.6em;border-radius:2px;margin-top:.55em;background:var(--text-3)}
.notice.warning{border-color:rgba(255,200,87,.42)}
.notice.warning .ic{background:var(--warn)}
.notice.info .ic{background:var(--accent-3)}
.notice .tt{font-weight:700;color:var(--text-1)}
.notice>div{min-width:0}
/* 正文那条 1fr 要能被压窄，否则 nowrap 会把整条告警撑出卡片外（实测溢出到 × 按钮外面） */
.notice .ds{color:var(--text-2);margin-top:.15em;overflow-wrap:anywhere;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
/* 1.30.10：正文默认只占一行（一条高）。超了就折叠，⛔ 不让五行长文把告警区撑满。 */
.notice.open .ds{white-space:normal;overflow:visible}
.notice .more{margin-left:.6em;font-weight:400;font-family:var(--font);background:none;border:0;padding:0;color:var(--accent-3);font-size:max(11.5px,.92em);cursor:pointer;text-decoration:underline;text-underline-offset:2px}
.notice .more:hover{color:var(--text-1)}
.notice .x{font-family:var(--font);background:none;border:1px solid rgba(226,244,255,.22);color:var(--text-3);border-radius:999px;width:1.5em;height:1.5em;line-height:1;cursor:pointer;font-size:.9em}
.notice .x:hover{color:var(--text-1);border-color:rgba(226,244,255,.45)}

/* ── 撞坞 LED 灯牌（2026-11-28 第三版）──────────────────────────
   标题单独慢滚，正文用浅色小字；点阵只画在 LED 视口内，⛔ 不外露。
   展开状态保存在 DOM 之外，1.8s 轮询重绘后仍保持展开。 */
.notice.led{grid-template-columns:minmax(0,1fr);align-items:start;gap:2px;
  cursor:pointer;overflow:visible;flex:0 0 auto;max-height:none}
  border-color:rgba(255,145,48,.34);background:#090705;
  box-shadow:inset 0 1px 0 rgba(255,180,92,.10),inset 0 -1px 0 rgba(0,0,0,.7)}
.notice.led>div{min-width:0}
.notice.led .led-head{display:flex;align-items:center;gap:5px;min-width:0;height:16px}
.notice.led .ds{position:relative;flex:1;min-width:0;height:16px;margin:0;
  overflow:hidden;text-overflow:clip;white-space:nowrap;color:#ffb15c;
  font-family:var(--font);font-size:12px;font-weight:400;line-height:16px;
  letter-spacing:0;
  /* 用户令：灯珠点亮要看得见。提高芯点亮度与近场橙光，⛔ 不加大字号。 */
  text-shadow:0 0 1px rgba(255,190,105,.85),0 0 3px rgba(255,137,42,.52)}
.notice.led .led-viewport{position:absolute;inset:0;display:block;overflow:hidden;
  line-height:16px;white-space:nowrap;
  background-image:radial-gradient(circle,rgba(255,177,83,.38) .65px,transparent .95px);
  background-size:2px 2px}
.notice.led .led-viewport::after{content:"";position:absolute;inset:0;pointer-events:none;
  background-image:radial-gradient(circle,transparent .3px,rgba(5,3,2,.16) .7px);
  background-size:2px 2px}
.notice.led .led-track{display:inline-flex;align-items:flex-start;white-space:nowrap;
  will-change:transform;animation:berthLedScroll var(--led-duration,30s) linear infinite;
  animation-play-state:paused}
.notice.led .led-track.scrolling{animation-play-state:running}
.notice.led .led-copy{display:block;flex:0 0 auto;height:16px;line-height:16px;
  white-space:nowrap;padding-right:0}
.notice.led .led-copy+.led-copy{padding-left:48px}
.notice.led .more{display:none!important;position:static;flex:0 0 auto;margin:0;padding:0 3px;
  background:#090705;color:#ffad60;font-size:10px;line-height:14px;height:14px;
  text-decoration:none;border:1px solid rgba(255,155,66,.28);border-radius:2px}
.notice.led .more:hover{color:#ffd0a0;border-color:rgba(255,155,66,.6)}
.notice.led .x{position:static;flex:0 0 14px;width:14px;height:14px;margin:0;
  color:#c87939;border-color:rgba(255,155,66,.28);font-size:10px;line-height:12px}
.notice.led .x:hover{color:#ffc080;border-color:rgba(255,155,66,.6)}
.notice.led .led-detail{display:none;margin:5px 0 1px;color:#d2ccc2;
  font-family:var(--font);font-size:11px;font-weight:400;line-height:1.65;
  white-space:normal;text-shadow:none;border-top:1px solid rgba(255,155,66,.14);padding-top:5px}
.notice.led .detail-item{display:block;margin:0 0 5px;padding-left:8px;position:relative}
.notice.led .detail-item:last-child{margin-bottom:0}
.notice.led .detail-item::before{content:'·';position:absolute;left:0;color:#c87939}
.notice.led .detail-item{overflow-wrap:normal;word-break:normal;line-break:strict}
.notice.led .detail-path{overflow-wrap:anywhere;word-break:break-all}
.notice.led.open .led-detail{display:block;overflow:visible;max-height:none;height:auto;flex:0 0 auto}
.notice.led.open{overflow:visible;max-height:none;height:auto}
/* 展开卡正文参与外层正常布局；⛔ 不用 absolute 撑出父盒后被裁底。 */
#notices:has(.notice.open){overflow-y:auto;align-content:flex-start}
.notice.led.open .ds{flex:1}
.notice.led.open .led-track{transform:none}
@keyframes berthLedScroll{from{transform:translateX(0)}to{transform:translateX(var(--led-shift,-50%))}}
@media (prefers-reduced-motion:reduce){.notice.led .led-track{animation:none!important;transform:none!important}}
/* 航次报告弹窗（1.30.30） */
#report{width:min(980px,92vw);height:min(88vh,920px);max-width:none;max-height:none;margin:auto;padding:0;   /* 全局 *{margin:0} 会清掉 dialog 自带的居中，这里补回 */border:1px solid rgba(214,236,255,.22);border-radius:var(--radius);background:#070b11;color:var(--text-1);box-shadow:var(--shadow);overflow:hidden}
#report[open]{display:flex;flex-direction:column}
#report::backdrop{background:rgba(3,5,8,.74);backdrop-filter:blur(5px)}
/* 工具条（2026-12-02 水滴号）：行高必须容得下关闭钮的 44px 命中区——
   首版实测按钮盒 46px 而条高只有 38px，上下各 4px 溢出到 dialog 上，
   四角 elementFromPoint 全落到 #report（看着“热区很大”实际点不到）。
   ⇒ 用 min-height 把条撑到 ≥ 命中区，而不是让热区溢出到条外。 */
.rp-bar{display:flex;align-items:center;gap:1em;padding:.4em .6em .4em 1.1em;border-bottom:1px solid rgba(214,236,255,.12);font-size:.92em;min-height:calc(1.6em + 22px)}
#rp-title{flex:1;min-width:0;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
/* 工具条右侧（2026-12-02 水滴号）：
   ① 关闭钮的**可点判定区**要 ≥44px，但视觉仍是 1.6em 小圆；
   ② 加宽后的热区 ⛔ 不得盖住 md／新开页两条链接；
   ③ 窄屏不换行、不横向溢出。
   做法：命中区就是按钮**本体**的盒（44×44），视觉小圆交给 ::after 画——
   ⛔ 不用溢出到父盒外的伪元素（`#report` 是 `overflow:hidden`，溢出去的会被裁掉、点不到）；
   ⛔ 也不用 padding 撑盒（盒会高过 .rp-bar，四角落到 dialog 上）。 */
.rp-links{display:flex;align-items:center;gap:.7em;flex:0 0 auto;min-width:0}
.rp-links a{color:var(--accent-3);text-decoration:none;font-size:.86em;flex:0 0 auto;white-space:nowrap}
.rp-links a:hover{text-decoration:underline;text-underline-offset:2px}
/* 关闭钮（2026-12-02 水滴号，第四版定稿）：
   前三版实测教训（逐条都有读数）：
     ① 伪元素溢出到 #report 外 ⇒ 被 overflow:hidden 裁掉，点不到；
     ② padding 撑大按钮盒 ⇒ 盒比 .rp-bar 高，四角落到 dialog 上；
     ③ 绝对定位伪元素 ⇒ 伪元素不参与命中测试（elementFromPoint 仍返回 BUTTON 本体）。
   结论：**命中区必须就是按钮本体的盒**。做法＝按钮 44×44，
   视觉上的小圆用 ::after 画（画在盒中央、不参与命中），⛔ 不靠溢出。 */
#rp-close{font-family:var(--font);background:none;border:0;color:var(--text-3);
  line-height:1;cursor:pointer;font-size:1em;flex:0 0 auto;
  width:44px;height:44px;padding:0;box-sizing:border-box;
  display:inline-flex;align-items:center;justify-content:center;
  position:relative;z-index:2}
/* 视觉小圆：只画外观，不抢命中 */
#rp-close::after{content:"";position:absolute;top:50%;left:50%;
  width:1.6em;height:1.6em;transform:translate(-50%,-50%);
  border:1px solid rgba(226,244,255,.22);border-radius:999px;pointer-events:none}
#rp-close:hover::after{border-color:rgba(226,244,255,.45)}
#rp-close:hover{color:var(--text-1)}
/* 链接与热区之间留出 ≥ 热区外扩量（11px），⛔ 不让热区压住链接 */
.rp-links{gap:calc(.7em + 11px);position:relative;z-index:1}
/* 键盘焦点环（2026-12-02 水滴号，浮龟 interaction-feel §4「焦点必须看得见」）。
   实测：`#rp-close` 与两条链接原先**没有任何 :focus-visible 规则**——
   全局那条 `button:focus-visible{outline:2px solid var(--state-hi)}` 只覆盖 <button>，
   两条 <a> 完全落在外面，走浏览器默认 `outline:auto` + rgb(0,95,204)，
   在近黑弹窗上是一道刺眼的系统蓝，与本页其余控件（#crt-toggle／#coord-open／#voyage
   统一 rgba(120,170,255,.75)）不成一套。
   ⇒ 三个控件统一补同色环（不依赖 --state-* 变量，避免再被变量作用域绊一次）。
   ⚠️ 验证方式记一笔：`el.focus()` **不触发** :focus-visible，`getComputedStyle` 会读到
   `outline:none`——那是测法不对，不是环没画。正确测法是 CDP `CSS.forcePseudoState`
   强制 `focus-visible`，实测三控件均得 `solid rgba(120,170,255,.75)`。 */
#rp-close:focus-visible{outline:1px solid rgba(120,170,255,.75);outline-offset:2px}
/* 两条链接原先**没有任何 CSS 选择器**（只在 HTML 里作 id、在脚本里作 $('rp-md')），
   焦点环因此落到浏览器默认的 `outline:auto` + rgb(0,95,204)——在近黑弹窗上是一道刺眼的系统蓝，
   与本页其余控件（#crt-toggle／#coord-open／#voyage 统一 rgba(120,170,255,.75)）不成一套。
   实测读数：Tab 到 #rp-md 时 outlineStyle=auto、outlineColor=rgb(0,95,204)。
   ⇒ 补上同色环；链接是行内小字，环贴一点（offset:2px）才不飘。 */
#rp-md:focus-visible,#rp-open:focus-visible{outline:1px solid rgba(120,170,255,.75);outline-offset:2px;border-radius:2px}
/* 窄屏：收紧字号与间距，保证三项完整可见且不溢出 */
@media (max-width:960px){
  .rp-bar{gap:.5em;padding:.4em .45em .4em .7em}
  .rp-links{gap:calc(.45em + 11px)}
  .rp-links a{font-size:.8em}
  #rp-close{width:44px;height:44px}
}
#rp-frame{display:block;flex:1;width:100%;border:0;background:var(--bg)}
/* 报告与协图共用同一弹窗骨架；iframe 内页只保留内容，不再嵌一套页头／返回按钮。 */
#report[data-kind="coordination"] .rp-links a{display:none}

/* 航迹：一埭一个点。空的埭也占位（⛔ 空着会被读成「没问题」） */
.dots{display:flex;align-items:center;gap:.32em;flex-wrap:nowrap;margin-top:.15em;min-width:0;flex:0 0 100%}
.dots .lab{font-size:.72em;color:var(--text-3);margin-right:.15em;white-space:nowrap}
.dots .d{width:.62em;height:.62em;border-radius:2px;background:var(--text-3);opacity:.45}
.dots .d.ok{background:var(--good);opacity:1}
.dots .d.bad{background:var(--bad);opacity:1}
.dots .d.na{background:transparent;border:1px dashed var(--text-3);opacity:.8}
.dots .slot{width:.62em;height:.62em;border-radius:2px;border:1px dashed rgba(139,152,166,.45)}
.dots .none{font-size:.72em;color:var(--text-3)}
/* 读数只出现一次（1.30.47）：方块画得出就由方块说，方块画不出（total>10）才由数字说。
   ⛔ 不再 margin-left:auto——那会把同一句读数推到行尾，与方块隔一整行，看着像两条信息。 */
.dots .cnt{font-size:.72em;color:var(--text-3);white-space:nowrap;font-variant-numeric:tabular-nums}
.crew .seat .probe{grid-column:1/-1;margin-top:.15em;font-size:.7em;color:var(--text-3)}
.crew .seat .probe.bad{color:var(--bad)}
.crew .seat .probe.never{color:var(--accent-2)}
/* 2026-12-05 加：时钟可疑单列 warn 色——不是「探活没过」（bad），是「时间输入不可信」 */
.crew .seat .probe.skew{color:var(--warn)}

#log{grid-area:log;display:flex;flex-direction:column;min-height:0;min-width:0;padding:1.1em 1.3em}
#log h2{font-size:1.05em;font-weight:700;display:flex;align-items:center;gap:.6em;margin-bottom:.6em}
#log h2 .src{font-size:.75em;color:var(--text-3);font-weight:500;letter-spacing:.06em}
#logmode{display:flex;gap:.35em;margin-left:auto}
#logmode button{font-family:var(--font);font-size:.72em;font-weight:700;padding:.12em .6em;border-radius:999px;border:1px solid rgba(226,244,255,.24);background:rgba(255,255,255,.05);color:var(--text-2);cursor:pointer;white-space:nowrap}
#logmode button.on{background:rgba(232,177,92,.18);color:var(--accent-2);border-color:rgba(232,177,92,.5)}
/* 撰稿行（旁白／异象）在手记态也留在日志里（1.32.x 教师令 2026-11-30）：
   1.30.25 曾把它整行隐掉，理由是「气象栏已经有了」——实测结果是人很少再看到维护员
   自己的话（气象栏默认只露两句，还得点开）。现在改为：照常出，但只留最近 6 条、
   用斜体与浅色区分，⛔ 不抢事实行的位置。原文态照旧全显。 */
body:not(.log-raw) #stream .ln.draft{display:block;font-style:italic;color:var(--text-2)}
body:not(.log-raw) #stream .ln.draft .m{color:var(--text-2)}
.ln .m.keeper{color:var(--text-1)}
.ln .m .tag{color:var(--accent-2);font-weight:700}
/* 旁白收成一行「气象栏」（1.30.25）：五句氛围文常驻日志卡顶是 108px 的装饰，
   用户来读的是日志。只露船位一句，其余四句点开才展开；锚点角标一律进 title。
   ⛔ 不用 opacity 变淡——变淡仍占位，一屏照样长。 */
#voice{border-bottom:1px solid rgba(214,236,255,.18);padding-bottom:.5em;margin-bottom:.5em;display:flex;flex-direction:column;gap:.28em;cursor:pointer;user-select:none}
#voice .vline{display:none}
#voice .vline:first-child,#voice .vline:nth-child(2){display:flex}
#voice.open .vline{display:flex}
#voice .vline .a{display:none}
#voice.open .vline .a{display:inline}
/* 开关是卡头「气象」胶囊（1.30.33）：⛔ 不再寄生在星位行尾——行内锚点也靠 auto 边距靠右，
   两处 auto 把空档劈成两半，芯片孤悬行中、「收起」被顶到极右读成又一枚芯片。 */
#voice:hover{border-bottom-color:rgba(214,236,255,.4)}
.vline{display:flex;gap:.6em;align-items:baseline;font-size:.92em}
.vline .k{flex:0 0 3.2em;font-weight:700;color:var(--state-hi)}
.vline .t{color:var(--text-1)}
.vline .a{margin-left:auto;flex:0 0 auto;font-size:.72em;color:var(--text-3);background:var(--state-soft);border:1px solid var(--state-edge);border-radius:6px;padding:0 .5em;white-space:nowrap}
.vline.odd .k{color:var(--accent-2)}.vline.odd .t{color:var(--text-2)}
#stream{flex:1;min-height:0;min-width:0;overflow-y:auto;overflow-wrap:anywhere;display:flex;flex-direction:column;gap:.3em;scrollbar-width:thin;scrollbar-color:rgba(139,152,166,.5) transparent;overflow-anchor:none}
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

#side>*{flex:0 0 auto}   /* ⛔ 别让 flex 先缩卡片：行高不够时卡片会被压扁、再被 overflow:hidden 切掉字 */
#side>.card{pointer-events:auto}   /* #side 本体不接指针（它向外垫了一圈给辉光衰减），只让卡自己接 */
/* 2026-12-01（移动端）：滚动链不许往外传——右栏滚到底继续拖，iOS 会把剩下的滑动交给文档，
   文档虽然 overflow:hidden，仍会整页橡皮筋回弹，人看到的就是「整个画面被上下滑动」。
   ⛔ 不是给文档再加一层 hidden 能解决的：挡的是「滚动传递」这件事，所以在内滚容器上收口。 */
#log,#stream,#side{overscroll-behavior:contain}
#side{grid-area:side;display:flex;flex-direction:column;gap:clamp(8px,1.4vmin,14px);min-height:0;overflow-y:auto;padding-block:24px;margin-block:-24px;padding-inline:22px;margin-inline:-22px;pointer-events:none;scrollbar-width:thin;scrollbar-color:rgba(139,152,166,.5) transparent;background:none!important;border:0!important;box-shadow:none!important;filter:none!important;
}
#side::before,#side::after{content:none!important;display:none!important;background:none!important;box-shadow:none!important}
#side .card{padding:.9em 1.1em}
#head .name{font-size:1.15em;font-weight:700;line-height:1.25}
.nameline{display:flex;align-items:baseline;gap:.5em;flex-wrap:wrap;min-width:0}
.indep-tag{flex:0 0 auto;font-size:.74em;font-weight:700;line-height:1.4;letter-spacing:.04em;
  padding:.1em .5em;border-radius:999px;color:#ffd9a8;
  background:rgba(180,96,32,.22);border:1px solid rgba(255,180,110,.45)}
.indep-tag[hidden]{display:none}
#head .coord{font-size:.8em;color:var(--text-3);margin-top:.2em}
/* 航次标签条（1.30.12 → 1.30.30）：航次切换是「导航」，站在 #side 之外。
   壳与 #strip 同一个 .card 胶囊；标签是胶囊里的胶囊，选中项描一圈状态色。
   增长逻辑：只平铺未完的航次（在航／待命／靠泊／搁浅）＋当前选中；已入港／停航收成末尾
   一枚「已收 N ▾」，点开在本条内换行列出。入口始终看得见（在航的全在、已收的有计数），
   ⛔ 不是 1.30.12 否掉的「把入口藏进下拉」；横向滚动只在未完项自己溢出时兜底。 */
.tabrail{grid-area:tabs;position:relative;z-index:6;display:flex;align-items:flex-start;gap:.5em;min-width:0;
  /* 右侧总埭数入口固定占一个槽位（⛔ 不把入口挤到下一行或垂直居中漂移）。
     左侧「航次」标签已删（2026-11-30 教师令：冗余，顶部执航胶囊已有航次号），左 padding 收窄。 */
  padding:.32em 4.6em .32em .7em;border-radius:999px;clip-path:inset(0 round 999px);font-size:.92em}
.tabrail.open{border-radius:22px;clip-path:inset(0 round 22px)}
.tabrail[hidden]{display:none}
#tabs{display:flex;align-items:center;gap:.25em;flex:1;min-width:0;overflow-x:auto;overflow-y:hidden;scroll-snap-type:x proximity;scrollbar-width:none;overscroll-behavior-x:contain;overscroll-behavior-y:contain}
/* 翻页牌风味（2026-11-28 用户令，第二版）：**原地翻 #vessel / #voyage 本身**，
   ⛔ 不再铺全屏 overlay。理由：用户要的是「船号 / 航次号作为一个整体牌子在翻」，
   全屏遮罩是弹窗感，抢戏。
   尺寸随行内字号走（em），⛔ 不撑破 `.seg.ident` 的布局；翻完换回纯文本。 */
.flap-inline{display:inline-flex;gap:.06em;vertical-align:baseline}
/* 2026-11-28 用户令：**两个牌子的字号与高度必须一致、上下对齐居中**。
   高度统一 1.5em（整块牌与逐字牌同高），靠 flex 居中。 */
.flap-card{position:relative;display:inline-flex;align-items:center;justify-content:center;
  /* 2026-11-28 修：等宽字符在 11.4px 下约 6.9px 宽，`.66em` 只有 7.5px ⇒ 挤。
     给到 .82em（≈9.4px）+ 内边距，字符不贴边。 */
  width:.82em;height:1.5em;perspective:400px;font-size:1em;font-weight:700;
  line-height:1;text-align:center;color:#f3f1e8;user-select:none;
  vertical-align:middle;font-family:var(--font-flap)}
/* 整块牌（2026-11-28 第三版）：整个船号作为一张牌，宽度按内容走，⛔ 不拆字母。 */
/* 整块牌（2026-11-28，第九版·定稿）：**放弃两片裁切，用单行文字 + 中缝线**。
   踩了七版才认：整块牌在 11px 字号下，两片裁切每片只剩 5px，怎么调都塌。
   真翻页牌的观感靠三件事，不靠裁字：
     ① 一块有厚度的牌（深底 + 圆角 + 内阴影）
     ② 中间一道明显的缝
     ③ 翻动时上片转下去、下片转上来
   ⇒ 文字只渲染一次（⛔ 不重复），中缝用 ::after 画，翻动靠 .flip-top/.flip-bottom 两片
     临时叠上去（只在翻的那 200ms 存在，平时不在 DOM 里）。 */
/* ═══ 牌面造型（2026-11-28 第十版·统一）═══
   用户令：「翻页的板子的造型也没统一，左边的执航板子你给了一些厚度（上方有一个浅色横条
   暗示了厚度），而右边的又是另外一套逻辑，请统一。」
   ⇒ **一套造型，两个牌子共用**：深底渐变 + 3px 圆角 + 上浅下深内阴影（厚度感）
     + 2px 渐变中缝。⛔ 不再给逐字牌单独一套（旧版 2px 圆角 / 1px 纯色缝 / .half 自带底色）。 */
.flap-card{
  background:linear-gradient(180deg,#2d3135 0%,#1d2023 100%);
  border-radius:3px;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.10), inset 0 -1px 0 rgba(0,0,0,.5)}
/* 中缝：所有牌共用一道 2px 渐变暗线 */
.flap-card::after{content:"";position:absolute;top:50%;left:0;right:0;
  height:2px;margin-top:-1px;z-index:10;pointer-events:none;
  background:linear-gradient(180deg,rgba(0,0,0,.9),rgba(0,0,0,.55))}

/* 整块牌：⛔ 不拆字母。
   用户令（2026-11-28）：「执航字牌的宽度由最长的船名决定，固定这个宽度。」
   ⇒ 宽度用 JS 量全池最长船名后写死（--vessel-w），⛔ 不再 max-content 随内容跳。
     滚动中间页（北辰号/望舒号…）与目标船号同宽，牌子不左右伸缩。 */
.flap-card.flap-whole{width:var(--vessel-w,max-content);min-width:1.2em;
  padding:0 .3em;letter-spacing:.01em;white-space:nowrap;overflow:hidden}

/* 上下两片：两个牌子共用同一套裁切（上片露上半、下片露下半），⛔ 不再各写一套 */
/* 用户令（2026-11-28）：.half 底色统一成 #232629 + 自己的渐变。
   上片亮一点（受光）、下片暗一点（背光），两片各带渐变才有厚度。 */
/* 裁切（2026-11-28 定稿，用户令「右侧的字母裁切逻辑还是有问题，裁切不到位，
   导致高度比执航的牌子要高」）：
   根因——`.top` 行高继承牌的 1（11.4px）而 `.bottom` 是 0，两半行高不一致，
   上片的字按 11.4px 排在 8.5px 盒里 ⇒ 字顶出盒、看着比整块牌高。
   正解（经典翻页牌）：**两半的文字行高都 = 牌高 1.5em**，文字包一层 .glyph：
     · 上片 top:0，.glyph 不位移 ⇒ 字的中心落在牌中线，露上半；
     · 下片 bottom:0，.glyph 用 translateY(-50%) 上移 ⇒ 同一个字的中心仍在牌中线，露下半。
   两半拼回去正好是一个完整的字，且与整块牌同高、同位置。 */
.flap-card .half{position:absolute;left:0;width:100%;height:50%;overflow:hidden;
  backface-visibility:hidden;background:#232629;
  line-height:1.5em;text-align:center}
.flap-card .half .glyph{display:block;line-height:1.5em;will-change:transform}
/* 厚度也要画在半片上：逐字牌平时上下两半覆盖底牌，底牌的 inset 高光/暗边
   会被遮住。上片补顶部 1px 浅色条，下片补底部 1px 深色条，与整块牌完全同语言。 */
.flap-card .top{top:0;border-radius:3px 3px 0 0;transform-origin:bottom center;
  background:linear-gradient(180deg,#2d3135 0%,#222528 100%);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.10)}
.flap-card .bottom{bottom:0;border-radius:0 0 3px 3px;transform-origin:top center;
  background:linear-gradient(180deg,#1d2023 0%,#262a2e 100%);
  box-shadow:inset 0 -1px 0 rgba(0,0,0,.5)}
.flap-card .bottom .glyph{transform:translateY(-50%)}
.flap-card .flip-top{z-index:3;animation:flapDownTop .1s ease-in forwards}
.flap-card .flip-bottom{z-index:4;transform:rotateX(90deg);
  animation:flapDownBottom .1s .1s ease-out forwards}
@keyframes flapDownTop{0%{transform:rotateX(0);filter:brightness(1)}100%{transform:rotateX(-90deg);filter:brightness(.45)}}
@keyframes flapDownBottom{0%{transform:rotateX(90deg);filter:brightness(.6)}100%{transform:rotateX(0);filter:brightness(1)}}
@media (prefers-reduced-motion:reduce){.flap-inline{display:none!important}}
.tabrail.open #tabs{flex-wrap:wrap;overflow:visible;row-gap:.2em;padding:.2em 0}
#tabs::-webkit-scrollbar{display:none}
/* 还能向右滚时，右缘渐隐——半截标签不该被当成完整标签读 */
#tabs.ovf{-webkit-mask-image:linear-gradient(90deg,#000 calc(100% - 26px),transparent);mask-image:linear-gradient(90deg,#000 calc(100% - 26px),transparent)}
#tabs [role=tab],#tabs .tabmore{flex:0 0 auto;display:flex;align-items:center;gap:.42em;max-width:16em;min-width:0;
  font-family:var(--font);font-size:max(12px,.8em);font-weight:700;line-height:1.3;padding:.28em .75em;
  border:0;border-radius:999px;background:transparent;color:var(--text-3);cursor:pointer;white-space:nowrap;transition:background .15s,color .15s}
#tabs [role=tab]{scroll-snap-align:center}
#tabs [role=tab]:hover,#tabs .tabmore:hover{color:var(--text-2);background:rgba(255,255,255,.055)}
#tabs [role=tab][aria-selected=true]{color:var(--text-1);background:rgba(255,255,255,.10);box-shadow:inset 0 0 0 1px var(--state)}
#tabs [role=tab] .nm{overflow:hidden;text-overflow:ellipsis}
#tabs [role=tab] .dot{flex:0 0 auto;width:.46em;height:.46em;border-radius:50%;background:var(--text-3);opacity:.7}
#tabs [role=tab][data-st=run] .dot{background:#4a8ae8;opacity:1}
#tabs [role=tab][data-st=ready] .dot{background:var(--good);opacity:1}
#tabs [role=tab][data-st=stuck] .dot{background:var(--bad);opacity:1}
#tabs [role=tab][data-st=idle] .dot{background:transparent;border:1px solid var(--text-3);opacity:1}
/* 折叠区：已入港／停航，以及超出待命窗口（最近 7 天、至多 12 张）的旧 pending，
   收在这里，⛔ 不是菜单——点开在原条内换行列出，计数常驻 */
#tabs .tabmore{color:var(--text-2);box-shadow:inset 0 0 0 1px rgba(214,236,255,.22)}
/* 总埭数入口（2026-12-01 用户令：「字体没有和左边的标签们上下居中对齐」）。
   旧版 top 固定 .32em + 自己的 1.6em 行高，而左边 tab 是 .8em 字号、1.3 行高 + .28em 内边距
   ⇒ 两者内容高差 ≈6px，字数又小一号，看着就是「浮在上面偏右」。
   改法：上下都钉到轨道内边距（top/bottom 各 .32em），自身拉满这一条的高度再 flex 居中，
   字号抬到与 tab 同一档的下限（.72em）；⛔ 不再用固定 height 去对。 */
.tabcount{position:absolute;top:.32em;bottom:.32em;right:.55em;z-index:2;
  display:inline-flex;align-items:center;padding:0 .45em 0 .7em;border:0;border-left:1px solid rgba(214,236,255,.14);
  background:transparent;font-family:var(--font);font-size:max(11.5px,.72em);color:var(--text-3);
  letter-spacing:.06em;white-space:nowrap;line-height:1;cursor:pointer}
.tabcount:hover,.tabcount[aria-expanded=true]{color:var(--text-1)}
.tabcount:focus-visible{outline:1px solid var(--accent-3);outline-offset:2px;border-radius:2px}
.stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:.5em .9em}
/* 证件卡下半段（2026-12-01）：一条内高光线把「是谁」与「走到哪」分开，不加第二层卡框。 */
.head-stats{margin-top:.55em;padding-top:.55em;border-top:1px solid rgba(226,244,255,.10)}
.head-stats:has(.stats:empty){display:none}
.stat{display:flex;justify-content:space-between;align-items:baseline;gap:.5em;background:rgba(255,255,255,.055);border:1px solid rgba(214,236,255,.08);border-radius:var(--radius-sm);padding:.35em .7em}
.stat .k{font-size:max(11px,.78em);color:var(--text-2);white-space:nowrap}
.stat .v{font-weight:700;font-size:.92em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.stat.unk .v{color:var(--text-3);font-weight:500}   /* 未报：字还在、色退一档，⛔ 不画成 0，也⛔ 叫「未读」（那是取件牌的字） */
.stat.cost{grid-column:span 2}   /* 「未报 / 8」在一格里会被省略号吃掉——读数件 ⛔ 不裁；横跨两列独占一行（「独立」格 2026-11-30 已删） */
.sec{font-size:.8em;font-weight:700;color:var(--text-3);letter-spacing:.08em;text-align:center;margin-bottom:.5em}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:.45em}
.chip{display:flex;align-items:center;gap:.5em;background:rgba(255,255,255,.055);border:1px solid rgba(214,236,255,.08);border-radius:var(--radius-sm);padding:.35em .7em;font-size:.82em}
.chip .ic{display:inline-block;flex:0 0 .62em;width:.62em;height:.62em;border-radius:2px;background:currentColor;box-shadow:inset 0 1px 0 rgba(255,255,255,.35)}
.chip.good .ic{color:var(--good)}.chip.bad .ic{color:var(--bad)}.chip.na .ic{color:var(--text-3)}
.evid-error,.evid-history{grid-column:1/-1;border-radius:var(--radius-sm);padding:.45em .65em;font-size:.75em;overflow-wrap:anywhere}
.evid-error{color:#ffd9bd;background:rgba(120,32,20,.42);border:1px solid rgba(247,154,109,.45)}
.evid-history{color:var(--text-2);background:rgba(139,152,166,.10);border:1px solid rgba(139,152,166,.30)}
/* 航况（1.30.29）：九项读数一个三列网格、一种语法——名 · 方块 · 计数。
   第一行三张票（验收票／评审票／航迹），后两行六个三态项。
   ⛔ 不再「左票右芯片＋竖线」两套语法；⛔ 不再有「尝试」行——它和航迹数的是同一批埭次，顶卡「轮次」也已说过。
   #votes/#evid 只作分组容器（display:contents），子项直接落网格。 */
.cond-body{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:.5em .9em;align-items:center;font-size:.78em}
.cond-body #votes,.cond-body #evid{display:contents}
.cond-body .dots{flex:none;margin-top:0;gap:.3em}
.cond-body .dots .lab{font-size:1em;color:var(--text-2);margin-right:.1em}
.cond-body .dots .cnt{font-size:1em;color:var(--text-3)}
.cond-body .chip{display:flex;align-items:center;gap:.4em;background:none;border:0;padding:0;font-size:1em;color:var(--text-2)}
.cond-body .chip .ic{width:.6em;height:.6em;flex-basis:.6em}
.cond-body .chip.na .cl{color:var(--text-3)}
.cond-body .evid-history,.cond-body .evid-error{grid-column:1/-1}
/* 航道＝全局调度容量，⛔ 不混进单卡航迹。点只表达槽位，不冒充实测 CPU。 */
.lane-head,.cond-head{display:flex;align-items:baseline;justify-content:space-between;gap:.6em;margin-bottom:.45em}
.lane-head .sec,.cond-head .sec{margin:0;text-align:left}.lane-count{font-size:.72em;color:var(--text-2);white-space:nowrap}
.lane-dots{display:flex;align-items:center;gap:.55em;min-height:1.2em;flex-wrap:wrap}
.lane-dot{width:.82em;height:.82em;flex:0 0 .82em;border-radius:3px;border:1px dashed rgba(182,194,206,.65)}
.lane-dot.active,.lane-dot.reserved{background:var(--accent-2);border:1px solid #ffd58c;box-shadow:0 0 8px rgba(232,177,92,.28)}
.lane-dot.reserved{background:rgba(232,177,92,.45)}
.lane-dot.exclusive{outline:1px solid var(--accent-2);outline-offset:2px}
.lane-dot.limited{background:#68727c;border:1px solid #8b98a6;opacity:.62}
.lane-note{margin-top:.4em;font-size:.68em;color:var(--text-3);overflow-wrap:anywhere}
.lane-note.warn{color:var(--warn)}
.crew{display:flex;flex-direction:column;gap:.4em}
.crew .seat{display:grid;grid-template-columns:auto 1fr auto;gap:.1em .6em;align-items:baseline;background:rgba(255,255,255,.045);border:1px solid rgba(214,236,255,.08);border-radius:var(--radius-sm);padding:.35em .65em}
.crew .seat .who{font-weight:700;font-size:.85em;white-space:nowrap}
.crew .seat .who .dot{display:inline-block;width:.5em;height:.5em;border-radius:50%;margin-right:.4em;vertical-align:baseline;background:var(--text-3)}
/* 2026-11-28 加：待定席（还没指定角色）——虚线框 + 灰字，⛔ 与「已配但探活失败」同色 */
.crew .seat.unassigned{border-style:dashed;border-color:rgba(214,236,255,.22);background:rgba(255,255,255,.02)}
.crew .seat.unassigned .who{color:var(--text-3)}
.crew .seat.unassigned .model .todo{color:var(--accent-2);font-style:italic}
.crew-todo{margin-bottom:.4em;padding:.35em .6em;border-radius:var(--radius-sm);
  border:1px dashed rgba(255,200,87,.45);background:rgba(255,200,87,.08);
  font-size:.78em;color:var(--text-1)}
.crew-todo .hint{color:var(--text-3);font-family:ui-monospace,monospace;font-size:.92em}
.crew .seat.ok .who .dot{background:var(--good)}
.crew .seat.bad .who .dot{background:var(--bad)}
.crew .seat .model{font-size:.78em;color:var(--accent-3);overflow-wrap:anywhere;text-align:right}
.crew .seat .pl{font-size:.72em;font-weight:700;color:var(--text-3);white-space:nowrap}
.crew .seat .pl.bad{color:var(--bad)}.crew .seat .pl.never{color:var(--accent-2)}
.crew .seat .duty{grid-column:1/-1;font-size:.72em;color:var(--text-2)}
.crew .seat .note{grid-column:1/-1;font-size:.7em;color:var(--text-3);overflow-wrap:anywhere}
.crew .empty{font-size:.8em;color:var(--text-3)}
#err{position:absolute;z-index:3;left:50%;bottom:2%;transform:translateX(-50%);background:rgba(120,20,36,.88);color:#fff;border:1px solid rgba(255,122,138,.55);border-radius:999px;padding:.3em 1.2em;font-size:max(11.5px,.8em);display:none}
/* 浏览器表面上主题：焦点环与选区（浮龟 craft-floor §7 / review-rubric §1） */
button:focus-visible{outline:2px solid var(--state-hi);outline-offset:2px}
::selection{background:var(--state);color:var(--state-ink)}
/* 动效分层（1.30.12）：常驻动效只留给宽屏。960–1279 停海面摇曳并把水面降到 half（JS 侧按视口封顶），
   <960 或高度 <620 直接停到 still。⛔ 不整体 transform:scale——那会把字缩糊、把点击热区错位。 */
@media (max-width:1279px){
  #still .sway{animation:none}
}
/* 窄屏 = 宽度 <960 **或** 高度 <620（1.30.21）。⛔ 只看宽度是错判——浏览器窗口常见「宽而矮」
   （1064×420 那类：笔记本上半屏、分屏、浮窗），宽度过了 960 就吃两栏，四行栅格一分，
   日志卡与侧栏各只剩两百来像素，正文挤成一团。矮窗口本来就该走「一屏底片 + 一列流淌」。
   ⛔ 也别说「门槛抬到 1600」——那会把 1280–1512 的正常笔记本一起判窄。
   方形舞台是病根——它把整页等比缩成一小方块；页面一长，#still 的 cover 又被拉到几千像素高，
   位图糊成一片、水面 canvas 也跟着变巨大。改成「一屏底片 + 一列流淌」：背景与水面钉在视口，内容在它上面滚，
   位图永远按视口比例裁切，⛔ 不随页面高度拉伸。 */
@media (max-width:959px), (max-height:619px){
  html,body{height:auto}
  /* 顶栏两条（执航条 / 航次标签栏）共用一条高度：3.02em 是执航条自己的内容高
     （.5em 上下内边距 + 1em 行高内容 ×1.5 牌高），标签栏照抄它，两条才齐平。 */
  :root{--bar-h:3.02em}
  body{display:block;overflow:auto;padding:0;font-size:clamp(12.5px,3.6vw,14.5px)}
  /* ⛔ 这里不能写 width:auto：本页里 #stage 会被算成收缩盒，实测解析成 max-content 939px（整页被撑宽）。
     写 100% 才是「填满 body」。 */
  #stage{position:static;width:100%;max-width:100%;aspect-ratio:auto;min-height:100vh;overflow:visible;--fs:clamp(12.5px,3.6vw,14.5px)}
  #still,#live{position:fixed;inset:0;height:100%}
  /* 2026-12-01 用户报（手机，荧屏 on）：「扫描线未固定在画面中，导致扫描线可以被滑动、挣脱」。
     机理：#crt 是 `position:absolute;inset:0`，桌面端挂在 fixed 的 #stage 里正好铺满一屏；
     窄屏 #stage 改成 static 后，它改以页面（文档）为包含块 ⇒ 铺满整篇文档、跟着内容一起滚。
     ⇒ 窄屏把它钉成 fixed 铺满视口，与 #still/#live 同一层语言；⛔ 别留 absolute。 */
  #crt{position:fixed;inset:0;height:100%}
  #still{background-position:50% 34%}
  /* 内容压在水面上：加一层竖向压暗，可读性从背景手里拿回来 */
  #still::after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,rgba(4,6,10,.52),rgba(4,6,10,.80))}
  #ui{position:relative;inset:auto;display:flex;flex-direction:column;gap:10px;padding:12px 12px 22px;min-height:100vh}
  /* 先看船票（横幅→告警→读数→航次标签），再看日志：DOM 序不动，只改排布顺序 */
  /* 2026-12-01 用户令（竖版）：「荧屏应该和标题同行，且画面靠右」。
     竖版没有桌面那条「banner | strip」的双列，荧屏原先跟在执航条后面（第二行），离标题很远。
     改法：荧屏从顶栏流里提出去，绝对钉在 #ui 右上角，与标题同高同顶（--top-h 两边共读）；
     标题给自己留出右侧缺口，⛔ 长标题不许钻到钮底下。 */
  #banner{order:1;align-self:flex-start;max-width:calc(100% - 5.6em)}
  /* 移动端退回流内（2026-11-27）：桌面端是右下角浮层，小屏浮层会盖住日志 */
  #notices{position:static;order:2;width:auto;max-height:none;overflow:visible;padding:0}
  /* 2026-12-01 用户报（手机）：「荧屏」位置奇怪、航次号被截。
     病根：窄屏下 #strip-wrap 是 wrap，荧屏单独占了一行居中；#strip 又是 nowrap + 船名牌写死宽度，
     整条比屏还宽 ⇒ 航次号被挤出屏外，页面跟着能左右滑。
     改法：顶栏只留一行——荧屏钉成右侧小钮（order:2），船票段 flex:1 且可缩（order:1），
     船名牌在窄屏放弃「全池最长名定宽」，按当前名自适应。 */
  #strip-wrap{order:3;align-self:stretch;justify-self:auto;flex-wrap:nowrap;align-items:stretch;gap:.5em;max-width:100%;min-width:0}
  /* 桌面用这圈左内边距给横幅让位；窄屏横幅本来就在上一行，⛔ 别再缩进 22vw（那是航次号被挤走的一半原因）。 */
  #strip-wrap{padding-left:0}
  /* 盒模型对齐横幅（字号/行高/竖向内边距/描边各抄一份），两条同高才叫「同一行」；
     ⛔ 别用 height:2.9em——em 按元素自己的字号算，editing 字号不同就错位（上一版 36.2 vs 44.1 就是这坑）。 */
  #crt-toggle{position:absolute;top:12px;right:12px;font-size:1.05em;line-height:1.5;padding:.55em 1em;
    border:1px solid transparent}
  #strip{order:1;flex:1 1 auto;min-width:0;overflow:hidden;flex-wrap:nowrap;gap:.5em .7em;justify-content:flex-start;border-radius:999px}
  /* 2026-12-01 用户报（iPhone）：「航次的翻页动画右侧被切除，切成一个弧形（似乎是容器的弧度）」。
     那道弧不是 #strip 的胶囊边，是 `.seg.ident` 自己的：基类给它 `border-radius:999px`，
     窄屏又加了 `overflow:hidden` ⇒ 它成了一个自带圆角裁切的容器。
     而它宽度 = 内容宽度（flex:0 1 auto，无人抢空间时不撑满），右缘正好压在弧上，
     于是最后一张航次牌被削掉一个弧角。实测：牌右缘 321 与 ident 右缘 321 严丝合缝。
     ident 只是「执航／航次」这一串的包，不是视觉容器（胶囊是 #strip），它不该裁东西；
     改法：不留圆角、裁切退回矩形，尾部再让出与条高一半等量（≈弧区）的内边距，
     牌整张落在弧内。要缩的时候也只会切在竖直边上，不会切出弧。 */
  #strip .seg.ident{flex:0 1 auto;min-width:0;overflow:hidden;border-radius:0;padding-right:calc(var(--bar-h,3.02em) / 2)}
  #strip .seg.ident b{min-width:0}
  /* 2026-12-01 用户报（iPhone）：「执航翻页动画进行时宽度错误」。
     两层塌：①`.flap-inline{max-width:100%}` 让牌变成可缩的 flex item，父级一窄就压到 1.2em（实测 20px，
     船名被裁成一截）；②翻动时 card.innerHTML 换成四个 position:absolute 的半片，宽度不再由文字撑，
     auto 直接塌到底。⇒ 牌一律 flex:0 0 auto，宽度读 --vessel-w（全池最长名），塌不了也不用现场量。 */
  /* 2026-12-01 用户令（第二次）：「执航的翻页动画的宽度是要依照最长船名全域固定的」。
     ⇒ 窄屏不再 width:auto，跟桌面读同一条 --vessel-w（全池最长名）；牌仍 flex:0 0 auto，⛔ 不许被压。 */
  #strip .seg.ident .flap-card.flap-whole{width:var(--vessel-w,max-content);max-width:none;min-width:1.2em;flex:0 0 auto}
  #strip .seg.ident .flap-inline{max-width:none;overflow:visible;flex:0 0 auto}
  #strip .div{display:none}
  /* 2026-12-01 用户报（iPhone）：「标签切换栏的高度异常，理应和上面的执航、航次容器一致」。
     旧版 tab 钉 min-height:44px（触摸靶），再加 tabrail 上下各 .3em ⇒ 54px，旁边的执航条只有 40px。
     改法：两条共用一个 --bar-h（40px 上下按字号走），tab 拉满这条高度、上下不再自己撑高；
     ⛔ 别再来一个 44px 的固定高——那正是这条缝的来源。 */
  #strip{height:var(--bar-h)}
  #tabrail{order:4;top:0;padding:0 .5em 0 .7em;height:var(--bar-h);display:flex;align-items:stretch}
  /* 2026-12-01 用户报（iPhone）：「点按 57 埭，无法正确展开」。
     上一条把栏高钉成 --bar-h 是为了和执航条齐平，但展开时 #tabs 会换行成多行，40px 的盒子把
     第二行以下全裁掉了（看着像没展开）。⇒ 收起态钉高、展开态放开高度；右边给绝对定位的计数钮
     留出位置，⛔ 别让标签钻到它底下。 */
  #tabrail.open{height:auto}
  /* 右缘留出计数钮的地：收起态也留，⛔ 别让标签钻到「57 埭」底下（渐隐就落在这条缝上）。 */
  #tabs{height:100%;padding-right:3.4em}
  #tabrail.open #tabs{height:auto}
  #tabs [role=tab]{font-size:max(12.5px,.86em);min-height:0;height:auto;padding:0 .6em}
  #side{order:6;overflow:visible;gap:10px}
  #log{order:5;min-height:clamp(200px,30vh,340px);background-image:var(--spectrum),linear-gradient(180deg,rgba(6,10,16,.92),rgba(4,7,11,.95))}
  #log h2{flex-wrap:wrap;white-space:nowrap}
  #logmode{margin-left:0;flex:0 0 100%}
  #stream{flex:0 0 auto;max-height:42vh}
  #err{position:fixed;bottom:calc(10px + env(safe-area-inset-bottom))}
}
/* 2026-12-01 用户报（iPad 上「作为网页应用打开」）：画面整体偏上、底部露一条黑边。
   机理：`apple-mobile-web-app-status-bar-style=black-translucent` + `viewport-fit=cover` 的独立网页应用里，
   position:fixed 的那层是按**载入时的 layout viewport** 结算的；状态栏与底部 home indicator 那两截
   是在首次布局之后才让出来的，fixed 层不会自己长高——于是整页被顶高一截，底下露出 body 的底色（黑）。
   判据：⛔ 不信 `height:100%`，也⛔ 拿 `100vh` 顶（iOS 上 100vh 就是那个偏大的 layout viewport，症状一样）。
   正解：`visualViewport.height` 写进 `--stage-h`，`#stage` 读变量；resize／转屏／visualViewport resize 都重算。
   ⚠ 只改高度、不改结构：UI 层还是 grid，自己会跟着长。 */
/* ⚠ 只在桌面分支生效：窄屏分支的 #stage 是 static（整页流淌），⛔ 别给它钉高度，否则不能滚。 */
@media (min-width:960px) and (min-height:620px){#stage{height:var(--stage-h,100%)}}
/* 2026-12-01 用户报（移动端）：「有极大概率整个页面都被上下滑动，理应除了左侧的部分容器之外，
   整个画面都是固定的」。
   ⛔ 页面层（html/body）不许滚：舞台是 fixed 的，滚动只该发生在 #log 的流与 #side 自己的滚动条里。
   来由：这一档 body 带 padding + min-height:100vh，而 fixed 舞台不占流——body 因此比视口高出一截
   （padding 上下各一份），整页就能被拖着走；一滚 iOS 就收工具栏，--stage-h 跟着变，
   左侧 #log 的高度就跟着跳（同一晚的另一条报障，见 makePanGuard）。
   ⚠ 只在「舞台是 fixed」这一档收口：窄屏分支 stage 是 static（整页流淌），页面必须能滚。 */
@media (min-width:960px) and (min-height:620px){
  html,body{height:100%;overflow:hidden;overscroll-behavior:none}
  /* 同一晚的第二层（同宽伸缩的余量）：`#ui` 的内边距与间距原来是 `3vmin`／`1.8vmin`，
     vmin 吃的是「宽高中的小者」——视口一矮，它们跟着缩，行高就变几 px，左栏照样在动。
     ⇒ 这一档改用 vw（只随宽度变；转屏改宽才是真变化）。系数按 1194 宽回算：
     2.1vw ≈ 25.07px（原 3vmin@1194×834 = 25.02），1.26vw ≈ 15.04px（原 15.01）。 */
  #ui{padding:clamp(12px,2.1vw,28px);gap:clamp(10px,1.26vw,18px)}
  /* 第三层：全局字号 --fs 也是 vmin（`1.55vmin`）。字号一动，顶栏两条（em 定高）跟着矮，
     1fr 行把它吃回来——实测视口矮 44px，左栏反而长 4px，正好是两道 em 高的差。
     ⇒ 这一档按宽算：1.08vw@1194 = 12.9px，与原来 1.55vmin@1194×834 的 12.93 对齐。 */
  :root{--fs:clamp(11px,1.08vw,15px)}
}
/* 底部安全区：内容不许压在 home indicator 那条横线上（桌面分支才有意义，窄屏分支自带 padding）。 */
@supports(padding:max(0px)){
  #ui{padding-bottom:calc(clamp(12px,3vmin,28px) + env(safe-area-inset-bottom,0px))}
}
/* 展开的航次条封顶（2026-12-01）：57 埭全铺开会吃掉五行高度，把日志挤没；给个上限、内部滚。 */
.tabrail.open #tabs{max-height:min(46vh,300px);overflow-y:auto}
/* 2026-12-01 用户令：「57 埭」只对齐收起态；展开时位置保持不变。
   上一条把 top/bottom 同时钉在轨道内边距上，收起时正好压住一条 tab 的高度；一展开整条变高，
   它会被拉成竖跨好几行、字跟着往下漂。展开态改回「只钉顶、给一个第一行高的盒子」，人眼看到的是它没动。 */
.tabrail.open .tabcount{top:calc(.32em + .28em);bottom:auto;height:1.94em}   /* 展开时 #tabs 自己也加了 .2em 上内边距，跟着走 */

@media (max-width:420px){
  .stat{padding:.3em .5em}
  .stat .k{font-size:max(11px,.72em)}
  #tabs [role=tab]{max-width:10em}
}
</style>
</head>
<body>
<div id="stage">
  <div id="still"><div class="sway"></div></div>
  <div id="live"><canvas></canvas></div>
  <div id="crt"></div>
  <div id="ui">
    <div id="banner" class="run">…</div>
    <div id="notices"></div>
    <div id="strip-wrap">
      <button id="crt-toggle" class="card" type="button" aria-pressed="false" aria-label="荧屏" title="荧屏：扫描线＋暗角（静态合成层，静止时零重绘）">荧</button>
      <div id="strip" class="card">
        <span class="seg ident"><span class="k">执航</span><b id="vessel">--</b><span class="k">航次</span><b id="voyage">--</b></span>
      </div>
      <!-- 未读取件（2026-12-01 改）：原来是常驻顶栏的「未读 N」胶囊，用户判为「按了没反应、动态也看不出变化，
           摆在那儿没意义」。它确实是个死控件——GUI 只读，点它什么都不会变（清读走 `aurora inbox --read`）。
           改法：顶栏不再占位，页面载入时若仍有未取件，走告警条给一次提示（可关，每次刷新最多一次）；
           未读数继续挂在 document.title 上，机器原文照旧在 /api/state 的 inbox 段。 -->
    </div>
    <!-- 航次＝导航层（1.30.12）：整栏通宽的一条，站位在告警条与正文之间——浏览器标签页的位置。
         之前它蜷在航卡内部当一行小胶囊，看着像那张卡的字段，没人知道那是切换航次的入口。 -->
    <div class="tabrail card" id="tabrail" hidden>
      <div id="tabs" role="tablist" aria-label="航次（点选或按左右方向键切换）" aria-orientation="horizontal"></div>
      <button class="tabcount" id="tabcount" type="button" aria-expanded="false" title="展开已入港／停航的航次"></button>
    </div>
    <div id="log" class="card">
      <h2>航海日志
        <span id="logmode"><button id="wx" aria-expanded="false" title="展开气象：星位／天光／旁白／呼号，以及每句的锚点（linkage / era / atmosphere / hail）">气象</button><button data-m="raw" title="切到机器原文（命令、退出码、JSON）">原文</button><button id="coord-open" type="button" title="另开一页看协调视图（Esc 关闭）" aria-label="打开协调视图（Esc 关闭）">协图</button></span>
      </h2>
      <div id="voice"></div>
      <div id="stream"></div>
      <div id="idle" hidden>… <span id="idleTxt"></span></div>
    </div>
    <div id="side">
      <!-- 2026-12-01 用户令：卡名与读数本是「这是谁／走到哪」，合成一张证件卡，⛔ 不做卡中卡。 -->
      <div class="card" id="head">
        <div class="nameline"><div class="name" id="tname">加载中…</div><span class="indep-tag" id="indep-tag" hidden title="评审席与实现席同源、或单模型串行不参与放行——本卡的票不构成独立评审">独立性不足</span></div>
        <div class="coord" id="tcoord"></div>
        <div class="head-stats"><div class="stats" id="stats"></div></div>
      </div>
      <div class="card" id="lanes-card">
        <div class="lane-head"><div class="sec">航 道</div><div class="lane-count" id="lane-count">容量读取中</div></div>
        <div class="lane-dots" id="lane-dots"></div>
        <!-- 2026-12-01 用户令：这一段原来的图例＋「不是物理 CPU 监控／灰点不指向特定进程」＋
             自适应总/本次/窗口，全是给实现者看的免责与自证，读者只需知道「还有几张在等」。
             语义与声明全部下沉到 #lanes-card 的 title（悬停才出），屏上只留有事的告警。 -->
        <div class="lane-note" id="lane-note" hidden></div>
        <div class="lane-note warn" id="patrol-note" hidden></div>
      </div>
      <div class="card">
        <!-- 2026-12-01 用户令：耗时（ledger.jsonl 记的外部命令耗时）不是重点，挪进「航况」标题行靠右，
             标题靠左，排版照「航道」那行（flex／baseline／space-between）。id 仍是 elapsed，JS 不动。 -->
        <div class="cond-head">
          <div class="sec" id="cond-title">航 况</div>
          <div id="elapsed-pill" title="ledger.jsonl 已记录的外部命令执行耗时，不含排队与人工等待"><b id="elapsed">0s</b></div>        </div>
        <div class="cond-body" id="cond">
          <div id="votes"></div>
          <div id="evid"></div>
        </div>
      </div>
      <div class="card"><div class="crew" id="crew"></div></div>
    </div>
  </div>
  <div id="err"></div>
  <div id="copy-toast" role="status" aria-live="polite"></div>
</div>
<script>
"use strict";
/* ── 泳池焦散 shader（原 demo 逐字移植，池底马赛克换成蓝图贴图）── */
/* 加权洗牌袋：每轮精确兑现票额，跨轮也不相邻重名。
   与 aurora._shuffle_bag 同一可行性检查；⛔ 不宣称这是 Apple 未公开的实现。 */
var VESSEL_SHUFFLE={key:'',bag:[],last:''};
function shuffledVesselBag(pool,weights,last){
  var left={},total=0,previous=weights&&weights[last]?last:null,bag=[];
  pool.forEach(function(name){
    var count=Math.floor((weights&&weights[name])||1);
    if(count<1)throw new Error('shuffle weight must be positive');
    left[name]=count;total+=count;
  });
  while(total){
    var feasible=[];
    Object.keys(left).forEach(function(name){
      var count=left[name];if(!count||name===previous)return;
      left[name]-=1;
      var remaining=total-1,valid=true;
      if(remaining){
        var maxName='',maxCount=0;
        Object.keys(left).forEach(function(k){if(left[k]>maxCount){maxName=k;maxCount=left[k];}});
        var limit=maxName===name?Math.floor(remaining/2):Math.ceil(remaining/2);
        valid=maxCount<=limit;
      }
      left[name]+=1;if(valid)feasible.push([name,count]);
    });
    if(!feasible.length)throw new Error('weighted bag has no non-repeating arrangement');
    var sum=feasible.reduce(function(n,item){return n+item[1];},0),pick=Math.floor(Math.random()*sum),chosen='';
    for(var i=0;i<feasible.length;i++){if(pick<feasible[i][1]){chosen=feasible[i][0];break;}pick-=feasible[i][1];}
    bag.push(chosen);left[chosen]-=1;total-=1;previous=chosen;
  }
  return bag;
}
/* 通用洗牌袋：所有「从有限集合反复取一个随机值」的地方共用，
   一轮每项恰好一次，取完再洗。船号只是这个机制的一个调用方。
   ⛔ 声明必须早于背景 IIFE 的首次 drop()，否则 var 提升会留下 undefined。 */
var SHUFFLE_BAGS={};
function shuffleBagValues(key,pool){
  var signature=JSON.stringify(pool);
  var state=SHUFFLE_BAGS[key];
  if(!state||state.signature!==signature){
    state=SHUFFLE_BAGS[key]={signature:signature,bag:[]};
  }
  if(!state.bag.length)state.bag=shuffledVesselBag(pool);
  return state.bag.shift();
}
function vesselShufflePages(pool,count,prevText,weights){
  var weightKey=JSON.stringify(weights||{}),key=pool.join('\u0001')+'|'+weightKey;
  var out=[],last=prevText||VESSEL_SHUFFLE.last;
  if(VESSEL_SHUFFLE.key!==key){VESSEL_SHUFFLE={key:key,bag:[],last:last};}
  if(!pool.length)return out;
  while(out.length<count){
    if(!VESSEL_SHUFFLE.bag.length){
      VESSEL_SHUFFLE.bag=shuffledVesselBag(pool,weights,last);
    }
    var pick=VESSEL_SHUFFLE.bag.shift();
    out.push(pick);last=pick;
  }
  VESSEL_SHUFFLE.last=last;
  return out;
}


var pool={speed:0.5,depth:0.6,chop:1,bend:0.05,ripple:1,autoDrop:7.7,quality:0.9,maxPixels:1200000,glow:1};
var RINGS=4;
var VERTEX="attribute vec2 position;void main(){gl_Position=vec4(position,0.,1.);}";
var FRAGMENT=`
precision highp float;
uniform vec2 uRes;uniform float uTime,uDepth,uChop,uBend,uGlow;uniform vec4 uRings[4];uniform sampler2D uFloor;
uniform vec3 uEdgeT,uEdgeB,uEdgeL,uEdgeR;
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
  // 池底＝蓝图地形图，透过水面折射读取。uv 天然把 1:1 位图落在最短边那一格（uv 0..1），
  // ⛔ 不拉伸：出界的方向按该侧边缘色补，并用 smoothstep 化开接缝——宽屏两侧、竖屏上下都是同一条规则。
  vec2 f0=p-g*uBend;vec2 uv=f0*0.25+0.5;
  vec3 floorTex=texture2D(uFloor,clamp(uv,0.001,0.999)).rgb;
  // 边界按「没被水波推过的」p 判定：1:1 位图恒落在以画面中心为准的正方形里（半边长 p=2.0）。
  // ⛔ 不用 uv 判边界——位移把 uv 推出/拉进 0..1 时，位图会被抹到空白区，接缝跟着跑到屏幕边上。
  float sx=max(abs(p.x)-2.0,0.0),sy=max(abs(p.y)-2.0,0.0);
  float out_=max(sx,sy)/4.0;                                       // 折成 uv 单位，与旧阈值同量级
  float sEdge=max(abs(p.x),abs(p.y))-2.0;                          // <0 在位图内，>0 在外（p 单位）
  vec3 sideCol=mix(uEdgeL,uEdgeR,clamp(uv.x,0.0,1.0));
  vec3 vertCol=mix(uEdgeT,uEdgeB,clamp(uv.y,0.0,1.0));
  // 空白区一律纯色渐变：该侧边色（一维混色）→ 四边均色的深档，⛔ 不叠噪声/折光。
  vec3 edgeCol=mix(vertCol,sideCol,clamp(sx/(sx+sy+1e-4),0.0,1.0));
  vec3 deepCol=(uEdgeT+uEdgeB+uEdgeL+uEdgeR)*0.25*0.55;
  edgeCol=mix(edgeCol,deepCol,smoothstep(0.02,0.30,out_));
  // 渐变带向位图内**压进去**一截（sEdge -0.36→0.02 p，约位图短边的 9%），
  // ⛔ 不只在边界外侧过渡：只在外侧化开会留一道硬边，位图一入水就像贴上去的。
  vec3 floorCol=mix(floorTex,edgeCol,smoothstep(-0.36,0.02,sEdge));
  floorCol*=0.95+0.10*noise(f0*3.1)*(1.0-smoothstep(0.0,0.05,out_));
  vec3 col=floorCol*(0.8+(light-0.8)*vec3(1.0,0.97,0.88));
  col*=vec3(0.90,0.98,1.0);
  col=mix(col,vec3(0.3,0.78,0.88)*(0.75+0.25*light.g),0.05);
  vec3 ns=normalize(vec3(-g*0.42,1.0));
  // 辉光（1.30.38）：⛔ 不是后期 bloom——不做亮部提取与分离模糊，那是 4 个额外 pass。
  // 焦散本来就是解析算出来的，把同一条高光瓣在指数上摊开两级，就是「光从源头渗出来」：
  // 窄瓣（2600）仍是那颗星，宽瓣（180/700）在它周围给出晕。多两次 pow，⛔ 不多一个 draw。
  float nl=max(dot(ns,normalize(vec3(0.22,0.34,1.0))),0.0);
  float glint=pow(nl,2600.0);
  float halo=(pow(nl,180.0)*0.55+pow(nl,700.0)*0.45)*uGlow;
  col+=vec3(1.0,0.99,0.94)*glint*0.75;
  col+=vec3(0.82,0.94,1.0)*halo*0.30;
  vec2 c=gl_FragCoord.xy/uRes-0.5;col*=1.0-0.32*dot(c,c);
  col=mix(col,1.0-exp(-col*1.35),0.5);
  col+=(hash(gl_FragCoord.xy+fract(uTime)*13.0)-0.5)*0.012;
  // 位图以外一律回落到纯色渐变（edgeCol→deepCol），⛔ 不让焦散/折光/颗粒漏进空白区：
  // 空白区一旦跟着水面闪，宽屏两侧就会显出一条花花绿绿的带子，接缝也就藏不住。
  float blank=smoothstep(0.02,0.10,out_);
  vec3 flatCol=edgeCol*(1.0-0.22*smoothstep(0.0,0.30,out_));
  col=mix(col,flatCol,blank);
  gl_FragColor=vec4(col,1.0);}`;
var BVERT="attribute vec2 position;varying vec2 vUv;void main(){vUv=position*.5+.5;gl_Position=vec4(position,0.,1.);}";
var FRAG_BRIGHT=`precision mediump float;varying vec2 vUv;uniform sampler2D uTex;uniform float uTh;
void main(){vec3 c=texture2D(uTex,vUv).rgb;float l=max(max(c.r,c.g),c.b);
  // 软阈值：只留高出 uTh 的部分，再按原亮度归一回去（硬切会让亮部边缘出现一圈台阶）
  float k=max(l-uTh,0.0)/max(l,0.0001);gl_FragColor=vec4(c*k,1.0);}`;
var FRAG_BLUR=`precision mediump float;varying vec2 vUv;uniform sampler2D uTex;uniform vec2 uDir;
// 13 抽头（半径 6 texel，σ=2.5），权重归一：0.1610+2×(0.1486+0.1169+0.0784+0.0448+0.0218+0.0090)=1.0000
// 比 9 抽头（半径 3，σ≈1.5）散得远一倍，光晕不再是一圈硬边而是自然衰减到零。
void main(){vec3 s=texture2D(uTex,vUv).rgb*0.1610000;
  s+=texture2D(uTex,vUv+uDir).rgb*0.1486000;s+=texture2D(uTex,vUv-uDir).rgb*0.1486000;
  s+=texture2D(uTex,vUv+2.0*uDir).rgb*0.1169000;s+=texture2D(uTex,vUv-2.0*uDir).rgb*0.1169000;
  s+=texture2D(uTex,vUv+3.0*uDir).rgb*0.0784000;s+=texture2D(uTex,vUv-3.0*uDir).rgb*0.0784000;
  s+=texture2D(uTex,vUv+4.0*uDir).rgb*0.0448000;s+=texture2D(uTex,vUv-4.0*uDir).rgb*0.0448000;
  s+=texture2D(uTex,vUv+5.0*uDir).rgb*0.0218000;s+=texture2D(uTex,vUv-5.0*uDir).rgb*0.0218000;
  s+=texture2D(uTex,vUv+6.0*uDir).rgb*0.0090000;s+=texture2D(uTex,vUv-6.0*uDir).rgb*0.0090000;
  gl_FragColor=vec4(s,1.0);}`;
var FRAG_COPY=`precision mediump float;varying vec2 vUv;uniform sampler2D uTex;uniform vec2 uTexel;
void main(){gl_FragColor=vec4(0.25*(texture2D(uTex,vUv+vec2(-0.5,-0.5)*uTexel).rgb+texture2D(uTex,vUv+vec2(0.5,-0.5)*uTexel).rgb
  +texture2D(uTex,vUv+vec2(-0.5,0.5)*uTexel).rgb+texture2D(uTex,vUv+vec2(0.5,0.5)*uTexel).rgb),1.0);}`;
// 两档光：近档（半分辨率，紧）+ 远档（四分之一分辨率，摊得开）。远档才给人「辉光」而不是「描边」的观感。
var FRAG_CMP=`precision mediump float;varying vec2 vUv;uniform sampler2D uScene,uB1,uB2;uniform float uS1,uS2;
void main(){gl_FragColor=vec4(texture2D(uScene,vUv).rgb+texture2D(uB1,vUv).rgb*uS1+texture2D(uB2,vUv).rgb*uS2,1.0);}`;
(function(){
  var live=document.getElementById('live'),canvas=live.querySelector('canvas');
  var gl=canvas.getContext('webgl',{antialias:false,alpha:false});if(!gl)return;
  function compile(t,s){var sh=gl.createShader(t);gl.shaderSource(sh,s);gl.compileShader(sh);return sh;}
  var prog=gl.createProgram();gl.attachShader(prog,compile(gl.VERTEX_SHADER,VERTEX));gl.attachShader(prog,compile(gl.FRAGMENT_SHADER,FRAGMENT));gl.linkProgram(prog);
  if(!gl.getProgramParameter(prog,gl.LINK_STATUS)){console.error(gl.getProgramInfoLog(prog));return;}
  gl.useProgram(prog);gl.bindBuffer(gl.ARRAY_BUFFER,gl.createBuffer());gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),gl.STATIC_DRAW);
  var pos=gl.getAttribLocation(prog,'position');gl.enableVertexAttribArray(pos);gl.vertexAttribPointer(pos,2,gl.FLOAT,false,0,0);
  function at(n){return gl.getUniformLocation(prog,n);}
  var u={res:at('uRes'),time:at('uTime'),rings:at('uRings'),eT:at('uEdgeT'),eB:at('uEdgeB'),eL:at('uEdgeL'),eR:at('uEdgeR')};
  gl.uniform1f(at('uDepth'),pool.depth);gl.uniform1f(at('uChop'),pool.chop);gl.uniform1f(at('uBend'),pool.bend);
  // 辉光开关：?glow=0 关（对照/省电），缺省开。
  if((location.search.match(/[?&]glow=(0|off)/)||[])[1])pool.glow=0;
  gl.uniform1f(at('uGlow'),pool.glow);
  // ── Bloom 后处理（2026-11-30，教师令：强度 1.20／亮部阈值 0.45）
  // ⛔ 只能吃「画进 canvas 的像素」——水面与池底在这一层，DOM 的字与卡片取不到样，
  //    字光仍旧走 CSS（text-shadow／cardhalo），⛔ 别指望 bloom 去给字加光。
  // 链路：场景→FBO(全分辨率) → 亮部提取(半分辨率) → H+V 各一轮 9 抽头高斯(半分辨率) → 加法合成。
  // 净增 3 个 draw，且全落在半分辨率上；?bloom=0|off 关，缺省开。
  // 强度拆两档：近档贴着亮部，远档（四分之一分辨率）负责「一大团光」。
  // 现场可调：?bs1= / ?bs2= / ?bt=（只改 URL，不进 localStorage，不写盘）。
  var bS1=1.40,bS2=1.10,bTh=0.45;   // 2026-11-30 定稿：单尺度 1.20 时教师报「辉光感不明显」，加远档并抬到 1.40/1.10
  // 背景光是「水光」，跟荧屏无关：关荧屏时照样亮，只是减弱一档（教师 2026-11-30 令），
  // 荧屏开着时给满值（scanlines/暗角已经压过一道），关掉时按 bOff 打折，免得素屏上糊一层。
  var bOff=0.72;
  (function(){function n(k,d){var m=location.search.match(new RegExp('[?&]'+k+'=([\\d.]+)'));var v=m?parseFloat(m[1]):NaN;return isFinite(v)?v:d;}
    bS1=n('bs1',bS1);bS2=n('bs2',bS2);bTh=n('bt',bTh);bOff=n('bso',bOff);})();
  if((location.search.match(/[?&]bloom=(0|off)/)||[])[1])pool.bloom=0;
  function mkP(fs){var p=gl.createProgram();gl.attachShader(p,compile(gl.VERTEX_SHADER,BVERT));gl.attachShader(p,compile(gl.FRAGMENT_SHADER,fs));gl.linkProgram(p);
    if(!gl.getProgramParameter(p,gl.LINK_STATUS)){console.error(gl.getProgramInfoLog(p));return null;}return p;}
  var pB=mkP(FRAG_BRIGHT),pV=mkP(FRAG_BLUR),pC=mkP(FRAG_CMP),pS=mkP(FRAG_COPY);
  function newTex(){var t=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,t);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
    gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,1,1,0,gl.RGBA,gl.UNSIGNED_BYTE,null);return t;}
  function newFBO(){var t=newTex(),f=gl.createFramebuffer();gl.bindFramebuffer(gl.FRAMEBUFFER,f);
    gl.framebufferTexture2D(gl.FRAMEBUFFER,gl.COLOR_ATTACHMENT0,gl.TEXTURE_2D,t,0);gl.bindFramebuffer(gl.FRAMEBUFFER,null);return {t:t,f:f,w:1,h:1};}
  function sizeFBO(o,w,h){o.w=w;o.h=h;gl.bindTexture(gl.TEXTURE_2D,o.t);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,w,h,0,gl.RGBA,gl.UNSIGNED_BYTE,null);}
  var fScene=newFBO(),fA=newFBO(),fB=newFBO(),fC=newFBO(),fD=newFBO();
  // 采样一律走 TEXTURE1/2：TEXTURE0 留给水面着色器的 uFloor，⛔ 不许抢——
  // 抢了下一帧场景就会把上一帧的合成结果当池底读，画面自己吃自己。
  var uB={tex:0,th:0},uV={tex:0,dir:0},uC={scene:0,b1:0,b2:0,s1:0,s2:0},uS={tex:0,texel:0};
  if(pB){uB.tex=gl.getUniformLocation(pB,'uTex');uB.th=gl.getUniformLocation(pB,'uTh');}
  if(pV){uV.tex=gl.getUniformLocation(pV,'uTex');uV.dir=gl.getUniformLocation(pV,'uDir');}
  if(pC){uC.scene=gl.getUniformLocation(pC,'uScene');uC.b1=gl.getUniformLocation(pC,'uB1');uC.b2=gl.getUniformLocation(pC,'uB2');
    uC.s1=gl.getUniformLocation(pC,'uS1');uC.s2=gl.getUniformLocation(pC,'uS2');}
  if(pS){uS.tex=gl.getUniformLocation(pS,'uTex');uS.texel=gl.getUniformLocation(pS,'uTexel');}
  function useP(p){gl.useProgram(p);var a=gl.getAttribLocation(p,'position');gl.enableVertexAttribArray(a);gl.vertexAttribPointer(a,2,gl.FLOAT,false,0,0);}
  function bloomOn(){return !!(pool.bloom!==0&&pB&&pV&&pC&&pS);}
  var tex=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,tex);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
  gl.uniform1i(at('uFloor'),0);
  var img=new Image();
  // 边缘取色（1.30.13）：把位图缩到 32×32，只取最外两像素，得到上下左右四条边的主色。
  // 用途是给「位图之外」补色——⛔ 不靠肉眼定 hex，素材换了颜色自动跟着换。
  function edgeTint(src){
    var c=document.createElement('canvas');c.width=c.height=32;var g=c.getContext('2d');
    g.drawImage(src,0,0,32,32);var d=g.getImageData(0,0,32,32).data;
    var acc={t:[0,0,0],b:[0,0,0],l:[0,0,0],r:[0,0,0]},n={t:0,b:0,l:0,r:0};
    for(var y=0;y<32;y++)for(var x=0;x<32;x++){var i=(y*32+x)*4,keys=[];
      if(y<2)keys.push('t');if(y>29)keys.push('b');if(x<2)keys.push('l');if(x>29)keys.push('r');
      for(var k=0;k<keys.length;k++){var o=acc[keys[k]];o[0]+=d[i];o[1]+=d[i+1];o[2]+=d[i+2];n[keys[k]]++;}}
    function norm(a,cnt){return a.map(function(v){return Math.max(0.012,v/Math.max(cnt,1)/255);});}
    var t=norm(acc.t,n.t),b=norm(acc.b,n.b),l=norm(acc.l,n.l),r=norm(acc.r,n.r);
    // 左右并成一色、上下并成一色：四边各用各的会让宽屏两侧明度差一眼可辨
    var out={t:t,b:b,l:[(l[0]+r[0])/2,(l[1]+r[1])/2,(l[2]+r[2])/2],r:[(l[0]+r[0])/2,(l[1]+r[1])/2,(l[2]+r[2])/2]};
    var avg=[0,1,2].map(function(j){return Math.round((out.t[j]+out.b[j]+out.l[j]+out.r[j])/4*255);});
    document.documentElement.style.setProperty('--floor-edge','rgb('+avg.join(',')+')');  // 海报层与兜底色共用
    gl.uniform3f(u.eT,out.t[0],out.t[1],out.t[2]);gl.uniform3f(u.eB,out.b[0],out.b[1],out.b[2]);
    gl.uniform3f(u.eL,out.l[0],out.l[1],out.l[2]);gl.uniform3f(u.eR,out.r[0],out.r[1],out.r[2]);
  }
  function feedTex(src){gl.bindTexture(gl.TEXTURE_2D,tex);gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,true);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGB,gl.RGB,gl.UNSIGNED_BYTE,src);edgeTint(src);resize();start();}
  // 底图读不到就现画一张同色调池底（渐变＋细网格＋柔光斑），动效照跑。
  // 病根：以前只有 img.onload 里才 resize();start()，素材一缺，canvas 一帧不画、#live 永不 on，整块背景静默消失。
  function fallbackFloor(){var c=document.createElement('canvas');c.width=c.height=128;var g=c.getContext('2d');
    var bg=g.createLinearGradient(0,0,0,128);bg.addColorStop(0,'#1d5a70');bg.addColorStop(.5,'#12414f');bg.addColorStop(1,'#0a2833');g.fillStyle=bg;g.fillRect(0,0,128,128);
    g.strokeStyle='rgba(150,220,255,.10)';g.lineWidth=1;
    for(var i=8;i<128;i+=16){g.beginPath();g.moveTo(i,0);g.lineTo(i,128);g.stroke();g.beginPath();g.moveTo(0,i);g.lineTo(128,i);g.stroke();}
    for(var k=0;k<26;k++){var fx=Math.random()*128,fy=Math.random()*128,fr=6+Math.random()*20,rg=g.createRadialGradient(fx,fy,0,fx,fy,fr);rg.addColorStop(0,'rgba(160,230,255,.14)');rg.addColorStop(1,'rgba(160,230,255,0)');g.fillStyle=rg;g.fillRect(fx-fr,fy-fr,fr*2,fr*2);}
    return c;}
  img.onload=function(){feedTex(img);};img.onerror=function(){feedTex(fallbackFloor());};img.src='/assets/floor.jpg';
  // ── 动效档位：60fps → 30fps → 关。老机器不该为背景动画付账。
  // 手动：?fx=60|30|off；?reduce=1 或系统「减少动态效果」直接到「关」；降过档的记在 localStorage，下次接着用。
  var REDUCED=/[?&]reduce=1/.test(location.search)||matchMedia('(prefers-reduced-motion: reduce)').matches;
  var FXQ=(location.search.match(/[?&]fx=(60|30|off)/)||[])[1]||'';
  var FXKEY='aurora.fx.v1',FXTTL=600000;
  // 降档记录写成「档位|毫秒时间戳」并只认 10 分钟内的——⛔ 早先只存一个裸字符串，
  // 那是单向棘轮：一次卡顿（切标签、窗口被拖到异屏、舞台塌成半屏那阵）就把「关」永久钉在当地，
  // 后来机器再快也升不回来，用户看到的就是「动效暂停了」。裸格式一概不认，直接自愈。
  function fxLoad(){try{var v=localStorage.getItem(FXKEY)||'',p=v.split('|');if(p.length!==2)return '';
    var t=p[0],ts=+p[1];if(t!=='half'&&t!=='still')return '';if(!ts||Date.now()-ts>FXTTL)return '';return t;}catch(e){return '';}}
  function fxSave(t){if(FXQ)return;try{localStorage.setItem(FXKEY,t+'|'+Date.now());}catch(e){}}
  var tier='full',acc=0,probeSum=0,probeN=0,lastDemote=0;
  if(REDUCED||FXQ==='off')tier='still';
  else if(FXQ==='30')tier='half';
  else if(!FXQ){var savedFx=fxLoad();if(savedFx)tier=savedFx;}
  // 视口封顶（1.30.12）：窄屏不该为背景水面付账。只按视口压档，⛔ 不写 localStorage——
  // 那不是「这台机器跑不动」，是「这块屏不需要」。宽屏恢复时自动放开。
  var RANK={still:0,half:1,full:2},lastEff='';
  function capTier(){var w=innerWidth,h=innerHeight;return (w<960||h<620)?'still':(w<1280?'half':'full');}
  function effTier(){var c=capTier();return RANK[c]<RANK[tier]?c:tier;}
  var rings=new Float32Array(RINGS*4);for(var i=0;i<RINGS;i++)rings[i*4+2]=-100;
  var next=0,raf=0,time=30,before=0,w=1,h=1,lastDrop=0,touched=-1e9,last={x:0,y:0};
  // 自动涟漪间隔每次触发后重抽，落在 [7.7, 17.7) 秒（shader 时间，随 0.5x 一起放慢）。
  /* 涟漪间隔也走洗牌：9 个间隔整轮各出现一次，⛔ 不再独立抽随机数。 */
  var autoGap=shuffleBagValues('ripple-gap',[7.7,8.95,10.2,11.45,12.7,13.95,15.2,16.45,17.7]);
  function drop(x,y,s){rings.set([x,y,time,s*pool.ripple],next*4);next=(next+1)%RINGS;lastDrop=time;
    autoGap=shuffleBagValues('ripple-gap',[7.7,8.95,10.2,11.45,12.7,13.95,15.2,16.45,17.7]);}
  function drawScene(){
    // 每帧显式把池底贴图绑回 TEXTURE0：bloom 的离屏纹理在上传/改尺寸时也会抢这个槽，
    // 不重绑就会把上一帧的合成纹理当池底读——画面一片发暗（2026-11-30 实测 mean 39.4→24.7 就是这么来的）。
    gl.activeTexture(gl.TEXTURE0);gl.bindTexture(gl.TEXTURE_2D,tex);gl.uniform1i(at('uFloor'),0);
    gl.uniform1f(u.time,time);gl.uniform4fv(u.rings,rings);gl.drawArrays(gl.TRIANGLES,0,3);
  }
  function draw(){
    var cw=canvas.width,ch=canvas.height;
    if(!bloomOn()){gl.bindFramebuffer(gl.FRAMEBUFFER,null);gl.viewport(0,0,cw,ch);useP(prog);drawScene();return;}
    // 1) 场景进 FBO（全分辨率）
    gl.bindFramebuffer(gl.FRAMEBUFFER,fScene.f);gl.viewport(0,0,cw,ch);useP(prog);drawScene();
    var bw=fA.w,bh=fA.h;
    // 2) 亮部提取（半分辨率，软阈值 uTh）
    gl.bindFramebuffer(gl.FRAMEBUFFER,fA.f);gl.viewport(0,0,bw,bh);useP(pB);
    gl.activeTexture(gl.TEXTURE1);gl.bindTexture(gl.TEXTURE_2D,fScene.t);
    gl.uniform1i(uB.tex,1);gl.uniform1f(uB.th,bTh);gl.drawArrays(gl.TRIANGLES,0,3);
    // 3) 横向 9 抽头高斯 A→B
    gl.bindFramebuffer(gl.FRAMEBUFFER,fB.f);gl.viewport(0,0,bw,bh);useP(pV);
    gl.bindTexture(gl.TEXTURE_2D,fA.t);gl.uniform1i(uV.tex,1);gl.uniform2f(uV.dir,1/bw,0);gl.drawArrays(gl.TRIANGLES,0,3);
    // 4) 纵向 9 抽头高斯 B→A
    gl.bindFramebuffer(gl.FRAMEBUFFER,fA.f);gl.viewport(0,0,bw,bh);useP(pV);
    gl.bindTexture(gl.TEXTURE_2D,fB.t);gl.uniform2f(uV.dir,0,1/bh);gl.drawArrays(gl.TRIANGLES,0,3);
    // 5) 远档：半分辨率结果降到四分之一，再做一轮 H/V 13 抽头（屏幕上半径翻倍＝一大团光）
    var qw=fC.w,qh=fC.h;
    gl.bindFramebuffer(gl.FRAMEBUFFER,fC.f);gl.viewport(0,0,qw,qh);useP(pS);
    gl.bindTexture(gl.TEXTURE_2D,fA.t);gl.uniform1i(uS.tex,1);gl.uniform2f(uS.texel,1/bw,1/bh);gl.drawArrays(gl.TRIANGLES,0,3);
    gl.bindFramebuffer(gl.FRAMEBUFFER,fD.f);gl.viewport(0,0,qw,qh);useP(pV);
    gl.bindTexture(gl.TEXTURE_2D,fC.t);gl.uniform1i(uV.tex,1);gl.uniform2f(uV.dir,1/qw,0);gl.drawArrays(gl.TRIANGLES,0,3);
    gl.bindFramebuffer(gl.FRAMEBUFFER,fC.f);gl.viewport(0,0,qw,qh);useP(pV);
    gl.bindTexture(gl.TEXTURE_2D,fD.t);gl.uniform2f(uV.dir,0,1/qh);gl.drawArrays(gl.TRIANGLES,0,3);
    // 6) 合成：scene + 近档×bS1 + 远档×bS2
    gl.bindFramebuffer(gl.FRAMEBUFFER,null);gl.viewport(0,0,cw,ch);useP(pC);
    gl.activeTexture(gl.TEXTURE1);gl.bindTexture(gl.TEXTURE_2D,fScene.t);gl.uniform1i(uC.scene,1);
    gl.activeTexture(gl.TEXTURE2);gl.bindTexture(gl.TEXTURE_2D,fA.t);gl.uniform1i(uC.b1,2);
    gl.activeTexture(gl.TEXTURE3);gl.bindTexture(gl.TEXTURE_2D,fC.t);gl.uniform1i(uC.b2,3);
    var gm=document.documentElement.classList.contains('crt-on')?1:bOff;   // 关荧屏＝打折，不是熄灯
    gl.uniform1f(uC.s1,bS1*gm);gl.uniform1f(uC.s2,bS2*gm);gl.drawArrays(gl.TRIANGLES,0,3);
    gl.activeTexture(gl.TEXTURE0);
  }
  function setTier(t){if(t===tier)return;tier=t;if(RANK[t]<2)lastDemote=performance.now();fxSave(t);start();}
  function resize(){w=canvas.clientWidth||1;h=canvas.clientHeight||1;var sc=Math.min(Math.min(Math.max(devicePixelRatio||1,1),2)*pool.quality,Math.sqrt(pool.maxPixels/(w*h)));canvas.width=Math.max(1,Math.round(w*sc));canvas.height=Math.max(1,Math.round(h*sc));gl.viewport(0,0,canvas.width,canvas.height);gl.uniform2f(u.res,canvas.width,canvas.height);// bloom 的三张离屏：场景全分辨率，亮部与两轮模糊都是半分辨率（像素量只剩 1/4）
  if(bloomOn()){sizeFBO(fScene,canvas.width,canvas.height);var bw=Math.max(1,canvas.width>>1),bh=Math.max(1,canvas.height>>1);sizeFBO(fA,bw,bh);sizeFBO(fB,bw,bh);sizeFBO(fC,Math.max(1,canvas.width>>2),Math.max(1,canvas.height>>2));sizeFBO(fD,Math.max(1,canvas.width>>2),Math.max(1,canvas.height>>2));}
  draw();live.classList.add('on');syncFx();}
  // 自适应只按「相邻两帧的真实间隔」判：full 期 >20ms 说明跑不住 60；half 期 >45ms 说明连 30 都困难。
  // ⛔ 不拿 draw() 自身耗时判——GPU 异步，量到的只是提交时间，会把老机器的卡顿漏掉。
  function judge(raw){
    if(FXQ||document.hidden||!document.hasFocus())return;   // 后台/失焦标签被节流，帧间隔不算数
    if(raw>200){probeSum=0;probeN=0;return;}     // 切标签/掉帧长停不是「这块屏跑不动」
    probeSum+=raw;probeN++;
    if(probeN<45)return;
    var avg=probeSum/probeN;probeSum=0;probeN=0;
    if(tier==='full'&&avg>20)setTier('half');
    else if(tier==='half'&&avg>45)setTier('still');
  }
  // 跨断点换档：窄↔宽时才动一次，不在每次 resize 都重启循环
  function syncFx(){var t=effTier();if(t!==lastEff){lastEff=t;start();}}
  function loop(now){raf=requestAnimationFrame(loop);
    /* 自愈那条（同 2026-12-01 转屏拉伸）：事件可能晚、可能丢、也可能量到转屏前的布局。
       每 500ms 拿盒子的实际尺寸与位图尺寸比一次，不一致就重建位图——⛔ 不靠事件把这事办完。 */
    if(now-(loop._rz||0)>500){loop._rz=now;
      if(canvas.clientWidth!==w||canvas.clientHeight!==h){resize();}}
    var raw=now-(before||now);before=now;var dt=Math.min(raw/1000,0.05);time+=dt*pool.speed;
    if(now-touched>2500&&time-lastDrop>autoGap){var wide=(w/Math.min(w,h))*2,tall=(h/Math.min(w,h))*2;drop(Math.sin(time*1.31)*wide*0.6,Math.cos(time*0.83)*tall*0.55,0.85);}
    judge(raw);
    var eff=effTier();
    if(eff==='still'){draw();return;}       // 判到「关」，或视口太窄：画完这一帧就停
    acc+=raw;
    if(eff==='half'&&acc<1000/30-2)return;   // 隔帧画，落在 30fps
    acc=0;draw();}
  function start(){cancelAnimationFrame(raf);before=0;acc=0;probeSum=0;probeN=0;
    if(effTier()==='still'){draw();live.classList.add('on');return;}
    if(!document.hidden)raf=requestAnimationFrame(loop);}
  // 回档探针：降过档就每 30s 试着升一档，被 judge 再降回来则退避 3 分钟。
  // ⛔ 只降不升的棘轮就是「动效暂停了」的第二种来路——机器变快、窗口回宽，它也回不来。
  setInterval(function(){
    if(FXQ||REDUCED||document.hidden||!document.hasFocus()||tier==='full')return;
    if(performance.now()-lastDemote<180000)return;
    setTier(tier==='still'?'half':'full');
  },30000);
  function onPointer(e){if(effTier()==='still')return;if(e.target instanceof Element&&e.target.closest('#banner,#strip,#log,#side>.card'))return;var b=canvas.getBoundingClientRect();if(e.clientX<b.left||e.clientX>b.right||e.clientY<b.top||e.clientY>b.bottom)return;var s=Math.min(b.width,b.height);var x=((e.clientX-b.left-b.width/2)/s)*4,y=(-(e.clientY-b.top-b.height/2)/s)*4;touched=performance.now();if(Math.hypot(x-last.x,y-last.y)>0.45&&time-lastDrop>0.16){last.x=x;last.y=y;drop(x,y,1);}}
  drop(1.1,0.3,0.9);rings[2]=time-0.9;
  /* 2026-12-01 用户报（移动端）：「来回竖版、横版切换后，背景动效被拉伸显示了（位图肯定被拉伸过）」。
     根因：`resize()` 只挂在 window.resize 上，而 iOS 转屏时那个事件**常在布局换完之前**就发一次——
     量到的还是旧 clientWidth/clientHeight（甚至 0），canvas 位图按旧比例分配，再之后没有补发，
     于是 CSS 把旧位图拉满新的盒子：背景与水面一起被横向抻开。
     ⇒ 转屏/可视视口变化后连量三拍（立即、120ms、400ms），以最后一次布局为准；⛔ 不是冗余，
     缺的正是转屏后那一拍。 */
  var rzTimer=0;
  function resizeSettled(){
    /* 工具栏伸缩不是转屏：滚动页面时 iOS 会连发 resize，若照单全收，就是滚一下重排三次 canvas（闪），
       还顺手把 --stage-h 改成新的可视高度（左栏跟着呼吸）。拦在这里，见 makePanGuard 的判据。
       双指放大同理且更快：pinch 期间 scale>1，可视高度一路缩，这里必须整体让路（2026-12-02）。 */
    if(zooming())return;
    if(panCanvas())return;
    resize();
    clearTimeout(rzTimer);
    rzTimer=setTimeout(resize,120);
    setTimeout(resize,400);
  }
  addEventListener('resize',resizeSettled);
  addEventListener('orientationchange',resizeSettled);
  if(window.visualViewport)visualViewport.addEventListener('resize',resizeSettled);
  if(window.screen&&screen.orientation&&screen.orientation.addEventListener)screen.orientation.addEventListener('change',resizeSettled);
  document.addEventListener('visibilitychange',start);
  addEventListener('pointermove',onPointer,{passive:true});
})();

/* ── 数据层：只读轮询 ── */
/* ── 视口守卫（2026-12-01 移动端）：滚动不该让舞台「呼吸」 ──
   用户报「手指滑动页面右侧，左侧容器高度跟着变」。链条是：iOS 滚动 → 工具栏/地址栏伸缩 →
   visualViewport.resize 连发 → 既重排背景 canvas，又把 --stage-h 写成新的可视高度 →
   #ui 的 grid 第三行（1fr）重算 → 左栏 #log 高度跳。
   ⛔ 舞台是「装内容的盘」，不该跟着工具条伸缩；判据：宽度没变 且 高度变化 < 150px 就是工具条在动
   （iOS 工具栏+地址栏合计 ≤110px；转屏必改宽度，分屏也改宽度），触摸设备才启用——
   桌面上拖窗口边缘是真变化，照常重算。
   ⚠ 两个使用者各持一份 last：共用一份的话，先判的那个把 last 更新掉，后判的就把同一件事认成真变化。 */
/* ── 缩放守卫（2026-12-02 用户报：移动端双指放大后 GUI 闪跳、容器闪缩、右上角露黑）──
   病根：pinch zoom 时 `visualViewport.height` = 布局高度 ÷ scale，放大两倍就少一半（远超 150px），
   于是被上一段判成「真尺寸变化」——① `--stage-h` 被写成缩放后的可视高度，fixed 舞台当场缩成
   layout 左上角一小块，舞台之外露出 body 黑底；② 背景 canvas 每发一次 resize 就重分配一次 FBO
   （闪跳）；③ #ui 的 1fr 行跟着重算，左栏闪缩。三件事同一个根：把「人在放大」当成「设备在换尺寸」。
   判据：`visualViewport.scale > 1.005` 或双指还没收 —— 就是在缩放；此时一律不动，也不记 last
   （记了 last 会在退出缩放那一下把新尺寸认成旧的，反而漏掉一次真重算）。
   ⚠ 触摸设备之外不禁：桌面 pinch／Ctrl+滚轮走的是 CSS zoom 或浏览器整页缩放，不该被这里管。 */
var _fingers=0,_pinchHold=0;
addEventListener('touchstart',function(e){_fingers=e.touches?e.touches.length:0;if(_fingers>1)_pinchHold=1e15;},{passive:true});
addEventListener('touchend',function(e){_fingers=(e.touches&&e.touches.length)||0;if(_fingers<=1&&_pinchHold)_pinchHold=performance.now()+500;},{passive:true});
addEventListener('touchcancel',function(){_fingers=0;if(_pinchHold)_pinchHold=performance.now()+500;},{passive:true});
function zooming(){
  var vv=window.visualViewport;
  if(vv&&vv.scale>1.005)return true;
  return performance.now()<_pinchHold;
}

function makePanGuard(){
  var coarse=(navigator.maxTouchPoints||0)>0;
  var lastW=0,lastH=0;
  return function toolbarPan(){
    var w=Math.round(window.innerWidth||0);
    var vv=window.visualViewport;
    var h=Math.round((vv&&vv.height)||window.innerHeight||0);
    if(!h||!w)return false;
    if(coarse&&zooming())return true;   /* 缩放中：当成「不该动」，且不写 last */
    if(!lastH){lastW=w;lastH=h;return false;}
    var pan=coarse&&w===lastW&&Math.abs(h-lastH)<150;
    if(!pan){lastW=w;lastH=h;}
    return pan;
  };
}
var panCanvas=makePanGuard(),panStage=makePanGuard();

/* 舞台高度跟随可视视口（2026-12-01，iPad 独立网页应用的黑边）。
   visualViewport 在 iOS 上才是「人真正看见的那块」；没有它就退回 innerHeight。
   ⛔ 不写 document.documentElement.clientHeight：独立应用里它停在首次布局的高度。
   ⛔ 也不挂 visualViewport.scroll：滚动只改偏移，不改可见区高度，跟着它只会把工具条伸缩算成尺寸变化。 */
var stageSet=(function syncStageH(){
  var root=document.documentElement;
  function set(){
    /* 缩放期间不写 --stage-h：见上方「缩放守卫」。放大时写进去就是把舞台缩成左上角一块。 */
    if(zooming())return;
    if(panStage())return;
    var vv=window.visualViewport;
    var h=Math.round((vv&&vv.height)||window.innerHeight||0);
    if(h>0)root.style.setProperty('--stage-h',h+'px');
  }
  set();
  addEventListener('resize',set);
  addEventListener('orientationchange',function(){setTimeout(set,120);});
  if(window.visualViewport)visualViewport.addEventListener('resize',set);
  return set;
})();
/* 收手后补一拍：放大期间 set 被拦住，退出那一下若没有新的 resize 事件（iOS 有时不给），
   舞台就停在放大前的值——平时正好是对的，但「缩放中途转屏」这类会差一截，补一次。 */
addEventListener('touchend',function(){setTimeout(function(){if(!zooming())stageSet();},560);},{passive:true});
addEventListener('touchcancel',function(){setTimeout(function(){if(!zooming())stageSet();},560);},{passive:true});

var BUILD='__BUILD__';
var S={tasks:[],sel:new URLSearchParams(location.search).get('task')||(function(){try{return localStorage.getItem('aurora.lastTask')||null}catch(e){return null}})(),offset:0,logAnchored:false,logFrom:null,logCap:400,lastLine:Date.now(),voiceKey:'',voiceDraftSig:'',lat:null,pin:true,logMode:'keeper',evidence:[],rawLog:[],tabMore:false,lastVessel:null,lastCode:null};
var $=function(id){return document.getElementById(id);};
// 撰稿块（日志维护员写的）：旁白／异象；其余为事实行。
var DRAFT_KEYS={旁白:1,异象:1};
function isDraftKey(k){return !!DRAFT_KEYS[k];}
$('stream').addEventListener('scroll',function(){var st=this;S.pin=st.scrollHeight-st.scrollTop-st.clientHeight<40;});
// 维护员手记 / 机器原文：只换显示文本，数据不动。原文存 S.rawLog，切回时重渲染。
// 航次标签条：右边还有没露出来的标签时才渐隐（⛔ 不是一有溢出就永久蒙一层）
function syncTabOvf(){var tk=$('tabs');if(!tk)return;tk.classList.toggle('ovf',tk.scrollWidth-tk.clientWidth-tk.scrollLeft>2);}
/* 2026-12-01 用户令：「补个右缘渐隐」。
   ovf 只在 renderTabs 末尾算过一次，而那会儿轨道刚 unhidden／字还没量完，scrollWidth 常常还等于 clientWidth
   ⇒ 类永远挂不上，右缘就是一刀切的硬边。改为四处都算一遍：滚动时、窗口尺寸变时、渲染后的下一帧、以及
   120ms 后再补一次（等字体与 scroll-snap 落定）。⛔ 不是「一有溢出就永久蒙一层」——滚到底要自己摘掉。 */
$('tabs').addEventListener('scroll',syncTabOvf,{passive:true});
addEventListener('resize',syncTabOvf);
// 航次标签条键盘切换（WAI-ARIA tablist）：←/→ 循环、Home/End 跳首尾，选中即切。
// 焦点在重渲染后会丢，所以 renderTabs 里用 hadFocus 把焦点还给新选中项。
$('tabs').addEventListener('keydown',function(e){
  var tabs=Array.prototype.slice.call($('tabs').querySelectorAll('[role=tab]'));
  var i=tabs.indexOf(document.activeElement);
  if(i<0||!tabs.length)return;
  var j=i;
  if(e.key==='ArrowRight')j=(i+1)%tabs.length;
  else if(e.key==='ArrowLeft')j=(i-1+tabs.length)%tabs.length;
  else if(e.key==='Home')j=0;
  else if(e.key==='End')j=tabs.length-1;
  else return;
  e.preventDefault();
  tabs[j].focus();tabs[j].click();
});
$('tabs').addEventListener('scroll',syncTabOvf,{passive:true});
addEventListener('resize',syncTabOvf);
/* 双按钮收成一枚切换（1.30.25）：默认维护员手记；按一下看原文，再按回来。 */
(function(){
  var b=$('logmode').querySelector('button[data-m]');   // ⛔ 不写 querySelector('button')：卡头先有「气象」（1.30.33），裸选择器会把「手记/原文」文案写到它头上
  function paint(){var raw=S.logMode!=='keeper';b.textContent=raw?'手记':'原文';b.title=raw?'切回维护员手记':'切到机器原文（命令、退出码、JSON）';b.className=raw?'on':'';document.body.classList.toggle('log-raw',raw);}
  paint();
  b.onclick=function(){
    S.logMode=S.logMode==='keeper'?'raw':'keeper';paint();
    var st=$('stream');st.innerHTML='';
    S.rawLog.forEach(function(l){appendLog([l],true);});
    if(S.pin)requestAnimationFrame(function(){st.scrollTop=st.scrollHeight;});
  };
})();
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function fmtClock(t){var d=new Date(t);return d.toLocaleTimeString('zh-CN',{hour12:false});}
function fmtDur(s){s=Math.round(s||0);if(s<60)return s+'s';var m=Math.floor(s/60);if(m<60)return m+'m'+(s%60)+'s';return Math.floor(m/60)+'h'+(m%60)+'m';}
function stateClass(st){if(st==='ready_to_commit'||st==='committed')return 'ready';if(st==='stuck')return 'stuck';if(st==='pending'||st==='cancelled')return 'idle';return 'run';}
// ── 荧屏图层（CRT 观感）：扫描线＋暗角。?crt=on|off 覆盖；缺省认上次选择，都没有就开。
// ⛔ devicePixelRatio<1.5 一律不画：2.5 设备像素的明暗栅格压在小字笔画上只会变糊，
// 1× 屏上这不是「效果轻一点」，是纯负收益。要强行看给 ?crt=on（本地调试用）。
var CRTKEY='aurora.crt.v1';
var crtEl=document.getElementById('crt'),crtBtn=document.getElementById('crt-toggle');
function crtAllowed(){return (devicePixelRatio||1)>=1.5;}
function crtPitch(){var d=Math.max(1,devicePixelRatio||1);document.documentElement.style.setProperty('--p',(2.5/d).toFixed(3)+'px');}
function crtSet(on,remember){
  on=!!on&&crtAllowed();
  crtEl.classList.toggle('on',on);
  // 弹窗在 top layer，盖在 #crt 之上，得靠 <html> 上的类再套一层：
  // ⛔ 不在 dialog 上挂类——本脚本执行时 <dialog> 还没解析出来，初始化那次会漏掉。
  document.documentElement.classList.toggle('crt-on',on);

  // 弹窗里是另一个文档（/report、/coordination），它自己听不到这个类；
  // 广播一声，让帧内容按需挂上/摘掉字光（⛔ 父文档的样式表管不到 iframe 内部）。
  try{dispatchEvent(new CustomEvent('crtchange'));}catch(e){}
  crtBtn.setAttribute('aria-pressed',on?'true':'false');
  crtBtn.title=on?'荧屏：扫描线＋暗角已开（点一下关）'
    :(crtAllowed()?'荧屏：点一下开扫描线＋暗角':'荧屏：本屏 DPR<1.5，栅格会吃笔画，已自动停用');
  if(remember){try{localStorage.setItem(CRTKEY,on?'1':'0');}catch(e){}}
}
(function(){
  var q=(location.search.match(/[?&]crt=(on|off|1|0)/)||[])[1],want;
  if(q)want=(q==='on'||q==='1');
  else{try{var v=localStorage.getItem(CRTKEY);want=(v===null);if(v!==null)want=(v==='1');}catch(e){want=true;}}
  crtPitch();crtSet(want,false);
  /* 骨架辉光与水面辉光共用一个开关：?glow=0|off 一并关掉。
     荧屏关（含 1× 屏强制降级）时它也随 html.crt-on 一起消失。 */
  if((location.search.match(/[?&]glow=(0|off)/)||[])[1])document.documentElement.classList.add('glow-off');
  addEventListener('resize',crtPitch);
  crtBtn.addEventListener('click',function(){crtSet(!crtEl.classList.contains('on'),true);});
})();

function bannerText(st){return {pending:'待命 pending',planning:'备航 planning',implementing:'发船 implementing',fixing:'抢修 fixing',testing:'试航 testing',reviewing:'会审 reviewing',ready_to_commit:'靠泊 ready_to_commit',committed:'已入港 committed',stuck:'搁浅 stuck',cancelled:'停航 cancelled'}[st]||st;}
function showErr(msg){var e=$('err');if(msg){e.textContent=msg;e.style.display='block';}else e.style.display='none';}

/* ── 告警条（1.30.5）：只读、只提示。关掉的条按「id + 30 分钟」记在本机，
   到期或正文一变（id 变）就重说一遍——⛔ 不做「关了就永远闭嘴」。 */
var NOTICE_KEY='aurora.notice.dismissed';
function dismissedMap(){
  try{return JSON.parse(localStorage.getItem(NOTICE_KEY)||'{}')||{};}catch(e){return {};}
}
function dismissedSave(m){try{localStorage.setItem(NOTICE_KEY,JSON.stringify(m));}catch(e){}}
/* 横幅组对齐真实容器，⛔ 不猜页面 padding：
   右缘 = 右侧栏 #side 的右缘；下缘 = 左侧航海日志 #log 的下缘。
   展开只让横幅组向上长，底边不动。 */
var noticeCompact=matchMedia('(max-width:959px), (max-height:619px)');
function alignNotices(){
  var el=$('notices'),log=$('log'),side=$('side');
  if(!el||!log||!side)return;
  if(noticeCompact.matches){
    el.style.removeProperty('right');el.style.removeProperty('bottom');el.style.removeProperty('max-height');return;
  }
  var lr=log.getBoundingClientRect(),sr=side.getBoundingClientRect();
  el.style.right=Math.max(0,innerWidth-sr.right)+'px';
  el.style.bottom=Math.max(0,innerHeight-lr.bottom)+'px';
  /* 展开时按「日志下缘 − 顶部安全区」给足高度；折叠仍维持原 38vh/320px。
     旧版展开卡 345px 而组高只有 304px ⇒ 下缘被裁 48px。 */
  if(el.querySelector('.notice.open')){
    var bottom=Math.max(0,innerHeight-lr.bottom);
    el.style.maxHeight=Math.max(120,Math.floor(innerHeight-bottom-12))+'px';
  }else{el.style.removeProperty('max-height');}
}
function queueAlignNotices(){requestAnimationFrame(alignNotices);}
addEventListener('resize',queueAlignNotices);
if(noticeCompact.addEventListener)noticeCompact.addEventListener('change',queueAlignNotices);
else noticeCompact.addListener(queueAlignNotices);
if(window.ResizeObserver){
  ['log','side'].forEach(function(id){var n=document.getElementById(id);if(n)new ResizeObserver(alignNotices).observe(n);});
}
function renderNotices(list,ttlS){
  var el=$('notices');if(!el)return;
  var keep=ttlS||1800,now=Date.now(),m=dismissedMap(),dirty=false;
  Object.keys(m).forEach(function(k){if(!(m[k]>now)){delete m[k];dirty=true;}});
  if(dirty)dismissedSave(m);
  var shown=(list||[]).filter(function(n){return !(m[n.id]>now);});
  var merged=[],bucket={};
  shown.forEach(function(n){
    var key=n.title.split(' · ')[0];
    if(bucket[key]!==undefined){merged[bucket[key]].more.push(n.title+'：'+n.desc);return;}
    bucket[key]=merged.length;merged.push(Object.assign({},n,{more:[]}));
  });
  shown=merged;
  var wanted={};shown.forEach(function(n){wanted[n.id]=true;});
  Array.prototype.slice.call(el.children).forEach(function(card){if(!wanted[card.dataset.id])card.remove();});
  shown.forEach(function(n){
    var expanded=n.desc+(n.more.length?' ｜ '+n.more.join(' ｜ '):'');
    var card=el.querySelector('[data-id="'+n.id+'"]');
    if(!card){
      card=document.createElement('div');card.dataset.id=n.id;
      card.tabIndex=0;card.setAttribute('role','button');card.setAttribute('aria-expanded','false');
      card.innerHTML='<div class="led-head"><div class="ds"><span class="led-viewport">'+
        '<span class="led-track"><span class="led-copy"></span>'+
        '<span class="led-copy" aria-hidden="true"></span></span></span></div>'+
        '<button class="x" type="button" aria-label="关闭这条提示">×</button></div>'+
        '<div class="led-detail"></div>';
      el.appendChild(card);
      /* 整卡点按展开；再点同一卡也可收起。× 独立，⛔ 不冒泡成展开。 */
      card.addEventListener('click',function(ev){
        if(ev.target.closest('.x'))return;
        ev.stopPropagation();
        var open=!card.classList.contains('open');
        /* 同组一次只展开一张，避免多张长正文互相挤裁。 */
        el.querySelectorAll('.notice.open').forEach(function(other){
          if(other!==card){other.classList.remove('open');other.setAttribute('aria-expanded','false');syncCard(other);}
        });
        card.classList.toggle('open',open);card.setAttribute('aria-expanded',String(open));
        syncCard(card);alignNotices();
      });
      card.addEventListener('keydown',function(ev){
        if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();card.click();}
        if(ev.key==='Escape'){card.classList.remove('open');card.setAttribute('aria-expanded','false');syncCard(card);}
      });
      card.querySelector('.x').onclick=function(ev){
        ev.stopPropagation();var mm=dismissedMap();mm[n.id]=Date.now()+keep*1000;dismissedSave(mm);card.remove();
      };
      card.querySelector('.x').title='关闭（'+Math.round(keep/60)+' 分钟内不再说；事实一变会再说）';
      if(window.ResizeObserver){new ResizeObserver(function(){syncCard(card);}).observe(card.querySelector('.ds'));}
    }
    card.className='notice led '+esc(n.severity)+(card.classList.contains('open')?' open':'');
    card.setAttribute('aria-expanded',String(card.classList.contains('open')));
    card.title='点按展开正文；点页面其他区域收起';
    var copies=card.querySelectorAll('.led-copy');
    copies[0].textContent=n.title;copies[1].textContent=n.title;
    card.querySelector('.ds').title=n.title;
    var detail=card.querySelector('.led-detail');detail.textContent='';
    var parts=[];
    expanded.split(' ｜ ').forEach(function(chunk){
      chunk.split(/\s+(?=(?:\/Users\/|skills\/|⛔))/).forEach(function(part){if(part.trim())parts.push(part.trim());});
    });
    parts.forEach(function(part){
      var item=document.createElement('span');item.className='detail-item';item.textContent=part;
      if(/[\/]/.test(part))item.classList.add('detail-path');detail.appendChild(item);
    });
    syncCard(card);
  });
  alignNotices();
  function syncCard(card){
    var ds=card.querySelector('.ds'),led=card.querySelector('.led-track'),first=led.querySelector('.led-copy');
    var over=first.scrollWidth>ds.clientWidth+2;
    var distance=first.scrollWidth+48;
    led.style.setProperty('--led-shift','-'+distance+'px');
    led.style.setProperty('--led-duration',(distance/18).toFixed(2)+'s');
    var moving=over&&!(typeof effTier==='function'&&effTier()==='still')&&
      !matchMedia('(prefers-reduced-motion: reduce)').matches;
    led.classList.toggle('scrolling',moving);
    if(!moving)led.style.transform='none';else led.style.removeProperty('transform');
  }
}
/* 点页面其他区域收起；⛔ 点横幅内部不收（展开/选中文本仍可用）。 */
document.addEventListener('click',function(ev){
  if(ev.target.closest('#notices'))return;
  document.querySelectorAll('#notices .notice.open').forEach(function(card){
    card.classList.remove('open');card.setAttribute('aria-expanded','false');
    card.dispatchEvent(new Event('notice-collapse'));
  });
  alignNotices();
},true);

/* 航迹：一埭一个点。点数来自 /api/state 的 dots（判据在 Python，这里只上色）。
   1.30.47：max>10 时不铺点，只写数字（点多了数不清，铺满一行只会挤成一条虚线）。 */
function dotsHTML(t){
  var d=t.dots||{used:0,slots:[]},max=d.max||t.max_attempts||0,body='',pad='';
  if(max>10)body='<span class="cnt">'+d.used+' / '+max+'</span>';
  else if(!d.slots.length){for(var i=0;i<(max||1);i++)body+='<span class="slot" title="第 '+(i+1)+' 埭 · 还没跑"></span>';}
  else{
    body=d.slots.map(function(s){return '<span class="d '+esc(s.tone)+'" title="第 '+s.n+' 埭'+(s.stage?'（'+s.stage+'）':'')+'：'+(s.why||'通过')+'"></span>';}).join('');
    for(var j=d.used;j<max;j++)pad+='<span class="slot" title="第 '+(j+1)+' 埭 · 还没跑"></span>';
  }
  var title=d.slots.length?'':'一埭还没跑 · ⛔ 空白不等于一次过';
  return '<div class="dots"'+(title?' title="'+title+'"':'')+'><span class="lab">航迹</span>'+body+pad+'</div>';
}


function renderLanes(lanes){
  var box=$('lane-dots'),note=$('lane-note'),count=$('lane-count');
  if(!box||!lanes)return;
  var dots=lanes.dots||[];
  box.innerHTML=dots.map(function(d){
    return '<span class="lane-dot '+esc(d.kind)+(d.exclusive?' exclusive':'')+'" title="'+esc(d.title||d.kind)+'" aria-label="'+esc(d.title||d.kind)+'"></span>';
  }).join('');
  count.textContent='总 '+(lanes.capacity==null?'—':lanes.capacity)+' · 闲 '+(lanes.free==null?'—':lanes.free)+' · 待 '+((lanes.pending||[]).length);
  /* 屏上只说话当有事：超载／读数未知。其余（待航不占点、槽位是估算不是 CPU 监控）进 title。 */
  var parts=[];
  if(lanes.over_capacity)parts.push('超载 '+lanes.over_capacity+' 条：手动超发不缩点');
  if((lanes.unknown||[]).length)parts.push('读数未知：'+(lanes.unknown||[]).join('、')+'，按保守档');
  note.textContent=parts.join(' · ');
  note.hidden=!parts.length;
  note.classList.toggle('warn',!!lanes.over_capacity);
  var adaptive=lanes.adaptive||{},interaction=adaptive.interaction||{};
  var actTxt=(interaction.state==='active'?'用户活动：降档':interaction.state==='idle'?'用户空闲':'用户活动未知：不猜');
  $('lanes-card').title=[
    '虚线 空闲；灰 本机限流；橙 在航／占位；待航不占点',
    '待航 '+((lanes.pending||[]).length)+' 张',
    '自适应总 '+(adaptive.total==null?'—':adaptive.total)+' · 本次 '+(adaptive.instant==null?'—':adaptive.instant)+' · 窗口 '+((adaptive.window||[]).join('/'))+' · '+actTxt,
    lanes.note||'调度槽位估算，不是物理 CPU 监控；灰点不指向特定外部进程'
  ].concat(lanes.reasons||[],adaptive.reasons||[]).join('\n');
  var patrol=(S.lastState&&S.lastState.patrol)||{},findings=patrol.findings||[];
  var pn=$('patrol-note');
  /* 巡狩：没异常就整行不出现（旧版常驻一行「异常 0 项 · 只读；自适应…」，读者从中得不到任何决定）。 */
  pn.hidden=!findings.length;
  pn.textContent=findings.length?('轻巡狩 · 异常 '+findings.length+' 项'):'';
  pn.title=['内置轻巡狩：只读，不杀进程、不卸载服务、不改系统设置',
    '自适应总 '+(adaptive.total==null?'—':adaptive.total)+' · 本次 '+(adaptive.instant==null?'—':adaptive.instant)+' · 窗口 '+((adaptive.window||[]).join('/')),
    actTxt
  ].concat(patrol.suggested_actions||[],adaptive.reasons||[]).join('\n');
}


function renderCrew(crew){
  var el=$('crew');if(!el)return;
  el.dataset.scope='当前全局默认席位；历史航次的实际执行者见航次卡';
  if(!crew.length){el.innerHTML='<div class="empty">未选角 · aurora crew assign</div>';return;}
  /* 2026-11-28 加（用户令）：没配的席位显示「待定」，并在顶部明说还缺几席。
     ⛔ 旧版直接跳过没配的席 ⇒ 界面只剩一个「未选角」，用户看不出缺哪几个、缺几个。 */
  /* 二副是可选席（用户令）：缺它不算「还缺」，但照样显示「待定（可选）」 */
  var missing=crew.filter(function(c){return c.unassigned&&c.key!=='second_mate';});
  var head=missing.length
    ? '<div class="crew-todo">还缺 '+missing.length+' 席：'+missing.map(function(c){return esc(c.name);}).join('、')+
      '　<span class="hint">aurora crew assign</span></div>'
    : '';
  el.innerHTML=head+crew.map(function(c){
    var un=!!c.unassigned;
    var cls=un?'unassigned':(c.probe_pending?'':(c.probe_ok===true?'ok':c.probe_ok===false?'bad':''));
    var model=un?('<span class="todo">'+(c.key==='second_mate'?'待定（可选）':'待定')+'</span>')
      :(esc(c.provider)+' / '+esc(c.model));
    var note=c.note?'<div class="note">'+esc(c.note)+'</div>':'';
    /* 探活句（1.30.5）：三态各说各的——没探过／探过通过／探过没过，⛔ 不拿灰点糊过去 */
    var pstate=c.probe_state||'never';
    /* 2026-12-05 加 clock_skew：时间戳在未来且超容差 ⇒ 时钟可疑，单列一色，
       ⛔ 不并进 bad（那是「探活没过」，处置完全不同：这个该去核钟） */
    var pcls=(pstate==='never'||c.probe_pending)?'never':(pstate==='clock_skew'?'skew':(c.probe_ok===false?'bad':''));
    var probe=un?'':('<div class="probe '+pcls+'" title="'+(c.probe_at?esc('整批探活时刻：'+c.probe_at):'这艘船还没跑过探活')+'">'+esc(c.probe_line||'未探过活')+'</div>');
    /* 一席一行（1.30.25）：名 · 模型 · 探活灯；职责／备注／探活句整段进 title，⛔ 不常驻三行 */
    var full=[c.duty||'',c.note||'',c.probe_line||''].filter(Boolean).join(' ｜ ');
    var right=un
      ? '<span class="pl never" aria-label="这一席还没指定">待定</span>'
      : '<span class="pl '+pcls+'" aria-label="'+esc(c.probe_line||'未探过活')+'">'+esc(pstate==='never'?'未探':(c.probe_pending?'待核':(c.probe_ok===false?'未通过':'通过')))+'</span>';
    return '<div class="seat '+cls+' '+pcls+'" title="'+esc(full||(un?'这一席还没指定：aurora crew assign':''))+'"><span class="who"><span class="dot"></span>'+esc(c.name)+'</span>'+
      '<span class="model">'+model+'</span>'+
      right+'</div>';
  }).join('');
}
/* 翻页牌风味（2026-11-28 用户令，第四版）：**两个元素两种翻法**。
   - `#vessel`（船号）：**整个船号作为一张牌翻动**，翻完保持最后一帧形态
     （⛔ 不拆成几个字母、⛔ 不换回纯文本）。参考 youtube shorts ybr8wEdeSBw 的观感。
   - `#voyage`（航次号）：**逐字符翻**（原本的逻辑）——数字字母一位一位滚到目标。
   ⛔ 不铺 overlay、⛔ 不改布局（尺寸跟行内字号走）、⛔ 不拦点击。 */
function playFlapWhole(el, text, fromText, voyageDurationMs){
  if(!el) return;
  var finalText = String(text||'');
  if(!finalText) return;
  /* 2026-11-28 第九版：**平时只渲染一行文字**（⛔ 不重复、⛔ 不裁字），
     翻动时才临时叠上两片做转场——这是踩了七版裁切方案后的定稿。 */
  function renderStatic(){
    el.textContent='';
    var c=document.createElement('span');c.className='flap-card flap-whole';
    c.dataset.char=finalText;
    c.textContent=finalText;
    el.appendChild(c);
    return c;
  }
  var card=renderStatic();
  /* 2026-12-01 用户令（第二次）：「执航的翻页动画的宽度是要依照最长船名全域固定的」。
     ⇒ 牌子宽度只由**全池最长船名**决定，一次算、到处是它：翻动中、落定后、同名不翻时都同一个宽。
     ⚠ 这一步必须在早退**之前**：同名不翻时若不算，首屏就是 max-content 宽，直到第一次翻动才跳到池宽。 */
  var prevText0 = (fromText!==undefined && fromText!==null && String(fromText)!=='')
    ? String(fromText) : finalText;
  try{
    var all0 = (S.vesselPool||[]).concat([finalText, prevText0]);
    var cs0 = getComputedStyle(card);
    var cv0 = document.createElement('canvas').getContext('2d');
    cv0.font = cs0.fontWeight+' '+cs0.fontSize+' '+cs0.fontFamily;
    var maxW0 = 0;
    all0.forEach(function(nm){ if(nm){ var w0=cv0.measureText(nm).width; if(w0>maxW0) maxW0=w0; } });
    if(maxW0>0){
      var pad0 = parseFloat(cs0.paddingLeft||0)+parseFloat(cs0.paddingRight||0);
      card.style.setProperty('--vessel-w', Math.ceil(maxW0+pad0+2)+'px');
    }
  }catch(e){}
  /* 船号前后一样 ⇒ 不翻，宽度已经钉好，直接落静态形态。 */
  if(fromText!==undefined && String(fromText)===finalText){ return; }
  /* 动效降级：背景停（still）就只落最后一帧。 */
  if(typeof effTier==='function' && effTier()==='still'){ return; }
  /* 用户令（2026-11-28）：「执航动画仍然没有翻页感，你可以将其他备选的船号作为翻页内容，
     随机页数翻动，最好翻到目标执航船号。」
     ⇒ 像真翻页牌一样**滚几页再停**：从备选船号里随机取中间页，
       每页 110ms（与逐字牌同节奏），最后一页落到 finalText。
     每页：上片装旧值、下片装新值（⛔ 两片同值会看不出动）。 */
  var prevText = (fromText!==undefined && fromText!==null && String(fromText)!=='')
    ? String(fromText) : finalText;
  /* 真实池由后端 aurora.vessel_pool() 提供：37 条老船名＋显式指定船名。
     ⛔ 不再从 S.tasks 取（所有卡共用当前执航名，去重后只有 dia-shadow 号）；
     ⛔ 不再使用「北辰／望舒」等合成兜底名。 */
  var pool = (S.vesselPool||[]).filter(function(nm){
    return nm&&nm!==finalText&&nm!==prevText;
  });
  /* 用户令（2026-11-28 最新）：航次切换按钮同时触发两牌时，
     **航次保持完整逐字滚动，执航结束时刻与航次相差 <1s**。
     页数不再写死：由 playFlapChars 先按真实起止字符算出航次时长，
     执航据此随机取一个可达页数，最后目标页另计。
     时长模型与下方 tick 一致：40ms 起手＋每页 110ms＋末帧 210ms。
     目标区间 [V-650,V-250] 给定时器与渲染留余量；短航次只翻目标页。 */
  var voyageMs=Math.max(0,Number(voyageDurationMs)||0);
  var maxMid=Math.max(0,Math.floor((voyageMs-250-250)/110));
  var minMid=Math.max(0,Math.ceil((voyageMs-650-250)/110));
  if(minMid>maxMid)minMid=maxMid;
  var choices=[];
  for(var mi=minMid;mi<=maxMid;mi++)choices.push(mi);
  if(!choices.length)choices=[0];
  var n=Math.max(minMid,Math.min(maxMid,parseInt(shuffleBagValues('vessel-page-count',choices),10)||0));
  var mids = vesselShufflePages(pool,n,prevText,S.vesselWeights||{});
  /* 牌宽的算法已经上移到早退之前（见上），这里不再重算——一处算、到处同一个宽。 */
  var pages = mids.concat([finalText]);
  function flipOne(fromV, toV){
    card.innerHTML=
      '<span class="half top"><span class="glyph">'+esc(fromV)+'</span></span>'+
      '<span class="half bottom"><span class="glyph">'+esc(fromV)+'</span></span>'+
      '<span class="half top flip-top"><span class="glyph">'+esc(fromV)+'</span></span>'+
      '<span class="half bottom flip-bottom"><span class="glyph">'+esc(toV)+'</span></span>';
  }
  var idx = 0;
  function tick(){
    var fromV = idx===0 ? prevText : pages[idx-1];
    var toV = pages[idx];
    flipOne(fromV, toV);
    idx++;
    if(idx < pages.length){ setTimeout(tick, 110); }
    /* 最后一帧落定（2026-11-29 教师令）：执航牌宽度**全局恒定**——翻动时按全池最长船名
       写死 --vessel-w，落定后也保留，⛔ 不瞬切回当前船名的窄宽。航次号被吃的主修是
       strip-wrap 跨整行，与牌宽解耦；这里只负责「翻完把中间帧的 half 结构收回成静态文字」。 */
    else { setTimeout(function(){ card.textContent=finalText; }, 210); }
  }
  setTimeout(tick, 40);
}

function playFlapChars(el, text, fromText){
  if(!el) return 0;
  var CHARS=' ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-';
  var raw=String(text||'').toUpperCase().replace(/[^A-Z0-9-]/g,'');
  if(!raw) return 0;
  /* 2026-11-28 加（用户令）：**切航次时只翻变化的位**。
     `fromText` 是切换前的航次号；同位字符相同的格子直接落最终值、⛔ 不翻。
     例：61127AA → 61127AB 只翻最后一格 B。 */
  var from=String(fromText||'').toUpperCase().replace(/[^A-Z0-9-]/g,'');
  var slots=Math.min(raw.length,12);
  var target=raw.slice(0,slots);
  var wrap=document.createElement('span');wrap.className='flap-inline';
  var cards=[];
  for(var i=0;i<slots;i++){
    var startCh=(i<from.length)?from[i]:' ';
    var c=document.createElement('span');c.className='flap-card';c.dataset.char=startCh;
    c.innerHTML='<span class="half top" aria-hidden="true"><span class="glyph">'+startCh+'</span></span><span class="half bottom" aria-hidden="true"><span class="glyph">'+startCh+'</span></span>';
    wrap.appendChild(c);cards.push(c);
  }
  el.textContent='';el.appendChild(wrap);
  /* 2026-11-28 加（用户令）：背景动效停（still）就只落最后一帧，⛔ 不滚。 */
  if(typeof effTier==='function' && effTier()==='still'){
    cards.forEach(function(card,idx){
      card.dataset.char=target[idx];
      card.innerHTML='<span class="half top" aria-hidden="true"><span class="glyph">'+target[idx]+'</span></span><span class="half bottom" aria-hidden="true"><span class="glyph">'+target[idx]+'</span></span>';
    });
    return 0;
  }
  /* 航次时长是执航页数的唯一基准：每格完整滚动，⛔ 不收束。
     同一字符不翻；不同字符按 CHARS 环形距离计步，末格另有 idx*20ms 错峰。 */
  var voyageDurationMs=0;
  cards.forEach(function(card,idx){
    var cur=card.dataset.char,tgt=target[idx];
    var steps=(CHARS.indexOf(tgt)-CHARS.indexOf(cur)+CHARS.length)%CHARS.length;
    if(steps)voyageDurationMs=Math.max(voyageDurationMs,idx*20+steps*110);
  });
  function step(card,next,done){
    var prev=card.dataset.char;
    if(prev===next){done&&done();return;}
    card.innerHTML='<span class="half top" aria-hidden="true"><span class="glyph">'+next+'</span></span><span class="half bottom" aria-hidden="true"><span class="glyph">'+prev+
      '</span></span><span class="half top flip-top" aria-hidden="true"><span class="glyph">'+prev+'</span></span><span class="half bottom flip-bottom" aria-hidden="true"><span class="glyph">'+next+'</span></span>';
    setTimeout(function(){
      card.dataset.char=next;
      card.innerHTML='<span class="half top" aria-hidden="true"><span class="glyph">'+next+'</span></span><span class="half bottom" aria-hidden="true"><span class="glyph">'+next+'</span></span>';
      done&&done();
    },110);
  }
  cards.forEach(function(card,idx){
    var tgt=target[idx];
    setTimeout(function(){
      (function roll(){
        var cur=card.dataset.char;
        if(cur===tgt)return;
        /* 航次优先：保持逐格完整滚动，⛔ 不按执航页数收束。 */
        var ni=(CHARS.indexOf(cur)+1)%CHARS.length;
        step(card,CHARS[ni],roll);
      })();
    }, idx*20);
  });
  return voyageDurationMs;
}

var COPY_TOAST_TIMER=0;
function showCopyToast(ok){
  var el=$('copy-toast');if(!el)return;
  el.textContent=ok?'已复制本航次信息':'复制失败，请允许剪贴板权限后重试';
  el.classList.toggle('fail',!ok);
  /* 浮龟 motion.md：重复点击⛔ 从头重播；新结果直接替换，2.4s 主动隐去。 */
  el.classList.add('show');clearTimeout(COPY_TOAST_TIMER);
  COPY_TOAST_TIMER=setTimeout(function(){el.classList.remove('show');},ok?2400:6000);
}
function copyVoyageInfo(){
  var el=$('voyage'),text=el.dataset.copyText||'';
  if(!text){showCopyToast(false);return;}
  function fallback(){
    var area=document.createElement('textarea');area.value=text;area.readOnly=true;
    area.style.cssText='position:fixed;opacity:0;pointer-events:none';
    document.body.appendChild(area);area.select();
    var ok=false;try{ok=document.execCommand('copy');}catch(e){}
    area.remove();showCopyToast(ok);
  }
  if(navigator.clipboard&&navigator.clipboard.writeText){
    navigator.clipboard.writeText(text).then(function(){showCopyToast(true);},fallback);
  }else{fallback();}
}
/* 点击复制（2026-11-29 教师令：触发区扩大到整个执航容器）：
   以前只绑在 #voyage（航次牌）上，点船名/标签没反应。现在绑在整个 .seg.ident
   （执航／船名／航次号／整条胶囊）上，点哪儿都复制同一份三字段信息。
   ⛔ 只在容器绑一次：#voyage 不再单独绑 click，避免冒泡重复触发。
   文本源仍是 #voyage.dataset.copyText（renderState 里刷新），copyVoyageInfo 读它不变。 */
(function(){
  var el=document.querySelector('#strip .seg.ident');if(!el)return;
  el.tabIndex=0;el.setAttribute('role','button');
  el.addEventListener('click',copyVoyageInfo);
  el.addEventListener('keydown',function(ev){
    if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();copyVoyageInfo();}
  });
})();

function renderInbox(d){
  /* 未读取件（2026-12-01 用户令：顶栏那个「未读 N」按了没反应、动态也看不出变化，只留一次性提示）。
     · 屏上不再有常驻胶囊；未取件的提示走告警条，每次页面载入最多一条（S.inboxHinted 只在本页有效）。
     · 未读数仍写进 document.title（切到别的标签页也看得见），机器原文在 /api/state.inbox。
     ⛔ 只读：这里不改 read 状态，清读走 `aurora inbox --read`。 */
  var box=d&&d.inbox||{};
  var n=Number(box.count||0);
  var base='天明渡 · 航海日志';
  document.title=n>0?(base+' · '+n+' 未读'):base;
  if(!n||S.inboxHinted)return null;
  S.inboxHinted=true;
  return {id:'inbox-hint',title:'取件',
    desc:'有 '+n+' 张卡靠岸未取件：'+((box.tasks||[]).join('、')||'—')+'；取件后清读：aurora inbox --read'};
}

function renderState(d){
  S.lastState=d;
  S.tasks=d.tasks||[];
  var inboxHint=renderInbox(d);
  if(d.vessel_pool&&d.vessel_pool.length)S.vesselPool=d.vessel_pool.slice();
  if(d.vessel_weights)S.vesselWeights=d.vessel_weights;
  renderCrew(d.crew||[]);
  renderNotices([].concat(inboxHint?[inboxHint]:[],d.notices||[]),d.notice_ttl_s);
  if(d.attention_keep)S.attentionKeep=d.attention_keep;
  if(!S.sel||!S.tasks.some(function(t){return t.id===S.sel;}))S.sel=S.tasks.length?S.tasks[0].id:null;
  /* 2026-11-28 加（用户令「全批」）：记住上次看的卡，下次打开直接跳回去。
     ⛔ 只写 localStorage，不写 URL（URL 是「这一页看哪张」的即时状态，不该被历史污染）。 */
  try{if(S.sel)localStorage.setItem('aurora.lastTask',S.sel)}catch(e){}
  var t=S.tasks.find(function(x){return x.id===S.sel;});
  if(!t){
    $('tname').textContent=S.boot?'暂无任务卡':'正在读取';
    $('stream').innerHTML=S.boot?'<div class="empty">这个仓库还没有 .aurora 任务卡。先跑 aurora init。</div>':'<div class="empty"><span class="spin"></span>正在读取 .aurora…</div>';
    return;
  }
  // 状态由左上 banner 独占，strip 不再重复（原 #mode 徽章已删）。
  /* 2026-11-28 第三版：翻页牌是**整块牌且保持最后一帧**（⛔ 不换回纯文本）。
     所以轮询重写时要先看「牌还在不在」——在就只更新 title，⛔ 别把牌拆了。 */
  var _vEl=$('vessel');
  if(!(_vEl.querySelector && _vEl.querySelector('.flap-card'))){
    _vEl.textContent=t.vessel||'—';
  }
  _vEl.title='执航船舶：'+(t.vessel_full||t.vessel||'—')+'（长 ID 已缩略，此处为完整身份）';
  var _yEl=$('voyage');
  if(!(_yEl.querySelector && _yEl.querySelector('.flap-card'))){
    _yEl.textContent=t.code||'不可考';
  }
  _yEl.dataset.copyText='【执航】'+(t.vessel||'—')+' 【航次】'+(t.code||'不可考')+' 【状态】'+(t.state||'unknown');
  /* 点击复制提示也落到整个容器（2026-11-29）：复制触发区已是 .seg.ident，
     title/aria 跟着走，鼠标悬停整条胶囊都提示可复制。数据源仍挂 #voyage。 */
  var _copyHost=document.querySelector('#strip .seg.ident');
  if(_copyHost){
    _copyHost.setAttribute('aria-label','复制本航次信息：'+_yEl.dataset.copyText);
    _copyHost.title='点击复制本航次信息（执航／航次号／状态）';
  }
  /* 翻页牌（2026-11-28 第四版）：**每次切航次都播**，且**只翻变化的位**。
     - 船号：整块牌翻；前后一样就不翻（playFlapWhole 里判）。
     - 航次号：逐字符翻；同位字符相同的格子不翻（playFlapChars 里判）。
     旧值从 S.lastVessel / S.lastCode 取（上一次渲染记下的），首次渲染没有旧值 ⇒ 从空格翻起。 */
  var _vNow=t.vessel||'', _yNow=t.code||'';
  if(!S.flapDone || S.lastVessel!==_vNow || S.lastCode!==_yNow){
    S.flapDone=true;
    /* 先算航次真实时长，再让执航对齐；航次本身不收束。 */
    var voyageMs=playFlapChars($('voyage'), _yNow, S.lastCode);
    playFlapWhole($('vessel'), _vNow, S.lastVessel, voyageMs);
    S.lastVessel=_vNow; S.lastCode=_yNow;
  }
  /* 耗时分口径（2026-12-04）：跨埭才写两段——「本埭」是 ledger 里 episode_id 等于
     current_run 的那些行，「累计」是全卡。只跑过一埭就收成一段，⛔ 不并排两个相同的数。
     空档＝本埭跨度（首末 ledger 时间差）− 净执行：已发生的事实，⛔ 不拿墙钟减，
     页面开两小时也算不进等待。船位那句只报埭次，时长一律看这里。 */
  var _et=t.elapsed||0,_er=(t.elapsed_run==null?null:t.elapsed_run);
  var _es=(t.elapsed_span==null?null:t.elapsed_span);
  var _tip='本埭净执行 '+( _er==null?'—':fmtDur(_er))+'（各席命令之和，多席并行时会大于跨度）';
  if(_es!=null)_tip+='；本埭跨度 '+fmtDur(_es)+'（首末 ledger 时间差）';
  if(_es!=null&&_er!=null&&_es>_er)_tip+='，其中空档 '+fmtDur(_es-_er)+'（串行口径：排队、人工、等命令之外）';
  _tip+='；累计 '+fmtDur(_et)+' 是全卡所有埭次。⛔ 都不含页面停留时间';
  if(_er!=null && _er>0 && _et>_er+1){
    $('elapsed').textContent='本埭 '+fmtDur(_er)+' · 累计 '+fmtDur(_et);
  }else{
    $('elapsed').textContent=fmtDur(_et);
  }
  $('elapsed').title=_tip;
  renderLanes(S.lastState&&S.lastState.lanes);
  var currentAttempts=t.evidence_stale&&t.state==='pending'?0:(t.attempts_used||0);
  // 成本读数（1.30.31）：只有调用方自报（cost_source=caller）才算读数；来源未知 ⛔ 不把 0 画成「花了 0」（SKILL 规则 16）。
  var currentCost=t.evidence_stale&&t.state==='pending'?null:t.cost_measured;
  var costKnown=currentCost!=null&&t.cost_source==='caller',ceiling=t.cost_ceiling;
  var costNote=(costKnown?('已花 '+currentCost+'，调用方自报（cost_source=caller）'):'成本未报：没有按调用回报用量的来源（cost_source='+(t.cost_source||'unknown')+'），⛔ 未知不画成 0')+(ceiling!=null?'；上限 '+ceiling+'，花到上限下一轮会被挡':'；卡未写上限');
  var observedKnown=t.cost_observed!=null;
  if(observedKnown)costNote+='；网关观测 '+t.cost_observed+'（cost_observed，独立读数，不与自报相加）';
  var costValue=(costKnown?String(currentCost):'未报')+(observedKnown?' · 网关观测 '+String(t.cost_observed):'');
  var costCell='<div class="stat cost'+(costKnown||observedKnown?'':' unk')+'" title="'+esc(costNote)+'"><span class="k">成本</span><span class="v">'+esc(costValue)+(ceiling!=null?' / '+esc(String(ceiling)):'')+'</span></div>';
  var cls=stateClass(t.state);$('stage').dataset.state=cls;
  var b=$('banner');var txt=t.card_error?('卡定义无效 · '+t.card_error):(bannerText(t.state)+(t.state==='stuck'&&t.reason?' · '+t.reason:''));
  /* 无证渔获 a/b（2026-12-05 用户令）：横幅尾部挂角标，b 类更显眼（它等的是人拍板捡哪些）。 */
  if(t.quarantine_a||t.quarantine_b){txt+=' · 🐟 渔获 a'+(t.quarantine_a||0)+' b'+(t.quarantine_b||0);}
  if(b.textContent!==txt){b.textContent=txt;b.className=cls+' pop';setTimeout(function(){b.classList.remove('pop');},300);}else b.className=cls;
  updateBannerEvidence();
  $('tname').textContent=t.name;
  /* 独立性不足 tag（2026-11-30 教师令）：只在同源票（same_vendor）或单模型串行
     （single_model_serial／运行时的 advisory_single_model）时挂；cross_vendor 与未声明不显示。
     2026-12-03 第四档：advisory_same_source（卡上口径）与 advisory_mixed（运行时读数）同属
     「有同源建议席、不含跨厂商独立票」⇒ 一样要挂，⛔ 不许只在回执写、GUI 漏挂。 */
  var indepTag=$('indep-tag');
  if(indepTag){
    var weak=String(t.independence||'');
    indepTag.hidden=!(weak==='same_vendor'||weak==='single_model_serial'||weak==='advisory_single_model'
                      ||weak==='advisory_same_source'||weak==='advisory_mixed');
  }
  $('tcoord').textContent=t.branch||'';
  // 2026-11-30 教师令：卡头「· 北N°」与「本航次水手」两处冗余已删——
  //   纬度在航海日志「船位 N°N … [lat=N]」里已有；水手在船员区／报告里已有。
  //   ⛔ 后端 state 的 actual_sailor／lat 字段保留（selftest_view 测的是它，不是显示）。
  // 航次标签条（1.30.12）：全列。⛔ 不再「只留最近 7 个、其余塞进『更多 ▾』」——那等于把入口
  // 藏进二级菜单，正是要治的毛病。溢出交给横向滚动，当前项自己滚进视野（浏览器标签页的做法）。
  var rail=$('tabrail'),tk=$('tabs'),hadFocus=tk.contains(document.activeElement);
  /* ⛔ 这里不许再无条件 `tk.innerHTML=''`（2026-12-01 修）：增量更新分支在签名未变时只改
     已有节点，先清空就等于把要改的节点全删了，标签条会恒为空。清空只发生在签名变化那一支。 */
  if(S.tasks.length>1){
    rail.hidden=false;
    function switchTo(id){
      if(id===S.sel)return;
      S.sel=id;try{localStorage.setItem('aurora.lastTask',id)}catch(e){}
      S.offset=0;$('stream').innerHTML='';S.voiceDraftSig='';S.voiceKey='';S.evidence=[];
      /* 首屏还没定锚：⛔ 不许此刻开 SSE（否则 offset=0 全量重推，见 streamOpen 注释）。 */
      S.logAnchored=false;
      S.logFrom=null;S.logCap=400;S.rawLog=[];
      if(S._es){try{S._es.close();}catch(e){}S._es=null;}
      /* 2026-11-29：先用已有快照立即换卡，⛔ 不等 /api/state 全量往返。
         旧版只发 poll(true)，点击后标题、标签、报告都停在旧卡直到 1.7–4s 后。 */
      if(S.lastState)renderState(S.lastState);
      poll(true);
    }
    // 排序（1.30.19）：在航的排前面，已入港/搁浅/停航的压到最后——⛔ 不让跑完的埭数占住最左那几个位。
    function tabRank(st){
      if(st==='planning'||st==='implementing'||st==='testing'||st==='fixing'||st==='reviewing')return 0;
      if(st==='pending')return 1;
      if(st==='ready_to_commit')return 2;
      if(st==='stuck')return 3;
      if(st==='committed'||st==='cancelled')return 4;
      return 2;
    }
    var ranked=S.tasks.slice().sort(function(a,b){return tabRank(a.state)-tabRank(b.state);});
    /* 待命窗口（2026-12-04）：pending 只平铺最近 PEND_DAYS 天、至多 PEND_MAX 张，
       其余并入同一个折叠。⛔ 不折叠 stuck／在航——那是当下要看、要处理的；
       ⛔ 不按天数判死，这是显示层默认收起，点开就在，状态一个字没动。 */
    var PEND_DAYS=7, PEND_MAX=12;
    function _age(x){
      var t=Date.parse(String(x.updated_at||''));
      return isNaN(t)?1e9:(Date.now()-t)/86400000;
    }
    var oldPend={};
    (function(){
      var p=ranked.filter(function(x){return x.state==='pending'&&x.id!==S.sel;})
                 .sort(function(a,b){return _age(a)-_age(b);});
      p.forEach(function(x,i){if(i>=PEND_MAX||_age(x)>PEND_DAYS)oldPend[x.id]=1;});
    })();
    // 未完的（rank ≤ 3）＋当前选中平铺；已入港／停航（rank 4）与较早待命收进同一个折叠。
    var done=function(x){return (tabRank(x.state)>=4||oldPend[x.id])&&x.id!==S.sel;};
    var shown=ranked.filter(function(x){return !done(x);}),rest=ranked.filter(done);
    rail.classList.toggle('open',!!(S.tabMore&&rest.length));
    function mk(x){
      var b=document.createElement('button');
      b.type='button';
      b.dataset.tid=x.id;                                  // 增量更新靠它认领节点（aurora-perf-p1）
      b.setAttribute('role','tab');
      b.setAttribute('aria-selected',x.id===S.sel?'true':'false');
      b.setAttribute('aria-controls','ui');
      b.tabIndex=x.id===S.sel?0:-1;
      b.dataset.st=stateClass(x.state);
      /* 航次标签（2026-11-30 教师令）：显示中文航卡名的缩略版（前 10 字＋…），
         ⛔ 英文 id 不变——留在 title 里供核对（同名卡也靠 id 区分）。CSS 的 ellipsis 兜底。 */
      var fullName=String(x.name||x.id||'');
      var chars=Array.from(fullName);
      b.title='航次 '+x.id+' · '+(x.state||'—')+' · '+fullName;
      var d=document.createElement('span');d.className='dot';d.setAttribute('aria-hidden','true');
      var nm=document.createElement('span');nm.className='nm';
      nm.textContent=chars.length>10?chars.slice(0,10).join('')+'…':fullName;
      b.appendChild(d);b.appendChild(nm);
      b.onclick=function(){switchTo(x.id);};
      tk.appendChild(b);
    }
    var act=tk.querySelector('[role=tab][aria-selected=true]');
    /* 增量更新（aurora-perf-p1，2026-12-01）：以前这里先 `tk.innerHTML=''` 把 N 个按钮全拆掉，
       再 `shown.forEach(mk)` 重建 N 个——每 1.8s 一轮，N = 卡数（本机 40）。数据没变也照拆照建。
       现在按 `id` 复用已有按钮：只改变化的那几个属性与文本，只有「卡集合真的变了」才增删节点。
       ⛔ 信息内容、排序、`role=tab`／`aria-selected`／`tabIndex`／`title`／`data-st` 全部逐字不变；
       ⛔ 不改刷新时效（仍是每轮轮询一次）。
       缓存键带上 `tabMore`：展开／收起是两种不同的可见集合，不能复用同一份。 */
    var sig=shown.map(function(x){return x.id;}).join('\u0001')
          +(S.tabMore?'\u0001M'+rest.map(function(x){return x.id;}).join('\u0001'):'');
    if(S._tabSig!==sig){
      S._tabSig=sig;
      tk.innerHTML='';
      shown.forEach(mk);
      if(S.tabMore)rest.forEach(mk);
    }else{
      /* 集合没变：只把每个按钮的可变部分对一遍（状态色、选中、标题、缩略名）。 */
      var want={};shown.forEach(function(x){want[x.id]=x;});
      if(S.tabMore)rest.forEach(function(x){want[x.id]=x;});
      Array.prototype.slice.call(tk.querySelectorAll('[role=tab]')).forEach(function(b){
        var x=want[b.dataset.tid];
        if(!x){b.remove();return;}
        var sel=x.id===S.sel?'true':'false',st=stateClass(x.state);
        if(b.getAttribute('aria-selected')!==sel)b.setAttribute('aria-selected',sel);
        var ti=x.id===S.sel?0:-1;
        if(b.tabIndex!==ti)b.tabIndex=ti;
        if(b.dataset.st!==st)b.dataset.st=st;
        var fullName=String(x.name||x.id||''),chars=Array.from(fullName);
        var title='航次 '+x.id+' · '+(x.state||'—')+' · '+fullName;
        if(b.title!==title)b.title=title;
        var nm=b.querySelector('.nm'),short=chars.length>10?chars.slice(0,10).join('')+'…':fullName;
        if(nm&&nm.textContent!==short)nm.textContent=short;
      });
    }
    act=tk.querySelector('[role=tab][aria-selected=true]');
    /* 用户令：去掉「已收 N」第二入口，总埭数本身就是展开／收起按钮。
       文案只报总数；已收数量放 title，⛔ 不在条内重复计数。 */
    var count=$('tabcount');
    count.textContent=S.tasks.length+' 埭';
    count.hidden=!rest.length;
    count.setAttribute('aria-expanded',S.tabMore?'true':'false');
    count.title=rest.length
      ? '共 '+S.tasks.length+' 埭；其中暂收 '+rest.length+' 埭（已入港／停航与较早待命），点击'+(S.tabMore?'收起':'展开')
      : '共 '+S.tasks.length+' 埭';
    count.onclick=function(){if(rest.length){S.tabMore=!S.tabMore;renderState(S.lastState);}};
    // 手动算 scrollLeft（等效 scrollIntoView 的 inline:center）：⛔ 不调 scrollIntoView，
    // 那会连带把整页纵向滚一下，窄屏上等于页面自己跳。
    if(act)tk.scrollLeft=Math.max(0,act.offsetLeft-(tk.clientWidth-act.offsetWidth)/2);
    syncTabOvf();
    /* 布局/字体落定后再量一次：见 syncTabOvf 上面的注释。 */
    if(typeof requestAnimationFrame==='function')requestAnimationFrame(syncTabOvf);
    setTimeout(syncTabOvf,120);
    if(hadFocus&&act)act.focus();
  }else{rail.hidden=true;$('tabcount').textContent='';}
  var shortState={pending:'待命',planning:'备航',implementing:'航行',fixing:'抢修',testing:'试航',reviewing:'会审',ready_to_commit:'靠泊',committed:'入港',stuck:'搁浅',cancelled:'停航'};
  /* 独立性（2026-11-30 教师令）：从 stats 格移到卡名旁的小 tag，只在「独立性不足」时显示。
     空值（—）不再占一格：常年是 —，没有信息量；真正要紧的是 same_vendor / 单模型串行。 */
  /* 状态（2026-11-30 教师令）：从 stats 格删——左上 banner 已显示状态；标签条圆点也带状态色。
     独立性上一轮已移走；这里只剩轮次/改动两格＋成本。 */
  /* 内容签名短路（aurora-perf-p1，2026-12-01）：这三块以前每轮轮询都无条件重写 `innerHTML`，
     即使一字未变也触发一次解析 + 子树重建 + 布局。现在先算字符串、与上一轮比，相同就不赋值。
     ⛔ 不改任何信息内容：算出来的 HTML 与以前逐字相同，只是「一样就不写」。
     签名存在 S 上（页面内存），刷新页面即清空，不构成第二个真值源。 */
  function paintHTML(id,html){
    var k='_h_'+id;
    if(S[k]===html)return;
    S[k]=html;$(id).innerHTML=html;
  }
  /* 三格标头统一两字（改动文件→改件），值位不再被单位挤：两字标题左缘齐、值位留宽；
     全称落 title，⛔ 靠读者猜「改件」是名词还是动词（1.30.49）。 */
  paintHTML('stats',[['轮次',currentAttempts+' / '+(t.max_attempts||'—')],['改件',String(t.changes),'改动文件数']].map(function(kv){return '<div class="stat"'+(kv[2]?' title="'+esc(kv[2])+'"':'')+'><span class="k">'+esc(kv[0])+'</span><span class="v">'+esc(kv[1])+'</span></div>';}).join('')+costCell);
  /* 票与尝试都是「n / m」的离散计数（1.30.28）：⛔ 不画进度条——条暗示连续比例，和航迹用同一种方块。
     票：绿块＝通过，虚框＝其余；尝试：中性实块＝已用，⛔ 不染绿（用掉不等于通过）。
     m>10 时只留数字不画方块（⛔ 画一半的方块等于说谎）；数字顶在方块原位，一个读数只说一次（1.30.47）。 */
  function bar(lab,used,total,tone){
    var u=Math.max(0,Math.min(used||0,total||0)),t=total||0,body='';
    if(!t)body='<span class="none">—</span>';
    else if(t<=10){for(var i=0;i<t;i++)body+='<span class="d '+(i<u?(tone||''):'slot')+'" title="'+lab+'：'+u+' / '+t+'"></span>';}
    else body='<span class="cnt">'+u+' / '+t+'</span>';
    return '<div class="dots" title="'+lab+'：'+(t?u+' / '+t:'还没有票')+'"><span class="lab">'+esc(lab)+'</span>'+body+'</div>';
  }
  $('cond-title').textContent=t.evidence_stale?'航 况 · 历史回执':'航 况';
  paintHTML('votes',bar('验收票',t.acc_pass,t.acc_total,'ok')+bar('评审票',t.reviews_pass,t.reviews_total,'ok')+dotsHTML(t));
  function chip(lab,ok){var cls=ok===true?'good':ok===false?'bad':'na';var state=ok===true?'通过':ok===false?'未通过':'未报';return '<div class="chip '+cls+'" title="'+lab+'：'+state+'"><span class="cl">'+lab+'</span><span class="ic" role="img" aria-label="'+lab+' '+state+'"></span></div>';}
  var goalOk=t.goal_status==='pass'?true:t.goal_status==='fail'?false:null;
  paintHTML('evid',(t.evidence_stale?'<div class="evid-history">历史回执：'+esc(t.receipt_state)+'；不是当前 '+esc(t.state)+' 的新证据。</div>':'')+chip('构建',t.build_ok)+chip('测试',t.test_ok)+chip('评审',t.reviews_total?t.reviews_pass===t.reviews_total:null)+chip('目标',goalOk)+chip('越界',t.violations===0?true:false)+chip('指纹',t.fingerprint?true:null)+(t.read_errors||[]).map(function(x){return '<div class="evid-error">'+esc(x)+'</div>';}).join(''));
  paintIdle();   // 轮询换卡后立刻对表（1.30.35）：⛔ 不在这里直接写 hidden——与秒针两处写同一行，卡会按 1s/1.8s 的拍子跳
}
/* 「静默」行只有一个真源（1.30.35）：以前轮询说「stuck 且 waiting_on 就显」、秒针说「非 running 就隐」，
   stuck 卡上一秒显一秒隐，窄屏 #stream 按内容定高，整张日志卡随之跳、下面的卡全跟着跳。 */
/* 接船决策（2026-11-28 用户令「全批」）：stuck 时的 resume_kind → 结构化标签 + 下一步。
   灵感是视频《流式输出》的 A2UI——agent 要人接手时，给「这是什么决定」而不是只丢一段散文。
   ⛔ 只读：只把 receipt 里的 resume_kind/waiting_on 读出来上屏，不写 .aurora、不参与裁决。 */
var RESUME_KIND={fix_card:{label:'改卡',next:'改卡后 run --resume'},awaiting_budget:{label:'等额度',next:'提上限或另立预算后 --resume'},awaiting_lane:{label:'等泊位',next:'航道空出来直接 run（⛔ 不用 --resume）'},awaiting_host:{label:'等签字',next:'宿主逐条核验收款后 --resume'},awaiting_channel:{label:'等通道',next:'修通道（重新登录／换模型档／补 key）后 --resume'},rework:{label:'人接手',next:'看 result.md，改实现或写答复后 --resume'},awaiting_panel:{label:'等合议',next:'看 escalation.json 定夺'},awaiting_agent:{label:'等 agent',next:'等宿主/agent 续跑（host 落交接单后 --resume）'},unknown:{label:'未分类',next:'先看 evidence/ 与 result.md 再定'}};
function paintIdle(){
  var t=S.tasks.find(function(x){return x.id===S.sel;});var el=$('idle');if(!el||!t){return;}
  var idle=Math.max(0,Math.round((Date.now()-S.lastLine)/1000));
  var running=stateClass(t.state)==='run';
  var waiting=t.state==='stuck'&&!!t.waiting_on;        // 停船等接手：行常驻、读数 0，⛔ 不随秒针闪
  /* 2026-11-27 加（用户令）：状态是运行态、但**没有 run 进程** ⇒ 船没在走。
     现场：会话暂停在向用户提问时，进程挂着等 stdin，state 仍是 implementing，
     旧判据只看 state ⇒ 照样写「船在走，日志未落盘」——读数件说了与事实相反的话。
     run_alive 三态：true＝进程在／false＝进程没了／null＝ps 查不到（⛔ 不当成 false）。 */
  var dead=!waiting&&running&&t.run_alive===false;
  var show=waiting||dead||(running&&idle>45);
  el.hidden=!show;
  // 停船就说停船（1.30.36）：⛔ 不再对着一条停了的船写「船在走」——读数件不许说与状态相反的话。
  // 2026-11-28 加：接船决策结构化——stuck 时把 resume_kind 亮成标签 + waiting_on + 下一步，
  //   让人一眼知道「要做什么决定」，⛔ 不写盘、不进裁决，只读 receipt 上屏。
  if(show){
    var txt=waiting
      ?('['+(RESUME_KIND[t.resume_kind]||RESUME_KIND.unknown).label+'] '+(t.waiting_on||'等接手')+' · '+(RESUME_KIND[t.resume_kind]||RESUME_KIND.unknown).next)
      :dead?'船没在走：没有 run 进程（可能停在向你提问，或已退出）；日志不再落盘'
      :'静默 '+idle+'s（船在走，日志未落盘）';
    /* 空转降频（aurora-perf-p1，2026-12-01）：本函数由 1s 秒针调，
       而「静默 Ns」每秒都变——但**只有 show 为真时**才需要写。
       以前无条件写 textContent，即使值一字未变也触发一次样式重算。
       现在值没变就不写；秒针节奏、读数时效一字不改。 */
    if($('idleTxt').textContent!==txt)$('idleTxt').textContent=txt;
  }
}
function updateBannerEvidence(){
  var b=$('banner');
  // 横幅统一指向实时渲染的 md 航次报告（人和 agent 都好读），不再跳某个 json 证据文件。
  b.title='点击弹出航次报告（Esc 关闭）';
  b.style.cursor='pointer';
  b.setAttribute('role','button');b.tabIndex=0;
}
function renderVoice(v){
  var el=$('voice');var wasOpen=el.classList.contains('open');el.innerHTML='';
  if(wasOpen)el.classList.add('open');
  el.title='点开：星位／天光／旁白／呼号，以及每句的锚点（linkage / era / atmosphere / hail）';
  el.setAttribute('role','button');el.tabIndex=0;el.setAttribute('aria-expanded',wasOpen?'true':'false');
  // 开关只有一处真源：卡头「气象」胶囊（1.30.33）。整块仍可点、可键盘开合，⛔ 不在行尾另养一个「收起」。
  var w=$('wx');
  function paint(){var o=el.classList.contains('open');el.setAttribute('aria-expanded',o?'true':'false');w.classList.toggle('on',o);w.setAttribute('aria-expanded',o?'true':'false');w.title=o?'收起气象':'展开气象：星位／天光／旁白／呼号，以及每句的锚点（linkage / era / atmosphere / hail）';}
  function tog(){el.classList.toggle('open');paint();}
  el.onclick=tog;
  el.onkeydown=function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();tog();}};
  w.onclick=function(e){e.stopPropagation();tog();w.focus();};
  paint();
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
  // 日志维护员撰稿（旁白/异象/补记）同步进流式日志，带时间戳。
  // ⛔ 按内容签名去重：同一句只打一次。旁白/补记内容同一小时固定，
  // 用时间节流会每 25s 重复打同一句（截图里的「补记疯狂打印」事故）。
  // 只有内容真变了（agent 改了槽、或换航次）才再打一条；切航次时清空签名。
  if(drafts.length){
    var sig=drafts.map(function(d){return d.msg;}).join('|');
    if(sig!==S.voiceDraftSig){
      S.voiceDraftSig=sig;
      appendLog(drafts);
    }
  }
}
function logRow(l){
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
  return row;
}
function appendLog(lines,rebuilding){
  var st=$('stream');var nearBottom=st.scrollHeight-st.scrollTop-st.clientHeight<40;
  lines.forEach(function(l){
    if(!rebuilding)S.rawLog.push(l);
    st.appendChild(logRow(l));
    if(!rebuilding)S.lastLine=Date.now();
  });
  // 撰稿行只留最近 6 条：旁白是氛围文，堆多了挤掉事实行（1.32.x）。
  var drafts=st.querySelectorAll('.ln.draft');
  for(var i=0;i<drafts.length-6;i++){drafts[i].remove();}
  /* 行数上限（2026-12-05）：默认 400，保证切卡轻。人主动往前翻页时放宽到 logCap，
     ⛔ 不能因为翻页就被裁掉刚 prepend 的行。 */
  var cap=S.logCap||400;
  while(st.children.length>cap){st.removeChild(st.firstChild);if(!rebuilding)S.rawLog.shift();}
  if(nearBottom)requestAnimationFrame(function(){st.scrollTop=st.scrollHeight;});
}
function prependLog(lines){
  /* 往前翻页：插到省略提示行之后。⛔ 不动 S.offset（那是增量游标），
     ⛔ 不进 S.rawLog（rawLog 只跟增量，翻页是历史）。 */
  var st=$('stream');if(!lines||!lines.length)return;
  S.logCap=Math.max(S.logCap||400,(st.children.length+lines.length)+1200);
  var anchor=st.querySelector('.log-omitted');
  var frag=document.createDocumentFragment();
  lines.forEach(function(l){frag.appendChild(logRow(l));});
  if(anchor&&anchor.nextSibling)st.insertBefore(frag,anchor.nextSibling);
  else st.insertBefore(frag,st.firstChild);
}
function streamOpen(){
  /* SSE 日志流（2026-11-28 用户令「全批」）：loop 增量实时推，⛔ 不再等 1.8s 轮询。
     ⛔ 不用 EventSource 固定 URL 自动重连——它会把过期 offset 重推一遍（重复行）。
     改为：断流就置空，下一轮 poll() 带当前 offset 重建。 */
  if(!S.sel)return;
  /* 首屏定锚闸（2026-12-05 排障）：切卡时 S.offset=0，若此刻开流，服务端会从 0 起
     把整份 loop.log 推下来（61202QC 33,442 行 / 7.4 MB，主线程 16 秒）。
     ⇒ 等首屏 tail=600 的 fetch 落定（S.offset 已到 total）再开流。 */
  if(!S.logAnchored)return;
  // 已在流当前任务且连接活着：别动（poll 每 1.8s 都会来一次，⛔ 别每次都重连）
  if(S._es&&S._esTask===S.sel&&S._es.readyState===1)return;
  if(S._es){try{S._es.close();}catch(e){}S._es=null;}
  S._esTask=S.sel;
  var es=new EventSource('/api/stream?task='+encodeURIComponent(S.sel)+'&offset='+S.offset);
  var dead=false;
  es.addEventListener('log',function(e){
    try{var d=JSON.parse(e.data);}catch(err){return;}
    if(d.lines&&d.lines.length){appendLog(d.lines);S.offset=d.next;}
    if(d.omitted>0)logOmitted(d.omitted,S.sel);
  });
  es.addEventListener('state',function(){poll(true);});
  es.addEventListener('eof',function(){dead=true;es.close();S._es=null;});
  es.onerror=function(){if(!dead){dead=true;es.close();S._es=null;}};
  S._es=es;
}
function logOmitted(n,tid){
  /* 省略提示：首屏只载尾部 600 行。要更早的**按页往前翻**（2026-12-05）：
     旧版「载入全部」一次拉 7.4 MB / 三万多行，等于把刚治好的卡顿再点回来一次。
     现在每页 2000 行 prepend 到顶部，翻到最早就把按钮收成一行文字。 */
  var st=$('stream');
  var old=st.querySelector('.log-omitted');if(old)old.remove();
  var left=(S.logFrom==null)?n:S.logFrom;
  var row=document.createElement('div');
  row.className='ln log-omitted';
  row.innerHTML='<span class="ts">…</span><span class="m">已省略更早的 '+left+' 行（首屏只载最近 600 行）· '
    +(left>0?'<a href="#" class="load-all">载入更早 2000 行</a>':'已到最早')
    +'</span>';
  var a=row.querySelector('.load-all');
  if(a)a.addEventListener('click',function(e){
    e.preventDefault();
    if(a.dataset.busy)return;a.dataset.busy='1';a.textContent='读取中…';
    var from=Math.max(0,(S.logFrom||0)-2000);
    fetch('/api/log?task='+encodeURIComponent(tid)+'&offset='+from+'&limit=2000').then(function(r){return r.json();}).then(function(dl){
      a.removeAttribute('data-busy');
      if(S.sel!==tid)return;
      var before=st.scrollHeight;
      prependLog(dl.lines);S.logFrom=from;
      logOmitted(n,tid);
      /* 保持视口里的内容不动：插到顶部后把滚动位置往下补回插入的高度。 */
      requestAnimationFrame(function(){st.scrollTop+=st.scrollHeight-before;});
    }).catch(function(){a.removeAttribute('data-busy');a.textContent='载入更早 2000 行';});
  });
  st.insertBefore(row,st.firstChild);
}
function poll(force){
  /* 请求发出时记下航次；响应回来时若用户已切走，⛔ 旧响应不得覆盖新卡。 */
  var requested=S.sel;
  fetch('/api/state').then(function(r){return r.json();}).then(function(d){
    if(requested!==S.sel)return;
    showErr('');if(!S.boot){S.boot=1;S.offset=0;S.logAnchored=false;$('stream').innerHTML='';}renderState(d);
    var t=S.tasks.find(function(x){return x.id===S.sel;});if(!t)return;
    var key=t.id+':'+t.mtime+':'+Math.floor(Date.now()/30000);
    if(force||key!==S.voiceKey){
      S.voiceKey=key;
      fetch('/api/voice?task='+encodeURIComponent(t.id)).then(function(r){return r.json();}).then(function(v){if(S.sel===t.id)renderVoice(v);}).catch(function(){});
      fetch('/api/evidence?task='+encodeURIComponent(t.id)).then(function(r){return r.json();}).then(function(ev){
        if(S.sel!==t.id)return;
        // 证据按可读性排序：result.md > verdict.md > receipt.json > arrival.md > 其余。
        var rank={'result.md':0,'verdict.md':1,'receipt.json':2,'arrival.md':3};
        S.evidence=(ev.files||[]).slice().sort(function(a,b){return (rank[a.name]||9)-(rank[b.name]||9);});
        updateBannerEvidence();
      }).catch(function(){});
    }
    if(!(S._es&&S._es.readyState===1)){
      /* 首屏只取尾部：跑多轮的卡 loop.log 到 MB 级，一次全量就是几万行 DOM，
         切卡要卡好几秒（2026-12-05 排障：61202QC 那张 offset=0 回了 7.4 MB）。 */
      var _tail=S.offset===0?600:0;
      fetch('/api/log?task='+encodeURIComponent(t.id)+'&offset='+S.offset+(_tail?'&tail='+_tail:'')).then(function(r){return r.json();}).then(function(dl){
        if(S.sel!==t.id)return;
        if(_tail&&S.logFrom===null)S.logFrom=Math.max(0,dl.total-(dl.lines?dl.lines.length:0));
        if(dl.next>S.offset||force){
          appendLog(dl.lines);S.offset=dl.next;
          if(dl.omitted>0)logOmitted(dl.omitted,t.id);
          if(force){var st=$('stream');requestAnimationFrame(function(){st.scrollTop=st.scrollHeight;});}
        }
        /* 首屏定锚完成（游标已到 total）：现在才允许开 SSE，⛔ 不从 0 起重推。 */
        S.logAnchored=true;streamOpen();
      }).catch(function(){S.logAnchored=true;streamOpen();});
    } else {
      S.logAnchored=true;
    }
    streamOpen();
  }).catch(function(e){if(requested===S.sel)showErr('读取 .aurora 失败：'+e);});
}
// 横幅点击：页内弹出当前航次的报告（实时渲染，不落盘；1.30.30 起 ⛔ 不再新开标签页）。
$('banner').addEventListener('click',function(){window.openReport();});
$('banner').addEventListener('keydown',function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();window.openReport();}});
$('coord-open').addEventListener('click',function(){window.openCoordination();});
setInterval(function(){
  if(S.pin){var st=$('stream');st.scrollTop=st.scrollHeight;}
  paintIdle();
},1000);
if(document.fonts&&document.fonts.ready)document.fonts.ready.then(function(){if(S.pin){var st=$('stream');st.scrollTop=st.scrollHeight;}});
/* 版本对表（1.30.22）：服务端重启后已开着的标签页仍停在旧文档上——改 CSS 只会「看着没生效」。
   每 10s 问一次 /api/ver，构建指纹变了就自己重载一次（只在文档对表，不动业务数据）。 */
(function(){
  var since=-1e9;
  setInterval(function(){
    fetch('/api/ver').then(function(r){return r.json();}).then(function(d){
      if(d&&d.build&&d.build!==BUILD){
        if(Date.now()-since<30000)return;   // 防抖：重载后拿到的还是旧指纹时不打转
        since=Date.now();location.reload();
      }
    }).catch(function(){});
  },10000);
})();
/* 探针（?probe=1）：左下角一行读数，用来分清「页面旧了」还是「布局真错」。
   只在带探针参数的地址上出现，⛔ 常驻。 */
(function(){
  if(!/[?&]probe/.test(location.search))return;
  var el=document.createElement('div');
  el.style.cssText='position:fixed;z-index:9;left:8px;bottom:8px;padding:.3em .7em;border-radius:8px;background:rgba(4,7,11,.86);border:1px solid rgba(226,244,255,.28);color:#b6c2ce;font:11.5px/1.5 ui-monospace,Menlo,monospace;white-space:pre;pointer-events:none';
  document.body.appendChild(el);
  function tick(){
    var one=getComputedStyle(document.getElementById('ui')).display==='flex';   // ⛔ 别看 gridTemplateColumns：flex 下它仍保留旧值
    el.textContent='build '+BUILD+'  '+innerWidth+'×'+innerHeight+'  dpr '+(devicePixelRatio||1)
      +'  '+Math.round(document.documentElement.clientWidth)+'×'+Math.round(document.documentElement.clientHeight)
      +'  '+(one?'单列':'两栏')+'  zoom '+(window.visualViewport?visualViewport.scale:1).toFixed(2);
  }
  tick();addEventListener('resize',tick);setInterval(tick,1000);
})();
// 页面隐藏时停轮询：后台标签页继续 fetch 是纯浪费（本机实测隐藏 6s 仍 8 次 API）。
// 回到前台立刻补一次，避免看到旧数据。
// 低频降档（2026-11-29 教师令）：GUI 常驻服务，前台挂着但用户没在动手时，
// 把 1.8s 轮询降到 9s——只读展示层，降档期间慢一点没有裁决后果；一有活动
// （鼠标/键盘/滚动/触摸）立刻恢复全速并补一次 force。判据：连续 30s 无活动。
var IDLE_AFTER_MS=30000, ACTIVE_POLL_MS=1800, IDLE_POLL_MS=9000;
var _lastAct=Date.now(), _pollTimer=null, _pollTimerPace=0;
function _pollPace(){ return (Date.now()-_lastAct>IDLE_AFTER_MS)?IDLE_POLL_MS:ACTIVE_POLL_MS; }
// ⛔ setInterval 的返回值在浏览器里是**数字 id**，不是对象：挂 `_pollTimer._pace` 在严格模式下
// 直接 TypeError: Cannot create property '_pace' on number 'N'，而这段脚本块开头就是 "use strict"。
// 节奏记在独立变量里，定时器 id 只用来 clearInterval。
function _retune(){ // 按当前节奏重建 interval；节奏没变就不动（⛔ 别每秒 clearInterval）
  var pace=_pollPace();
  if(_pollTimer!==null && _pollTimerPace===pace)return;
  if(_pollTimer!==null)clearInterval(_pollTimer);
  _pollTimer=setInterval(function(){if(!document.hidden)poll(false);},pace);
  _pollTimerPace=pace;
}
function _markActive(){ _lastAct=Date.now(); _retune(); }
['mousemove','keydown','wheel','touchstart','click','scroll'].forEach(function(ev){
  addEventListener(ev,_markActive,{passive:true,capture:true});
});
setInterval(function(){ _retune(); },2000); // 降速巡逻：活动监听管提速，这里管切慢档
_retune();
document.addEventListener('visibilitychange',function(){if(!document.hidden)poll(true);});
// 首帧先立加载态：第一次 /api/state 回来之前⛔ 不许显示「这个仓库还没有」（弱网下等于误报空仓）
$('tname').textContent='正在读取';
$('stream').innerHTML='<div class="empty"><span class="spin"></span>正在读取 .aurora…</div>';
poll(true);
</script>
<!-- 航次报告弹窗（1.30.30）：报告是服务端渲染的整页 HTML，用 iframe 承载——
     ⛔ 不抓回来注入主文档，两套样式会打架。条上留「md」「新开页」给 agent 与存档。 -->
<dialog id="report" aria-label="航次报告">
  <div class="rp-bar"><span id="rp-title">航次报告</span><span class="rp-links"><a id="rp-md" target="_blank" rel="noopener" title="纯文本 md（给 agent 读／存档）">md</a><a id="rp-open" target="_blank" rel="noopener" title="在新标签页打开整页">新开页</a><button id="rp-close" type="button" aria-label="关闭报告" title="关闭（Esc）">×</button></span></div>
  <iframe id="rp-frame" title="航次报告内容"></iframe>
</dialog>
<script>
/* 报告／协调视图 → 同一个页内弹窗：⛔ 不再 window.open 新标签页。
   Esc／×／点遮罩都能关；关掉即清空 iframe，⛔ 不让后台页面继续占资源。 */
(function(){
  var d=$('report'),f=$('rp-frame'),opener=null;
  /* 弹窗里的整页（/report、/coordination）是同一台服务器上的文档，父页面样式进不去，
     荧屏开着时往它的 <head> 注一份字光，关荧屏/glow 立刻摘掉（同一份规则，⛔ 不各写一遍）。 */
  /* 字光（2026-12-01 用户报「协图弹窗文字可读性很差」）：text-shadow 会**继承**，
     `html.tglow body` 一铺就是整页每一粒字都套三层晕——包括 12px 的 .muted 与 .refs。
     航次报告页是单列大字号文档，三层晕压得住；协图是密排小字的网格，22px 那层空气光
     直接盖到邻行，灰字（--text-3）被自己的晕洗掉，笔画粘成一片。
     改法不是全页减光（会把报告页一起拖暗），而是**按页分档**：
       报告页照旧三层；协图页身降到两层、去掉 22px 空气层，
       地名/指标标题留一层中晕保「亮」，muted／refs 这类小字只留 1.5px 贴笔画，
       让字先「看清」再谈「发光」。 */
  var TGLOW_CSS='html.tglow,html.tglow body{text-shadow:0 0 3px rgba(190,225,255,.55),0 0 10px rgba(110,170,245,.30),0 0 22px rgba(70,120,210,.16)}'
    +'html.tglow[data-kind="coordination"],html.tglow[data-kind="coordination"] body{text-shadow:0 0 2px rgba(190,225,255,.34),0 0 6px rgba(110,170,245,.14)}'
    +'html.tglow[data-kind="coordination"] :is(h1,h2,b,.metric b){text-shadow:0 0 3px rgba(190,225,255,.45),0 0 9px rgba(110,170,245,.22)}'
    +'html.tglow[data-kind="coordination"] :is(.muted,.refs,.sub,.tag,.metric,small,code){text-shadow:0 0 1.5px rgba(190,225,255,.16)}'
    +'html.tglow :is(code,small,.k,.cap,.lab,.meta,.sub,.tiny,.hint,.note){text-shadow:0 0 3px rgba(190,225,255,.35),0 0 7px rgba(110,170,245,.16)}';
  function glowWanted(){var h=document.documentElement;return h.classList.contains('crt-on')&&!h.classList.contains('glow-off');}
  function syncFrameGlow(){
    var doc=null;try{doc=f.contentDocument;}catch(e){return;}
    if(!doc||!doc.documentElement)return;
    var want=glowWanted();
    /* 分档靠这个属性：报告页不带 data-kind，只认 coordination 这一档。 */
    doc.documentElement.setAttribute('data-kind',d.dataset.kind||'');
    if(want&&!doc.getElementById('tglow')){
      var st=doc.createElement('style');st.id='tglow';st.textContent=TGLOW_CSS;
      (doc.head||doc.documentElement).appendChild(st);
    }
    doc.documentElement.classList.toggle('tglow',want);
  }
  /* 字体联动（2026-12-05 用户令）：弹窗内的报告／协图也要跟荧屏走——
     扫描线态＝扇尾、清爽态＝黑体，与 #ui 同档。
     iframe 是另一份文档，父页样式表进不去，只能在帧内插一条变量覆盖；
     报告页 body 读 var(--font)，协图 body 硬编码了字体族，所以两条都给。 */
  var SYSFONT="-apple-system,BlinkMacSystemFont,'PingFang SC','Helvetica Neue','Hiragino Sans GB',sans-serif";
  var FONT_CSS='html.afont-sys{--font:'+SYSFONT+'}html.afont-sys body{font-family:'+SYSFONT+'}';
  function syncFrameFont(){
    var doc=null;try{doc=f.contentDocument;}catch(e){return;}
    if(!doc||!doc.documentElement)return;
    var want=!document.documentElement.classList.contains('crt-on');   // 清爽态＝黑体
    if(want&&!doc.getElementById('afontsys')){
      var st=doc.createElement('style');st.id='afontsys';st.textContent=FONT_CSS;
      (doc.head||doc.documentElement).appendChild(st);
    }
    doc.documentElement.classList.toggle('afont-sys',want);
  }
  function syncFrameAll(){syncFrameGlow();syncFrameFont();}
  if(f)f.addEventListener('load',syncFrameAll);
  addEventListener('crtchange',syncFrameAll);
  function openFrame(title,url,md,trigger){
    if(!d)return;
    if(typeof d.showModal!=='function'){window.open(url,'_blank','noopener');return;}   // 老浏览器兜底
    opener=trigger||document.activeElement;
    d.setAttribute('aria-label',title);
    d.dataset.kind=url.indexOf('/coordination')===0?'coordination':'report';
    $('rp-title').textContent=title;
    $('rp-md').hidden=!md;if(md)$('rp-md').href=md;
    $('rp-open').href=url;
    f.title=title+'内容';f.src=url+(url.indexOf('?')>=0?'&':'?')+'embed=1';
    if(!d.open)d.showModal();
    $('rp-close').focus();
  }
  window.openReport=function(){
    if(!S.sel)return;
    var u='/report/'+encodeURIComponent(S.sel);
    openFrame('航次报告 · '+S.sel,u,u+'?format=md',$('banner'));
  };
  window.openCoordination=function(){openFrame('协调视图','/coordination',null,$('coord-open'));};
  $('rp-close').onclick=function(){d.close();};
  d.addEventListener('click',function(e){if(e.target===d)d.close();});    // 点遮罩
  d.addEventListener('close',function(){f.src='about:blank';delete d.dataset.kind;if(opener&&opener.focus)opener.focus();opener=null;});
})();
</script>
</body>
</html>
"""


BUILD = hashlib.sha1(HTML.encode("utf-8")).hexdigest()[:8]

# SSE 日志流（2026-11-28 用户令「全批」）：把 1.8s 轮询改成服务端推送。
# ⛔ 只读：只 tail loop.jsonl/loop.log 与 task.json，不写 .aurora、不参与裁决。
STREAM_POLL_SECONDS = 1.0      # 服务端看文件的间隔（比客户端 1.8s 轮询更跟手）
STREAM_MAX_SECONDS = 1800      # 单连接上限 30 分钟，⛔ 不让断连/僵尸占死线程
STREAM_HEARTBEAT = 15          # 心跳注释 `: ping` 间隔，防代理/防火墙掐空闲长连接
# 首帧定锚（2026-12-05 排障）：offset=0 时⛔ 不许把整份 loop.log 一次推给浏览器。
# 61202QC 那张卡 33,442 行 / 7.4 MB，单条 SSE 消息解析 + 三万行 DOM = 主线程 16 秒。
# 首帧只推尾部 N 行，游标直接落到 total；客户端拿到 omitted 自行提示。增量同样限行。
STREAM_TAIL_ON_CONNECT = 600
STREAM_MAX_LINES_PER_PUSH = 2000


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

    def _sse(self, event, obj):
        """发一条 SSE 事件帧：`event:` 名 + `data:` JSON。⛔ 只发事件，不判读。"""
        payload = json.dumps(obj, ensure_ascii=False)
        self.wfile.write(("event: %s\ndata: %s\n\n" % (event, payload)).encode("utf-8"))
        self.wfile.flush()

    def _stream(self, repo, tid, offset):
        """SSE 流：把 loop 增量 + 状态变化推给客户端（2026-11-28 用户令「全批」）。

        ⛔ 只读：只 tail loop.jsonl/loop.log 与 task.json，不写 .aurora、不参与裁决。
        线程由 ThreadingHTTPServer 提供（一连接一线程）；客户端断开、到点上限都会退出，
        ⛔ 不永久挂线程。loop 增量游标由客户端回传 `offset`，服务端不替它记状态。
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        d = task_dir(repo, tid)
        state_file = d / "task.json"
        try:
            last_state = state_file.stat().st_mtime_ns if state_file.is_file() else None
        except OSError:
            last_state = None
        deadline = time.monotonic() + STREAM_MAX_SECONDS
        last_beat = time.monotonic()
        try:
            while True:
                if time.monotonic() > deadline:
                    self._sse("eof", {"reason": "max_duration"})
                    break
                # 1) loop 增量（游标在客户端手上，⛔ 服务端不记）
                #    首帧（offset<=0）只取尾部，避免把整份日志一次推成 MB 级消息；
                #    增量超过上限也只推最近的一段，游标照样落到 total（omit 由前端提示）。
                _tail = STREAM_TAIL_ON_CONNECT if offset <= 0 else 0
                got = collect_log(repo, tid, offset, tail=_tail)
                if len(got["lines"]) > STREAM_MAX_LINES_PER_PUSH:
                    cut = len(got["lines"]) - STREAM_MAX_LINES_PER_PUSH
                    got["lines"] = got["lines"][cut:]
                    got["omitted"] = got.get("omitted", 0) + cut
                if got["lines"]:
                    self._sse("log", {"lines": got["lines"], "next": got["next"],
                                      "omitted": got.get("omitted", 0)})
                    offset = got["next"]
                # 2) 状态变化（task.json mtime 变了 ⇒ 前端该重拉 /api/state）
                try:
                    m = state_file.stat().st_mtime_ns if state_file.is_file() else None
                except OSError:
                    m = None
                if m != last_state:
                    last_state = m
                    self._sse("state", {"task": tid})
                # 3) 心跳（防中间层掐空闲长连接）
                now = time.monotonic()
                if now - last_beat >= STREAM_HEARTBEAT:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    last_beat = now
                time.sleep(STREAM_POLL_SECONDS)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # 客户端断开：静默退出，⛔ 不刷错误日志

    def do_GET(self):
        CFG["last_hit"] = time.time()   # 空闲自关的判据：有人来就续命
        u = urlparse(self.path)
        q = parse_qs(u.query)
        repo = CFG["repo"]
        if u.path in ("/", "/index.html"):
            # 默认仍是原航海日志；协调视图是独立页，⛔ 不抢首屏。
            self._send(200, HTML.replace("__BUILD__", BUILD), "text/html; charset=utf-8")
        elif u.path in ("/coordination", "/coordination.html"):
            import coordination_view
            self._send(200, coordination_view.HTML, "text/html; charset=utf-8")
        elif u.path == "/api/ver":
            self._json({"build": BUILD})
        elif u.path == "/api/health":
            # 启动／复用探活只核进程与仓库身份，⛔ 不 collect_state 重算全部航次。
            self._json({"ok": True, "repo": str(repo), "build": BUILD})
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
        elif u.path in ("/favicon.jpg", "/favicon.ico", "/favicon-32.png",
                        "/apple-touch-icon.png", "/icon-192.png", "/icon-512.png"):
            # 按用途给真实尺寸：32px 浏览器图标、180px Apple、192/512px PWA。
            # /favicon.ico 复用 512px JPEG 正本（浏览器按内容 sniff），⛔ 不把 JPEG 标成 PNG。
            _icon_name = "favicon.jpg" if u.path == "/favicon.ico" else u.path.lstrip("/")
            _icon_path = SKILL_ROOT / "assets" / _icon_name
            try:
                data = _icon_path.read_bytes()
            except OSError:
                data = b""
            if data:
                self._send(200, data, "image/png" if _icon_name.endswith(".png") else "image/jpeg")
            else:
                self._send(404, "icon missing: " + _icon_name, "text/plain; charset=utf-8")
        elif u.path == "/manifest.webmanifest":
            self._json({
                "name": "天明渡 · 航海日志", "short_name": "天明渡",
                "start_url": "/", "scope": "/", "display": "standalone",
                "background_color": "#05060a", "theme_color": "#05060a",
                "icons": [
                    {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                    {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"},
                ],
            })
        elif u.path == "/assets/floor.jpg":
            p = CFG["floor"]
            try:
                data = p.read_bytes()
            except OSError:
                data = b""  # 云盘占位文件（EDEADLK）读不动：别把连接打断，前端会自己补一张兜底池底
            if data:
                self._send(200, data, "image/jpeg")
            else:
                self._send(404, "floor missing", "text/plain")
        elif u.path == "/api/state":
            self._json(collect_state(repo))
        elif u.path == "/api/log":
            tid = (q.get("task") or [""])[0]
            off = int((q.get("offset") or ["0"])[0])
            tail = int((q.get("tail") or ["0"])[0])
            limit = int((q.get("limit") or ["0"])[0])
            self._json(collect_log(repo, tid, off, tail, limit))
        elif u.path == "/api/stream":
            tid = (q.get("task") or [""])[0]
            off = int((q.get("offset") or ["0"])[0])
            self._stream(repo, tid, off)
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


def _view_url(port: int, tid: str | None = None, host: str = "127.0.0.1") -> str:
    query = "?" + urlencode({"task": tid}) if tid else ""
    return f"http://{host}:{port}/{query}"


def _local_hostname() -> str | None:
    """本机的 mDNS 主机名（`<name>.local`），拿不到返回 None。

    2026-11-28 加（用户令「全批」）：地址会漂是 DX 硬伤——IP 换网就变，
    收藏的链接明天可能打不开。`.local` 名字不随网络变，是「地址固定」的正解。

    ⚠️ 与 `_lan_ip` 的注释不冲突：那里拒绝的是「**拿 .local 当唯一对外地址**」
    （同事的机器解析不了 mDNS），这里只是**多印一个**，让用户自己选。
    macOS 用 `scutil --get LocalHostName`；其他平台退回 `socket.gethostname()`。
    """
    try:
        r = subprocess.run(["scutil", "--get", "LocalHostName"],
                           capture_output=True, text=True, timeout=3)
        name = (r.stdout or "").strip()
        if r.returncode == 0 and name:
            return f"{name}.local"
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        name = socket.gethostname().split(".")[0].strip()
        if name and name.lower() not in ("localhost",):
            return f"{name}.local"
    except OSError:
        pass
    return None


def _lan_ip() -> str:
    """本机对外的局域网 IPv4。查法不明说 IP：开一个 UDP「连接」让内核选出口网卡。

    ⛔ 不用 socket.gethostbyname(socket.gethostname())：macOS 上常回 127.0.0.1 或画名（*.local），
    拿到的地址同事根本连不上。UDP connect 不发包，只是让路由表挑一张网卡。
    """
    for probe in ("8.8.8.8", "223.5.5.5", "1.1.1.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(0.4)
                s.connect((probe, 80))
                ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            continue
    return "127.0.0.1"


def _display_host(bind_host: str) -> str:
    """绑在 0.0.0.0 / :: 时，给人看的是局域网地址；绑在具体地址就照抄。"""
    if bind_host in ("0.0.0.0", "::", ""):
        return _lan_ip()
    return bind_host


def _urls(port: int, tid: str | None = None, bind_host: str = "0.0.0.0") -> tuple[str, str]:
    """(对外可分享的地址, 本机地址)。对外那只是给人复制的，本机那只给探活与自检。"""
    lan = _view_url(port, tid, _display_host(bind_host))
    local = _view_url(port, tid, "127.0.0.1")
    return lan, local


def _probe_view(repo: Path, port: int):
    try:
        # 轻量健康面：30 张卡的 /api/state 首次聚合可超过 5 秒，不能拿它当启动闸。
        with urlopen(_view_url(port).rstrip("/") + "/api/health", timeout=2.0) as response:
            data = json.load(response)
        return data if data.get("ok") is True and data.get("repo") == str(repo) else None
    except (OSError, ValueError):
        return None


def _port_listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.15):
            return True
    except OSError:
        return False


# 20 个口。10 个不够：自检／中断的 run 各漏几只就能占满，见 reap_stale_views。
# 2026-11-27 起从 8765 挪到 8870：8765–8784 这一段同时被别的 skill 的自检预览页、
# 以及中断的 run 占用，实测把 8765 起的那只真 GUI 和 8766–8769 的残留夹在一起时，
# 来雪亭的 selftest 会整轮 FAIL（同一份代码清完端口再跑 2/2 绿）。
PORT_RANGE = range(8870, 8890)
# 2026-11-28 加（用户令「全批」）：优先固定口。地址稳定是 DX 硬要求——
# 收藏的链接不该因为「上次的残留还占着 8870」就漂到 8871。
PREFERRED_PORT = 8870
# 2026-12-02 加（教师令「规定尽量固定 IP 和端口，方便固定地址访问」）：
# 固定地址要成立，先得保证**固定口只归正本仓**。实测 8870 被
# /private/var/folders/…/aurora-selftest-…/repo 这种临时仓实例占住，正本反而打不开。
# 于是：仓根落在系统临时目录的一律走 8890 段（自检、回归夹具、临时试玩），
# ⛔ 不许碰 8870——它们是短命页，口不该与「人收藏的地址」争。
SCRATCH_PORT_RANGE = range(8890, 8900)


def _is_scratch_repo(repo) -> bool:
    """仓根在系统临时目录下（自检／回归夹具／临时试玩）。"""
    try:
        root = str(Path(repo).expanduser().resolve())
        tmp = str(Path(tempfile.gettempdir()).resolve())
    except (OSError, ValueError):
        return False
    return root == tmp or root.startswith(tmp + os.sep)


def preferred_port_for(repo, configured=None) -> tuple[int, list[int]]:
    """(首选口, 候选口序)。固定口只给正本仓；临时仓从 8890 起找。"""
    if configured not in (None, ""):
        port = int(configured)
        return port, [port]
    if _is_scratch_repo(repo):
        return SCRATCH_PORT_RANGE[0], list(SCRATCH_PORT_RANGE)
    return PREFERRED_PORT, list(PORT_RANGE)


def _process_snapshot():
    """一次 `ps` 的进程行；不可用返回 None（与旧三态一致，⛔ 不当没在跑）。"""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.splitlines()


def _run_alive(repo, task_id, process_lines=None):
    """这张卡现在有没有 `aurora.py run` 在跑：(alive, why)。

    为什么需要它（2026-11-27 用户令）：「静默」行把 `state in ACTIVE_STATES` 一律读成
    「船在走」，于是**会话暂停在向用户提问**时（进程挂着等 stdin，状态仍是 implementing）
    GUI 照样写「船在走，日志未落盘」——读数件说了与事实相反的话。

    判据只能是**进程存活**，不是日志静默：等用户时进程活着但不吐字，与「慢」在日志上同形；
    而进程没了（run 已退出）就一定没在走。⛔ 不拿「日志多久没动」当唯一凭据。

    只读 `ps`，不探端口、不猜。查不到（ps 不可用）返回 (None, 'ps 不可用')，
    调用方据此**不下结论**（⛔ 不把「查不到」读成「没在跑」）。
    """
    if process_lines is None:
        process_lines = _process_snapshot()
    if process_lines is None:
        return None, "ps 不可用"
    repo_s = str(repo)
    tid = str(task_id)
    for line in process_lines:
        line = line.strip()
        if not line or "aurora_view.py" in line:
            continue
        if "aurora.py" not in line or " run" not in line:
            continue
        # 认卡：命令行里带 --task <id>，或至少带同一个 --repo
        if f"--task {tid}" in line or f"--task={tid}" in line:
            return True, "run 进程在"
        if repo_s and (f"--repo {repo_s}" in line or f"--repo={repo_s}" in line):
            return True, "同仓 run 在"
    return False, "没有 run 进程"


_VIEWER_PYTHON = re.compile(r"[Pp]ython(?:\d+(?:\.\d+)*(?:t?d?|-dbg))?")


def _viewer_raw_path(command):
    fields = command.split(maxsplit=1)
    if fields and fields[0].startswith("/") and any(char in fields[0] for char in "'\"\\"):
        return fields[0]
    return ""


def _viewer_command_tokens(command, count=2):
    argv = shlex.shlex(command, posix=True)
    argv.whitespace_split = True
    argv.commenters = ""
    tokens = []
    try:
        for _ in range(count):
            if _viewer_raw_path(command[argv.instream.tell():]):
                return ("",) * count
            tokens.append(argv.get_token() or "")
    except ValueError:
        return ("",) * count
    return tuple(tokens)


def _view_script_matches(pid, command):
    executable, script = _viewer_command_tokens(command)
    if (_VIEWER_PYTHON.fullmatch(os.path.basename(executable))
            and os.path.basename(script) == "aurora_view.py"):
        return True

    # ps 可能原样输出空格、引号或反斜杠。用同一 PID 的信息确定解释器边界。
    if not command.startswith("/") or not re.search(rf"/{_VIEWER_PYTHON.pattern}\s", command):
        return False
    try:
        if sys.platform == "darwin":
            executable = subprocess.run(
                ["ps", "-ww", "-p", str(pid), "-o", "comm="], capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=5, check=True,
            ).stdout.strip()
        elif sys.platform.startswith("linux"):
            with Path("/proc", str(pid), "cmdline").open("rb") as handle:
                fields = handle.read(8192).split(b"\0", 2)
            if len(fields) != 3:
                return False
            executable, script = map(os.fsdecode, fields[:2])
        else:
            return False
    except (OSError, subprocess.SubprocessError):
        return False

    if (not executable.startswith("/")
            or not _VIEWER_PYTHON.fullmatch(os.path.basename(executable))
            or not command.startswith(executable)
            or not command[len(executable):len(executable) + 1].isspace()):
        return False
    if sys.platform == "darwin":
        script_args = command[len(executable):]
        script = _viewer_raw_path(script_args)
        if not script:
            script, = _viewer_command_tokens(script_args, count=1)
    return os.path.basename(script) == "aurora_view.py"


def _view_pids():
    """本机所有 aurora_view.py 进程：(pid, repo, cmd)。只读 `ps`，不探端口、不猜。

    2026-11-28 修（`--stop` 实测踩到）：旧版只做 `"aurora_view.py" in line` 子串匹配，
    于是 `grep aurora_view.py`、`zsh -c "... aurora_view.py ..."` 这类**命令行里提到它**
    的进程也被当成查看器 ⇒ `--stop` 把自己的 shell 一起杀了（实测 SIGTERM 掉整条命令）。
    只识别 Python 直接运行本脚本。macOS Framework Python 在进程表里的程序名是 `Python`。
    """
    try:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    procs = []
    for line in out.stdout.splitlines():
        line = line.strip()
        if "aurora_view.py" not in line:
            continue
        head, _, cmd = line.partition(" ")
        if not head.isdigit():
            continue
        pid = int(head)
        if not _view_script_matches(pid, cmd):
            continue
        m = re.search(r"--repo\s+(\"[^\"]+\"|'[^']+'|\S+)", cmd)
        procs.append((pid, m.group(1).strip("\"'") if m else None, cmd))
    return procs


def reap_stale_views(keep_repo=None, quiet=True):
    """回收残留查看器：只动「仓已不在磁盘」或「仓在系统临时目录」的。

    ⛔ 收得太狠会打死人正在看的页面：仓仍存在、且不在临时目录的，一律不碰。
    典型残留来自自检与被中断的 run——它们的仓在 /tmp/aurora-selftest-*/ 下，进程却一直挂着占口。
    """
    keep = str(Path(keep_repo).expanduser().resolve()) if keep_repo else None
    tmp_root = str(Path(tempfile.gettempdir()).resolve())
    killed = []
    for pid, repo, cmd in _view_pids():
        if pid == os.getpid() or not repo:
            continue
        exists = Path(repo).exists()
        resolved = str(Path(repo).resolve()) if exists else repo
        if resolved == keep:
            continue
        if exists and not resolved.startswith(tmp_root):
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            killed.append(pid)
        except OSError:
            continue
    if not killed:
        return []
    time.sleep(0.4)
    for pid in killed:
        try:
            os.kill(pid, signal.SIGKILL)  # SIGTERM 没走的补一刀；已退则抛 OSError，忽略
        except OSError:
            pass
    if not quiet:
        print(f"回收残留查看器 {len(killed)} 只（仓已不在或位于临时目录）", file=sys.stderr, flush=True)
    time.sleep(0.15)  # 让内核把口真正放掉，别下一轮又探到
    return killed


def _browser_allowed() -> bool:
    """要不要**自动弹浏览器**（2026-12-03 教师令：只开不关会白烧内存）。

    现场：自指优化任务里引擎自动起页并 `webbrowser.open`，无人监控时会话里也没人看，
    标签页与渲染进程一直挂着。判据只认「有没有人在终端前」：
      `AURORA_VIEW_OPEN=1/0` 显式覆盖；否则**只有 stdin 与 stdout 都是终端才弹**。
    ⛔ 页面本身照旧起（地址照印），只是不替你开窗口——agent 场景下这一步没有任何收益。
    """
    flag = (os.environ.get("AURORA_VIEW_OPEN") or "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    if flag in ("0", "false", "no", "off"):
        return False
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def ensure_view(repo, tid: str | None = None, enabled: bool = True, open_browser: bool = True,
                port: int | None = None, host: str | None = None, stream=None):
    """随 run 起一只读页；复用同仓库实例，失败由调用方降级，绝不阻断裁决。

    2026-11-28 改（用户令「全批」，借 DeskFleet 的 `second-instance → reopen` 判据）：
    **第二次启动不该开新窗口，该聚焦已有的。** 旧版 `webbrowser.open` 是无条件的，
    于是跑十张卡弹十个标签页——实测 8870–8878 全被占满就是这么来的。
    现在只有**新起进程**才弹；复用已有实例只印地址，不弹。

    2026-11-29：服务必须脱离启动器会话。Popen 的 start_new_session + DEVNULL +
    日志重定向是产品边界；调用方退出或工具后台任务到期，只结束启动器，不带走 GUI。
    """
    if not enabled or os.environ.get("AURORA_VIEW", "").strip().lower() in ("0", "false", "off"):
        return None
    repo = Path(repo).expanduser().resolve()
    configured_port = port if port is not None else os.environ.get("AURORA_VIEW_PORT", "").strip()
    requested_port, candidates = preferred_port_for(repo, configured_port)
    bind_host = host or os.environ.get("AURORA_VIEW_HOST", "").strip() or "0.0.0.0"
    if host is None and not os.environ.get("AURORA_VIEW_HOST", "").strip() \
            and _is_scratch_repo(repo):
        # 临时仓的页只给自己看：绑 0.0.0.0 会和一个 *:8890 的实例抢同一个口
        # （实测两者能同时 bind，127.0.0.1 那只悄悄被 0.0.0.0 那只盖住）。
        bind_host = "127.0.0.1"
    port = None
    for candidate in candidates:
        if _probe_view(repo, candidate):
            port = candidate
            break
    # 复用已有实例 ⇒ 不弹浏览器（DeskFleet 的 second-instance → reopen：聚焦，不新开）
    reused = port is not None
    if port is None:
        reap_stale_views(repo, quiet=False)  # 先清残留，再找口：留着它们只会让下一个 run 没页面
        # 固定地址是产品契约：默认只用 8870。同仓实例已在别的口时，上面已复用；
        # 这里若目标口被别仓／别程序占，明确报错，⛔ 不静默漂端口。
        if not _port_listening(requested_port):
            port = requested_port
        else:
            reap_stale_views(repo, quiet=True)
            if not _port_listening(requested_port):
                port = requested_port
            else:
                raise RuntimeError(
                    f"固定 GUI 地址 http://127.0.0.1:{requested_port}/ 已被其他仓库或程序占用；"
                    f"⛔ 不自动换端口。先关闭占用者（aurora_view.py --stop --port {requested_port}），"
                    "或本次显式指定 --port（这会改变地址）")
        digest = hashlib.sha1(str(repo).encode("utf-8")).hexdigest()[:10]
        log_path = Path(tempfile.gettempdir()) / f"aurora-view-{digest}.log"
        with open(log_path, "a", encoding="utf-8") as log:
            proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--repo", str(repo),
                 "--port", str(port), "--host", bind_host],
                cwd=str(repo), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, close_fds=True,
            )
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if _probe_view(repo, port):
                break
            if proc.poll() is not None:
                raise RuntimeError(f"查看器进程退出，详见 {log_path}")
            time.sleep(0.12)
        else:
            raise RuntimeError(f"查看器 15 秒内未就绪，详见 {log_path}")
    # 本机那只给用户自己的浏览器：不依赖局域网地址能否解析，打开必成。
    # 局域网那只印出来供同事／手机复制，绑 0.0.0.0 时才有意义。
    local = _view_url(port, tid)
    lan = _view_url(port, tid, _display_host(bind_host))
    if open_browser and not reused and _browser_allowed():
        try:
            webbrowser.open(local, new=2)
        except Exception:
            pass  # 无浏览器／远程会话：仍把 URL 交给用户，不影响 run。
    elif open_browser and not reused:
        print("（没替你开浏览器窗口：非交互会话；要看就点上面的地址，"
              "AURORA_VIEW_OPEN=1 可强制弹窗）", file=stream or sys.stdout, flush=True)
    print_view_links(port, tid, bind_host=bind_host, reused=reused, stream=stream)
    return local


def print_view_links(port, tid=None, bind_host="0.0.0.0", reused=False, stream=None):
    """每次 run 都输出可点击的本机／局域网地址；每条 URL 独立成行。

    旧版把本机地址塞在「本机也可用 …（说明）」同一行，宿主只认第一只 URL，
    用户看得见却未必点得动。这里把地址与说明彻底分开；`.local` 是可选的固定名，
    不冒充局域网可达性证据（同网段、防火墙与 mDNS 支持仍由用户环境决定）。
    """
    out = stream or sys.stdout
    lan, local = _urls(port, tid, bind_host)
    print("航海日志 GUI（只读，点击打开）", file=out, flush=True)
    print(f"本机：{local}", file=out, flush=True)
    if lan != local:
        print(f"局域网：{lan}", file=out, flush=True)
        print("　同网设备可尝试打开；实际可达性取决于防火墙与网络。", file=out, flush=True)
    mdns = _local_hostname() if lan != local else None
    if mdns:
        print(f"固定名：{_view_url(port, tid, mdns)}", file=out, flush=True)
        print("　换网通常不变；需设备支持 mDNS。", file=out, flush=True)
    print("　同仓复用一页；只想本机可见：AURORA_VIEW_HOST=127.0.0.1", file=out, flush=True)
    if reused:
        print("　已复用现有页面，未新开标签页；检阅后：aurora_view.py --stop --repo <仓>",
              file=out, flush=True)


def stop_views(repo=None, port=None, quiet=False):
    """关掉查看器进程：`--stop` 的实装。

    为什么要有它（2026-11-28 用户令）：
    「我发现你会调用打开很多次天明渡航海日志 gui 来查看和检测，但是从不关闭，
    请你写入机制，要求调用的 agent 在自行打开检阅完 gui 后，需要自己关闭。」

    现场：`reap_stale_views` 只清「仓已不在」或「在临时目录」的——它明确写着
    「仓仍存在、且不在临时目录的，一律不碰」。于是 agent 打开的真实仓页面（如技能库根）
    **永远不清**，一整天下来 8870–8878 全被占满。

    判据：**谁开的谁关**。`--stop` 是给人/agent 用的显式关法，
    ⛔ 不自动关（那会打死用户正在看的页面）——但必须有一条能关的路。

    三种关法：
      --stop                 关掉本仓的所有查看器（按 --repo 认）
      --stop --port 8870     只关这一个口
      --stop --all           关掉本机所有查看器（含别的仓）
    """
    keep_repo = None
    if repo:
        keep_repo = str(Path(repo).expanduser().resolve())
    # ⛔ 排除自身与祖先：`--stop --all` 这条命令行里也含 aurora_view.py，
    # 不排除就会把自己的 shell 一起 SIGTERM（实测踩到两次）。
    self_chain = set()
    pid = os.getpid()
    for _ in range(8):
        self_chain.add(pid)
        try:
            ppid = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)],
                                      capture_output=True, text=True, encoding="utf-8",
                                      errors="replace", timeout=3).stdout.strip() or 0)
        except (OSError, ValueError, subprocess.SubprocessError):
            break
        if ppid <= 1 or ppid in self_chain:
            break
        pid = ppid
    killed = []
    for pid, r, cmd in _view_pids():
        if pid in self_chain:
            continue
        if port is not None:
            m = re.search(r"--port\s+(\d+)", cmd)
            if not m or int(m.group(1)) != port:
                continue
        elif keep_repo is not None:
            if not r:
                continue
            try:
                if str(Path(r).expanduser().resolve()) != keep_repo:
                    continue
            except OSError:
                continue
        try:
            os.kill(pid, signal.SIGTERM)
            killed.append((pid, r))
        except OSError:
            continue
    if killed:
        time.sleep(0.4)
        for pid, _ in killed:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.15)
    if not quiet:
        if killed:
            print(f"已关闭 {len(killed)} 只查看器：" +
                  "、".join(f"pid={p}" for p, _ in killed), file=sys.stderr, flush=True)
        else:
            print("没有匹配的查看器在跑", file=sys.stderr, flush=True)
    return killed


def main():
    ap = argparse.ArgumentParser(description="天明渡 网页航海日志（只读）")
    ap.add_argument("--repo", help="仓库根（含 .aurora）")
    ap.add_argument("--port", type=int, default=None,
                    help="默认固定 8870（临时仓从 8890 起，⛔ 不占固定口）；显式改口需同时接受网页应用地址变化")
    # 默认绑 0.0.0.0：页面是只读的，同事在同一个局域网里能直接看航海日志。
    # 只要本机能看就 --host 127.0.0.1，或设环境变量 AURA_VIEW_HOST=127.0.0.1。
    ap.add_argument("--host", default=os.environ.get("AURORA_VIEW_HOST", "").strip() or "0.0.0.0")
    ap.add_argument("--font", type=Path, default=DEFAULT_FONT)
    ap.add_argument("--floor", type=Path, default=DEFAULT_FLOOR)
    # 2026-11-28 加：显式关闭口。⛔ 不自动关（会打死用户正在看的页面），
    # 但 agent 自己开的必须能自己关——否则 8870–8889 一天就被占满。
    ap.add_argument("--idle-timeout", type=int, default=None,
                    help="空闲多少秒自动关；缺省：临时仓 900、正本仓不限（0＝不限）")
    ap.add_argument("--stop", action="store_true",
                    help="关掉查看器（默认按 --repo 认；配 --port 只关那一个；配 --all 关全部）")
    ap.add_argument("--all", action="store_true", help="配 --stop：关掉本机所有查看器")
    args = ap.parse_args()

    if args.stop:
        repo_arg = None if args.all else (args.repo or os.getcwd())
        port_arg = args.port if args.port else None
        killed = stop_views(repo=repo_arg, port=port_arg)
        return 0

    CFG["repo"] = find_repo(args.repo)
    if args.port is None:
        args.port, _ = preferred_port_for(CFG["repo"], os.environ.get("AURORA_VIEW_PORT", "").strip())
    if _is_scratch_repo(CFG["repo"]) and not os.environ.get("AURORA_VIEW_HOST", "").strip():
        args.host = "127.0.0.1"     # 临时页只给本机，⛔ 不与 *:8890 的实例抢口
    CFG["font"] = args.font.expanduser()
    CFG["floor"] = args.floor.expanduser()
    CFG["favicon"] = DEFAULT_FAVICON
    if not (CFG["repo"] / ".aurora").is_dir():
        print(f"警告：{CFG['repo']} 下没有 .aurora，页面将显示空态。", file=sys.stderr)
    CFG["bind_host"] = args.host
    # 空闲自关：临时仓默认带寿命，正本仓默认不设（人收藏的地址不该自己消失）。
    idle = args.idle_timeout
    if idle is None:
        idle = SCRATCH_IDLE_TIMEOUT if _is_scratch_repo(CFG["repo"]) else 0
    CFG["idle_timeout"] = max(0, int(idle))
    CFG["last_hit"] = time.time()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    lan, local = _urls(args.port, None, args.host)
    print(f"天明渡航海日志 → {lan}")
    print(f"　repo={CFG['repo']}，只读；绑在 {args.host}；端口 {args.port}"
          f"{'（固定口）' if args.port == PREFERRED_PORT else ''}")
    mdns = _local_hostname()
    if mdns and lan != local:
        print(f"　固定名 {_view_url(args.port, None, mdns)}（换网不变，需 mDNS）")
    if lan != local:
        print(f"　本机直达 {local}（只想本机可见：--host 127.0.0.1）")
    else:
        print(f"　警告：拿不到局域网地址，只在本机可见", file=sys.stderr)
    if CFG["idle_timeout"]:
        _t = CFG["idle_timeout"]
        print("　临时页：无人访问 %s后自动关闭（⛔ 不常驻）"
              % (("%d 秒" % _t) if _t < 120 else ("%d 分钟" % (_t // 60))))
    try:
        _watch_idle(srv)
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def _watch_idle(srv):
    """空闲自关的后台线程：到点就 shutdown（⛔ 只对临时仓，正本 0＝不限）。"""
    timeout = int(CFG.get("idle_timeout") or 0)
    if not timeout:
        return None

    def _loop():
        while True:
            time.sleep(min(30, max(5, timeout // 4)))
            idle = time.time() - float(CFG.get("last_hit") or 0)
            if idle >= timeout:
                print(f"　临时页空闲 {int(idle)}s，自动关闭（要看再开：aurora.py view）",
                      file=sys.stderr, flush=True)
                try:
                    srv.shutdown()
                except Exception:  # noqa: BLE001
                    pass
                return

    t = threading.Thread(target=_loop, name="aurora-view-idle", daemon=True)
    t.start()
    return t


if __name__ == "__main__":
    main()