"""提示词装配账：答三问——这段给没给、为什么没给、这段是哪一版写的。

## 为什么要有

给执行器的提示词若是一股脑递过去的（`stage_env` 把十几条环境变量拼好就发走），
出了偏差只能翻流水猜「哪段起了作用」。本件把那一份装配**只读派生**成一张账：
每段一行，写清给没给、没给的具体原因、估算字数。

## 三条硬规矩

1. **只读派生**：账从现有真实输入（卡声明、执行器能力、仓库现状）算出来，
   ⛔ 另存一份可手改的「标准答案」，⛔ 进任何裁决（ready 合取、评审票、回执既有字段）。
2. **确定性**：同一输入两次生成逐字相同。账里 ⛔ 时间戳、⛔ 随机 ID、⛔ 绝对临时路径。
   路径一律折成仓库相对写法。
3. **丢段必须给具体原因**：`card_not_declared`／`capability_no_tools`／`no_content`／
   `file_missing`／`not_committed`。⛔ 写「按需」「优化」这类空话——那等于没记账。

## 一段递不递，由三件共同决定（缺一不可）

| 决定项 | 取值来源 | 不满足时 |
|---|---|---|
| 本卡声明 | `allowed_paths`／`references`／`skills` | `card_not_declared` |
| 执行器能力 | 通道形状（有无读文件工具）、上下文窗口粗档 | `capability_no_tools` |
| 仓库现状 | 文件在不在、是否已 committed | `file_missing`／`not_committed` |

⛔ 一律全塞（把没声明的东西也递进去），也 ⛔ 为省 token 静默丢段。

## 错误分两层

`LedgerError.human` 是一句人话（不含 path:line、不含栈），`LedgerError.details`
是机器可读的那份。GUI 默认只显人话，`--json` 出 details。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

# 提示词装配规范的版本。**改本件任何会影响「递什么给执行器」的判据时 +1。**
# 与 `card_upgrade.CARD_SCHEMA_VERSION`（写卡规范）是两件事，⛔ 合成一个数：
# 一个是「卡怎么写」，一个是「卡怎么变成递给执行器的那份提示词」。
# 历史：
#   1 —— 首版：段清单、三问、能力画像粗档（大／中／小）
PROMPT_VERSION = 1

# 段的交付状态。⛔ 加新值要同时改 `REASON_TEXT`，否则人话层会漏。
DELIVERED = "delivered"
WITHHELD = "withheld"

# 未交付原因词表。每一条都必须能指着某个具体决定项，⛔ 收「按需」「优化」这类空话。
REASON_TEXT = {
    "card_not_declared": "卡未声明这一段",
    "capability_no_tools": "执行器没有读文件/跑命令的工具，递路径它也读不到",
    "no_content": "这一段本身没有内容可递",
    "file_missing": "卡上点名了这个文件，但仓库里没有",
    "not_committed": "文件在工作区但没进版本库，换一棵树就找不到",
}

# 能力画像的上下文窗口粗档。本仓没有统一能力表，⛔ 为此新建注册表（另一张卡的事），
# 只按命令里声明的档位词给粗档。
WINDOW_LARGE = "大"
WINDOW_MEDIUM = "中"
WINDOW_SMALL = "小"

# 档位词 → 窗口粗档。只认通用词，⛔ 点厂商。
_LARGE_TIER_WORDS = ("1m", "pro 1m", "standard 1m", "max", "long")
_MEDIUM_TIER_WORDS = ("pro", "standard", "high", "default", "auto")


class LedgerError(Exception):
    """账算不出来时的两层错误：人话给界面，details 给脚本。"""

    def __init__(self, human, details=None):
        super().__init__(human)
        self.human = human
        self.details = details or {}

    def render(self):
        return self.human


def _canonical(obj):
    """确定性序列化：键排序、无多余空白。账的逐字可比全靠它。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _rel(path, root):
    """把一条路径折成仓库相对写法；折不成返回 None（⛔ 把绝对路径写进账）。"""
    text = str(path or "").strip().replace("\\", "/")
    if not text:
        return None
    candidate = Path(text)
    if not candidate.is_absolute():
        return candidate.as_posix()
    if root is None:
        return None
    try:
        return candidate.resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return None


def _chars(text):
    """估算字数：按字符数算，⛔ 按 token 猜（猜出来的数不可复算）。"""
    return len(str(text or ""))


