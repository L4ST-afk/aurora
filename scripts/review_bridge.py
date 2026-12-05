#!/usr/bin/env python3
"""评审桥：把 worktree 里的真实证据拼进提示，再点一个**无手的**外部模型判票。

为什么要有它：`review_commands` 里若只写「读 $PWD 下被改的文件…」，纯 API 模型
（HTTP 桥、桌面席直连）根本读不到文件——它只能凭这句话猜，票是空的。
2026-11-26 实测发现 crew.json 里 mate 的命令正犯此病：提示词叫模型去读，
而模型一侧没有文件系统。这个桥把 diff／验收条／回执自己读出来塞进去，
模型只做「判」，不假装「读」。

用法（在卡上）：
    python3 <skill>/scripts/review_bridge.py --provider ide --model qwen4-max \
        --reviewer-id mate-qwen4max

约定：末行必须是 {"reviewer_id": ..., "verdict": "pass|fail|abstain|split", "reason": ...}；
天明渡按末行 JSON 抽票，⛔ 不看退出码。模型没给出合规末行时，本脚本原样打印它的
回答并补一行 abstain——把「没判」与「判过」分开。
"""
from __future__ import annotations

import argparse
import ast
import channels
import email.utils
import hashlib
import json
import os
import re
import subprocess
import time
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Any

import review_policy

MAX_DIFF = 24000
MAX_FILE = 6000
MAX_NEW_FILE = 100000
MAX_REVIEW_DOC = 30000
BRIDGE_SKILL = Path(__file__).resolve().parent.parent.name

# 通道端点不从源码里写死：公开仓里出现厂商域名或内网地址，等于把「用什么通道、
# 走哪家」一起贴出去。端点按「环境变量 > 本机配置 > 空」三级取，空就是没配、
# 调用时报清楚，⛔ 不拿一个默认值冒充「已经可用」。
#   环境变量：AURORA_<CHANNEL>_ENDPOINT（通道名大写）
#   本机配置：~/.aurora/channels.json → {"<channel>": "https://…/v1/chat/completions"}
def _channel_endpoints():
    """通道端点与身份模式：全部来自本机 `~/.aurora/channels.json`，仓里不写厂商与端口。

    端点取值顺序在 `channels.endpoint()` 里：环境变量 `AURORA_<ID>_ENDPOINT` ＞ 本机配置 ＞
    缺省（缺省只给本机回环）。没配就没有端点，调用时明说「没配」，
    ⛔ 拿一个默认值冒充「已经可用」。
    """
    out = {}
    for name in channels.channel_ids():
        mode = str((channels.auth_spec(name) or {}).get("mode") or "none")
        out[name] = (channels.endpoint(name), mode)
    return out


ENDPOINTS = _channel_endpoints()


class _ChannelFailureText(str):
    """保持 ask_* 的字符串返回值兼容，同时携带结构化通道事实。"""

    def __new__(cls, message: str, error: review_policy.ChannelError):
        obj = super().__new__(cls, message)
        obj.channel_error = error
        return obj


def _failure_text(message: str, error: review_policy.ChannelError) -> _ChannelFailureText:
    return _ChannelFailureText(message, error)


def _channel_error_from_why(why: Any) -> review_policy.ChannelError:
    error = getattr(why, "channel_error", None)
    if isinstance(error, review_policy.ChannelError):
        return error
    return review_policy.classify_channel_result({
        "ok": False,
        "status": "reviewer_unavailable",
        "error": str(why or "review channel unavailable"),
    })


def _retry_after_seconds(value: Any, fallback: float) -> float:
    """Retry-After 支持秒数与 HTTP 日期；非法值回落到调用方既有等待。"""
    if value is None:
        return fallback
    text = str(value).strip()
    try:
        return max(0.0, float(text))
    except (TypeError, ValueError):
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if parsed is None:
        return fallback
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds())


def _channel_reason(error: review_policy.ChannelError) -> str:
    if error.code.isdigit():
        return f"通道不可用（HTTP {error.code}）"
    labels = {
        "timeout": "通道超时（timeout）",
        "network": "通道网络失败（network）",
        "permission": "通道权限不足（permission）",
        "command_failed": "通道命令失败（command_failed）",
        "os_error": "通道系统错误（os_error）",
        "reviewer_unavailable": "评审通道不可用（reviewer_unavailable）",
    }
    return labels.get(error.code, f"评审通道不可用（{error.code}）")


def channel_failure_payload(reviewer_id: str, error: review_policy.ChannelError,
                            reason: str = "") -> dict:
    """生成可供 normalize_vote/decide_review 再归一的非实质失败票。"""
    error = review_policy.classify_channel_error(
        error, attempt=error.attempt, handle=error.handle,
    )
    normalized = review_policy.normalize_vote({
        "reviewer_id": reviewer_id,
        "verdict": "abstain",
        "status": "reviewer_unavailable",
        "reason": reason or _channel_reason(error),
        "channel_error": error.to_dict(),
    })
    channel_error = normalized["channel_error"]
    payload = {
        "reviewer_id": reviewer_id,
        "verdict": "abstain",
        "status": "reviewer_unavailable",
        "reason": normalized["reason"],
        "channel": channel_error["code"],
        "channel_error": channel_error,
        "ok": False,
    }
    for key in ("retry_after", "auth_epoch", "root_cause", "attempt", "handle"):
        payload[key] = channel_error[key]
    if channel_error["code"].isdigit():
        payload["http_status"] = int(channel_error["code"])
    return payload


def emit_channel_failure(reviewer_id: str, error: review_policy.ChannelError,
                         reason: str = "") -> int:
    print(json.dumps(channel_failure_payload(reviewer_id, error, reason), ensure_ascii=False))
    return 0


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

    2026-11-27 补第三路（github-l4st-account-refit-p1 八连 abstain 的根因）：
    当卡的 `allowed_paths` 全在 `--repo` **之外**（本卡就是：仓库在 ~/gitty/L4ST-afk，
    主仓在技能库根），评审命令按卡上要求 `cd` 到目标仓再跑 ⇒ `work` 与 `repo` 都指向
    目标仓，上溯五层也到不了主仓 ⇒ 本函数返回 None ⇒ evidence 段整个为空 ⇒
    评审席连判八次「闸门运行证据仍为空」，而 gates.txt 明明在 evidence/ 里。
    修法：加第三路——从 `work` 用 git 反查主工作树（common-dir），再试一次。
    """
    # 卡的 worktree 在 `<主仓>/.aurora/worktrees/<id>`，于是主仓在 work 的「上两三层」。
    # 逐级上溯（限 5 层，⛔ 不扫到根），别写死层数——换布局就失效。
    for start in (work, repo):
        for base in [start, *islice(start.parents, 5)]:
            d = base / ".aurora" / "tasks" / task_id
            if d.is_dir():
                return d
    # 第三路：目标仓与主仓不同源时（allowed_paths 在 --repo 之外），从 git common-dir 反查主仓。
    try:
        root = main_root(work)
    except Exception:  # noqa: BLE001
        root = None
    if root is not None:
        for base in [root, *islice(root.parents, 5)]:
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


def _strip_self_verdict(body: str) -> str:
    """从 result.md 里剔掉「评审自己的结论行」，只留客观事实。

    为什么（2026-11-28 实测，浮龟卡六轮循环）：`result.md` 是引擎写的航次报告，
    里面有 `- Reviews: FAIL` 这一行——它记的是**上一轮评审自己给出的结论**。
    评审席读到它，就判「闸门证据显示 Reviews FAIL，未满足闸全绿」，
    下一轮引擎又把它写成 FAIL，于是**评审拿自己的上一句话当证据**，永远过不了。

    判据：喂给评审的应该是**可独立核的事实**（build/test/goal/changes/改动内容），
    ⛔ 不是「上一轮评审说了什么」。后者是结论，不是证据；循环引用不产生新信息。

    ⛔ 不删 build/test/goal：那三项是闸门真跑的结果，评审该看。
    ⛔ 不删 Blocked/State：那是停因事实，不是评审意见。
    """
    drop_prefixes = ("- Reviews:", "- Escalation:", "- Violations:")
    kept = []
    for line in (body or "").splitlines():
        if any(line.lstrip().startswith(p) for p in drop_prefixes):
            continue
        kept.append(line)
    kept.append("")
    kept.append("> （评审结论行已剔除：上一轮评审自己的 verdict 不是证据，"
                "请按下方 build／test／goal 与改动内容独立判）")
    return "\n".join(kept)


def current_machine_facts(evdir: Path) -> tuple[dict | None, str]:
    draft = evdir / "result.draft.md"
    if not draft.is_file():
        return None, ""
    try:
        body = draft.read_text(encoding="utf-8")
        raw = body.split("<!-- AURORA_MACHINE_FACTS\n", 1)[1].split("\nAURORA_MACHINE_FACTS -->", 1)[0]
        facts = json.loads(raw)
    except (OSError, ValueError, IndexError):
        return None, ""
    expected = None
    run_id = os.environ.get("AURORA_RUN_ID", "")
    if run_id:
        expected = {"task_id": os.environ.get("AURORA_TASK_ID", ""),
                    "run_id": run_id, "episode": os.environ.get("AURORA_EPISODE", ""),
                    "started_at": os.environ.get("AURORA_RUN_STARTED_AT", "")}
    else:
        try:
            record = json.loads((evdir.parent / "task.json").read_text(encoding="utf-8"))
            expected = {"task_id": str(record.get("id") or ""), **(record.get("current_run") or {})}
        except (OSError, ValueError):
            return None, ""
    if not expected or not expected.get("task_id") or not expected.get("run_id") or expected.get("episode") in (None, ""):
        return None, ""
    for field in ("task_id", "run_id", "episode"):
        if str(facts.get(field) or "") != str(expected[field]):
            return None, ""
    if expected.get("started_at") and facts.get("started_at") != expected["started_at"]:
        return None, ""
    header = "## 本轮机器事实（评审前生成）\n```json\n" + json.dumps(
        facts, ensure_ascii=False, sort_keys=True) + "\n```"
    return facts, header


def _timestamp(value: str) -> float | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return None


def current_log_body(path: Path, started_at: str) -> str | None:
    if not started_at:
        return None
    started = _timestamp(started_at)
    if started is None:
        return None
    stat = path.stat()
    if stat.st_mtime < started:
        return None
    body = path.read_text(encoding="utf-8")
    timestamped = [line for line in body.splitlines() if _timestamp(line[:19]) is not None]
    if timestamped:
        current = [line for line in body.splitlines()
                   if _timestamp(line[:19]) is not None and _timestamp(line[:19]) >= started]
        return "\n".join(current) if current else None
    birth = getattr(stat, "st_birthtime", None)
    return body if birth is not None and birth >= started else None


def source_ledger_summary(path: Path) -> str:
    raw = path.read_bytes()
    rows = json.loads(raw)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("来源账不是对象数组")
    required = ("source_id", "path", "name", "read_status", "description", "mechanisms",
                "lustratio", "aurora", "reject")
    missing = []
    exceptions = []
    for row in rows:
        absent = [key for key in required
                  if not (key == "name" and row.get("name_status") == "absent")
                  and not str(row.get(key) or "").strip()]
        if absent:
            missing.append({"source_id": row.get("source_id"), "path": row.get("path"), "missing": absent})
        if (row.get("read_status") != "read_frontmatter_and_body"
                or row.get("name_status") not in ("present", "absent") or absent):
            exceptions.append({"source_id": row.get("source_id"), "path": row.get("path"),
                               "read_status": row.get("read_status"), "name_status": row.get("name_status"),
                               "missing": absent})
    partitions = {}
    for row in rows:
        source_path = str(row.get("path") or "")
        # 分区名从**数据里的路径**现推（`…/<库>/skills/<skill>/…` 的第二段），
        # ⛔ 不把本机库名写进源码：换一台机器、换一个库名，这里照样对。
        _m = re.search(r"/([^/]+)/skills/[^/]+/", source_path)
        partition = _m.group(1) if _m else "other"
        partitions[partition] = partitions.get(partition, 0) + 1
    adopted = {"lustratio": [], "aurora": []}
    for target in adopted:
        for row in rows:
            if re.match(r"^已采纳", str(row.get(target) or "").strip()):
                adopted[target].append(row.get("source_id"))
    paths = [str(row.get("path") or "") for row in rows]
    payload = {
        "file": path.name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
        "rows": len(rows), "partitions": partitions,
        "read_status": {key: sum(row.get("read_status") == key for row in rows)
                        for key in sorted({str(row.get("read_status")) for row in rows})},
        "name_status": {key: sum(row.get("name_status") == key for row in rows)
                        for key in sorted({str(row.get("name_status")) for row in rows})},
        "missing_required_rows": missing, "exceptions": exceptions,
        "duplicate_paths": sorted({p for p in paths if paths.count(p) > 1}),
        "duplicate_source_ids": sorted({str(row.get("source_id")) for row in rows
                                        if sum(str(other.get("source_id")) == str(row.get("source_id"))
                                               for other in rows) > 1}),
        "adopted_source_ids": adopted,
        "scope": "机器从当前来源账全文计算的结构摘要；不是逐行正文，也不独立证明来源文件曾被读取。",
    }
    return "```json\n" + json.dumps(payload, ensure_ascii=False, indent=2) + "\n```"


def attachment_ledger_summary(path: Path) -> str:
    raw = path.read_bytes()
    payload = json.loads(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get("sources"), list):
        raise ValueError("附属入口账不是对象")
    sources = payload["sources"]
    required = ("source_id", "status", "file_count", "bytes", "lines", "dir_counts", "sha256", "exceptions")
    missing = [{"source_id": item.get("source_id"), "missing": [key for key in required if key not in item]}
               for item in sources if any(key not in item for key in required)]
    compact = [{
        "source_id": item.get("source_id"),
        "status": item.get("status"),
        "files": item.get("file_count"),
        "bytes": item.get("bytes"),
        "lines": item.get("lines"),
        "references": (item.get("dir_counts") or {}).get("references"),
        "scripts": (item.get("dir_counts") or {}).get("scripts"),
        "tests": (item.get("dir_counts") or {}).get("tests"),
        "sha256": item.get("sha256"),
        "exceptions": item.get("exceptions") or [],
    } for item in sources]
    nonempty = [{
        "source_id": item.get("source_id"),
        "files": item.get("file_count"),
        "bytes": item.get("bytes"),
        "lines": item.get("lines"),
    } for item in compact if item.get("files")]
    zero_ids = [item.get("source_id") for item in compact if not item.get("files")]
    summary = {
        "file": path.name,
        "bytes": len(raw),
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "source_ledger_sha256": payload.get("source_ledger_sha256"),
        "source_count": payload.get("source_count", len(sources)),
        "file_count": payload.get("file_count"),
        "total_bytes": payload.get("total_bytes"),
        "total_lines": payload.get("total_lines"),
        "scope": payload.get("scope"),
        "status_counts": {key: sum(item.get("status") == key for item in sources)
                          for key in sorted({str(item.get("status")) for item in sources})},
        "zero_attachment_source_count": len(zero_ids),
        "zero_attachment_source_ids": zero_ids,
        "nonempty_sources": nonempty,
        "missing_required_sources": missing,
        "note": "完整逐文件账的机器聚合；非空源列计数，零入口源见 ID 清单。不是附属文件正文，也不独立证明语义判断。",
    }
    return "```json\n" + json.dumps(summary, ensure_ascii=False, separators=(",", ":")) + "\n```"


def is_new_file_diff(diff: str) -> bool:
    return bool(re.search(r"^new file mode\b", diff, re.MULTILINE))


def review_file_text(rel: str, path: Path) -> str:
    if path.name.startswith("source-attachments-") and path.suffix.lower() == ".json":
        return "（附属入口逐文件账的完整逐源汇总，由评审桥读取全文后计算）\n" + attachment_ledger_summary(path)
    if path.name.startswith("source-ledger-") and path.suffix.lower() == ".json":
        return "（来源账结构摘要，由评审桥读取全文后计算）\n" + source_ledger_summary(path)
    if path.name.startswith("source-ledger-") and path.suffix.lower() == ".md":
        return path.read_text(encoding="utf-8")[:2500] + "\n…（逐份字段与状态见同名 JSON 的结构摘要；此处保留总览）"
    if "/internal-reviews/" in rel and path.suffix.lower() == ".md":
        body = path.read_text(encoding="utf-8")
        if len(body) <= MAX_REVIEW_DOC:
            return body
        # 互学账的核心章节与尾部缺口必须同时可见，⛔ 不只留开头。
        markers = ("## 二、", "## 三、", "## 四、", "## 五、", "## 六、", "## 七、")
        positions = [body.find(marker) for marker in markers if body.find(marker) >= 0]
        core_start = min(positions) if positions else 0
        head = body[:2500]
        tail_budget = min(10000, max(3000, MAX_REVIEW_DOC // 3))
        tail = body[-tail_budget:]
        middle_budget = max(0, MAX_REVIEW_DOC - len(head) - len(tail) - 200)
        middle = body[core_start:core_start + middle_budget] if middle_budget > 0 else ""
        return (head + "\n…（互学账中段按章节保留，后接尾部缺口）\n" + middle
                + "\n…（互学账中部省略，以下为验证与剩余缺口尾部）\n" + tail)
    return clip_block(path.read_text(encoding="utf-8"), MAX_NEW_FILE)


def review_reference_excerpt(rel: str, path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    picked = []
    for idx, line in enumerate(lines, 1):
        if re.search(r"selftest|SUMMARY|回归|测试|评审|证据", line, re.IGNORECASE):
            picked.append(f"L{idx}: {line}")
    return "\n".join(picked)[:2500] or "（未命中回归／评审相关现行行）"


def review_path_rank(rel: str) -> int:
    if "/scripts/" in rel:
        return 0
    if "mutual-learning-" in rel:
        return 1
    if "execution-result-" in rel:
        return 2
    if "source-ledger-" in rel or "source-attachments-" in rel:
        return 3
    if rel.endswith("SKILL.md"):
        return 4
    if "/references/" in rel:
        return 5
    return 6


def target_constraint_blocks(work: Path, paths: list[str]) -> list[str]:
    """目标约束文件单独成段，不与长脚本／来源账争同一份预算。

    目标自身读 worktree 正本；其余来源只读。只收本卡实际触及目标的
    SKILL／INTERNAL／AGENTS／README，避免把无关仓库说明塞进评审。
    """
    roots = sorted({str(Path(*Path(rel).parts[:2])) for rel in paths
                    if rel.startswith("skills/") and len(Path(rel).parts) >= 3})
    blocks = []
    for root in roots:
        base = work / root
        for name in ("SKILL.md", "INTERNAL.md", "AGENTS.md", "README.md", "README.en.md"):
            path = base / name
            if not path.is_file():
                continue
            body = path.read_text(encoding="utf-8")
            # README 只取约束相关行；SKILL 保留开头与边界／验收行，避免说明文挤掉互学账。
            limit = 3500 if name.startswith("README") else 8000
            if len(body) > limit:
                lines = body.splitlines()
                picked = lines[:60]
                picked += [line for line in lines[60:]
                           if re.search(r"约束|边界|验收|评审|证据|selftest|⛔|唯一|真源|人工|保护|constraint|acceptance|review|evidence", line, re.I)]
                body = "\n".join(picked)[:limit] + "\n…（目标约束长文节选；完整文件在 worktree）"
            blocks.append(f"### {root}/{name}\n{body}")
    return blocks


def verification_review_block(work: Path, paths: list[str]) -> str:
    """执行汇总只作验证事实摘要，不把上一轮评审结论喂回评审。"""
    for rel in paths:
        if "execution-result-" not in rel or not rel.endswith(".md"):
            continue
        path = work / rel
        if not path.is_file():
            continue
        body = _strip_self_verdict(path.read_text(encoding="utf-8"))
        return f"### {rel}\n{body[:12000]}"
    return ""


def collect_auto_evidence(evdir: Path) -> tuple[str, str]:
    facts, header = current_machine_facts(evdir)
    chunks = [header] if header else []
    excluded = {"result.md", "result.draft.md", "receipt.json", "escalation.json", "votes.json",
                "verdicts.json", "verdict.md", "host-verdict.json", "arrival.md", "feedback.md",
                "ledger.jsonl", "loop.jsonl"}
    handoff = evdir / "implement.done.json"
    if handoff.is_file():
        try:
            chunks.append("### implement.done.json（宿主声明，⛔ 不是机器实跑事实）\n" +
                          handoff.read_text(encoding="utf-8"))
        except OSError:
            pass
    started_at = str((facts or {}).get("started_at") or os.environ.get("AURORA_RUN_STARTED_AT", ""))
    for f in sorted(evdir.glob("*")):
        if not f.is_file() or f.name in excluded:
            continue
        if f.suffix.lower() not in {".txt", ".md", ".json", ".log"} or f.stat().st_size >= 200_000:
            continue
        try:
            body = f.read_text(encoding="utf-8")
        except OSError:
            continue
        if f.suffix.lower() == ".log":
            if facts:
                try:
                    body = current_log_body(f, started_at)
                except OSError:
                    continue
                if body is None:
                    continue
            elif started_at:
                body = "\n".join(line for line in body.splitlines() if line[:19] >= started_at)
                if not body.strip():
                    continue
        if f.name.endswith(("-review.log", "-acceptance_review.log")):
            continue
        chunks.append(f"### {f.name}\n{body}")
    # 2026-12-05 加（评审席实测反哺）：build/test/goal 的实跑日志在 `logs/`，不在
    # `evidence/`——上面那段只扫 evdir，评审席因此连判「没有对应实跑日志」。
    # 现场：mutual-learning-operations-p1-p2 的回执里 test 有 1979 行输出、710 秒耗时，
    # logs/0229-test.log 也在盘上，但评审席读不到，判 fail 说「仅有回执声明」。
    # 判据：把本轮（started_at 之后）最新的 build/test/goal 日志各取一份递给评审席。
    # ⛔ 只递日志原文，不替它下结论；⛔ 不做「日志里有 PASS 就算过」这种推断。
    logs_dir = evdir.parent / "logs"
    if logs_dir.is_dir():
        for kind in ("build", "test", "goal"):
            cands = sorted(logs_dir.glob(f"*-{kind}.log"))
            if not cands:
                continue
            latest = cands[-1]
            try:
                if latest.stat().st_size >= 200_000:
                    continue
                body = latest.read_text(encoding="utf-8")
            except OSError:
                continue
            if started_at:
                body = "\n".join(line for line in body.splitlines() if line[:19] >= started_at)
                if not body.strip():
                    continue
            chunks.append(f"### logs/{latest.name}（本轮 {kind} 实跑日志）\n{body}")
    if not facts:
        ledger = evdir / "ledger.jsonl"
        if ledger.is_file():
            try:
                lines = ledger.read_text(encoding="utf-8").splitlines()
                if started_at:
                    current = []
                    for line in lines:
                        try:
                            row = json.loads(line)
                        except ValueError:
                            continue
                        if str(row.get("at") or row.get("ts") or "") >= started_at:
                            current.append(line)
                    lines = current
                if lines:
                    chunks.append("### ledger.jsonl（当前 run）\n" + "\n".join(lines))
            except OSError:
                pass
    return "\n\n".join(chunks), (json.dumps(facts, sort_keys=True, ensure_ascii=False) if facts else "")


def _parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _run_started_at(task_dir: Path):
    markers = []
    path = task_dir / "loop.jsonl"
    if not path.is_file():
        return None
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("event") not in ("resume_decision", "plan_ready"):
                continue
            at = _parse_time(row.get("ts"))
            if at is not None:
                markers.append(at)
    except OSError:
        return None
    return max(markers) if markers else None


def _current_run(task_dir: Path) -> dict:
    events = []
    events_file = task_dir / "events.jsonl"
    if events_file.is_file():
        try:
            events = [json.loads(line) for line in events_file.read_text(encoding="utf-8").splitlines()
                      if line.strip()]
        except (OSError, ValueError):
            events = []
    marker = _run_started_at(task_dir)
    if marker is not None:
        segment = []
        for event in events:
            at = _parse_time(event.get("t"))
            if at is not None and at >= marker:
                segment.append(event)
    else:
        exits = [i for i, event in enumerate(events) if event.get("kind") == "exit"]
        if events and events[-1].get("kind") == "exit":
            start = exits[-2] + 1 if len(exits) > 1 else 0
        else:
            start = exits[-1] + 1 if exits else 0
        segment = events[start:]
    stage_kinds = {"plan", "impl", "fix", "feedback", "build", "test", "goal"}
    stages = [event for event in segment if event.get("kind") in stage_kinds]
    logs = []
    for event in stages:
        try:
            seq = int(event["seq"])
        except (KeyError, TypeError, ValueError):
            continue
        path = task_dir / "logs" / ("%04d-%s.log" % (seq, event.get("kind")))
        if path.is_file():
            logs.append((event, path))
    started_at = marker or (_parse_time(segment[0].get("t")) if segment else None)
    if started_at is None and logs:
        started_at = datetime.fromtimestamp(min(path.stat().st_mtime for _, path in logs),
                                            timezone.utc)
    result = task_dir / "evidence" / "result.md"
    result_stale = bool(started_at and result.is_file()
                        and result.stat().st_mtime < started_at.timestamp())
    return {"events": segment, "stages": stages, "logs": logs,
            "started_at": started_at, "result_stale": result_stale}


def auto_evidence(task_dir: Path) -> str:
    evdir = task_dir / "evidence"
    if not evdir.is_dir():
        return ""
    current = _current_run(task_dir)
    started_at = current["started_at"]
    chunks = []
    stages = current["stages"]
    if stages:
        summary = ["## 本轮阶段日志（按 run-start／exit 边界取当前 run，不信任 attempt 编号）"]
        for event in stages:
            summary.append("- seq=%s stage=%s exit=%s" %
                           (event.get("seq"), event.get("kind"), event.get("exit")))
        if current["result_stale"]:
            summary.append("- 上一轮 result.md 已排除：mtime 早于本轮首次阶段")
        chunks.append("\n".join(summary))
        priority = {"build": 0, "test": 1, "goal": 2, "impl": 3,
                    "fix": 4, "feedback": 5, "plan": 6}
        for event, path in sorted(current["logs"],
                                  key=lambda item: priority.get(item[0].get("kind"), 9)):
            try:
                body = path.read_text(encoding="utf-8")
            except OSError:
                continue
            limit = 1800 if event.get("kind") in ("impl", "fix") else 5000
            if len(body) > limit:
                head = int(limit * 0.6)
                body = body[:head] + "\n…（中段略）…\n" + body[-(limit - head):]
            chunks.append("### 本轮 %s\n%s" % (path.name, body))

    has_implementer = any(event.get("kind") in ("impl", "fix") for event in stages)
    current_result = ""
    for name in ("result.md", "implement.done.json"):
        path = evdir / name
        if not path.is_file():
            continue
        if name == "result.md" and current["result_stale"]:
            continue
        if (name == "implement.done.json" and started_at and has_implementer
                and path.stat().st_mtime < started_at.timestamp()):
            continue
        try:
            body = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if name == "result.md":
            current_result = _strip_self_verdict(body)
            continue
        chunks.append("### %s\n%s" % (name, body))

    skipped = {"result.md", "ledger.jsonl", "implement.done.json", "verdicts.json",
               "receipt.json", "escalation.json", "votes.json", "verdict.md",
               "host-verdict.json"}
    for path in sorted(evdir.glob("*")):
        if not path.is_file() or path.name in skipped:
            continue
        if path.suffix.lower() not in (".txt", ".md", ".json", ".log"):
            continue
        if path.stat().st_size >= 200_000:
            continue
        if (started_at and path.suffix.lower() in (".txt", ".json", ".log")
                and path.stat().st_mtime < started_at.timestamp()):
            continue
        try:
            chunks.append("### %s\n%s" % (path.name, path.read_text(encoding="utf-8")))
        except OSError:
            pass

    ledger = evdir / "ledger.jsonl"
    if ledger.is_file():
        lines = []
        try:
            for line in ledger.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                stage = str(row.get("stage") or "")
                if stage in ("review", "panel", "acceptance_review"):
                    continue
                at = _parse_time(row.get("at"))
                if started_at and (at is None or at < started_at):
                    continue
                lines.append(line)
        except OSError:
            lines = []
        if lines:
            chunks.append("### ledger.jsonl（本轮客观阶段）\n" + "\n".join(lines))

    evidence = "\n\n".join(chunks)
    seen, uniq = set(), []
    for line in evidence.splitlines():
        if line in seen and line.strip():
            continue
        seen.add(line)
        uniq.append(line)
    keep_words = ('命中', '无解', '误配', '分歧', 'PASS', 'FAIL', 'exit', '族', '式',
                  '↓', '降级', '梁架', '成稿闸', 'manifest', 'versions',
                  'if ', 'return', 'def ', 'class ', '==', 'ref', 'append', 'TXT',
                  '```', '## ', 'seq=', 'stage=')
    slim = [line for line in uniq
            if any(word in line for word in keep_words) or line.lstrip().startswith('{')]
    evidence = ("\n".join(slim) if len(slim) >= 10 else "\n".join(uniq)
                if len(evidence) > 12000 else "\n".join(uniq))
    skip_hand = {"result.md", "verdict.md", "implement.done.json", "verdicts.json",
                 "receipt.json", "escalation.json", "votes.json", "host-verdict.json"}
    hand = []
    if current_result:
        hand.append("### result.md（本轮事实，未经白名单过滤）\n" + current_result)
    for path in sorted(evdir.glob("*.md")):
        if path.name in skip_hand:
            continue
        try:
            hand.append("### %s（原文，未经白名单过滤）\n%s" %
                        (path.name, path.read_text(encoding="utf-8")))
        except OSError:
            pass
    if hand:
        evidence = "\n\n".join(hand) + "\n\n" + evidence
    return evidence


def clip_block(block: str, room: int) -> str:
    if room <= 0:
        return ""
    if len(block) <= room:
        return block
    marker = "\n…（中段省略；保留头尾）…\n"
    if room <= len(marker) + 2:
        return block[:room]
    keep = room - len(marker)
    head = keep // 2
    tail = keep - head
    return block[:head] + marker + (block[-tail:] if tail else "")


def fit_blocks(blocks: list[str], room: int) -> str:
    if not blocks or room <= 0:
        return ""
    full = "\n\n".join(blocks)
    if len(full) <= room:
        return full
    separators = 2 * (len(blocks) - 1)
    if room <= separators:
        return clip_block(full, room)
    available = room - separators
    share = available // len(blocks)
    if share < 1:
        return clip_block(full, room)
    sizes = [share] * len(blocks)
    for index in range(available - share * len(blocks)):
        sizes[index] += 1
    return "\n\n".join(clip_block(block, size) for block, size in zip(blocks, sizes))


def python_change_excerpts(rel: str, text: str, diff: str, max_chars: int = 8000) -> list[str]:
    changed = []
    for match in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff, re.M):
        start = int(match.group(1))
        count = int(match.group(2) or 1)
        changed.append((start, start + max(count, 1) - 1))
    if not changed:
        return []
    lines = text.splitlines()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    blocks = []
    covered = []
    for node in tree.body:
        start = getattr(node, "lineno", 0)
        end = getattr(node, "end_lineno", start)
        if not start:
            continue
        hits = [(lo, hi) for lo, hi in changed if lo <= end and hi >= start]
        if not hits:
            continue
        covered.extend(hits)
        name = getattr(node, "name", "")
        if not name and isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            name = next((target.id for target in targets if isinstance(target, ast.Name)), "")
        label = name or type(node).__name__
        if end - start + 1 <= 120:
            ranges = [(start, end)]
        else:
            ranges = [(max(start, lo - 14), min(end, hi + 14)) for lo, hi in hits[:10]]
        for index, (lo, hi) in enumerate(ranges, 1):
            suffix = "" if len(ranges) == 1 else f"#{index}"
            out = [f"### {rel}（改动函数正文：{label}{suffix}；行号对应当前 worktree）",
                   f"--- L{lo}-L{hi} ---"]
            out.extend(f"{number:6d} {lines[number - 1]}" for number in range(lo, min(hi, len(lines)) + 1))
            blocks.append(clip_block("\n".join(out), max_chars))
    uncovered = [(lo, hi) for lo, hi in changed
                 if not any(lo <= end and hi >= start for start, end in covered)]
    for index, (lo, hi) in enumerate(uncovered, 1):
        lo, hi = max(1, lo - 18), min(len(lines), hi + 18)
        out = [f"### {rel}（改动函数正文：module#{index}；行号对应当前 worktree）",
               f"--- L{lo}-L{hi} ---"]
        out.extend(f"{number:6d} {lines[number - 1]}" for number in range(lo, hi + 1))
        blocks.append(clip_block("\n".join(out), max_chars))
    return blocks


def split_diff_hunks(block: str) -> list[str]:
    lines = block.splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith("@@ ")]
    if not starts:
        return [block]
    header = lines[:starts[0]]
    prefix = header[:1] if header else []
    return ["\n".join((header if index == 0 else prefix) + lines[start:end])
            for index, (start, end) in enumerate(zip(starts, starts[1:] + [len(lines)]))]


def fit_weighted_blocks(blocks: list[str], room: int, minimum: int = 0, front: int = 0) -> str:
    if not blocks or room <= 0:
        return ""
    full = "\n\n".join(blocks)
    if len(full) <= room:
        return full
    separators = 2 * (len(blocks) - 1)
    if room <= separators:
        return clip_block(full, room)
    available = room - separators
    bases = [minimum if index < front else 0 for index in range(len(blocks))]
    if sum(bases) > available:
        bases = [0] * len(blocks)
    sizes = bases[:]
    pool = available - sum(bases)
    remaining = set(range(len(blocks)))
    while remaining:
        weights = {index: max(1, len(blocks[index]) - bases[index]) ** 0.65 for index in remaining}
        total_weight = sum(weights.values())
        quotas = {index: int(pool * weight / total_weight) for index, weight in weights.items()}
        completed = [index for index in remaining
                     if len(blocks[index]) <= bases[index] + quotas[index]]
        if not completed:
            for index, quota in quotas.items():
                sizes[index] = bases[index] + quota
            leftover = pool - sum(quotas.values())
            for index in sorted(remaining, key=lambda item: len(blocks[item]), reverse=True):
                if leftover <= 0:
                    break
                sizes[index] += 1
                leftover -= 1
            break
        for index in completed:
            sizes[index] = len(blocks[index])
            pool -= sizes[index] - bases[index]
            remaining.remove(index)
    return "\n\n".join(clip_block(block, size) for block, size in zip(blocks, sizes))[:room]


def fit_priority_blocks(blocks: list[str], room: int) -> str:
    if not blocks or room <= 0:
        return ""
    full = "\n\n".join(blocks)
    if len(full) <= room:
        return full

    def priority(block: str) -> int:
        title = block.splitlines()[0] if block.splitlines() else ""
        own = f"/{BRIDGE_SKILL}/" in title
        if "（改动函数正文" in title:
            return 0 if own else 2
        if own and ("/scripts/" in title or "/tests/" in title):
            return 1
        if "/scripts/" in title or "/tests/" in title:
            return 3
        if "/internal-reviews/" in title:
            return 4
        if title.endswith("SKILL.md") or "/references/" in title:
            return 5
        if "/fixtures/" in title or "/meta/" in title:
            return 6
        return 5

    groups: dict[int, list[str]] = {}
    for block in blocks:
        groups.setdefault(priority(block), []).append(block)
    weights = {0: 50, 1: 20, 2: 10, 3: 5, 4: 5, 5: 7, 6: 3}
    present = sorted(groups)
    total_weight = sum(weights[rank] for rank in present)
    available = max(0, room - 2 * (len(present) - 1))
    quotas = {rank: available * weights[rank] // total_weight for rank in present}
    for rank in present:
        quotas[rank] += 1
    packed = []
    for rank in present:
        ordered = groups[rank]
        packed.append(fit_weighted_blocks(
            ordered, quotas[rank], 360 if rank == 0 else 0, 24 if rank == 0 else 0))
    return "\n\n".join(filter(None, packed))[:room]


def ledger_ids(lines: list[str]) -> list[str]:
    ids = []
    for line in lines:
        match = re.match(r"^- ([A-Za-z]{0,8}-?\d{3,})｜", line)
        if match and match.group(1) not in ids:
            ids.append(match.group(1))
    return ids


def evidence_coverage(prompt: str, paths: list[str], file_blocks: list[str],
                      ledger_lines: list[str], boundary_text: str = "") -> dict:
    manifest_visible = [path for path in paths if f"- {path}｜" in prompt]
    body_paths = [block.split("\n", 1)[0][4:].split("（", 1)[0] for block in file_blocks
                  if block.startswith("### ")]
    body_visible = [path for path in body_paths
                    if re.search(rf"^### {re.escape(path)}(?:\n|（)", prompt, re.M)]
    expected_ids = ledger_ids(ledger_lines)
    visible_ids = [ident for ident in expected_ids
                   if re.search(rf"^- {re.escape(ident)}｜", prompt, re.M)]
    samples = [paths[index] for index in sorted({0, len(paths) // 2, len(paths) - 1})] if paths else []
    missing_samples = [path for path in samples if f"- {path}｜" not in prompt]
    boundary_visible = not boundary_text or boundary_text in prompt
    return {
        "ok": (len(manifest_visible) == len(paths)
               and len(body_visible) == len(body_paths)
               and len(visible_ids) == len(expected_ids)
               and not missing_samples and boundary_visible),
        "files_total": len(paths),
        "files_visible": len(manifest_visible),
        "bodies_total": len(body_paths),
        "bodies_visible": len(body_visible),
        "sources_total": len(expected_ids),
        "sources_visible": len(visible_ids),
        "missing_files": [path for path in paths if path not in manifest_visible],
        "missing_bodies": [path for path in body_paths if path not in body_visible],
        "missing_sources": [ident for ident in expected_ids if ident not in visible_ids],
        "missing_samples": missing_samples,
        "boundary_visible": boundary_visible,
    }


def ledger_rows(text: str) -> list[str]:
    sections: list[tuple[str, list[str]]] = []
    current_id, current_lines = "", []
    for line in text.splitlines():
        if line.startswith(("## ", "### ")):
            if current_id:
                sections.append((current_id, current_lines))
            heading = line.lstrip("#").strip()
            candidate = heading.split()[0].strip("：:·.-") if heading else ""
            current_id = candidate if re.fullmatch(r"[A-Za-z]{0,8}-?\d{3,}", candidate) else ""
            current_lines = []
        elif current_id:
            current_lines.append(line)
    if current_id:
        sections.append((current_id, current_lines))
    rows = []
    for ident, lines in sections:
        fields = [line[2:].strip() for line in lines if line.startswith("- ") and ("：" in line or ": " in line)]
        path = next((field.split("：", 1)[-1].split(": ", 1)[-1].strip()
                     for field in fields if "绝对路径" in field or field.lower().startswith("path")), "")
        rows.append(f"- {ident}｜{len(fields)}字段｜{path or '未标路径'}")
    return rows if len(rows) >= 10 else []


def file_evidence(paths: list[str], top: Path, work: Path) -> tuple[list[str], list[str], list[str]]:
    blocks, manifest, indexes = [], [], []
    for rel in paths:
        f = top / rel
        if not f.is_file():
            f = work / rel
        if not f.is_file():
            manifest.append(f"- {rel}｜缺失或非普通文件")
            continue
        try:
            raw = f.read_bytes()
            text = raw.decode("utf-8", errors="replace")
        except OSError as exc:
            manifest.append(f"- {rel}｜读取失败：{type(exc).__name__}")
            continue
        headings = [line.strip()[:120] for line in text.splitlines() if line.lstrip().startswith("#")]
        outline = " / ".join(headings[:8]) + (" / …" if len(headings) > 8 else "")
        digest = hashlib.sha256(raw).hexdigest()[:16]
        manifest.append(
            f"- {rel}｜{len(raw)}B｜{len(text.splitlines())}行｜sha256:{digest}"
            + (f"｜标题:{outline}" if outline else "")
        )
        if not rel.endswith((".pptx", ".png", ".jpg", ".jpeg", ".woff2", ".woff")):
            blocks.append(f"### {rel}\n{text}")
            rows = ledger_rows(text)
            if rows:
                indexes.append(f"### {rel}｜{len(rows)} 条")
                indexes.extend(rows)
    return blocks, manifest, indexes


def review_run_boundary(repo: Path, work: Path, task_id: str, top: Path,
                        manifest: list[str]) -> dict:
    td = task_dir(repo, work, task_id) if task_id else None
    current = _current_run(td) if td else {"started_at": None, "events": []}
    started_at = current.get("started_at")
    events = current.get("events") or []
    marker = os.environ.get("AURORA_RUN_ID", "").strip()
    if not marker and started_at:
        marker = started_at.isoformat()
    if not marker and events:
        last = events[-1]
        marker = f"seq={last.get('seq')}@{last.get('t')}"
    if not marker:
        marker = f"adhoc:{task_id or 'no-task'}"
    head = run(["git", "-C", str(top), "rev-parse", "HEAD"], work).strip()
    diff = run(["git", "-C", str(top), "diff", "HEAD"], work)
    digest = hashlib.sha256()
    digest.update(head.encode("utf-8", "ignore"))
    digest.update((diff or "").encode("utf-8", "ignore"))
    digest.update("\n".join(manifest).encode("utf-8", "ignore"))
    fingerprint = "sha256:" + digest.hexdigest()[:32]
    receipt_fp = ""
    receipt_state = "未找到本轮回执"
    artifacts, historical = [], []
    if td:
        receipt_path = td / "evidence" / "receipt.json"
        if receipt_path.is_file():
            try:
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                receipt_fp = str(receipt.get("fingerprint") or "")
                stale = bool(started_at and receipt_path.stat().st_mtime < started_at.timestamp())
                receipt_state = "历史回执（仅身份参考）" if stale else "本轮回执"
            except (OSError, ValueError):
                receipt_state = "回执不可读"
        evdir = td / "evidence"
        if evdir.is_dir():
            for path in sorted(evdir.iterdir()):
                if not path.is_file():
                    continue
                try:
                    stale = bool(started_at and path.stat().st_mtime < started_at.timestamp())
                    size = path.stat().st_size
                except OSError:
                    stale, size = True, 0
                row = f"{path.name}（{size}B）"
                (historical if stale else artifacts).append(row)
    return {
        "run_id": marker,
        "started_at": started_at.isoformat() if started_at else "未标记",
        "evidence_fingerprint": fingerprint,
        "receipt_fingerprint": receipt_fp or "未记",
        "receipt_state": receipt_state,
        "artifacts": artifacts,
        "historical": historical,
    }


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
        out = run(["git", "-C", str(git_root(work)), "diff", "--name-only", "-z", f"{ref}^", ref], work)
        return [x for x in out.split("\0") if x.strip()]
    out = run(["git", "-C", str(git_root(work)), "status", "--porcelain", "-z",
               "--untracked-files=all"], work)
    paths = []
    fields = out.split("\0")
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if len(entry) > 3:
            paths.append(entry[3:])
            if entry[:2] in {"R ", "C ", " R", " C"} and index < len(fields):
                index += 1
    return paths


def auth_headers(auth: str) -> dict:
    """按通道的身份模式取头。⛔ 取不到就空手发出去＝拿 401 当「模型判不了」，那是骗自己。

    模式与取值全在本机配置：`bearer_file` 读文件（可带 `path` 逐层取字段）、
    `key` 读环境变量或密钥库。文件路径、变量名都在 `~/.aurora/channels.json` 里。

    2026-12-02 修（二副改 loomy GLM 时实测）：`ENDPOINTS` 存的是 **mode 字符串**
    （`"bearer_file"`／`"key"`／`"none"`），而 `auth_spec()` 要的是**通道名**（`gui`／`gui2`）。
    旧版把 mode 当通道名传进去，`auth_spec("bearer_file")` 查不到 ⇒ 回 `{'mode':'none'}`
    ⇒ 空手发请求 ⇒ 网关回空 body、`model: ""`，桥却当成「模型没说话」。
    现在两种入参都认：先当通道名查，查不到再看它本身是不是一个 mode 字符串。
    """
    if not auth or auth == "none":
        return {}
    spec = channels.auth_spec(auth)
    if str(spec.get("mode") or "none") == "none" and auth in {"bearer_file", "key"}:
        # 传进来的是 mode 字符串：找第一个用这个 mode 的通道，拿它的完整规格。
        for cid in channels.channel_ids():
            cand = channels.auth_spec(cid)
            if str(cand.get("mode") or "none") == auth:
                spec = cand
                break
    value = channels.read_secret(spec)
    return {"Authorization": "Bearer " + value} if value else {}


def parse_verdict(content, reviewer_id):
    """从模型原话里取票：容忍 ``` 包裹、容忍 JSON 前后夹散文。⛔ 不要求「最后一行」。

    2026-11-27 实测（lescio-pyramid-p2 大副席）：原文末尾停在「3. ✓ CSS」——**输出被
    截断**，压根没有末行可读，桥却报「模型未给出合规末行」，把一个额度问题记成态度问题。
    所以取票改成两把尺：先扫所有 `{…}` 片段（raw_decode 逐个试），再回落到末行。
    """
    if not content:
        return None
    text = str(content)
    dec = json.JSONDecoder()
    i, found = 0, None
    while True:
        i = text.find("{", i)
        if i < 0:
            break
        try:
            obj, _end = dec.raw_decode(text[i:])
        except Exception:  # noqa: BLE001
            obj = None
        if isinstance(obj, dict) and obj.get("verdict") in ("pass", "fail", "abstain", "split"):
            found = obj  # 取**最后**一个合法院式：前面的多是引用格式样例
        i += 1
    if found is None:
        return None
    found.setdefault("reviewer_id", reviewer_id)
    return found


def truncated(content) -> bool:
    """判断这段回话是不是被切了：末尾不在句读／括号上，且不含任何合法院式。"""
    tail = str(content or "").rstrip()[-1:]
    return tail not in ("。", "！", "？", ".", "!", "?", "}", "`", "）", ")")