# ── 能力画像 ────────────────────────────────────────────────────────────────

def _tier_words(command):
    """从命令里取声明的档位词（`--model X`、`--mode Y` 之外的那类）。"""
    import re
    words = []
    for match in re.finditer(r"--(?:model|tier)\s+(\S+)", str(command or "")):
        words.append(match.group(1).strip().strip("'\"").lower())
    return words


def window_tier(command):
    """上下文窗口粗档：大／中／小。⛔ 精确值——本仓没有统一能力表。"""
    for word in _tier_words(command):
        if any(mark in word for mark in _LARGE_TIER_WORDS):
            return WINDOW_LARGE
    for word in _tier_words(command):
        if word in _MEDIUM_TIER_WORDS:
            return WINDOW_MEDIUM
    return WINDOW_SMALL


def has_tools(command, harness_kind=None):
    """执行器有没有读文件/跑命令的工具。

    判据与 `crew.probe_review_capability` 同源，⛔ 另立一套：
    本地脚本与桥（`review_bridge.py`／`host_seat.py`／本机脚本）读文件是本职；
    声明了能力参数的通道按 `--mode` 判；`--mode ask` 明确没有工具。
    认不出的通道返回 `None`——「不知道」不等於「没有」，由调用方按未知处理。
    """
    cmd = str(command or "")
    if not cmd.strip():
        return None
    if "review_bridge.py" in cmd or "host_seat.py" in cmd:
        return True
    kind = str(harness_kind or "")
    if kind in ("bridge", "local-script"):
        return True
    import re
    if re.search(r"--mode\s+ask\b", cmd):
        return False
    if re.search(r"--mode\s+(agents|plan)\b", cmd):
        return True
    if kind in ("plain", "marked"):
        # 纯正文／标记型通道：没有结构化工具声明，按「无工具」算。
        return False
    if kind in ("json_snapshot", "json_cli"):
        # 结构化通道没写 --mode：默认档未必带工具。按无工具算，⛔ 乐观假设。
        return False
    return None


def capability_profile(command, harness_kind=None):
    """能力画像：工具有无 + 窗口粗档。⛔ 猜模型名、⛔ 新建能力注册表。"""
    tools = has_tools(command, harness_kind)
    return {
        "tools": tools,
        "tools_known": tools is not None,
        "window": window_tier(command),
        "harness_kind": str(harness_kind or "unknown"),
    }


# ── 仓库现状 ────────────────────────────────────────────────────────────────

def _tracked_paths(repo_root):
    """版本库里已跟踪的路径集合。取不到就返回 None（「不知道」≠「没跟踪」）。"""
    if not repo_root:
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "-z"],
            capture_output=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return {os.fsdecode(name) for name in result.stdout.split(b"\0") if name}


def _file_state(path, repo_root, tracked):
    """一条路径在仓库里的现状：exists／committed。"""
    exists = bool(path) and Path(path).is_file()
    rel = _rel(path, repo_root)
    committed = None
    if tracked is not None and rel is not None:
        committed = rel in tracked
    return {"exists": exists, "committed": committed, "rel": rel}


# ── 段清单 ──────────────────────────────────────────────────────────────────

def _segment(name, delivered, reason, chars, detail=None):
    """一段的账。⛔ 未交付而不给原因——那行账等于没记。"""
    row = {
        "segment": name,
        "delivered": bool(delivered),
        "status": DELIVERED if delivered else WITHHELD,
        "reason": None if delivered else reason,
        "chars": int(chars),
    }
    if detail:
        row["detail"] = detail
    return row


def _reference_paths(card, repo_root, skill_root):
    """卡上点名、且落在 `references/` 下的卷（去重、按相对写法排序）。

    卡上可以点一个**目录**（`.../references/`）也可以点单卷。点目录时把它下面的
    `.md` 逐卷展开——那才是「这一趟到底递了哪几卷」的真实问题；只记一行
    `references/` 等于没记。⛔ 猜目录里有什么：只读真实存在的文件。
    """
    found = []
    for raw in (card.get("allowed_paths") or []):
        if not isinstance(raw, str) or not raw.strip():
            continue
        rel = _rel(raw, repo_root)
        if rel is None:
            continue
        # 认三种写法：`…/references/x.md`、`…/references/`、`…/references`。
        padded = "/" + rel.rstrip("/") + "/"
        if "/references/" not in padded:
            continue
        if Path(rel).suffix == ".md":
            if rel not in found:
                found.append(rel)
            continue
        # 目录条目：展开成它下面的 .md 卷。
        for root in (repo_root, skill_root):
            if root is None:
                continue
            folder = Path(root) / rel
            if not folder.is_dir():
                continue
            for volume in sorted(folder.glob("*.md")):
                volume_rel = _rel(volume, root)
                if volume_rel and volume_rel not in found:
                    found.append(volume_rel)
            break
    return sorted(found)


def _resolve_declared_path(rel, repo_root, skill_root):
    """把仓库相对写法落回一个真实路径，供「文件在不在」判。"""
    for root in (repo_root, skill_root):
        if root is None:
            continue
        candidate = Path(root) / rel
        if candidate.is_file():
            return candidate
    for root in (repo_root, skill_root):
        if root is not None:
            return Path(root) / rel
    return None


def build(card, *, repo_root=None, skill_root=None, command=None, harness_kind=None,
          tracked=None):
    """把一份卡的装配算成账。纯函数式：同样输入两次调用逐字相同。

    `command` 缺省取卡上的 `implement_command`／`fix_command` 里先有的那条——
    那是执行器真正拿到手的那份命令。`tracked` 可注入，供测试固定仓库现状。
    """
    if not isinstance(card, dict):
        raise LedgerError(
            "这张卡读不出结构，算不了装配账。",
            {"code": "card_not_object", "got": type(card).__name__},
        )
    cmd = command
    if cmd is None:
        cmd = card.get("implement_command") or card.get("fix_command") or ""
    cmd = str(cmd or "")
    if tracked is None:
        tracked = _tracked_paths(repo_root)
    profile = capability_profile(cmd, harness_kind)

    rows = []

    # ① 命令本身：执行器拿到的那条命令。没有命令就没有这一趟。
    rows.append(_segment(
        "command", bool(cmd.strip()),
        "no_content" if not cmd.strip() else None,
        _chars(cmd),
    ))

    # ② 卡的意图三段：描述／验收／禁令。禁令走 `AURORA_FORBIDDEN`，其余由命令侧读卡。
    description = str(card.get("description") or "")
    rows.append(_segment("card.description", bool(description.strip()),
                         "no_content" if not description.strip() else None,
                         _chars(description)))

    acceptance = card.get("acceptance") or []
    acceptance_text = "\n".join(str(item) for item in acceptance)
    rows.append(_segment("card.acceptance", bool(acceptance_text.strip()),
                         "no_content" if not acceptance_text.strip() else None,
                         _chars(acceptance_text)))

    forbidden = card.get("forbidden") or []
    forbidden_text = "\n".join(str(item) for item in forbidden)
    rows.append(_segment("card.forbidden", bool(forbidden_text.strip()),
                         "no_content" if not forbidden_text.strip() else None,
                         _chars(forbidden_text)))

    # ③ 技能连锁：只递位置，⛔ 塞正文。
    skills = card.get("skills") or []
    skills_text = "\n".join(
        "{}｜{}｜{}".format(item.get("name"), item.get("path"), item.get("relation") or "")
        for item in skills if isinstance(item, dict)
    )
    if not skills:
        rows.append(_segment("card.skills", False, "card_not_declared", 0))
    elif not profile["tools"]:
        # 递了路径也读不到：能力不支持。
        rows.append(_segment("card.skills", False, "capability_no_tools", _chars(skills_text)))
    else:
        rows.append(_segment("card.skills", True, None, _chars(skills_text)))

    # ④ 计划：`AURORA_PLAN` 由 `stage_env` 从 `plan.json` 读，读不到就没有这一段。
    plan = card.get("_plan") if isinstance(card.get("_plan"), dict) else None
    if plan is None:
        rows.append(_segment("plan", False, "no_content", 0))
    else:
        rows.append(_segment("plan", True, None, _chars(_canonical(plan))))

    # ⑤ 来源游标：`AURORA_SOURCES`。
    sources = card.get("sources") or []
    if not sources:
        rows.append(_segment("sources", False, "card_not_declared", 0))
    else:
        rows.append(_segment("sources", True, None,
                             _chars(_canonical(sources))))

    # ⑥ worktree：`AURORA_WORKTREE`。没有树就没有这一段。
    worktree = card.get("worktree")
    if not worktree:
        rows.append(_segment("worktree", False, "no_content", 0))
    else:
        rows.append(_segment("worktree", True, None, _chars(str(worktree))))

    # ⑦ references 逐卷：三件共同决定（声明／能力／现状）。
    for rel in _reference_paths(card, repo_root, skill_root):
        real = _resolve_declared_path(rel, repo_root, skill_root)
        state = _file_state(real, repo_root, tracked)
        name = "references/" + rel.split("references/", 1)[-1]
        if not state["exists"]:
            rows.append(_segment(name, False, "file_missing", 0, {"path": rel}))
            continue
        if state["committed"] is False:
            rows.append(_segment(name, False, "not_committed", 0, {"path": rel}))
            continue
        if not profile["tools"]:
            rows.append(_segment(name, False, "capability_no_tools", 0, {"path": rel}))
            continue
        try:
            body = real.read_text(encoding="utf-8", errors="replace")
        except OSError:
            rows.append(_segment(name, False, "file_missing", 0, {"path": rel}))
            continue
        if not body.strip():
            rows.append(_segment(name, False, "no_content", 0, {"path": rel}))
            continue
        rows.append(_segment(name, True, None, _chars(body), {"path": rel}))

    rows.sort(key=lambda row: row["segment"])

    delivered = [row for row in rows if row["delivered"]]
    ledger = {
        "schema": 1,
        "prompt_version": PROMPT_VERSION,
        "capability": profile,
        "segments": rows,
        "summary": {
            "total": len(rows),
            "delivered": len(delivered),
            "withheld": len(rows) - len(delivered),
            "chars_delivered": sum(row["chars"] for row in delivered),
        },
    }
    ledger["ledger_hash"] = "sha256:" + hashlib.sha256(
        _canonical(ledger).encode("utf-8")).hexdigest()[:32]
    return ledger