def ask_snapshot(model, prompt, timeout):
    """快照型执行器：CLI 传提示，取信封里的正文。返回 (content, 说明)。

    可执行文件名形状表里取（`kind = json_snapshot`），⛔ 仓里不写具体是谁。
    """
    exe = channels.exe_of_kind("json_snapshot")
    if not exe:
        return "", "没配快照型执行器：请在 ~/.aurora/channels.json 的 harnesses 里写一条 json_snapshot"
    cmd = [exe, "run", prompt, "--model", model, "--json"]
    last_error = None
    for attempt in range(2):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
            raw = r.stdout.strip()
            try:
                obj = json.loads(raw)
            except Exception:  # noqa: BLE001
                obj = {}
            if obj.get("ok") is False or str(obj.get("status")).lower() == "failed":
                result_obj = obj
                if re.search(r"busy|wait a moment", str(obj.get("error") or ""), re.I):
                    result_obj = dict(obj, error="model is busy")
                last_error = review_policy.classify_channel_result(
                    result_obj, attempt=attempt, root_cause="snapshot_command_failure",
                    handle=getattr(r, "handle", None),
                )
                if last_error.retryable and attempt == 0:
                    delay = _retry_after_seconds(last_error.retry_after, 45)
                    print(f"评审桥等待：快照通道临时失败，{delay:g}s 后重试（第 1 次）")
                    time.sleep(delay)
                    continue
                return "", _failure_text(
                    f"快照通道不可用（{last_error.code}）", last_error,
                )
            if r.returncode != 0 and not obj:
                last_error = review_policy.classify_channel_result(
                    {"ok": False, "exit": r.returncode, "output": raw or r.stderr},
                    attempt=attempt, root_cause="snapshot_command_failure",
                    handle=getattr(r, "handle", None),
                )
                return "", _failure_text(
                    f"快照通道不可用（{last_error.code}）", last_error,
                )
            content = (obj.get("assistantText") or obj.get("text") or obj.get("content")
                       or obj.get("output") or raw)
            return (content if isinstance(content, str) else json.dumps(content)), ""
        except Exception as exc:  # noqa: BLE001
            last_error = review_policy.classify_channel_error(
                exc, attempt=attempt, root_cause=type(exc).__name__,
                handle=getattr(exc, "handle", None),
            )
            print(f"评审桥起不来：{last_error.code}")
            return "", _failure_text(
                f"快照通道不可用（{last_error.code}）", last_error,
            )
    if last_error is None:
        last_error = review_policy.ChannelError(
            "reviewer_unavailable", retryable=False, owner="channel",
            root_cause="snapshot_unavailable", attempt=1,
        )
    return "", _failure_text(f"快照通道不可用（{last_error.code}）", last_error)