# ── 反向校验：账说没说真话 ──────────────────────────────────────────────────

def declared_segments(card, *, repo_root=None, skill_root=None):
    """这张卡**应当**在账里出现的段名集合。反向校验的参照系。

    ⛔ 从账本身推——那等于拿账验账。只从卡声明与仓库现状推：卡上点名了什么，
    账里就必须有那一行（给没给另说，但**不许整行消失**）。
    """
    names = {"command", "card.description", "card.acceptance", "card.forbidden",
             "card.skills", "plan", "sources", "worktree"}
    for rel in _reference_paths(card, repo_root, skill_root):
        names.add("references/" + rel.split("references/", 1)[-1])
    return names


def validate(ledger, card=None, *, repo_root=None, skill_root=None):
    """查账自己有没有说谎。返回违规清单（空＝过）。

    查五件，⛔ 只查「账存在」：
      ① 未交付的段必须给原因，且原因在词表里（⛔ 「按需」这类空话）；
      ② 交付的段不许带原因（带了说明状态自相矛盾）；
      ③ 段名不重复；
      ④ 摘要里的计数与段清单一致；
      ⑤ 给了卡就查覆盖：卡上点名的段**整行消失**即报红——这条才是「账说真话」。
    """
    problems = []
    if not isinstance(ledger, dict):
        return [{"code": "ledger_not_object", "detail": "账不是对象"}]
    rows = ledger.get("segments")
    if not isinstance(rows, list):
        return [{"code": "segments_missing", "detail": "账里没有 segments"}]
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            problems.append({"code": "segment_not_object", "detail": "段不是对象"})
            continue
        name = row.get("segment")
        if not name:
            problems.append({"code": "segment_unnamed", "detail": "段没有名字"})
            continue
        if name in seen:
            problems.append({"code": "segment_duplicate", "detail": str(name)})
        seen.add(name)
        delivered = row.get("delivered")
        reason = row.get("reason")
        if delivered is False:
            if not reason:
                problems.append({"code": "withheld_without_reason", "detail": str(name)})
            elif reason not in REASON_TEXT:
                problems.append({"code": "reason_not_specific",
                                 "detail": "{}：{}".format(name, reason)})
        elif delivered is True:
            if reason:
                problems.append({"code": "delivered_with_reason",
                                 "detail": "{}：{}".format(name, reason)})
        else:
            problems.append({"code": "delivered_not_boolean", "detail": str(name)})
    summary = ledger.get("summary") or {}
    if summary:
        counted = sum(1 for row in rows if isinstance(row, dict) and row.get("delivered"))
        if summary.get("delivered") != counted:
            problems.append({"code": "summary_delivered_mismatch",
                             "detail": "{}≠{}".format(summary.get("delivered"), counted)})
        if summary.get("total") != len(rows):
            problems.append({"code": "summary_total_mismatch",
                             "detail": "{}≠{}".format(summary.get("total"), len(rows))})
    if isinstance(card, dict):
        expected = declared_segments(card, repo_root=repo_root, skill_root=skill_root)
        missing = sorted(expected - seen)
        if missing:
            problems.append({"code": "segment_silently_dropped",
                             "detail": "卡上点名但账里整行消失：" + "、".join(missing)})
    return problems


def assert_honest(ledger, card=None, *, repo_root=None, skill_root=None):
    """校验不过就抛两层错误。"""
    problems = validate(ledger, card, repo_root=repo_root, skill_root=skill_root)
    if not problems:
        return ledger
    first = problems[0]
    raise LedgerError(
        "装配账没通过自检（{} 处）：{}。".format(len(problems), first.get("detail")),
        {"code": "ledger_dishonest", "problems": problems},
    )


# ── 呈现 ────────────────────────────────────────────────────────────────────

def render(ledger, lang="zh"):
    """人读摘要：先给总数，再逐段一行。⛔ 打 JSON，那是 `--json` 的事。"""
    if not isinstance(ledger, dict):
        return "装配账读不出来。"
    summary = ledger.get("summary") or {}
    profile = ledger.get("capability") or {}
    tools = profile.get("tools")
    tools_text = "有" if tools is True else ("没有" if tools is False else "未判")
    lines = [
        "提示词装配账  v{}  共 {} 段：给 {} 段 / 没给 {} 段，约 {} 字".format(
            ledger.get("prompt_version"), summary.get("total", 0),
            summary.get("delivered", 0), summary.get("withheld", 0),
            summary.get("chars_delivered", 0)),
        "能力画像  工具={}  窗口={}  通道={}".format(
            tools_text, profile.get("window") or "?", profile.get("harness_kind") or "?"),
    ]
    for row in ledger.get("segments") or []:
        if row.get("delivered"):
            lines.append("  ✓ {:<28} {:>6} 字".format(row.get("segment"), row.get("chars")))
        else:
            lines.append("  ✗ {:<28} {:>6} 字  {}".format(
                row.get("segment"), row.get("chars"),
                REASON_TEXT.get(row.get("reason"), row.get("reason") or "（没写原因）")))
    return "\n".join(lines)


def summary_line(ledger):
    """`status` 里那一行。⛔ 多打——状态摘要已经够长。"""
    summary = (ledger or {}).get("summary") or {}
    return "提示词  {} 段：给 {} / 没给 {}，约 {} 字（v{}）".format(
        summary.get("total", 0), summary.get("delivered", 0),
        summary.get("withheld", 0), summary.get("chars_delivered", 0),
        (ledger or {}).get("prompt_version"))


def write(directory, ledger):
    """把账落盘到 `<task>/evidence/prompt-ledger.json`。⛔ 落进裁决语境。"""
    path = Path(directory) / "evidence" / "prompt-ledger.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return path


def read(directory):
    """读回已落的账；没有就返回 None（⛔ 编一份空账冒充）。"""
    path = Path(directory) / "evidence" / "prompt-ledger.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ── 自检 ────────────────────────────────────────────────────────────────────