def ask_http(provider, model, prompt, timeout, max_tokens=9000):
    """HTTP 通道（ide/gui）：返回 (content, finish_reason, 说明)。

    max_tokens 从 6000 提到 9000：2026-11-27 实测 qwen3.8-flash 的正文被切在半句上，
    body 额度一半花在 reasoning_content——切了就被桥记成「末行不合规」。
    """
    url, auth = ENDPOINTS[provider]
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": max_tokens}).encode()
    headers = {"Content-Type": "application/json"}
    try:
        headers.update(auth_headers(auth))
    except (SystemExit, Exception) as exc:  # noqa: BLE001
        # 凭据缺失/不可读是宿主所有权事实；不回显异常正文，避免泄露密钥或配置内容。
        error = review_policy.classify_channel_error(
            PermissionError("credentials_unavailable"),
            root_cause=f"credentials_{type(exc).__name__}",
        )
        return "", "", _failure_text(f"通道不可用（{error.code}）", error)
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=body, headers=headers)
            data = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            finish = str(choice.get("finish_reason") or "")
            content = (msg.get("content") or msg.get("reasoning_content") or "").strip()
            return content, finish, ""
        except urllib.error.HTTPError as exc:
            error = review_policy.classify_channel_error(
                exc, attempt=attempt, root_cause=f"http_{exc.code}",
                handle=getattr(exc, "handle", None),
            )
            # 429 保留既有三次调用上限；其余临时 HTTP 故障只重试一次。
            can_retry = (error.code == "429" and attempt < 2) or (
                error.code != "429" and attempt == 0
            )
            if error.retryable and can_retry:
                delay = _retry_after_seconds(error.retry_after, 30 * (attempt + 1))
                print(f"评审桥等待：HTTP {exc.code}，{delay:g}s 后重试（第 {attempt + 1} 次）")
                time.sleep(delay)
                continue
            print(f"评审桥起不来：HTTPError: HTTP Error {exc.code}")
            return "", "", _failure_text(f"通道不可用（HTTP {exc.code}）", error)
        except Exception as exc:  # noqa: BLE001
            error = review_policy.classify_channel_error(
                exc, attempt=attempt, root_cause=type(exc).__name__,
                handle=getattr(exc, "handle", None),
            )
            print(f"评审桥起不来：{error.code}")
            return "", "", _failure_text(f"通道不可用（{error.code}）", error)
    return "", "", "通道不可用"