def self_test():
    """本件的自证：确定性、三问、反向用例（故意漏段／故意给坏原因）。"""
    import tempfile
    cases = []

    def case(name, cond, detail=""):
        cases.append({"name": name, "ok": bool(cond), "detail": detail})

    with tempfile.TemporaryDirectory(prefix="aurora-ledger-") as tmp:
        root = Path(tmp)
        (root / "references").mkdir()
        (root / "references" / "here.md").write_text("# 在的\n正文\n", encoding="utf-8")
        (root / "references" / "empty.md").write_text("   \n", encoding="utf-8")

        card = {
            "id": "t",
            "description": "改一处",
            "acceptance": ["改好了"],
            "forbidden": ["⛔ 别动保护路径"],
            "allowed_paths": [
                "references/here.md", "references/empty.md", "references/absent.md",
                "scripts/",
            ],
            "skills": [{"name": "X", "path": "/x", "relation": "applies"}],
            "sources": [{"name": "s"}],
            "worktree": str(root),
            "implement_command": "python3 scripts/x.py --mode agents",
        }
        tracked = {"references/here.md", "references/empty.md"}

        first = build(card, repo_root=root, skill_root=root, tracked=tracked)
        second = build(card, repo_root=root, skill_root=root, tracked=tracked)
        case("同一输入两次生成逐字相同",
             _canonical(first) == _canonical(second))

        blob = _canonical(first)
        case("账里没有时间戳",
             not re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", blob))
        case("账里没有绝对临时路径", tmp not in blob)

        names = {row["segment"]: row for row in first["segments"]}
        case("三问之一：给没给", names["references/here.md"]["delivered"] is True)
        case("三问之二：没给的原因具体到文件不存在",
             names["references/absent.md"]["reason"] == "file_missing")
        case("三问之二：空文件按无内容记",
             names["references/empty.md"]["reason"] == "no_content")
        case("三问之三：账带提示词版本",
             first.get("prompt_version") == PROMPT_VERSION)

        # 能力画像：无工具的通道 ⇒ references 一律递不进去
        blind = build(dict(card, implement_command="python3 scripts/x.py --mode ask"),
                      repo_root=root, skill_root=root, tracked=tracked)
        blind_names = {row["segment"]: row for row in blind["segments"]}
        case("能力不支持：无工具通道不递 references",
             blind_names["references/here.md"]["reason"] == "capability_no_tools")
        case("能力画像：窗口粗档给出大／中／小之一",
             blind["capability"]["window"] in (WINDOW_LARGE, WINDOW_MEDIUM, WINDOW_SMALL))

        # 未 committed 的段要报出来
        uncommitted = build(card, repo_root=root, skill_root=root, tracked=set())
        uncommitted_names = {row["segment"]: row for row in uncommitted["segments"]}
        case("仓库现状：未 committed 的卷不递",
             uncommitted_names["references/here.md"]["reason"] == "not_committed")

        # 反向用例一：故意漏一段（且把摘要改圆）⇒ 账必须报出该段整行消失。
        # 这条是「账说真话」的核心：拿账验账验不出来，必须拿卡当参照系。
        dropped = json.loads(json.dumps(first))
        dropped["segments"] = [row for row in dropped["segments"]
                               if row["segment"] != "references/here.md"]
        dropped["summary"]["total"] = len(dropped["segments"])
        dropped["summary"]["delivered"] = sum(
            1 for row in dropped["segments"] if row["delivered"])
        case("反向用例：故意漏一段（摘要改圆）⇒ 账仍报出该段消失",
             any(p["code"] == "segment_silently_dropped"
                 for p in validate(dropped, card, repo_root=root, skill_root=root)))
        case("反向用例：漏段不改摘要 ⇒ 摘要计数也报红",
             any(p["code"] == "summary_total_mismatch"
                 for p in validate(dict(dropped, summary=first["summary"]))))

        # 反向用例二：故意给坏原因 ⇒ 账必须拒
        bad = json.loads(json.dumps(first))
        for row in bad["segments"]:
            if row["segment"] == "references/absent.md":
                row["reason"] = "按需"
        problems = validate(bad)
        case("反向用例：故意给「按需」这种空话 ⇒ 账报红",
             any(p["code"] == "reason_not_specific" for p in problems))

        # 反向用例三：未交付却不给原因
        mute = json.loads(json.dumps(first))
        for row in mute["segments"]:
            if row["segment"] == "references/absent.md":
                row["reason"] = None
        case("反向用例：未交付又不给原因 ⇒ 账报红",
             any(p["code"] == "withheld_without_reason" for p in validate(mute)))

        case("干净账通过自检",
             validate(first, card, repo_root=root, skill_root=root) == [])

    failed = [item for item in cases if not item["ok"]]
    for item in cases:
        print("{} {}".format("ok  " if item["ok"] else "FAIL", item["name"]))
    print("{} / {}".format(len(cases) - len(failed), len(cases)))
    return 0 if not failed else 1


if __name__ == "__main__":
    import sys
    sys.exit(self_test())