def _cli_conf() -> dict:
    """CLI 席的解释器／入口／模型前缀／relay：全部读本机配置，仓里不写绝对值。"""
    return channels.cli_spec()


def cli_model_id(model: str) -> str:
    """`<模型>` → `custom_provider:provider-255348/<模型>`。

    已经带 provider 前缀（含 `/`）的原样用：换桥／换 provider id 时不用改本文件。
    """
    m = (model or "").strip()
    if "/" in m:
        return m
    prefix = str(_cli_conf().get("model_prefix") or "")
    return f"{prefix}/{m}" if prefix else m


def cli_bare_model(model: str) -> str:
    """`custom_provider:provider-255348/<模型>` → `<模型>`（直发 relay 只用裸名）。"""
    return (cli_model_id(model).split("/")[-1] or "")


def ask_cli(model, prompt, timeout):
    """cli 席：**先直发 relay，CLI 只做长提示之外的兜底**。返回 (content, why, seen)。

    1.30.41 现场账（2026-11-27，同一台机、同一条 :8994 桥）：

      · `cli exec` 短提示（<30 字）→ 15s 内回话，能用；
      · `cli exec` 长提示（8k/26k 字符）→ 60s 后必撞
        `BYOK provider … upstream error: 502 中转连不上 agent.vendor.io` 或
        `The run failed: BYOK provider custom_provider:provider-255348`，重试三次也回不来；
      · 同一段 36k 字符提示**直发 relay 的 /messages** → **4.6s** 回话、`model` 字段带
        `<模型>`、usage 正常。

    结论：坏的从来不是桥和额度，是 cli 自己那层 BYOK 包装对长 payload 不成立。
    评审提示 12k 级是常态 ⇒ 默认走 relay（Anthropic Messages 形状），
    只有 relay 连不上、且提示够短（≤4000 字符）时才退回 CLI——
    ⛔ 长提示退回 CLI 等于明知会 502 还硬等，白白烧掉评审时间。
    """
    bare = cli_bare_model(model)
    # 完整证据会触发自适应思考：固定 16000 thinking budget，给最终票面留出输出空间；
    # 该模型拒绝 thinking.type=disabled（400），只能限制预算不能关闭。
    body = json.dumps({"model": bare, "max_tokens": 32000,
                       "thinking": {"type": "enabled", "budget_tokens": 16000},
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(
        _cli_conf().get("relay") or "", data=body,
        headers={"Content-Type": "application/json",
                 "x-api-key": str(_cli_conf().get("app_key") or ""),
                 "anthropic-version": "2023-06-01"})
    why = ""
    last_error = None
    retry_used = False
    for attempt in range(2):
        try:
            d = json.loads(urllib.request.urlopen(req, timeout=max(60, int(timeout))).read())
            if not isinstance(d, dict):
                raise TypeError("relay response is not an object")
        except Exception as exc:  # noqa: BLE001
            last_error = review_policy.classify_channel_error(
                exc, attempt=attempt, root_cause=type(exc).__name__,
                handle=getattr(exc, "handle", None),
            )
            why = f"relay 直发不成立（{last_error.code}）"
        else:
            blocks = d.get("content") or []
            text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict)).strip()
            seen = str(d.get("model") or "")
            if text:
                return text, "", seen
            last_error = review_policy.classify_channel_result(
                {"ok": False, "status": "reviewer_unavailable",
                 "reason": f"relay empty: stop_reason={d.get('stop_reason')}"},
                attempt=attempt, root_cause="cli_empty_response",
            )
            why = f"relay 回空（stop_reason={d.get('stop_reason')}）"
        if attempt == 0 and last_error.retryable:
            delay = _retry_after_seconds(last_error.retry_after, 10)
            print(f"评审桥等待：cli 第 1 次没成（{last_error.code}），{delay:g}s 后重试")
            time.sleep(delay)
            retry_used = True
            continue
        break
    if (len(prompt) <= 4000 and not retry_used and last_error is not None
            and last_error.code not in {"401", "403", "permission"}):
        print("评审桥改用 cli CLI 兜底（提示短，CLI 能吞）")
        env = dict(os.environ)
        env.setdefault(str(_cli_conf().get("app_key_env") or "APP_KEY"), str(_cli_conf().get("app_key") or ""))
        cmd = [str(_cli_conf().get("node") or ""), str(_cli_conf().get("script") or ""), "exec", "--cwd", os.getcwd(),
               "--prompt-mode", "work", "--model", cli_model_id(model), prompt]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=max(60, int(timeout)), env=env,
                                  stdin=subprocess.DEVNULL)
        except Exception as exc:  # noqa: BLE001
            error = review_policy.classify_channel_error(
                exc, attempt=1, root_cause=type(exc).__name__,
                handle=getattr(exc, "handle", None),
            )
            return "", _failure_text(f"{why}；CLI 也起不来（{error.code}）", error), ""
        out = (proc.stdout or "").strip()
        if proc.returncode == 0 and out:
            return out, "", ""   # CLI 的 stdout 不带 model ⇒ 落档留空（§2.384）
        tail = (proc.stderr or "").strip().splitlines()
        error = review_policy.classify_channel_result(
            {"ok": False, "exit": proc.returncode, "output": out or (tail[-1] if tail else "")},
            attempt=1, root_cause="cli_cli_failure",
            handle=getattr(proc, "handle", None),
        )
        return "", _failure_text(f"{why}；CLI 失败（{error.code}）", error), ""
    if last_error is None:
        last_error = review_policy.ChannelError(
            "reviewer_unavailable", retryable=False, owner="channel",
            root_cause="cli_unavailable", attempt=1,
        )
    return "", _failure_text(why or f"cli 通道不可用（{last_error.code}）", last_error), ""


REPAIR_PROMPT = ('你上一轮的回答没有给出可解析的票（多半是被截断了）。'
                 '现在**只回一行 JSON**，不要任何解释、不要代码块、不要前后缀：\n'
                 '{"reviewer_id":"%s","verdict":"pass|fail|abstain|split","reason":"≤80字"}\n'
                 '判据仍是你上一轮看到的那些条款与证据；拿不准就 abstain。')


def repair_prompt(reviewer_id, draft):
    """重问时把上一轮原话的**尾巴**带回给它（2026-11-27）。

    ⛔ 只发 REPAIR_PROMPT 等于让模型凭一句话空口落票——它已经看不到条款和证据，
    只能猜一个 pass/fail，等于用一张猜出来的票替掉一张 abstain。
    尾巴带上结论段（截断时正文尾部往往正是它在写结论的地方），它据自己的话落票。
    """
    text = REPAIR_PROMPT % reviewer_id
    tail = (draft or "").strip()
    if tail:
        text += ("\n\n（下面是你上一轮原话的末尾，据此落票；不要重评、不要补充分析）\n"
                 + tail[-1500:])
    return text


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        _self_test()
        return 0
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider",
                    choices=channels.channel_ids() + ["snapshot"],
                    default=(channels.channel_ids() or ["ide"])[0])
    ap.add_argument("--model", default="qwen4-max")
    ap.add_argument("--reviewer-id", default="bridge")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--evidence", help="运行证据文件（闸门实跑输出）；不给我就只能看代码")
    ap.add_argument("--ref", default="", help="已 commit 的卡用：评这个提交相对父提交（如 e3f844e2）")
    ap.add_argument("--dry-prompt", action="store_true",
                    help="只拼证据包、打印覆盖自检并把 prompt 落 /tmp：不发请求（调预算用）")
    ap.add_argument("--probe", action="store_true",
                    help="只核通道与模型落档：发一句最小问，打印 __AUR_LANDING__ 后退出（选角探活用）")
    args = ap.parse_args()

    if args.probe:
        if args.provider == "cli":
            content, why, seen = ask_cli(args.model, "只回两个字：在听",
                                           min(args.timeout, 180))
            landing = {"provider": "cli", "model": seen or "", "requested": args.model,
                       "ok": bool(content), "why": why, "echo": (content or "")[:40]}
            if not content:
                landing["channel_error"] = _channel_error_from_why(why).to_dict()
            print("__AUR_LANDING__" + json.dumps(landing, ensure_ascii=False))
            return 0
        if args.provider == "snapshot":
            content, why = ask_snapshot(args.model, "只回两个字：在听", args.timeout)
            landing = {"provider": "snapshot", "model": args.model, "ok": bool(content),
                       "why": why, "echo": (content or "")[:40]}
            if not content:
                landing["channel_error"] = _channel_error_from_why(why).to_dict()
            print("__AUR_LANDING__" + json.dumps(landing, ensure_ascii=False))
            return 0
        import urllib.request as _u
        url0, auth0 = ENDPOINTS[args.provider]
        body0 = json.dumps({"model": args.model,
                            "messages": [{"role": "user", "content": "只回两个字：在听"}],
                            "max_tokens": 300}).encode()
        headers0 = {"Content-Type": "application/json"}
        try:
            headers0.update(auth_headers(auth0))
            req0 = _u.Request(url0, data=body0, headers=headers0)
            d0 = json.loads(_u.urlopen(req0, timeout=args.timeout).read())
        except (SystemExit, Exception) as exc:  # noqa: BLE001
            if isinstance(exc, SystemExit):
                error = review_policy.classify_channel_error(
                    PermissionError("credentials_unavailable"),
                    root_cause="credentials_SystemExit",
                )
            else:
                error = review_policy.classify_channel_error(
                    exc, root_cause=type(exc).__name__, handle=getattr(exc, "handle", None),
                )
            print(f"probe 起不来：{error.code}")
            print(json.dumps({"ok": False, "channel_error": error.to_dict()}, ensure_ascii=False))
            return 0
        reported = str(d0.get("model") or "")
        print("__AUR_LANDING__" + json.dumps({"provider": args.provider, "model": reported},
                                            ensure_ascii=False))
        return 0

    work = Path(os.getcwd())
    task_id = os.environ.get("AURORA_TASK_ID", "")
    repo = Path(os.environ.get("AURORA_REPO", str(work)))
    top = git_root(work)
    if not args.ref:
        dirty = run(["git", "-C", str(top), "status", "--porcelain"], work).strip()
        if not dirty:
            args.ref = "HEAD"
            print("评审桥：worktree 干净（改动已提交），改按 HEAD 相对父提交评；"
                  "要评别的提交请显式给 --ref <sha>")
    paths = changed_paths(work, args.ref)
    paths.sort(key=review_path_rank)

    diff_parts = []
    new_paths = set()
    for rel in paths:
        base = f"{args.ref}^ {args.ref}" if args.ref else "HEAD"
        diff_result = subprocess.run(
            ["git", "-C", str(top), "diff", *base.split(),
             "--unified=32" if args.provider == "cli" else "--unified=3", "--", rel],
            cwd=str(work), capture_output=True, text=True, timeout=60)
        d = diff_result.stdout.strip() if diff_result.returncode == 0 else ""
        if d and not is_new_file_diff(d):
            if args.provider == "cli" and rel.endswith(".py"):
                source = top / rel
                if not source.is_file():
                    source = work / rel
                if source.is_file():
                    try:
                        excerpts = python_change_excerpts(
                            rel, source.read_text(encoding="utf-8", errors="replace"), d)
                    except OSError:
                        excerpts = []
                    diff_parts.extend(excerpts)
            diff_parts.append(clip_block(d, MAX_NEW_FILE))
        elif (top / rel).is_file() or (work / rel).is_file():
            new_paths.add(rel)
            diff_parts.append(f"（新增文件（未跟踪）：{rel} —— 全文见下方「文件正文」）")
    diff_blocks = diff_parts

    files_block = []
    ledger_blocks = []
    seen_ledger_hashes = set()
    for rel in paths:
        f = top / rel
        if not f.is_file():
            f = work / rel
        # .jsonl 逐条账（一份 300 KB / 289 行）不进正文：它的「编号／路径／字段数」
        # 已由 ledger_block 全量索引，正文本就是机器账不是人读件（VA 实测：两份 jsonl
        # 直接把 快照通道 26k 预算吃到只剩 0 正文）。
        if not f.is_file() or rel.endswith((".pptx", ".png", ".jpg", ".jpeg", ".woff2", ".woff", ".jsonl")):
            continue
        if args.provider == "cli" and f.name in {"selftest.py", "selftest_view.py"}:
            continue
        if rel not in new_paths and "/internal-reviews/" not in rel:
            if "/references/" in rel and rel.endswith(".md"):
                files_block.append(f"### {rel}（回归／评审相关现行行）\n{review_reference_excerpt(rel, f)}")
            continue
        if (Path(rel).name in {"SKILL.md", "INTERNAL.md", "AGENTS.md", "README.md", "README.en.md"}
                or "execution-result-" in rel):
            continue
        try:
            if f.name.startswith(("source-ledger-", "source-attachments-")):
                digest = hashlib.sha256(f.read_bytes()).hexdigest()
                if digest in seen_ledger_hashes:
                    continue
                seen_ledger_hashes.add(digest)
                ledger_blocks.append(f"### {rel}\n{review_file_text(rel, f)}")
            else:
                files_block.append(f"### {rel}\n{review_file_text(rel, f)}")
        except Exception:  # noqa: BLE001
            pass
    files_block = ledger_blocks + files_block

    _all_blocks, manifest_block, ledger_block = file_evidence(paths, top, work)
    evidence_root = top if (top / "skills").is_dir() else work
    constraint_blocks = target_constraint_blocks(evidence_root, paths)
    verification_block = verification_review_block(evidence_root, paths)
    boundary = review_run_boundary(repo, work, task_id, top, manifest_block)
    boundary_text = "\n".join([
        "## 本轮运行边界（先定身份，再谈阶段）",
        f"- run_id：{boundary['run_id']}",
        f"- 阶段：{os.environ.get('AURORA_STAGE', '未标记').strip() or '未标记'}",
        f"- 起始时间：{boundary['started_at']}",
        f"- 评审证据指纹：{boundary['evidence_fingerprint']}",
        f"- 回执：{boundary['receipt_state']}；回执指纹 {boundary['receipt_fingerprint']}",
        "- 当轮产物清单：" + ("、".join(boundary["artifacts"]) or "无"),
        "- 历史参考（不得当本轮事实）：" + ("、".join(boundary["historical"]) or "无"),
        "引用闸门数字或结论必须绑定本轮 run_id 与当轮产物；旧轮报告只作历史参考。",
    ])

    accept = acceptance_of(repo, task_id, work) if task_id else []
    evidence = ""
    if args.evidence == "auto":
        td = task_dir(repo, work, task_id) if task_id else None
        evdir = (td / "evidence") if td else None
        if evdir and evdir.is_dir():
            evidence, _facts = collect_auto_evidence(evdir)
    elif args.evidence and os.path.isfile(args.evidence):
        with open(args.evidence, encoding="utf-8") as fh:
            evidence = fh.read()[:MAX_DIFF]
    if args.provider == "cli":
        final_line = (f'只输出一行 JSON（⛔ 不要添加任何其他文字）：'
                      f'{{"reviewer_id":"{args.reviewer_id}",'
                      '"verdict":"pass|fail|abstain|split","reason":"≤80字"}')
    else:
        final_line = (f'最后一行只输出 JSON（⛔ 不要在它之后再加任何字；前面可以写判断理由）：'
                      f'{{"reviewer_id":"{args.reviewer_id}",'
                      '"verdict":"pass|fail|abstain|split","reason":"≤80字"}')

    def compose(budget: int) -> str:
        head = [
            f"你是评审席 {args.reviewer_id}（无通过权）。任务卡：{task_id}。",
            "下面是本地脚本读给你的**真实证据**（diff 与文件正文已在下面，你无需也无法读盘）。",
            "逐条判验收是否成立；证据不足就判 abstain，⛔ 不要凭印象给 pass。",
            "标注『截断』的正文不是全文；来源账结构摘要也不是逐行原文，⛔ 不得声称已逐行核验。",
            "附属入口账给出逐源文件数、字节、行数与汇总哈希；它是机器续读账，不冒充附属文件正文或语义判断。",
            "新增脚本全文在「文件正文」；最终 result.md 是评审后产物，本轮以评审前机器事实、日志与 result.draft 为依据，⛔ 不得因缺最终 result.md 判 abstain。",
        ]
        if args.provider == "cli":
            head.extend([
                "本次只做验收否决检查，不做开放式代码审查：核对机器事实、日志、目标改动与互学账是否支持验收条款，是否存在明确的一票否决违规，关键证据是否缺失。",
                "判定规则：证据支持全部条款且无明确违规＝pass；发现明确违规＝fail；关键证据缺失＝abstain。不要逐行复核来源，不要复述证据，不要写分析。",
            ])
        else:
            head.extend([
                "输出纪律：每条判断≤60字，总正文≤1200字；末行仍只输出规定的 JSON。",
                "计数基线是快照：执行时集合已重算且逐条闭环时，数量变化本身不等于失败；除非验收明确要求数量不变，否则必须指出具体缺失或无法对账的条目。",
            ])
        head.extend([
            f"证据包对象：改动文件 {len(paths)}，文本正文 {len(files_block)}，"
            f"来源索引 {len(ledger_ids(ledger_block))}；首／中／末对象均在覆盖自检内。",
            boundary_text,
        ])
        human_reply = os.environ.get("AURORA_REPLY", "").strip()
        if human_reply:
            head.extend(["## 人类答复（本轮授权口径，优先于一般性计数提示）", human_reply])
        review_stage = os.environ.get("AURORA_STAGE", "").strip()
        if review_stage in {"acceptance_review", "review"}:
            head.extend([
                "## 本轮评审时点",
                f"当前阶段是 `{review_stage}`：本轮审实现、build、test 及已生成的当前轮证据。",
                "`goal_check`、最终 `evidence/result.md`、独立评审汇总与船长签字由本阶段之后的流程生成；它们在当前阶段缺席是正常时序，⛔ 不得仅因此判 fail。",
                "仍须逐条审当前验收；当前证据不足判 abstain。后续闸若失败仍会阻断 ready_to_commit，本次 pass 不等于放宽或免除后续闸。",
            ])

        accept_block = [
            "## 验收条款", *[f"- {a}" for a in accept],
            # 2026-12-04 加（61203NE 三席连拦）：判 fail 只能引卡面条文，⛔ 不许自拟标准。
            "判据边界：只按上面列出的卡面条文判；卡面没写的额外要求（含对既有基线的改写要求）"
            "一律不得作为 fail 依据。引 「⛔」 类禁令时，须先分清它禁的是「把既有 A 改成 B」"
            "还是「文件里不许出现 A」——拿后者当前者判，等于替作者加了一条他没写的验收。",
            # 2026-12-04 加（用户令，默认在任何航卡中都成立）：把深浅纪律一并递给评审席。
            "## 输出纪律（评审也照此）",
            "不扩写空话、不凑字数。围绕核心问题往下深挖一层：① 指出最易翻车的隐藏假设"
            "（谁为它担保、失效时先坏哪块）；② 给一个反直觉但立得住的洞见（说清凭什么成立）；"
            "③ 直接给可落地结论与下一步动作。判 fail 时必须落到「哪一条假设塌了／哪一处会先坏」，"
            "⛔ 不得以篇幅、措辞、注释密度一类表面理由判 fail。",
        ]
        paths_block = ["## 改动文件", *[f"- {p}" for p in paths[:24]]]
        manifest_lines = ["## 改动文件清单（本地实读；正文超预算时保留头尾）", *manifest_block]
        ledger_lines = ["## 长账逐条索引（本地解析；编号／路径／字段数）", *ledger_block]
        constraint_text = "\n\n".join(constraint_blocks)
        verification_text = ("## 验证汇总（已剔除评审结论）\n" + verification_block) if verification_block else ""
        ev_block = ["## 闸门运行证据（本地实跑输出，不是模型自述）",
                    evidence or "（本轮未附运行证据：凡「必红/必绿」的声明只能判 abstain）"]
        diff_title = "## diff（git diff HEAD，可能截断）\n"
        full_diff = (diff_title + "\n\n".join(diff_blocks) if diff_blocks
                     else diff_title + "（无 diff：实现器可能没落盘）")
        full_files = "## 文件正文（每份独立配额；长文保留头尾）\n" + "\n\n".join(files_block) if files_block else ""
        full_parts = [
            "\n".join(head), "\n".join(accept_block), "\n".join(paths_block),
            "\n".join(manifest_lines), "\n".join(ledger_lines) if ledger_block else "",
            "## 目标约束文件（worktree 正本）\n" + constraint_text if constraint_text else "",
            verification_text, "\n".join(ev_block), full_diff, full_files,
        ]
        full_prompt = "\n\n".join([part for part in full_parts if part] + [final_line])
        if len(full_prompt) <= budget:
            return full_prompt

        def pack_file_blocks(blocks, room):
            if not blocks or room <= 0:
                return ""

            def priority(block):
                title = block.splitlines()[0] if block.splitlines() else ""
                if "mutual-learning-" in title:
                    return 0
                if "source-attachments-" in title:
                    return 1
                if "source-ledger-" in title and title.endswith(".json"):
                    return 2
                if "source-ledger-" in title:
                    return 3
                if "/scripts/" in title:
                    return 4
                return 5

            ordered = sorted(blocks, key=priority)
            return fit_blocks(ordered, room)

        head_text = "\n".join(head)
        accept_text = "\n".join(accept_block)
        manifest_text = "\n".join(manifest_lines)
        ledger_text = "\n".join(ledger_lines) if ledger_block else ""
        q_head = min(max(len(head_text) + 80, 5000), 14000)
        q_accept = min(max(len(accept_text) + 80, 1400), 12000)
        q_paths = 1800
        q_manifest = min(max(len(manifest_text) + 80, 0), 14000)
        q_ledger = min(max(len(ledger_text) + 80, 0), 14000)
        q_constraints = min(max(len(constraint_text) + 100, 0),
                            14000 if args.provider == "cli" else 8000)
        q_verification = min(max(len(verification_text) + 80, 0), 12000)
        fixed = (q_head + q_accept + q_paths + q_manifest + q_ledger
                 + q_constraints + q_verification + len(final_line) + 80)
        # 2026-12-01 修（VA 61128VA 第十一轮实测）：上面每项都写死了上限，
        # 小预算通道（快照通道 26k）里 head/约束/清单三样就能吃掉全部预算 ⇒ 拼到「目标约束文件」
        # 就到顶，diff 与「文件正文」被整段切掉 ⇒ 席面自检 正文 0/8 弃审。
        # 现在：固定段超过预算七成就按比例缩，缩完再算剩余。
        if fixed > budget * 0.7:
            scale = (budget * 0.7) / max(fixed, 1)
            q_head, q_accept, q_manifest, q_ledger, q_constraints, q_verification = [
                max(600, int(value * scale)) for value in
                (q_head, q_accept, q_manifest, q_ledger, q_constraints, q_verification)]
            q_paths = max(400, int(q_paths * scale))
            fixed = (q_head + q_accept + q_paths + q_manifest + q_ledger
                     + q_constraints + q_verification + len(final_line) + 80)
        rest = max(budget - fixed, 1200)
        q_ev = min(8000, max(2000, int(rest * 0.10)))
        q_diff = min(40000, max(4000, int(rest * (0.62 if args.provider == "cli" else 0.24))))
        # 清单必须全列（它是覆盖自检的「文件 n/n」）：几行小字不值当省，
        # ⛔ 让清单跟着比例缩会把 11 行缩成 7 行，票面就判「漏了四份文件」。
        q_manifest = max(q_manifest, min(len(manifest_text) + 80, max(600, budget // 3)))
        q_files = max(0, rest - q_ev - q_diff)
        # 正文也要有底：每份至少留「标题＋开头一小段」，否则席面看到 8 个空的 `### 路径`。
        _files_floor = sum(min(360, len(block)) + 12 for block in files_block) + 60
        if q_files < _files_floor:
            q_diff = max(1200, q_diff - (_files_floor - q_files))
            q_files = max(0, rest - q_ev - q_diff)
        mutual_blocks = [b for b in files_block if "mutual-learning-" in b.splitlines()[0]]
        ledger_summary_blocks = [b for b in files_block
                                 if b not in mutual_blocks and b.splitlines()[0].startswith("### ")
                                 and ("source-ledger-" in b.splitlines()[0]
                                      or "source-attachments-" in b.splitlines()[0])]
        other_blocks = [b for b in files_block if b not in mutual_blocks and b not in ledger_summary_blocks]
        # 2026-12-01 修：原来 q_mutual 直接取「正文实际长度」，两个 130 行的互学账就近 26k，
        # 一加就把总预算撑爆 ⇒ 末尾的「文件正文」被 [:budget] 整段切掉 ⇒ 席面自检
        # 「文件 11/11、正文 0/8」直接 abstain（VA 61128VA 第十轮实测）。现在按预算配额封顶。
        _want_mutual = sum(len(b) + 20 for b in mutual_blocks)
        _want_ledger = sum(len(b) + 20 for b in ledger_summary_blocks)
        _want_other = sum(len(b) + 20 for b in other_blocks)
        # 三组按「需要多少」分，但每组有下限（240/份）：⛔ 让互学账一家占满，
        # 把错题本与逐条账挤成 0 配额——那正是「正文 4/8」的来路（VA 实测）。
        _needs = (_want_mutual, _want_ledger, _want_other)
        _total_need = sum(_needs) or 1
        _floors = (240 * len(mutual_blocks), 240 * len(ledger_summary_blocks),
                   240 * len(other_blocks))
        _shares = [min(need, max(floor, int(q_files * need / _total_need)))
                   for need, floor in zip(_needs, _floors)]
        if sum(_shares) > q_files:  # 下限之和超预算：按比例压，⛔ 不整组抹零
            _scale = q_files / max(sum(_shares), 1)
            _shares = [max(120 if need else 0, int(share * _scale))
                       for share, need in zip(_shares, _needs)]
        q_mutual, q_ledger_files, q_other = _shares[0], _shares[1], max(
            0, q_files - _shares[0] - _shares[1])
        packed_files = "\n\n".join(filter(None, [
            pack_file_blocks(mutual_blocks, q_mutual),
            pack_file_blocks(ledger_summary_blocks, q_ledger_files),
            pack_file_blocks(other_blocks, q_other),
        ]))
        parts = [
            clip_block(head_text, q_head),
            clip_block(accept_text, q_accept),
            clip_block("\n".join(paths_block), q_paths),
            fit_blocks(manifest_lines, q_manifest),
            fit_blocks(ledger_lines, q_ledger) if ledger_block else "",
            clip_block("## 目标约束文件（worktree 正本）\n" + constraint_text, q_constraints)
            if constraint_text else "",
            clip_block(verification_text, q_verification),
            clip_block("\n".join(ev_block), q_ev),
            diff_title + fit_priority_blocks(
                [hunk for block in diff_blocks for hunk in split_diff_hunks(block)],
                max(q_diff - len(diff_title), 0))
            if diff_blocks else diff_title + "（无 diff：实现器可能没落盘）",
            "## 文件正文（每份独立配额；长文保留头尾）\n" + packed_files if packed_files else "",
        ]
        return "\n\n".join([part for part in parts if part] + [final_line])[:budget]

    tool_prefix = ("⛔ 不要执行任何命令、不要调用任何工具：你拿不到本机文件系统，"
                   "证据已随提示给全；凭空跑命令只会把评审卡死。\n")
    if args.provider in ("snapshot", "cli"):
        prompt_budget = 48000 if args.provider == "snapshot" else 120000
        prompt = tool_prefix + compose(prompt_budget - len(tool_prefix) - 2)
    else:
        prompt = compose(200000)
    coverage = evidence_coverage(prompt, paths, files_block, ledger_block, boundary_text)
    if args.dry_prompt:
        # 2026-12-01 加：覆盖不足时最需要看的是「prompt 到底拼成什么样」，
        # 而不是只看 0/8 这个计数。落一份 /tmp 供人眼查，⛔ 不发请求、不落票。
        out_path = Path(f"/tmp/review-prompt-{args.reviewer_id}.txt")
        try:
            out_path.write_text(prompt, encoding="utf-8")
        except OSError:
            out_path = None
        print(json.dumps({"reviewer_id": args.reviewer_id, "provider": args.provider,
                          "model": args.model, "budget": len(prompt),
                          "coverage": coverage, "prompt_path": str(out_path) if out_path else ""},
                         ensure_ascii=False))
        return 0
    if not coverage["ok"]:
        reason = ("证据包覆盖不足：文件 %s/%s、正文 %s/%s、来源 %s/%s，"
                  "运行边界 %s；本地 abstain，⛔ 不把残缺证据送审"
                  % (coverage["files_visible"], coverage["files_total"],
                     coverage["bodies_visible"], coverage["bodies_total"],
                     coverage["sources_visible"], coverage["sources_total"],
                     "完整" if coverage["boundary_visible"] else "缺失"))
        print(json.dumps({"reviewer_id": args.reviewer_id, "verdict": "abstain",
                          "reason": reason, "coverage": coverage}, ensure_ascii=False))
        return 0

    if args.provider in ("snapshot", "cli"):
        if args.provider == "snapshot":
            def ask(text):
                return ask_snapshot(args.model, text, args.timeout)
        else:
            def ask(text):
                out, why_, _seen = ask_cli(args.model, text, args.timeout)
                return out, why_
        content, why = ask(prompt)
        if not content:
            return emit_channel_failure(
                args.reviewer_id, _channel_error_from_why(why),
                f"{why or '快照通道不可用'}，未形成判断",
            )
        obj = parse_verdict(content, args.reviewer_id)
        if obj is None:
            print("评审桥：上一轮没有可解析的票，重问一次只要一行 JSON")
            content2, _why = ask(repair_prompt(args.reviewer_id, content))
            obj = parse_verdict(content2, args.reviewer_id)
            if obj is not None:
                return emit(content + "\n\n—— 重问后 ——\n" + content2, args.reviewer_id, obj)
            if not content2:
                return emit_channel_failure(
                    args.reviewer_id, _channel_error_from_why(_why),
                    f"重问通道失败（{_why or '无回话'}），未形成判断",
                )
            return emit(content, args.reviewer_id, None,
                        why=("输出被截断且重问后仍无可解析票" if truncated(content2)
                             else "两轮都没有可解析的票"))
        return emit(content, args.reviewer_id, obj)

    content, finish, why = ask_http(args.provider, args.model, prompt, args.timeout)
    if not content:
        return emit_channel_failure(
            args.reviewer_id, _channel_error_from_why(why),
            f"{why or '通道空回'}，未形成判断",
        )
    obj = parse_verdict(content, args.reviewer_id)
    if obj is None:
        print("评审桥：上一轮没有可解析的票（finish_reason=%s），重问一次只要一行 JSON" % (finish or "?"))
        content2, _finish, _why = ask_http(args.provider, args.model,
                                           repair_prompt(args.reviewer_id, content), args.timeout,
                                           max_tokens=900)
        obj = parse_verdict(content2, args.reviewer_id)
        if obj is not None:
            return emit(content + "\n\n—— 重问后 ——\n" + content2, args.reviewer_id, obj)
        if not content2:
            return emit_channel_failure(
                args.reviewer_id, _channel_error_from_why(_why),
                f"重问通道失败（{_why or '无回话'}），未形成判断",
            )
        return emit(content, args.reviewer_id, None,
                    why=("输出被截断（finish_reason=length）且重问后仍无可解析票"
                         if (finish == "length" or truncated(content)) else
                         "两轮都没有可解析的票"))
    return emit(content, args.reviewer_id, obj)


def emit(content: str, reviewer_id: str, obj=None, why: str = "") -> int:
    """打印原话＋一行票。obj 为 None 时按 abstain 出口，理由要说清是**哪种**没票：

    ⛔ 不再一律写「模型未给出合规末行」——那句话把「额度截断」「两轮都不给」「通道断」
    三件事混成一件，2026-11-27 大副席连栽三次就是被这句话带偏的。
    """
    if os.environ.get("AUR_BRIDGE_DUMP"):
        # 排障用：模型原话落盘。⛔ 只在显式给了 env 时写，平时不落。
        Path(os.environ["AUR_BRIDGE_DUMP"]).write_text(content, encoding="utf-8")
    print(content)
    if obj is None:
        print(json.dumps({"reviewer_id": reviewer_id, "verdict": "abstain",
                          "status": "review_invalid",
                          "reason": (why or "无可解析票") + "，票作 abstain"}, ensure_ascii=False))
        return 0
    print(json.dumps(obj, ensure_ascii=False))
    return 0


def _self_test() -> None:
    """本地确定性回归：不联网、不读密钥、不等待真实时长。"""
    import contextlib
    import io
    from unittest.mock import Mock, call, patch

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return json.dumps(self.payload).encode()

    def http_error(code, retry_after=None):
        headers = {"Retry-After": retry_after} if retry_after is not None else {}
        return urllib.error.HTTPError("https://example.invalid", code, "test", headers, None)

    for code in (401, 403):
        error = review_policy.classify_http_status(code)
        assert error.owner == "host" and not error.retryable
    for code in (500, 502, 503, 504, 408):
        assert review_policy.classify_http_status(code, attempt=0).retryable
        assert not review_policy.classify_http_status(code, attempt=1).retryable
    rate = review_policy.classify_http_status(429, retry_after="17")
    assert rate.retryable and rate.retry_after == "17"

    with patch.object(urllib.request, "urlopen", side_effect=http_error(401)) as opened, \
            patch.object(time, "sleep") as slept, contextlib.redirect_stdout(io.StringIO()):
        content, _finish, why = ask_http("ide", "model", "prompt", 1)
    assert not content and opened.call_count == 1 and not slept.called
    assert why.channel_error.code == "401" and why.channel_error.owner == "host"

    with patch.object(urllib.request, "urlopen", side_effect=[
            http_error(429, "7"), Response({"choices": [{"message": {"content": "ok"}}]}),
    ]) as opened, patch.object(time, "sleep") as slept, contextlib.redirect_stdout(io.StringIO()):
        content, _finish, why = ask_http("ide", "model", "prompt", 1)
    assert content == "ok" and not why and opened.call_count == 2
    assert slept.call_args_list == [call(7.0)]

    with patch.object(urllib.request, "urlopen", side_effect=[http_error(429, "3")] * 3) as opened, \
            patch.object(time, "sleep") as slept, contextlib.redirect_stdout(io.StringIO()):
        content, _finish, why = ask_http("ide", "model", "prompt", 1)
    assert not content and opened.call_count == 3 and slept.call_count == 2
    assert why.channel_error.code == "429" and why.channel_error.retry_after == "3"
    assert why.channel_error.retryable and why.channel_error.attempt == 2

    with patch.object(urllib.request, "urlopen", side_effect=http_error(500)) as opened, \
            patch.object(time, "sleep") as slept, contextlib.redirect_stdout(io.StringIO()):
        content, _finish, why = ask_http("ide", "model", "prompt", 1)
    assert not content and opened.call_count == 2 and slept.call_count == 1
    assert why.channel_error.code == "500" and why.channel_error.attempt == 1
    assert not why.channel_error.retryable

    timeout = TimeoutError("sensitive diagnostic")
    timeout.handle = "timeout-handle"
    network = urllib.error.URLError(ConnectionRefusedError("sensitive diagnostic"))
    network.handle = "network-handle"
    for exc, code, handle in ((timeout, "timeout", "timeout-handle"),
                              (network, "network", "network-handle")):
        with patch.object(urllib.request, "urlopen", side_effect=exc), \
                contextlib.redirect_stdout(io.StringIO()):
            content, _finish, why = ask_http("ide", "model", "prompt", 1)
        assert not content and why.channel_error.code == code
        assert why.channel_error.handle == handle and why.channel_error.retryable
        payload = channel_failure_payload("r", why.channel_error)
        normalized = review_policy.normalize_vote(payload)
        assert normalized["substantive"] is None and not normalized["valid"]

    assert review_policy.classify_channel_error(PermissionError()).owner == "host"
    assert review_policy.classify_channel_error(FileNotFoundError()).code == "command_failed"
    with patch.object(subprocess, "run", side_effect=FileNotFoundError("missing")), \
            contextlib.redirect_stdout(io.StringIO()):
        content, why = ask_snapshot("model", "prompt", 1)
    assert not content and why.channel_error.code == "command_failed"

    with patch.object(urllib.request, "urlopen", side_effect=http_error(403)) as opened, \
            patch.object(subprocess, "run") as cli, contextlib.redirect_stdout(io.StringIO()):
        content, why, _seen = ask_cli("model", "short", 1)
    assert not content and opened.call_count == 1 and not cli.called
    assert why.channel_error.code == "403" and why.channel_error.owner == "host"

    with patch.object(urllib.request, "urlopen", side_effect=[http_error(429, "4")] * 2) as opened, \
            patch.object(time, "sleep") as slept, patch.object(subprocess, "run") as cli, \
            contextlib.redirect_stdout(io.StringIO()):
        content, why, _seen = ask_cli("model", "short", 1)
    assert not content and opened.call_count == 2 and not cli.called
    assert slept.call_args_list == [call(4.0)]
    assert why.channel_error.code == "429" and why.channel_error.retry_after == "4"

    busy = Mock(returncode=0, stdout=json.dumps({"ok": False, "error": "model is busy"}), stderr="")
    with patch.object(subprocess, "run", side_effect=[busy, busy]), \
            patch.object(time, "sleep") as slept, contextlib.redirect_stdout(io.StringIO()):
        content, why = ask_snapshot("model", "prompt", 1)
    assert not content and slept.call_count == 1
    assert why.channel_error.code == "reviewer_unavailable" and why.channel_error.attempt == 1

    secret = "DO-NOT-PRINT-CREDENTIAL"
    with patch.dict(globals(), {"auth_headers": Mock(side_effect=SystemExit(secret))}), \
            patch.object(urllib.request, "urlopen") as opened, contextlib.redirect_stdout(io.StringIO()):
        content, _finish, why = ask_http("gui2", "model", "prompt", 1)
    assert not content and not opened.called and why.channel_error.code == "permission"
    assert secret not in str(why) and secret not in str(channel_failure_payload("r", why.channel_error))

    split = parse_verdict('{"reviewer_id":"r","verdict":"split","reason":"tie"}', "r")
    assert split and split["verdict"] == "split"

    import tempfile
    with tempfile.TemporaryDirectory() as temp_repo:
        repo = Path(temp_repo)
        many_paths = [f"missing-{index}.py" for index in range(25)]
        boundary = {
            "run_id": "run-test", "started_at": "2026-11-30T00:00:00Z",
            "evidence_fingerprint": "fp-test", "receipt_state": "reviewing",
            "receipt_fingerprint": "fp-receipt", "artifacts": [], "historical": [],
        }
        output = io.StringIO()
        http = Mock()
        with patch.object(sys, "argv", ["review_bridge.py", "--provider", "ide"]), \
                patch.dict(os.environ, {}, clear=True), \
                patch.object(os, "getcwd", return_value=str(repo)), \
                patch.dict(globals(), {
                    "git_root": Mock(return_value=repo),
                    "run": Mock(return_value=""),
                    "changed_paths": Mock(return_value=many_paths),
                    "file_evidence": Mock(return_value=([], [], [])),
                    "target_constraint_blocks": Mock(return_value=[]),
                    "verification_review_block": Mock(return_value=""),
                    "review_run_boundary": Mock(return_value=boundary),
                    "acceptance_of": Mock(return_value=[]),
                    "ask_http": http,
                }), \
                patch.object(subprocess, "run", return_value=Mock(returncode=1, stdout="")), \
                contextlib.redirect_stdout(output):
            assert main() == 0
        abstain = json.loads(output.getvalue().strip().splitlines()[-1])
        assert abstain["verdict"] == "abstain" and abstain["coverage"]["files_total"] == 25
        assert abstain["coverage"]["files_visible"] == 0
        assert not http.called

    print("review_bridge self-test PASS")


if __name__ == "__main__":
    sys.exit(main())
