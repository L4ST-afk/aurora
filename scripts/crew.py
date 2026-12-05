#!/usr/bin/env python3
"""船员配置（crew）—— 角色偏好的持久化与可用性重问。

## 为什么要有这个文件

2026-11-25 的一次真实事故：operator 用 `setup.py --yes` 接入仓库，角色问话被静默跳过，
于是拿到一张 `approval_policy: none` 的卡——**没有船长**。为了让它跑绿，operator 自己编了
两条 `python3 -c "...print(pass)"` 当评审席。这正是 `references/首航问话.md` 第 28 行
明令禁止的「恒 0 的船长」：整道闸变装饰，退出码替代了「它有没有能力说不」。

根因不是 operator 不守规矩，是**流程允许了跳过**：
1. `setup.py --yes` 把「必填题」变成「静默跳过」，且不产草卡、不提醒。
2. 没有任何地方记住「这艘船谁当船长」，于是每张新卡都要重新编。
3. 没有可用性检查——角色命令指向的模型/CLI 哪天不可用了，也没人知道。

本件补这三条：**记住**、**校验**、**不可用就重问**。

## 存哪

`~/.config/aurora/crew.json`（本机固定路径，**全局共用一份**，⛔ 不再跟着仓走）。
2026-11-27 用户令：船员配置像 magpie 用量账那样外置到本机，正本/仓内只留读取接口，
换仓不再换船员。可用 `AURORA_CREW_HOME` 覆盖目录（测试隔离用，仿 `FLUENSAND_HOME`）。
旧位置 `.aurora/crew.json` 已复制到新路径，仓内那份留作备份、不再读写。
格式见 `CREW_SCHEMA`。⛔ 不收凭据——只记命令字符串与可选的 `{provider, model}` 标签。

## 三个动作

- `resolve(crew, task)`：把偏好填进卡里缺的角色字段（卡上写死的优先，⛔ 不覆盖）。
- `probe(crew)`：两级探活——① 可执行文件在不在；② 模型真能落档吗。
- `needs_reassign(crew, probe_result)`：任一角色不可用 ⇒ True，调用方据此重问。

## 两级探活（2026-11-25 第二版）

第一版只查「命令第一个词在 PATH 里吗」。2026-11-25 实测证明这不够：
`<exe> run --model <名>` 回 `ok:true`、正文正常，但
`contextSnapshot.provider` 是 `auto`——**模型名被静默回退，命令却成功了**。
只查可执行文件的探活会对这种情形报 `probe_ok: true`，等于假阳性。

第二级补上：角色声明了 `model: {provider, model}` 时，真跑一次最小探活，
读回执 `contextSnapshot.provider/modelId`，与声明比对。不符 ⇒ 该角色不可用。

⛔ 判据不看退出码、不看 `ok:true`——只看落档的 provider/modelId。
（依据：本地AI通道 45 号档「不可用模型静默回退 auto，⛔ 把静默换模型读成点名成功」。）

## 边界

⛔ 本件不裁决、不写 `state`、不进 `ready` 合取。它只回答「谁在船上、还活着吗」。
"""
from __future__ import annotations

import channels
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CREW_FILE = "crew.json"


def default_captain() -> dict:
    """默认船长＝当前宿主（哪个 agent 执行，哪个就是宿主）。

    只在「尚未配置」时由 load() 补入；用户显式选过的船长永远优先。
    host_seat 不替人判：没有 host-verdict.json 签字就投 abstain。
    """
    return {
        "command": "python3 " + shlex.quote(str(Path(__file__).resolve().with_name("host_seat.py")))
                   + " --role captain --reviewer-id captain-host",
        "model": {"provider": "host", "model": "宿主"},
        "scope": "默认评审席（唯一通过权）＝当前执行宿主；未签字则 abstain",
        "default": True,
    }


# 宿主代实现（2026-12-02 用户令「水手设为宿主」）：水手席可以不是一条命令。
# 这一态下引擎 ⛔ 不跑任何实现器，等宿主（**当前运行这张航卡的 agent**）亲自改文件、落
# `evidence/implement.done.json`，再 `run --resume` 续 build/test/评审。
#
# ⚠️ 「宿主」是相对概念，⛔ 不是某个固定的人／机器／模型：谁在跑这张卡，谁就是宿主。
#    所以这一态只声明「不跑命令、由当前执行者动手」，不写死任何 agent 的名字。
#
# 表达方式：`"sailor": {"kind": "host", "command": "", "model": {"provider": "host", "model": "宿主"}}`
# 为什么要有它：`implementer: "host"` 原先只能逐张卡写，换全局水手时得改 20+ 张卡；
# 而外部通道反复零落盘（qoder 502／loomy 实测两次零落盘／perch auto 卡内不执行工具），
# 「谁动手」这件事本来就有全局默认，⛔ 不该只藏在卡面。
HOST_KIND = "host"


def is_host(slot) -> bool:
    """这一席是不是「宿主代做」态（没有命令，等交接单）。"""
    return str((slot or {}).get("kind") or "").strip().lower() == HOST_KIND


def host_sailor_slot(note: str = "") -> dict:
    """宿主代实现的水手席：命令留空，模型二元组写 host/宿主（诚实标注谁在动手）。

    ⚠️ 「宿主」是**相对概念**（2026-12-02 用户令）：谁在跑这张航卡，谁就是宿主——
    不是某个固定的人、机器或模型。所以这里只声明「这一席不跑命令、由当前执行者动手」，
    ⛔ 不写死任何具体 agent 的名字。换一个 agent 接手，宿主就换了人，判据不变。
    """
    slot = {
        "kind": HOST_KIND,
        "command": "",
        "fix_command": "",
        "model": {"provider": "host", "model": "宿主"},
        "scope": "实现席＝宿主（当前运行这张航卡的 agent 亲自改文件）："
                 "⛔ 不跑命令，等 evidence/implement.done.json 后 run --resume",
    }
    if note:
        slot["note"] = note
    return slot


CREW_SCHEMA = {
    "version": 1,
    "sailor": {"command": "", "fix_command": "", "model": None},
    "captain": {"command": "", "model": None},
    "mate": {"command": "", "model": None},
    "second_mate": {"command": "", "model": None},
    "probed_at": None,
    "probe_ok": None,
}

# 角色 → 卡字段（与 references/首航问话.md 第三节的表一致）
ROLE_TO_FIELD = {
    "sailor": "implement_command",
    "captain": "review_commands",       # [0]
    "mate": "panel_commands",           # [0]
    "second_mate": "panel_commands",    # [1]
}

# 只有这两个角色是必填（首航问话.md 第 78 行：只逼两个，水手与船长）
REQUIRED_ROLES = ("sailor", "captain")

# 每席 fallback 链上限（2026-11-29 教师批「最多 5 个」）：本机活通道就几个，
# 超过 5 说明在堆积配置；超限从尾部淘汰（rotate_on_assign 内）。
FALLBACK_CAP = 5


def crew_path(repo: Path) -> Path:
    """船员配置路径：本机固定、全局共用。repo 参数保留只为兼容调用点，已忽略。"""
    import os
    home = os.environ.get("AURORA_CREW_HOME")
    base = Path(home) if home else (Path.home() / ".config" / "aurora")
    return base / CREW_FILE


def load(repo: Path) -> dict | None:
    """读船员配置。不存在返回 None（＝还没选过角）。"""
    p = crew_path(repo)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    data.setdefault("version", 1)
    # 默认只补空缺，⛔ 不覆盖显式选角；不落盘，避免把「默认」写成用户选择。
    if not ((data.get("captain") or {}).get("command") or "").strip():
        data["captain"] = default_captain()
    return data


def validate_card_crew(raw, where="crew"):
    """卡级 `crew` 段的形状（1.30.9）：只认四个角色，每席是命令串或 {command, model}。

    ⛔ 不在这里判「命令好不好用」——那是探活的事。这条只管「写没写对形状」，
    因为卡是别的会话生成的，形状错的段会在发船前变成一个看不懂的报错。
    """
    if not isinstance(raw, dict):
        raise ValueError("{} must be an object of roles".format(where))
    allowed = {"sailor", "captain", "mate", "second_mate"}
    unknown = [key for key in raw if key not in allowed]
    if unknown:
        raise ValueError("{} 里不认这些角色：{}（只认 {}）".format(
            where, ", ".join(map(str, unknown)), "／".join(sorted(allowed))))
    for role, slot in raw.items():
        if isinstance(slot, str):
            if not slot.strip():
                raise ValueError("{}.{} 是空命令".format(where, role))
            continue
        if not isinstance(slot, dict):
            raise ValueError("{}.{} 必须是命令字符串或 {{command, model}}".format(where, role))
        # 宿主态：命令必须为空（这一席不跑命令），kind 只认 host。
        # ⛔ 别允许「kind=host 又带一条命令」——那会让「谁动手」变成两说。
        kind = str(slot.get("kind") or "").strip().lower()
        if kind and kind != HOST_KIND:
            raise ValueError("{}.{}.kind 只认 \"host\"（宿主代实现），收到 {!r}".format(where, role, slot.get("kind")))
        if kind == HOST_KIND and str(slot.get("command") or "").strip():
            raise ValueError("{}.{} 声明了 kind=host 又写了 command：宿主态不跑命令，二选一".format(where, role))
        command = slot.get("command")
        if command is not None and (not isinstance(command, str) or not command.strip()):
            if kind == HOST_KIND:
                continue
            raise ValueError("{}.{}.command 必须是非空字符串".format(where, role))
        model = slot.get("model")
        if model is not None:
            if (not isinstance(model, dict)
                    or not isinstance(model.get("provider"), str)
                    or not isinstance(model.get("model"), str)):
                raise ValueError("{}.{}.model 必须是 {{provider, model}}".format(where, role))
    return raw


def merge_card_crew(base, task):
    """卡上的 `crew` 段盖在全局那一份之上（1.30.9）。返回 (crew, overridden_roles, is_card_override)。

    base=None 也表示「尚未配置」：仍补默认宿主船长，但不虚构水手。
    

    ⛔ 只盖、不合并字段：卡上写了某席，就以卡上那一席整段为准（免得「命令取自卡、模型取自全局」
       这种半合并造出一对根本不存在于任何一处的组合）。没写的席仍用全局。
    """
    card = (task or {}).get("crew")
    if not card:
        if base is None:
            return {"captain": default_captain()}, [], False
        return base, [], False
    merged = json.loads(json.dumps(base or CREW_SCHEMA))
    if not ((merged.get("captain") or {}).get("command") or "").strip():
        merged["captain"] = default_captain()
    overridden = []
    for role, slot in card.items():
        merged[role] = {"command": slot} if isinstance(slot, str) else dict(slot)
        overridden.append(role)
    # 卡级船员的探活结果⛔ 不许写回全局 crew.json（那是另一条船的账）
    merged["_card_override"] = True
    merged["probe_cache"] = None
    # 卡级→全局回落（2026-11-29 教师令）：卡上覆盖了某席、但该席推不下去时，
    # 应回落到全局配置——按**单一角色**颗粒度，把全局该席追加为卡席 fallback
    # 链的最后一环（卡自己的 fallback 优先，全局兜底）。⛔ 只对**卡上覆盖的席**做
    # （未覆盖的席本来就是全局那席，给它接兜底＝自己→自己）；⛔ 不写回全局盘；
    # 全局那席与卡席同命令时不重复收。
    for role in overridden:
        slot = merged.get(role) or {}
        g_slot = (base or {}).get(role) or {}
        g_cmd = (g_slot.get("command") or "").strip()
        if not g_cmd or g_cmd == (slot.get("command") or "").strip():
            continue
        chain = [dict(a) for a in (slot.get("fallback") or [])]
        if any((a.get("command") or "").strip() == g_cmd for a in chain):
            continue
        g_alt = {"command": g_cmd}
        if g_slot.get("model"):
            g_alt["model"] = dict(g_slot["model"])
        chain.append(g_alt)
        slot["fallback"] = chain[:FALLBACK_CAP]
    return merged, sorted(overridden), True


def load_for(repo: Path, task):
    """发船时这一张卡该用哪套船员：全局打底，卡上覆盖。"""
    return merge_card_crew(load(repo), task)


def save(repo: Path, crew: dict) -> Path:
    p = crew_path(repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(crew, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def missing_roles(crew: dict | None) -> list[str]:
    """哪些必填角色还没定。crew 为 None ⇒ 两个都缺。"""
    if not crew:
        return list(REQUIRED_ROLES)
    out = []
    for role in REQUIRED_ROLES:
        slot = crew.get(role) or {}
        # 宿主态没有命令是**正常的**：这一席本来就不跑命令（等交接单）。
        # ⛔ 别把它读成「必填角色未定」——那会让 crew 闸把整船拦在发船前。
        if is_host(slot):
            continue
        if not (slot.get("command") or "").strip():
            out.append(role)
    return out


def _first_token(command: str) -> str:
    """按 shell 引号和转义读取**真正要跑的可执行文件**，跳过前置包装。

    2026-11-25 修：relay 命令形如 `AUR_PROMPT="含空格与 $PWD 的长串" python3 -c '...'`。
    旧版 `cmd.split()` 会把引号串拆碎，`$PWD` 被当首词 ⇒ 判「找不到可执行文件」。
    2026-12-03：改走 shlex，装到带空格的目录（`Application Support`）也能认出来。
    2026-12-04 修（真事故）：只剥 `VAR=…` 不够。装具命令为了钉住工作区写成
    `cd ${AURORA_WORKTREE} && /opt/homebrew/bin/opencode run …`，`cd` 是 shell 内建，
    于是 exe 被读成 `cd`（主仓里根本不存在），探活恒判 false、整条水手席被拦在发船前。
    现在按 shell 语义跳过前置包装：`VAR=…`、`cd …`、`env`、`timeout`／`gtimeout`、
    `nohup`／`exec`／`command`／`time`／`builtin`，剥完再取首词。
    """
    words = shlex.shlex(command or "", posix=True)
    words.whitespace_split = True
    words.commenters = ""
    try:
        tokens = list(words)
    except ValueError:  # 命令名前的引号或转义不完整
        return ""
    sep = {"&&", "||", ";", "&", "|"}
    i, n = 0, len(tokens)
    while i < n:
        word = tokens[i]
        if re.match(r"[A-Za-z_][A-Za-z0-9_]*=", word):
            i += 1
            continue
        if word in ("nohup", "exec", "command", "time", "builtin"):
            i += 1
            continue
        if word == "env":
            i += 1
            while i < n and (re.match(r"[A-Za-z_][A-Za-z0-9_]*=", tokens[i])
                             or tokens[i].startswith("-")):
                # `env -u NAME` / `env --unset=NAME` 这类带值的开关要多吞一格
                if tokens[i] in ("-u", "-C", "--unset", "--chdir"):
                    i += 2
                else:
                    i += 1
            continue
        if word in ("timeout", "gtimeout"):
            i += 1
            while i < n and tokens[i].startswith("-"):
                if tokens[i] in ("-s", "-k", "--signal", "--kill-after"):
                    i += 2
                else:
                    i += 1
            if i < n:      # 时长
                i += 1
            continue
        if word == "cd":
            i += 1
            while i < n and tokens[i] not in sep:
                i += 1
            if i < n:      # 跳过 && / ; 之类分隔符
                i += 1
            continue
        return word
    return ""


def probe_role(slot: dict) -> dict:
    """判一个角色是否还可用。

    三级：
    ① 命令的第一个词能在 PATH 里找到（或本身是可执行路径）——便宜，先做。
    ② 若角色声明了 `model: {provider, model}`，真跑一次最小探活，比对落档。
    ③ 若角色是评审席（captain/mate），检查它有没有读文件/跑命令的能力。

    ⛔ 第二级不看退出码、不看 `ok:true`：只看回执 `contextSnapshot` 里的
    `provider` / `modelId`。模型名不可用时 CLI 会静默回退 auto 并照样回 ok:true，
    这正是「假阳性」的来源（本地AI通道 45 号档）。

    ⛔ 第三级防的是另一种假阳性：评审席跑在 `--mode ask` 里，没有读文件与跑命令的
    工具，于是它只能说「我看不到，不能判」——但进程退出码是 0，`legacy_all` 把
    「进程退出了」读成「评审通过了」。2026-11-25 实测：gemini 船长在 ask 模式下
    明确判 fail（「Ask mode 无读取与执行工具」），天明渡却记 review=pass。
    """
    if is_host(slot):
        # 宿主席：没有可执行文件可查，也没有模型可探——它不是一个进程。
        # 判据只能是「这一席声明了谁动手」，⛔ 不假装跑通了一次命令。
        #
        # ⚠️ 四个角色的「宿主态」等的东西不一样（2026-12-02 语义扩到全席）：
        #   实现席等 evidence/implement.done.json（交接单）；
        #   评审席等 evidence/host-verdict.json（签字）——它必须有人投票，
        #   所以命令不是空的，而是 host_seat.py；这里只负责说清「在等什么」。
        declared = (slot or {}).get("model") if isinstance((slot or {}).get("model"), dict) else {}
        _role = str((slot or {}).get("role") or "")
        if _role in ("captain", "mate", "second_mate"):
            _waiting = "等当前宿主在 evidence/host-verdict.json 签字（没签就 abstain）"
        else:
            _waiting = "等 evidence/implement.done.json 后 run --resume"
        return {"ok": True, "exe": "host", "host": True,
                "model": {"ok": True,
                          "provider": str(declared.get("provider") or "host"),
                          "model": str(declared.get("model") or "宿主")},
                "reason": "宿主态：不跑外部命令，" + _waiting}
    command = (slot or {}).get("command") or ""
    exe = _first_token(command)
    if not exe:
        return {"ok": False, "reason": "命令为空",
                "fix": "给这一席填一条命令：`aurora crew assign --say \"<角色> 用 <模型>\"`；"
                       "要实现交给宿主就写 `--sailor-host`"}
    found = shutil.which(exe)
    if not found and not Path(exe).exists():
        reason = f"找不到可执行文件 {exe!r}（PATH 里没有）"
        return {"ok": False, "reason": reason, "fix": probe_fix_for(reason)}

    result = {"ok": True, "exe": found or exe}

    # ② 模型级探活（仅在角色声明了 model 时）
    declared = (slot or {}).get("model") or None
    if declared:
        # 2026-12-05 修：`model` 允许两种写法——dict {"provider","model"}（探活能核落档），
        # 或裸字符串 "wb/hy4flash-free"（人手写 crew.json 时最自然的写法）。
        # 旧代码直接 `dict(declared)`，遇到字符串抛 ValueError，整个探活线程炸掉，
        # 界面只显示「探活线程炸了」——人以为是通道坏了，其实是配置形状没设防。
        # ⛔ 字符串不猜 provider：拆不出 provider 就如实说「核不了落档」，不假装核过。
        if isinstance(declared, str):
            _raw = declared.strip()
            _prov, _, _mod = _raw.partition("/")
            if _mod:
                declared = {"provider": _prov, "model": _mod}
            else:
                declared = {"provider": "", "model": _raw}
        elif isinstance(declared, dict):
            declared = dict(declared)
        else:
            declared = {"provider": "", "model": str(declared)}
        declared["_role"] = str((slot or {}).get("role") or "")
        model_result = probe_model(command, declared)
        result["model"] = model_result
        if model_result.get("needs_gui_probe"):
            # 2026-11-27 修：GUI 席的「档位只能宿主核」以前也写 ok=False，
            # 界面照 ok 上色 ⇒ 显示成「未通过」，与 references/doubao-mode.md 的三态表
            # （needs_gui_probe＝放行并标「待核」）自相矛盾。这里改成 ok=None + pending_host：
            # 既不是通过、也不是不可用，⛔ 不拿 False 去填「还没核」这个空。
            result["ok"] = None
            result["pending_host"] = True
            result["reason"] = model_result.get("reason", "档位待宿主读界面确认")
            result["fix"] = probe_fix_for(result["reason"], model_result)
            return result
        if model_result.get("landing_unverifiable"):
            # 「跑通了、落档核不到」既不是 ✓ 也不是 ✗（1.30.41）：references/crew.md 的
            # 三态表写的是「放行并记账」，而 probe() 只按 ok is False 收硬失败 ⇒ 界面打 ✗。
            # 纯正文的执行器就是这种：回执不带模型身份。这里同样改成 ok=None + unverifiable。
            result["ok"] = None
            result["unverifiable"] = True
            result["reason"] = model_result.get("reason", "落档无法自证")
            result["fix"] = probe_fix_for(result["reason"], model_result)
            return result
        if not model_result.get("ok"):
            result["ok"] = False
            result["reason"] = model_result.get("reason", "模型探活失败")
            # 探活失败给修法（A·B3）：⛔ 不只报「不可用」，每条都要能直接照做。
            result["fix"] = probe_fix_for(result["reason"], model_result)

    # ③ 评审席能力探活：能不能读文件、能不能跑命令
    if (slot or {}).get("role") in REVIEW_ROLES or (slot or {}).get("needs_tools"):
        cap = probe_review_capability(command)
        result["capability"] = cap
        if not cap.get("ok"):
            result["ok"] = False
            result["reason"] = cap.get("reason", "评审席没有读/跑能力")
            result["fix"] = ("评审席必须能读文件、能跑命令。修法：① 命令里加 `--mode agents`（⛔ 不是 ask）；"
                             "② 豆包席改用电脑版 + 「本地电脑」档位 + 全部允许；"
                             "③ 换一席能读 worktree 的 harness")
    return result


# 评审席角色：必须有读文件与跑命令的能力，否则评不了
REVIEW_ROLES = ("captain", "mate", "second_mate")


def probe_review_capability(command: str) -> dict:
    """检查评审命令有没有读文件/跑命令的能力。

    判据分两类，⛔ 不能一刀切（2026-11-25 修）：
    - **声明了能力参数的命令**（本机配置 `capability`，如 `<exe> run ... --mode ask`）：
      没有文件与命令工具；`--mode agents`／`plan` 有。没写 `--mode` 一律拒——
      默认档未必带工具，而「凭上下文猜」投出来的票不是证据。
    - **本地脚本**（`python3 scripts/review.py` 之类）：它自己就是跑在本机的程序，
      读文件跑命令是它的本职，⛔ 不该要求它写 `--mode`。判过。

    ⚠️ 上一版对**所有**命令都要求 `--mode agents`，会把合法的本地脚本评审判死——
    那是把某一家的档位概念硬套到别的执行器上。

    ⛔ 本件不跑真活验证它「真的读了」——那要花钱且要构造场景。
    它只拦最确定的一种错：把评审席放进一个明确没有工具的档位。
    """
    cmd = (command or "").strip()
    if not cmd:
        return {"ok": False, "reason": "评审命令为空"}
    if "review_bridge.py" in cmd:
        return {"ok": True, "mode": "bridge",
                "note": "review_bridge.py：本地读 diff/证据再外发，工具能力由桥保证，不适用 --mode"}
    exe, spec = _harness_and_spec(cmd)
    cap = (spec or {}).get("capability")
    if not isinstance(cap, dict):
        # 本机配置没声明「这一席的能力由哪个参数决定」⇒ 当它是本地脚本：读文件跑命令是本职。
        return {"ok": True, "mode": "local-script",
                "note": "本地脚本评审：读文件/跑命令是它自己的事，不适用 --mode 判据"}
    flag = str(cap.get("flag") or "--mode")
    allow = [str(x) for x in (cap.get("allow") or ["agents", "plan"])]
    deny = [str(x) for x in (cap.get("deny") or ["ask"])]
    hit_deny = next((x for x in deny if f"{flag} {x}" in cmd), None)
    if hit_deny:
        return {
            "ok": False,
            "reason": (f"评审席跑在 {flag} {hit_deny} 里：没有读文件/跑命令的工具，只能凭上下文猜。"
                       f"改成 {flag} {allow[0]}。⛔ 否则它说「看不到不能判」时退出码仍是 0，"
                       "legacy_all 会把「进程退出了」读成「评审通过了」。"),
        }
    hit_allow = next((x for x in allow if f"{flag} {x}" in cmd), None)
    if hit_allow:
        return {"ok": True, "mode": hit_allow}
    # 没写这个参数：默认档未必带工具，拒。
    return {
        "ok": False,
        "reason": (f"评审命令没声明 {flag}。默认档未必带读文件/跑命令的工具，"
                   f"评审会退化成「凭上下文猜」。显式写 {flag} {allow[0]}。"),
    }


# 探活用的最小提示：只要两个字，够短，不烧钱
PROBE_PROMPT = "只回两个字：在的"


# 探活失败 → 具体修法（A·B3，2026-11-27 加）。
# 为什么要有：以前只报「不可用」，人拿到一句结论不知道下一步敲什么。
# ⛔ 这里只给修法文本，不改任何判定：`ok` 仍由 probe_model 算。
PROBE_FIX = {
    "model_fallback": (
        "模型没落档（命令里写了 --model，回执却是 auto 或别的）。"
        "修法：① 把角色命令里的 --model 换成该 harness 真有的名字（`aurora crew models --role <角色>` 看候选）；"
        "② 或把 model 声明改成回执里实际那个；③ 换一席：`aurora crew assign --say \"<角色> 用 <另一个模型>\"`"
    ),
    "landing_unverifiable": (
        "这一席跑通了、有正文，但该 harness 的回执不带模型身份，落档无法自证。"
        "这不是「不可用」，是「核不到」——天明渡会放行并记账。"
        "要真核：换一个回执带 provider/modelId 的快照型 harness，或接受「放行记账」这个状态。"
    ),
    "gui_probe": (
        "豆包 GUI 席只能靠接管：⓪ 先把 App 停在「工作」首页——CLI 起手要点「新工作任务」，"
        "找不到就直接 EXIT=2（⛔ 不是重试能好的，也不是档位问题）；"
        "然后三步：① 用 general_computer_use 打开 AUR_SEAT 指的会话；"
        "② 读会话头部模型标签；③ 把 __AUR_LANDING__{\"provider\":\"doubao\",\"model\":\"<标签>\"} "
        "写进读回文件末行，再跑 `aurora crew landing --role <角色> --file <读回文件>` 复核。"
        "⛔ 落档前这一席显示「待核」而不是「未通过」：没核过 ≠ 不可用，发船不拦它。"
    ),
    "worktree_unreadable": (
        "评审席读不到本机 worktree（豆包浏览器窗口的「本地电脑」点不出来）。三步："
        "① 改用豆包电脑版（com.bot.pc.doubao）而不是浏览器窗口；"
        "② 在该 App 的「工作任务」会话里，档位选「本地电脑」；③ 权限设「全部允许」，再重跑探活。"
    ),
    "exe_missing": (
        "命令第一个词在 PATH 里找不到。修法：① 把那个 CLI 装进 PATH 并 `which <名字>` 验一下；"
        "② 或把角色命令改成绝对路径；③ 或换一席。"
    ),
    "timeout": (
        "探活超时。修法：① 先手动跑一次那条命令看它是不是真在等网络；"
        "② 换一个响应快的模型；③ 确认本地 relay／服务在跑。"
    ),
}


def probe_fix_for(reason: str, model_result: dict | None = None) -> str:
    """把探活失败翻成一条可执行的修法（A·B3）。⛔ 只读文本，不改判定。"""
    model_result = model_result or {}
    if model_result.get("needs_gui_probe"):
        return PROBE_FIX["gui_probe"]
    if model_result.get("landing_unverifiable"):
        return PROBE_FIX["landing_unverifiable"]
    text = str(reason or "")
    if "超时" in text:
        return PROBE_FIX["timeout"]
    if "找不到可执行文件" in text:
        return PROBE_FIX["exe_missing"]
    if "模型没落档" in text or "落档" in text:
        return PROBE_FIX["model_fallback"]
    return "先手动跑一次该角色命令看报什么；`aurora crew probe` 有逐席明细"


def _say(msg: str) -> None:
    """探活期间的进度行。⛔ 写 stderr：stdout 要留给机器读的 JSON。

    2026-11-25 加（用户令）：探活要几十秒，全程静默时人以为卡死了。
    """
    try:
        sys.stderr.write(f"    │ {msg}\n")
        sys.stderr.flush()
    except (BrokenPipeError, ValueError):
        pass


def _run_streaming(cmd: str, timeout: int, label: str, quiet: bool = True) -> tuple:
    """跑一条命令，**边跑边报进度**，返回 (stdout, stderr, exit)。

    ⛔ 不用 subprocess.run(capture_output=True)：那是全程阻塞，几十秒屏幕零输出。
    做法同 aurora.run_command：读线程逐行读、逐行攒。

    `quiet=True`（探活默认）：**不逐行回显**。探活命令带 `--json`，输出是几百行
    机器结构（events/segments/contextSnapshot），逐行回显等于往屏幕上倒垃圾——
    那不是「有日志」，那是「有噪音」。改为**心跳**：每 10 秒报一行「还在跑，已等 N 秒」。
    `quiet=False`：逐行回显（给人类可读的命令用）。
    """
    import threading as _th
    out_buf, err_buf = [], []
    last = [time.monotonic()]
    proc = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            stdin=subprocess.DEVNULL, bufsize=1)

    def _pump(stream, sink, tag):
        try:
            for line in iter(stream.readline, ""):
                sink.append(line)
                last[0] = time.monotonic()
                if quiet:
                    continue
                shown = line.rstrip("\n")
                if len(shown) > 200:
                    shown = shown[:200] + " …"
                if shown.strip():
                    _say(f"{tag} {shown}")
        except (ValueError, OSError):
            pass
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    t1 = _th.Thread(target=_pump, args=(proc.stdout, out_buf, label), daemon=True)
    t2 = _th.Thread(target=_pump, args=(proc.stderr, err_buf, label), daemon=True)
    t1.start(); t2.start()

    # 心跳：静默 10 秒报一次。⛔ 只报「还在跑」，不解释、不猜结果。
    started = time.monotonic()
    while True:
        try:
            proc.wait(timeout=10)
            break
        except subprocess.TimeoutExpired:
            waited = int(time.monotonic() - started)
            if quiet and time.monotonic() - last[0] >= 10:
                # 航海语气（2026-11-25 用户「航海日志没显示」）：等待时也保持船在动的感觉。
                # ⛔ 只写船此刻的样子与已等多久，不猜结果、不报裁决。
                _say(f"│ {label} 测深中，已等 {waited}s / 上限 {timeout}s（船未搁浅）")
            if waited >= timeout:
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
                t1.join(timeout=2); t2.join(timeout=2)
                raise subprocess.TimeoutExpired(cmd, timeout)

    t1.join(timeout=3); t2.join(timeout=3)
    return "".join(out_buf), "".join(err_buf), proc.returncode


# 档位词：声明成「让 CLI 自己挑」的写法。本机配置里各执行器的 `tiers` 并进来，
# 再并一组各家通用的档位词——仓里只放通用词，不点厂商。
GENERIC_TIER_WORDS = ("auto", "default", "standard", "standard 1m", "pro", "pro 1m",
                      "max", "high", "medium", "low")


def _harness_and_spec(command: str) -> tuple[str, dict]:
    """命令里第一个出现在本机执行器表的可执行名 → (名字, 规格)。认不出返回 ("", {})。"""
    table = channels.harness_table() or {}
    for tok in re.split(r"[\s;&|]+", str(command or "") + " "):
        name = os.path.basename(tok.strip("'\""))
        spec = table.get(name) if name else None
        if isinstance(spec, dict):
            return name, spec
    return "", {}


def _tier_words() -> set[str]:
    words = {w.lower() for w in GENERIC_TIER_WORDS}
    for spec in (channels.harness_table() or {}).values():
        for tier in (spec.get("tiers") or []) if isinstance(spec, dict) else []:
            words.add(str(tier).strip().lower())
    return words


def _kind_of(harness: str) -> str:
    """外部执行器的回执形状：`json_snapshot`／`json_cli`／`plain`／`marked`。

    形状表不在仓里：每个执行器的形状、以及它叫什么，写在本机
    `~/.aurora/channels.json` 的 `harnesses` 段（键＝可执行文件名）。
    仓里只剩「怎么读这四种形状」，不剩「你是谁」。
    """
    entry = channels.harness_table().get(harness) or {}
    return str(entry.get("kind") or "")


def _harness_of(command: str) -> str:
    """判一条角色命令走哪个执行器。⛔ 按命令内容判，不按声明的 model 猜。

    顺序即优先级：
    1. 本仓自带的三种壳：GUI 席（`AUR_GUI=1`）、评审桥／宿主席（命令本身就是脚本）、
       本机 relay（直发 :8994 的 messages 形状）。
    2. 本机配置里的执行器表：取命令里出现的第一个可执行文件名去表里查。
    3. 豆包桌面 CLI。
    认不出就返回 `unknown`，⛔ 猜一个。
    """
    cmd = (command or "").strip()
    if "AUR_GUI=1" in cmd:
        # GUI 席：一席一会话，档位在界面里选；判据只看环境变量前缀。
        return "doubao_gui"
    # 桥名单按**词**比，不按子串比（2026-12-04，aurora-qoder-review-harness-p1-p2 实现席）。
    # 子串比会把 `qoder_reviewer.py`（多一个 er）也认成桥——名字像不等于同一个脚本，
    # 认错了就等于让一个不存在的桥去签落档。切词后逐个比，负例自然不中。
    # 按 basename 比：命令里可能是绝对路径（`/Users/x/.aurora/bin/oc_sailor.py`），
    # 切词后 token 是整条路径，直接比文件名会漏。取最后一段再比。
    _tokens = {t.rsplit("/", 1)[-1] for t in re.split(r"[\s;&|]+", cmd) if t}
    if _tokens & {"review_bridge.py", "host_seat.py", "oc_review.py",
                  "qoder_review.py", "oc_sailor.py", "wb_sailor.py",
                  "wb_review.py"}:
        # 评审桥／宿主席／水手桥：命令本身是桥，落档由桥打印 `__AUR_LANDING__`。
        # 2026-12-04 加 oc_sailor.py：opencode 那批免费档（nemotron 等）有手能写，
        # 但命令形状与 qoder2／豆包都不同，只能走桥；桥自己打落档标记。
        # 2026-12-05 加 wb_sailor.py：wb 直连 SSE（绕开 oc run 挂死）。同形——桥自己
        # 2026-12-05 加 wb_review.py：评审侧同一条直连路（qoder 403、relay URLError 时兜底）。
        # 打 `__AUR_LANDING__`，落档由桥代做（直连模型没有手）。
        return "bridge"
    # 直发端点：只认本机配置里出现过的主机/端口（仓里不写 8993／8994 这类指纹）。
    relay = str(channels.cli_spec().get("relay") or "")
    relay_host = relay.split("://")[-1].split("/")[0]
    if relay_host and relay_host in cmd and ("messages" in cmd or "mavis" in cmd):
        return "relay"
    for _ident in channels.channel_ids():
        _ep = str(channels.endpoint(_ident) or "")
        _host = _ep.split("://")[-1].split("/")[0]
        if _host and _host in cmd and ("chat/completions" in cmd or "/v1/" in cmd):
            # 本机回环上的 OpenAI 形状桥：形状与评审桥同（读 `__AUR_LANDING__`）。
            return "bridge"
    if re.search(r"(^|[\s;&|/])cli-anything-doubao", cmd + " "):
        # 豆包桌面 CLI：回执只有正文与用时，不带模型身份 ⇒ landing_unverifiable。
        # 先于表判：本机表里可能也有它，但两处口径必须一致。
        return "doubao"
    table = channels.harness_table()
    for token in re.split(r"[\s;&|]+", cmd):
        name = os.path.basename(token.strip("'\""))
        if name and name in table:
            return name
    if re.search(r"(^|[\s;&|/])cli-anything-doubao", cmd + " "):
        # 豆包桌面 CLI：回执只有正文与用时，不带模型身份 ⇒ landing_unverifiable。
        return "doubao"
    return "unknown"


def _model_ok(actual: str, expect: str) -> bool:
    """落档模型名比对：允许网关前缀不同，模型名必须逐字相等。

    `openrouter/deepseek/deepseek-v4.1-flash` 与 `deepseek/deepseek-v4.1-flash`
    是同一模型走不同网关；⛔ 放宽的是前缀，不是名字。
    """
    if actual == expect:
        return True
    if bool(actual) and (actual.endswith("/" + expect) or expect.endswith("/" + actual)):
        return True
    # GUI 席的标签是**显示名**，命令里的 tier 是**内部 id**：`Kimi Pro` 与 `kimi-pro`、
    # `GLM-5.3-Flash` 与 `glm 5.3 flash` 是同一档。只做「空格/连字符/大小写」归一，
    # ⛔ 不放过版本号与名字本身的差异（`flash` 与 `pro` 归一后仍不同）。
    def _norm(text: str) -> str:
        return "".join(ch for ch in str(text).lower() if ch not in " -_·／/")
    return bool(actual) and bool(expect) and _norm(actual) == _norm(expect)


def _landing_from_output(harness: str, output: str) -> tuple[str, str, bool]:
    """从一次探活输出里读出 (实际 provider, 实际 model, 这一跑成没成)。

    回执形状按 `_kind_of()` 分四类读，⛔ 不共用一套字段假设——这正是 1.22.0
    「答案在哪个字段」那条坑（§2.389）。读错字段，再好的比对也是空的。
    """
    text = output or ""
    kind = _kind_of(harness)
    if harness in ("bridge", "relay", "doubao_gui"):
        kind = "marked"
    elif harness == "doubao":
        kind = "plain"

    def _marked(default_provider: str):
        for line in reversed(text.splitlines()):
            if line.startswith("__AUR_LANDING__"):
                try:
                    obj = json.loads(line[len("__AUR_LANDING__"):])
                except ValueError:
                    return "", "", False
                return (str(obj.get("provider") or default_provider),
                        str(obj.get("model") or ""), True)
        return "", "", False

    if harness == "opencode":
        # opencode 的正文是给人看的，不带结构化回执；它把**实际**模型打在一行
        # `> build · <model>` 上（实测 2026-12-04：`> build · nemotron-3.5-lightning-free`）。
        # 只认这一行——⛔ 不把「命令里写了 --model」当成「落档核到了」。
        for line in reversed(text.splitlines()):
            m = re.match(r"^\s*>\s*build\s*[·•]\s*(\S+)\s*$", line.strip())
            if m:
                return "opencode", m.group(1), True
        return "opencode", "", bool(text.strip())

    if kind == "json_snapshot":
        payload = _extract_json(text)
        if payload is None or not payload.get("ok"):
            return "", "", False
        snap = payload.get("contextSnapshot") or {}
        return (str(snap.get("provider") or ""), str(snap.get("modelId") or ""), True)
    if kind == "marked":
        # 桥／relay／GUI 席：正文之外多打一行 `__AUR_LANDING__{…}`，只认这行标记。
        # relay 没打 provider 时记成 CLI 席（它直发的就是这一席）。
        return _marked("cli" if harness == "relay" else "")
    if kind == "json_cli":
        # 结构化流的 CLI：只有 step/text 之类，不带模型身份。
        # 跑通＋有正文 ⇒ 进程通了，但 model 留空 ⇒ landing_unverifiable，
        # ⛔ 不把「命令里写了 --model」当成「落档核到了」（§2.384 的假阳性）。
        has_text = False
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if obj.get("type") == "text" and (obj.get("part") or {}).get("text"):
                has_text = True
        return (harness, "", has_text)
    if kind == "plain":
        # 纯正文的执行器：有正文即已跑通；model 留空 ⇒ landing_unverifiable。
        return (harness, "", bool(text.strip()))
    return "", "", False


# ── 探活正文故障扫描（2026-12-05 加，假阳性修复）────────────────────────────
# 现场：qoder 通道实测 403（`inference.remoteChat.stream failed (403): {"pricingUrl":…}`），
# 但桥仍打 `__AUR_LANDING__{…model…}` 行 ⇒ `_landing_from_output` 读到落档就 ran_ok=True
# ⇒ `_model_ok` 匹配上 ⇒ probe_model 报 `ok: True`。于是 crew probe 印「全员可用」，
# 真跑却 403，卡发上去白烧 attempt。**「桥打了落档行」≠「通道可用」。**
# 这里在判 ok 之前扫一眼正文：命中通道级硬错就压成不可用。
# ⛔ 正本签名表在 aurora.py::CHANNEL_FAULT_SIGNATURES（全表，含模型下线／CDP 等运行期签名）；
#    探活只核「通道级硬错」这一窄类，且 crew 被 aurora import、不能反向 import（循环），
#    故此处持一份探活子集。改 aurora 主表时记得同步这子集的对应项。
PROBE_FAULT_SIGNATURES = (
    "failed (403)", "(403)", "pricingurl",
    "401 unauthorized", "invalid api key", "token expired",
    "usage limit reached", "free usage limit reached", "quota exceeded",
    "rate limit exceeded", "fair-use limit reached",
    "credential_missing", "no available channel", "your session needs a refresh",
    "isn't available right now", "is not available right now", "pick another model",
    "model not available", "model_not_found", "invalid model",
)


def _probe_fault_hit(output: str) -> str | None:
    """探活正文命中通道级硬错就返回命中的那一条；没命中返回 None。

    与 aurora.channel_fault_signature 同源口径：认报错原文子串，⛔ 不看退出码、
    ⛔ 不认厂商／模型名。探活正文是错误回执 ⇒ 这一席「现在不可用」，不是「核过」。
    """
    low = (output or "").lower()
    if not low.strip():
        return None
    for sig in PROBE_FAULT_SIGNATURES:
        if sig in low:
            return sig
    return None


def _probe_cli(declared: dict, timeout: int) -> dict:
    """本机 CLI 席探活：真派一句最小问，判它能不能把话送出去。

    配方全在本机 `~/.aurora/channels.json` 的 `cli` 段：`node`／`script`／
    `model_prefix`／`app_key_env`。仓里不写解释器路径、不写模型前缀——
    这些一写就是把「装在哪、挂哪个 provider」贴出去。
    """
    spec = channels.cli_spec()
    node = str(spec.get("node") or "")
    script = str(spec.get("script") or "")
    if not node or not script:
        return {"ok": False, "reason": "本机没配 CLI 席：请在 ~/.aurora/channels.json 的 "
                                      "cli.node／cli.script 写明解释器与入口"}
    if not Path(node).exists():
        return {"ok": False, "reason": f"解释器不存在（{node}）：这一席要求的运行时没装"}
    model = str(declared.get("model") or "")
    prefix = str(spec.get("model_prefix") or "")
    model_id = model if "/" in model else (f"{prefix}/{model}" if prefix else model)
    key_env = str(spec.get("app_key_env") or "")
    env_prefix = f'{key_env}="${{{key_env}:-oauth-relay}}" ' if key_env else ""
    cmd = (f'{env_prefix}"{node}" "{script}" exec --cwd /tmp --prompt-mode work '
           f'--model "{model_id}" "{PROBE_PROMPT}" < /dev/null')
    try:
        out, err, rc = _run_streaming(cmd, min(timeout, 180), "[cli] probe")
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": f"CLI 席探活超时（{min(timeout, 180)}s）"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"CLI 席探活起不来：{exc}"}
    text = (out or "").strip()
    if not text:
        tail = (err or "").strip().splitlines()
        return {"ok": False, "reason": (f"CLI 席探活没回话（rc={rc}）："
                                        f"{tail[-1][:120] if tail else '无输出'}")}
    return {"ok": False, "landing_unverifiable": True,
            "provider": "cli", "model": "",
            "reason": (f"这一席的回执不带模型身份字段，无法核落档（声明 "
                       f"{declared.get('provider')}/{model}）；这一席跑通了"
                       f"（回话「{text.splitlines()[0][:20]}」），但「落档对不对」不能自证")}


def _uses_local_cli_recipe(command: str) -> bool:
    """这条命令是不是**本机 CLI 席**（mcode 那一套 `node <script> exec`）的配方。

    2026-12-04 修（用户令「豆包还是不能作为水手？」）：旧判据是「kind==plain 且本机配了
    cli.script 就走 _probe_cli」。它把**所有** plain 型执行器都当成 mcode 那一席，于是
    豆包（doubao-cli，也是 plain）被劫持去跑 `node cli.js exec`，报的是 mcode 的错
    （rc=4 npm rebuild），豆包自己的命令一次都没被执行 ⇒ 好席被判死。

    ⛔ 判据必须是「这条命令里真的引用了那个 script／解释器」，不是「本机配了 script」——
    后者是本机配置，不是这一席的命令。抽成独立函数是为了自检能直接钉它（自检用夹具
    通道，读不到使用者本机的 harness 表）。
    """
    cmd = command or ""
    spec = channels.cli_spec()
    script = str(spec.get("script") or "")
    node = str(spec.get("node") or "")
    if not script and not node:
        return False
    if script and (script in cmd or os.path.basename(script) in cmd):
        return True
    return bool(node) and node in cmd


def probe_model(command: str, declared: dict, timeout: int = 180, say=None) -> dict:
    """真跑一次，比对回执里的落档模型与声明是否一致。

    做法：把角色命令里的任务替换成最小提示，按 harness 构造探活命令，
    从**该 harness 自己的回执字段**读落档，与声明比对。
    ⛔ 不改角色的其它参数（--model / --mode 原样保留）。
    ⛔ 不看退出码、不看 ok:true——只看落档（本地AI通道 45 号档）。

    `say` 可注入：自检里的**夹具探活**不该把横幅打进被测卡的 test 日志。
    12-05 荣新号 61202QC 实测：自检三段夹具探活把「探活 sx gemini/gemini-4-hydrogen」
    原样写进卡日志三次，看起来像这趟卡在测 gemini，实际一次网络请求都没发。
    """
    _emit = say or _say
    expect_provider = str(declared.get("provider") or "")
    expect_model = str(declared.get("model") or "")
    if not expect_provider or not expect_model:
        return {"ok": False, "reason": "model 声明缺 provider 或 model"}

    harness = _harness_of(command)
    if _kind_of(harness) == "plain" and _uses_local_cli_recipe(command):
        # 1.30.41：本机 CLI 席不再「一律判不可用」。2026-11-27 实测，经本机 OAuth 桥
        # （:8994，吃桌面 App 的额度）配成 custom provider 之后，
        # `node cli.js exec --model <本机 provider 前缀>/<模型>` 能真派活；
        # 未登录直连厂商模型才 401。探活走同一配方。
        return _probe_cli(declared, timeout)
    if harness == "unknown":
        return {"ok": False, "reason": "不认识的 harness，无法构造探活命令"}

    if harness == "doubao_gui":
        # GUI 席的档位没法靠子进程问出来：`ask` 不带 --model，回执也不带模型身份。
        # 真正的核法只有一条——宿主用 general_computer_use 打开该席会话，
        # 读会话头部模型标签，再写进 __AUR_LANDING__。子进程能做的只是把话发出去。
        # ⛔ 这里不假装「跑通就算核过」，也 ⛔ 不置 ok:true。
        return {"ok": False, "needs_gui_probe": True,
                "exe": "gcu://" + (re.search(r"AUR_SEAT=([^\s]+)", command).group(1)
                                   if re.search(r"AUR_SEAT=([^\s]+)", command) else "?"),
                "reason": ("这一席的档位要宿主读界面才能核：用 general_computer_use 打开 "
                           "AUR_SEAT 指的会话，读会话头部模型标签，把 "
                           "__AUR_LANDING__{\"provider\":\"doubao\",\"model\":\"<标签>\"} "
                           "写进读回文件末行，再跑 crew landing 复核")}

    cmd = _build_probe_command(command)
    if cmd is None:
        return {"ok": False, "reason": "无法从角色命令构造探活命令（找不到可替换的任务串）"}

    # 2026-12-04：装具命令为了钉工作区会写 `cd ${AURORA_WORKTREE}`。探活是独立进程，
    # 没人在它前面导出这些变量 ⇒ `cd` 到空路径、零输出、好席被判死。给一个一次性草稿
    # 目录把变量喂上，⛔ 不去改命令本身（探活必须走和真跑同一条命令）。
    # 2026-12-04 二次修（用户令「豆包还是不能作为水手？」）：旧写法是
    # `VAR="x" VAR2="y" <命令>`——那是**只对紧跟的那一条命令生效**的临时赋值，
    # 而且 `${VAR}` 在赋值生效之前就被 shell 展开 ⇒ `cd` 与 `--workspace` 都收到空串，
    # 豆包直接报 `--workspace requires a directory path`。改成 `export …; <命令>`，
    # 变量才是真 shell 变量，`${AURORA_WORKTREE}` 在命令任意位置都能展开。
    _scratch = tempfile.mkdtemp(prefix="aurora-probe-")
    cmd = (f'export AURORA_WORKTREE="{_scratch}" AURORA_REPO="{_scratch}" '
           f'AURORA_TASK_ID="probe"; ' + cmd)

    tag = (str(declared.get("_role") or "").strip() or "?")
    _emit(f"[{tag}] 探活 {harness} {expect_provider}/{expect_model}（最多 {timeout}s，边跑边报）")
    try:
        _out, _err, _rc = _run_streaming(cmd, timeout, f"[{tag}] probe")
    except subprocess.TimeoutExpired:
        _emit(f"探活超时（{timeout}s）")
        return {"ok": False, "reason": f"模型探活超时（{timeout}s）"}
    except Exception as exc:  # noqa: BLE001
        _emit(f"探活起不来：{exc}")
        return {"ok": False, "reason": f"模型探活起不来：{exc}"}

    actual_provider, actual_model, ran_ok = _landing_from_output(harness, _out or "")
    if _kind_of(harness) == "json_snapshot" and not ran_ok:
        # 快照型执行器特有：ok:false 要报原文（上游忙／额度／报错）
        payload = _extract_json(_out or "")
        if payload is not None and not payload.get("ok"):
            err = str(payload.get("error") or payload.get("status") or "未知")
            return {"ok": False, "reason": f"探活回执 ok:false：{err[:120]}"}
    if not ran_ok:
        head = (_out or "").strip().splitlines()
        hint = head[0][:120] if head else "（无输出）"
        return {"ok": False, "reason": f"探活没回可解析的落档：{hint}"}

    # 2026-12-05 假阳性修复：桥打了落档行 ≠ 通道可用。先扫正文有没有通道级硬错
    # （403／额度／下线），命中就压成不可用，⛔ 不让 403 席报「全员可用」。
    _fault = _probe_fault_hit(_out or "")
    if _fault:
        head = (_out or "").strip().splitlines()
        hint = head[0][:120] if head else "（无输出）"
        return {"ok": False, "channel_fault": _fault,
                "reason": (f"探活正文是通道错误回执（命中 {_fault!r}），不是可用回话："
                           f"这一席现在不可用，去换席或等额度重置，⛔ 别改代码。原文首行：{hint}")}

    if not actual_model and _kind_of(harness) in ("plain", "json_cli") or (
            not actual_model and harness in ("doubao", "bridge")):
        # 跑通了但回执不报模型身份 ⇒ 落档无法自证。⛔ 不报 ok:true 冒充核过。
        return {"ok": False, "landing_unverifiable": True,
                "reason": (f"{harness} 回执不带模型身份字段，无法核落档 "
                           f"（声明 {expect_provider}/{expect_model}）；"
                           "这一席跑通了，但「落档对不对」不能自证——"
                           "⛔ 别把命令里写了 --model 当成核过")}

    if actual_model and _model_ok(actual_model, expect_model):
        return {"ok": True, "provider": actual_provider, "model": actual_model,
                "gateway": actual_provider if actual_provider != expect_provider else None}

    # 档位声明（2026-12-01 加，用户令「水手改自动档」）：`--model auto/standard/pro`
    # 本来就是「让 CLI 自己挑」，落档必然是某个具体模型名，⛔ 不能拿它当「没落档」判红——
    # 那不是通道错，是声明方式不同。判据：**认档位即认它挑的那一个**，同时把实际落档
    # 记进回执（`tier` + `model`），⛔ 不静默当成点名成功。
    if actual_model and str(expect_model or "").strip().lower() in _tier_words():
        return {"ok": True, "provider": actual_provider, "model": actual_model,
                "tier": str(expect_model).strip(),
                "gateway": actual_provider if actual_provider != expect_provider else None}

    return {
        "ok": False,
        "reason": (f"模型没落档：声明 {expect_provider}/{expect_model}，"
                   f"实际 {actual_provider or '?'}/{actual_model or '?'}"
                   "（⛔ 别把 ok:true 读成点名成功）"),
        "provider": actual_provider,
        "model": actual_model,
    }


def _build_probe_command(command: str) -> str | None:
    """把角色命令里的任务串换成最小提示，并确保带 --json。

    角色命令形如：<exe> run "<长任务>" --model X --mode ask --cwd "$PWD" --json < /dev/null
    探活时把 "<长任务>" 换成 PROBE_PROMPT，其余原样。

    **2026-11-25 修**：旧版只找第一个 `"` 再找配对引号。任务串里若含 JSON 示例
    （`{"reviewer_id":"...","verdict":"pass|fail"}`），配对会在第一个内嵌 `"` 处提前断开，
    替换出一段被截断的命令 ⇒ 探活回「无输出」⇒ 好模型被判死。
    现在改成：扫出**所有**顶层引号串（双引号与单引号都认），取**最长**的那个当任务串。
    任务串天然是最长的；内嵌引号因为被外层包着，不会被当成顶层。
    """
    cmd = (command or "").strip()
    if not cmd:
        return None

    harness = _harness_of(cmd)

    if harness == "bridge":
        # 桥自带 --probe：原命令末尾追加，其余参数（provider/model/timeout）原样。
        return cmd + " --probe"

    if harness == "doubao_gui":
        # GUI 席：探活由宿主读界面完成（见 probe_model 里的 needs_gui_probe），
        # ⛔ 不给子进程探活命令——拿 CLI 发一条「在的」只能证明网通，证明不了档位。
        return None

    if harness == "doubao":
        # 角色命令把简报文件当参数传（`… seat.sh captain /tmp/captain.md`），命令里
        # 没有可替换的引号串。探活就按同一通道发一条最小问，只看通道跑不跑得通；
        # 落档仍由 _landing_from_output 判 landing_unverifiable。
        return ('cli-anything-doubao ask --mode chat '
                f'"{PROBE_PROMPT}" < /dev/null')

    if harness == "relay" or (_kind_of(harness) == "marked" and "AUR_PROMPT=" in cmd):
        # 直发 relay／标记型命令：prompt 在 `AUR_PROMPT="..."` 环境变量里，真正的代码在
        # `python3 -c '...'`。⛔ 通用逻辑会把 python3 -c 的代码当最长引号串替换掉，
        # 造出 `python3 -c "提示词"` 这种语法错误。这里只换 AUR_PROMPT 的值。
        # ⛔ 用 _top_level_quoted_spans 而不是正则：prompt 里有转义的 \"（评审票 JSON），
        #   正则的非贪婪匹配会在第一个 \" 处提前闭合，留下半截垃圾 ⇒ shell 语法错。
        m = re.search(r'AUR_PROMPT=', cmd)
        if m:
            spans = _top_level_quoted_spans(cmd)
            # 取紧跟在 AUR_PROMPT= 后面的那个引号串
            span = next((s for s in spans if s[0] == m.end()), None)
            if span:
                rebuilt = cmd[:span[0] + 1] + PROBE_PROMPT + cmd[span[1] - 1:]
                # 评审命令 print 裸正文（票能被 extract_assistant_text 抽到）；
                # 探活要读落档 model ⇒ AUR_PROBE=1 让内联代码多打一行落档标记。
                return "AUR_PROBE=1 " + rebuilt
        return None

    if _kind_of(harness) == "json_cli":
        # 结构化流的 CLI：`<exe> run --model X ... "<prompt>"`，prompt 是位置参数
        # （最长的顶层引号串）。
        # ⛔ 不能再追加 --json（已有）；保留 --standalone/--model 原样。
        spans = _top_level_quoted_spans(cmd)
        if spans:
            start, end = max(spans, key=lambda se: se[1] - se[0])
            return cmd[:start] + f'"{PROBE_PROMPT}"' + cmd[end:]
        return f'{cmd} "{PROBE_PROMPT}"'

    spans = _top_level_quoted_spans(cmd)
    if spans:
        # 最长的那个就是任务串
        start, end = max(spans, key=lambda se: se[1] - se[0])
        rebuilt = cmd[:start] + f'"{PROBE_PROMPT}"' + cmd[end:]
        # `--json` 只给吃它的执行器（json_cli／json_snapshot 已在上面各自分支处理）。
        # marked／plain 型（qoder2、qoder、豆包）不认这个开关：qoder2 实测直接
        # `error: unknown option '--json'`、零正文 ⇒ 探活判「无输出」把好席判死。
        if _kind_of(harness) in ("json_cli", "json_snapshot") and "--json" not in rebuilt:
            rebuilt += " --json"
        if "< /dev/null" not in rebuilt and "</dev/null" not in rebuilt:
            rebuilt += " < /dev/null"
        return rebuilt

    # 没有引号任务串：只在带 --model 时退回追加式
    if "--model" in cmd:
        rebuilt = f'{cmd} "{PROBE_PROMPT}"'
        if "--json" not in rebuilt:
            rebuilt += " --json"
        if "< /dev/null" not in rebuilt and "</dev/null" not in rebuilt:
            rebuilt += " < /dev/null"
        return rebuilt
    return None


def _top_level_quoted_spans(cmd: str) -> list[tuple[int, int]]:
    """扫出命令里所有顶层引号串的 [start, end) 区间（含引号本身）。

    「顶层」＝不在另一对引号内部。双引号内允许 `\\"` 转义；单引号内不认转义
    （shell 语义如此）。⛔ 不做完整 shell 解析——只要能把任务串挑出来。
    """
    spans = []
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if ch not in ('"', "'"):
            i += 1
            continue
        quote = ch
        j = i + 1
        while j < n:
            if quote == '"' and cmd[j] == "\\":
                j += 2
                continue
            if cmd[j] == quote:
                break
            j += 1
        if j >= n:
            break                      # 引号没闭合，丢掉
        spans.append((i, j + 1))
        i = j + 1
    return spans


def _extract_json(text: str) -> dict | None:
    """从命令输出里取出 JSON 对象（整段或最后一个 {...}）。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    # 退一步：从后往前找能解析的 JSON 块
    lines = text.splitlines()
    for idx in range(len(lines) - 1, -1, -1):
        chunk = "\n".join(lines[idx:])
        try:
            data = json.loads(chunk)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            continue
    return None



def config_fingerprint(crew: dict | None) -> str:
    """四席 command+model 的指纹。配置没变 ⇒ 指纹不变 ⇒ 探活结果可复用。

    只取影响「这一席跑什么」的字段：command 与 model。⛔ 不取 probed_at/probe_cache
    之类元数据，否则每次写缓存都会让指纹变、缓存永远命中不了。
    """
    import hashlib
    parts = []
    for role in ("sailor", "captain", "mate", "second_mate"):
        slot = (crew or {}).get(role) or {}
        parts.append(json.dumps({"command": slot.get("command") or "",
                                 "model": slot.get("model")},
                                ensure_ascii=False, sort_keys=True))
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def landing(crew: dict, role: str, readback: str, repo: Path | None = None) -> dict:
    """GUI 席落档复核：把宿主读回的 `__AUR_LANDING__` 行核一遍，核过才写进 probe_cache。

    为什么单开一条路：GUI 席的档位子进程问不出来（`ask` 不带 --model、回执不带模型身份），
    宿主读界面是**唯一**证据。以前探活理由里写着「跑 `aurora crew landing` 复核」，
    但这条子命令根本不存在——提示指向空气，等于让人照着做还是红的。

    口径（⛔ 一条不放宽）：
      1. 只认读回文本里的 `__AUR_LANDING__{"provider":…,"model":…}` 行，
         ⛔ 不拿 crew.json 里写的 tier／命令里的 AUR_TIER 当证据（写了不算核过）。
      2. provider 逐字比（不分大小写），model 走 `_model_ok`：只放宽网关前缀，名字不放宽。
      3. 核过才把这一席写 ok:true 并清掉 pending_host；核不过只报原因，⛔ 不顺手改成失败。
    """
    slot = (crew or {}).get(role) or {}
    if not (slot.get("command") or "").strip():
        return {"ok": False, "reason": f"没有 {role} 这一席（或命令为空）"}
    declared = slot.get("model") or {}
    if not isinstance(declared, dict) or not declared.get("model"):
        return {"ok": False, "reason": f"{role} 没声明 model，落档无从比对"}
    actual_provider, actual_model, ran_ok = _landing_from_output("doubao_gui", readback or "")
    if not ran_ok or not actual_model:
        return {"ok": False,
                "reason": ("读回文本里没有可解析的 __AUR_LANDING__ 行；"
                           "⛔ 不拿命令里写的档位当证据，重读一次界面标签再写")}
    expect_provider = str(declared.get("provider") or "")
    expect_model = str(declared.get("model") or "")
    if actual_provider and expect_provider and actual_provider.lower() != expect_provider.lower():
        return {"ok": False,
                "reason": (f"provider 对不上：声明 {expect_provider}，界面 {actual_provider}"
                           "（⛔ 名字不放宽）")}
    if not _model_ok(actual_model, expect_model):
        return {"ok": False,
                "reason": (f"档位对不上：声明 {expect_provider}/{expect_model}，"
                           f"界面 {actual_provider or '?'}/{actual_model}")}

    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cache = dict((crew or {}).get("probe_cache") or {})
    roles = dict(cache.get("roles") or {})
    seat = dict(roles.get(role) or {})
    seat["ok"] = True
    seat["pending_host"] = False
    seat["model"] = {"ok": True, "provider": actual_provider or expect_provider,
                     "model": actual_model, "landed": True}
    seat.pop("reason", None)
    seat.pop("fix", None)
    roles[role] = seat
    cache["roles"] = roles
    cache["at"] = now
    cache["ok"] = not any(v.get("ok") is False for v in roles.values())
    crew["probe_cache"] = cache
    crew["probed_at"] = now
    crew["probe_ok"] = cache["ok"]
    if repo is not None:
        save(repo, crew)
    return {"ok": True, "role": role, "provider": actual_provider or expect_provider,
            "model": actual_model, "landed_at": now, "probe_ok": cache["ok"]}


def probe_cached(crew: dict | None, ttl_seconds: int = 900, repo: Path | None = None) -> tuple[dict, bool]:
    """run 前的探活：配置没变且缓存新鲜就复用，否则真跑。

    返回 `(probe_result, from_cache)`。

    为什么需要：2026-11-25 换船员后，四席各走不同 harness，深探活要真跑四个模型，
    实测一次 run 开头就花 76 秒——屏幕全是「还在跑，已等 Ns」心跳，人以为卡死。
    探活是「这一席还活着吗」的体检，不是每次发船都要重做；配置没变、十几分钟内探过，
    复用即可。⛔ 配置一变（换模型/换命令）指纹立刻变，缓存自动失效，不会拿旧结果骗人。
    """
    fresh = config_fingerprint(crew)
    cache = (crew or {}).get("probe_cache") or {}
    if (cache.get("fingerprint") == fresh and cache.get("roles")
            and isinstance(cache.get("at"), str)):
        try:
            from datetime import datetime, timezone
            at = datetime.fromisoformat(cache["at"].replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - at).total_seconds()
            if 0 <= age <= ttl_seconds:
                result = {"ok": bool(cache.get("ok")), "roles": cache["roles"],
                          "deep": True, "from_cache": True, "cache_age_s": int(age)}
                return result, True
        except (ValueError, TypeError):
            pass  # 时间戳坏了 ⇒ 当缓存不存在，真跑
    result = probe(crew, deep=True)
    # 写回缓存（只在 repo 与 crew 都给定时；没配船员的卡不该凭空造出 crew.json）
    # ⛔ 卡级覆盖（任务卡自带 crew 段）的探活结果不写回：那会把 A 航次的船员记成全局默认。
    if repo is not None and crew is not None and not crew.get("_card_override"):
        from datetime import datetime, timezone
        crew["probe_cache"] = {
            "fingerprint": fresh,
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "ok": result.get("ok"),
            "roles": result.get("roles"),
        }
        crew["probed_at"] = crew["probe_cache"]["at"]
        crew["probe_ok"] = result.get("ok")
        try:
            save(repo, crew)
        except OSError:
            pass  # 缓存写不进去不影响本次判定
    return result, False


def reviewer_id_in_command(command: str) -> str:
    """从命令里抠 `--reviewer-id <id>` / `--reviewer-id=<id>`；没有就返回空串。

    为什么以命令为准：票面 reviewer_id 是命令里的那段 JSON 自报的，
    注册值必须与它同源，⛔ 不能靠上一次留下的字段。
    """
    try:
        args = shlex.split(str(command or ""))
    except ValueError:
        return ""
    for index, arg in enumerate(args):
        if arg == "--reviewer-id" and index + 1 < len(args):
            return args[index + 1].strip()
        if arg.startswith("--reviewer-id="):
            return arg.split("=", 1)[1].strip()
    return ""


def rotate_on_assign(slot: dict, new_command: str, new_model: dict | None = None) -> dict:
    """换首选时旧首选自动降为 fallback[0]，旧 fallback 顺位后移（2026-11-29 教师令）。

    用户用自然语言重指定角色模型时，往往指的是**全局修改**该角色——他不是要
    「丢掉旧通道」，是要「新通道当首选」。旧通道（连同它带过的 fallback 链）
    是实测排过序的可用资产，直接覆盖等于烧掉。所以：

        新首选 = 用户这次指定的
        fallback = [旧首选] + 旧 fallback（各自顺位后移一位）

    上限 FALLBACK_CAP=5：本机活通道就那么几个（各席一个），
    5 个覆盖不完的说明配置在堆积；超限从**尾部**淘汰——链头是新降位的（最近用过的
    上下文最相关），尾部是最久没轮到的，先走它。
    ⛔ 旧首选与旧 fallback 全等的不重复收（同一命令收两次只会浪费探活次数）。
    """
    new_command = (new_command or "").strip()
    if not new_command:
        return dict(slot or {})
    slot = dict(slot or {})
    old_command = (slot.get("command") or "").strip()
    chain = [dict(a) for a in (slot.get("fallback") or [])]
    if old_command and old_command != new_command:
        alt = {"command": old_command}
        if slot.get("model"):
            alt["model"] = dict(slot["model"])
        # 旧链里已有同一条命令的不重复收
        chain = [a for a in chain if (a.get("command") or "").strip() != old_command]
        chain.insert(0, alt)
    # 去重保序（新首选命令也不该在链里出现两次）
    seen, dedup = set(), []
    for a in chain:
        c = (a.get("command") or "").strip()
        if c and c != new_command and c not in seen:
            seen.add(c)
            dedup.append(a)
    slot["command"] = new_command
    if new_model:
        slot["model"] = dict(new_model)
    slot["fallback"] = dedup[:FALLBACK_CAP]
    # reviewer_id 跟着命令走（2026-12-04）。教训（61203NE）：换了命令里的 --reviewer-id，
    # 但 slot 里旧 id 没动，落卡时旧 id 优先 ⇒ 票面自报新 id、注册仍是旧 id ⇒
    # review_invalid，白烧一轮。这里改成：命令声明了就刷新；没声明就清空，
    # 落卡时再从命令里解析（⛔ 不拿上一次的 id 当这次的口径）。
    declared = reviewer_id_in_command(new_command)
    if declared:
        slot["reviewer_id"] = declared
    elif slot.get("reviewer_id"):
        slot.pop("reviewer_id", None)
    return slot


def model_conflicts(crew_state: dict, pairs=(("captain", "mate"),)) -> list:
    """软限制检查：这些角色对**最好不要**共用同一模型（意见多样性）。

    只报不拦——单模型全船是「能用」的，硬拦会把只有一条通道的用户挡在门外。
    返回 [(role_a, role_b, model_str), ...]。
    """
    out = []
    for a, b in pairs:
        ma = ((crew_state.get(a) or {}).get("model") or {})
        mb = ((crew_state.get(b) or {}).get("model") or {})
        # 没声明 model 的席（宿主席等）不参与比对
        if ma.get("provider") and ma.get("model") and ma == mb:
            out.append((a, b, f"{ma.get('provider')}/{ma.get('model')}"))
    return out


# 评审席里可被指定为宿主的那几席（水手⛔不在内：水手＝宿主是「当前执行 agent
# 亲自改文件」的另一形态，不涉及投票同源问题）。2026-12-05 用户令：开箱选角时
# 宿主坐评审席要**适时软提醒**——机制上合法（host_seat 只递票不替人判、不触发
# 修复），但多席全宿主＝独立互核折叠成单点人工，分歧信号被稀释。
REVIEW_HOST_SEATS = ("captain", "mate", "second_mate")


def host_seat_conflicts(crew_state: dict) -> list:
    """软提醒检查：评审席被指定为宿主的有几席；≥2 时提醒独立性稀释。

    返回 ([hosted_roles], 提示文案 or None)。文案 None＝不用提醒（0 或 1 席宿主
    是常态：宿主坐船长席正是 2026-12-05 用户令 B 的定案形态）。
    ⛔ 只报不拦——用户要全宿主也合法，那是裁决质量问题不是健壮性问题。
    """
    hosted = [r for r in REVIEW_HOST_SEATS
              if ((crew_state.get(r) or {}).get("model") or {}).get("provider") == "host"]
    if len(hosted) < 2:
        return hosted, None
    return hosted, (
        f"⚠️ 软提醒：{'、'.join(hosted)} 三席里 {len(hosted)} 席都是宿主签字——机制上合法"
        "（host_seat 只递票、不替人判，闸一道不少），但多席全宿主等于把独立互核折叠成"
        "单点人工：同一双眼看三遍，分歧信号被稀释，quorum 实际只剩一个人。建议至少留一席"
        "给活通道机器席（软提醒，不拦）。")


def resolve_fallback(crew: dict, role: str, probe_result: dict | None = None) -> dict:
    """探活失败时按 `fallback` 链换下一个通道，返回**生效的 crew**（不改盘）。

    为什么要有它（2026-11-28 用户令「全批」）：
    今天实测三条通道，两条坏——豆包 `no_doubao_tab`、relay OAuth 过期。
    `crew.json` 里每个角色**只有一个 command**，于是「一个通道坏 = 一张卡死」。
    实测两张卡（61127LA / 61127MA）都这么死的，而它们的活**其实早干完了**。

    `seat_pin` 是**防止换席**（修复沿用实现席），方向正好相反：它是「别换」，
    不是「换不了就换下一个」。本条补的正是后者。

    卡上写法：
        "sailor": {
          "command": "<首选>",
          "fallback": [
            {"command": "<次选>", "model": {"provider": "...", "model": "..."}},
            {"command": "<三选>", "model": {...}}
          ]
        }

    判据：
      ① 首选探活通过 ⇒ 原样返回，⛔ 不碰 fallback。
      ② 首选失败 ⇒ 按序试 fallback，**第一个探活通过的胜出**。
      ③ 全失败 ⇒ 返回原 crew，并把 `no_channel` 记进结果（调用方据此停卡）。
      ④ 换席是事实：胜出的那条要落 `_fallback_used` 标记，回执与日志都看得见。
    """
    if not crew:
        return crew
    slot = crew.get(role) or {}
    chain = slot.get("fallback") or []
    if not chain:
        return crew

    probe_result = probe_result or {}
    role_probe = (probe_result.get("roles") or {}).get(role) or {}
    if role_probe.get("ok") is True:
        return crew

    for idx, alt in enumerate(chain, 1):
        if not (alt.get("command") or "").strip():
            continue
        candidate = dict(alt)
        candidate["role"] = role
        try:
            got = probe_role(candidate)
        except Exception as exc:  # noqa: BLE001
            got = {"ok": False, "reason": f"探活线程炸了：{type(exc).__name__}: {exc}"}
        # ⚠️ 2026-11-28 补：`probe_role` 在**没声明 model** 时只查可执行文件、不真跑
        # （省钱设计）。但换席时「可执行文件在」不等于「这条通道能用」——
        # 实测 `python3 -c "exit(3)"` 会被判 ok=True，于是选中一条必坏的通道。
        # 判据：fallback 候选没声明 model ⇒ 追加一次真跑，退出码非 0 即判不可用。
        if got.get("ok") is True and not alt.get("model"):
            try:
                _r = subprocess.run(["bash", "-c", alt["command"]], capture_output=True,
                                    text=True, timeout=120, cwd=None)
                if _r.returncode != 0:
                    got = {"ok": False,
                           "reason": f"真跑退出码 {_r.returncode}（未声明 model，只能按退出码判）"}
            except (OSError, subprocess.SubprocessError) as exc:
                got = {"ok": False, "reason": f"真跑起不来：{type(exc).__name__}: {exc}"}
        # `landing_unverifiable`（跑通了但回执不带模型身份）也算可用：
        # 结构化 CLI／bridge 这类执行器的回执本来就不报模型 id，若只认 ok is True，
        # 回落链会永远判 no_channel（2026-11-28 实测：备用席真跑回 OK，
        # 却因「落档无法自证」被拒）。这里放行并留痕，⛔ 不冒充「核过落档」。
        _unverifiable = bool(got.get("landing_unverifiable") or got.get("unverifiable"))
        if got.get("ok") is True or _unverifiable:
            new_crew = dict(crew)
            chosen = dict(alt)
            chosen["_fallback_used"] = idx
            chosen["_fallback_from"] = slot.get("command")
            chosen["_fallback_reason"] = role_probe.get("reason")
            if _unverifiable:
                chosen["_fallback_landing_unverifiable"] = True
                chosen["_fallback_note"] = got.get("reason")
            new_crew[role] = chosen
            return new_crew

    new_crew = dict(crew)
    marked = dict(slot)
    marked["_no_channel"] = True
    marked["_no_channel_reason"] = role_probe.get("reason") or "首选与全部 fallback 都探活失败"
    new_crew[role] = marked
    return new_crew


def dedupe_same_model_after_fallback(crew_state: dict,
                                     probe_fn=None) -> dict:
    """fallback 换席后触发船长=大副同模型 ⇒ 让大副沿链再退一位（2026-11-29 教师令）。

    软限制的本意是评审意见多样性：fallback 是「能用就行」，但它可能把两席换到
    同一个模型上——两席同源会稀释分歧信号，这正是软警告要防的事。处置：
      - 触发方只可能是**大副**（无通过权的那席）；船长有通过权、位置神圣，
        ⛔ 不为避让而挪船长。
      - 让大副从当前位沿 fallback 链继续走一位（探活通过才算数），直到与
        船长不同模型、或链尽。链尽仍同源 ⇒ 保留同源但落 `_diversity_stuck`
        留痕，⛔ 不硬拦——软限制不升级成闸。
      - 未声明 model 的席（宿主席等）不参与比对；大副没开 fallback 链也直接跳过。
    返回（可能更新过的）crew_state；跳过的候选落 `_diversity_skipped`。
    """
    if probe_fn is None:
        probe_fn = probe_role
    cap = ((crew_state.get("captain") or {}).get("model") or {})
    if not cap.get("model"):
        return crew_state  # 船长没声明模型（宿主席等）⇒ 无同源可言
    mate = crew_state.get("mate") or {}
    mate_model = (mate.get("model") or {})
    same = (mate_model.get("model") == cap.get("model")
            and mate_model.get("provider") == cap.get("provider"))
    if not (mate_model.get("model") and same):
        return crew_state  # 不同源，或大副没声明模型 ⇒ 无事可做
    chain = [dict(a) for a in (mate.get("fallback") or [])]
    if not chain:
        new_state = dict(crew_state)
        marked = dict(mate)
        marked["_diversity_stuck_same_model"] = True
        marked["_diversity_skipped"] = []
        new_state["mate"] = marked
        return new_state
    skipped = []
    for idx, alt in enumerate(chain, 1):
        cmd = (alt.get("command") or "").strip()
        if not cmd:
            continue
        alt_model = (alt.get("model") or {})
        if alt_model.get("model") == cap.get("model") \
                and alt_model.get("provider") == cap.get("provider"):
            # 同模型候选直接跳过——探活都省了，它的目的就是避开同源
            skipped.append({"index": idx, "reason": "same_model_as_captain"})
            continue
        candidate = dict(alt)
        candidate["role"] = "mate"
        try:
            got = probe_fn(candidate)
        except Exception as exc:  # noqa: BLE001
            got = {"ok": False, "reason": f"探活线程炸了：{type(exc).__name__}: {exc}"}
        if got.get("ok") is True or got.get("landing_unverifiable") \
                or got.get("unverifiable"):
            new_state = dict(crew_state)
            chosen = dict(alt)
            chosen["_fallback_used"] = (mate.get("_fallback_used") or 0) + idx
            chosen["_diversity_advance"] = True
            chosen["_diversity_skipped"] = skipped
            if alt.get("model"):
                chosen["model"] = dict(alt["model"])
            else:
                chosen.pop("model", None)
            new_state["mate"] = chosen
            return new_state
        skipped.append({"index": idx, "reason": got.get("reason") or "probe failed"})
    new_state = dict(crew_state)
    marked = dict(mate)
    marked["_diversity_stuck_same_model"] = True
    marked["_diversity_skipped"] = skipped
    new_state["mate"] = marked
    return new_state


def probe(crew: dict | None, deep: bool = True) -> dict:
    """逐角色探活。返回 {role: {ok, ...}} 与整体结论。

    `deep=True`（默认）跑模型级探活；`deep=False` 只查可执行文件（自检用，省钱）。
    """
    if not crew:
        return {"ok": False, "roles": {}, "reason": "还没有船员配置"}
    roles = {}
    # 2026-11-27 改并发：四席串着探，每席上限 180s ⇒ 首次发船前先站 12 分钟看心跳，
    # 人只会以为卡死。四席互不依赖，改成同时探：总时长＝最慢那一席。
    # ⛔ 心跳带角色名前缀（[sailor] probe 已等 30s），并发后仍分得清是谁在等。
    pending = []
    for role in ("sailor", "captain", "mate", "second_mate"):
        slot = crew.get(role) or {}
        if is_host(slot):
            # 宿主态：没有命令要跑，也没有模型要探。⛔ 不报「必填角色未定」。
            # 实现席等交接单，评审席等签字——两者等的东西不同，说清是哪个。
            _waiting = ("等当前宿主在 evidence/host-verdict.json 签字"
                        if role in ("captain", "mate", "second_mate")
                        else "等 evidence/implement.done.json")
            roles[role] = {"ok": True, "exe": "host", "host": True,
                           "reason": "宿主态：不跑外部命令，" + _waiting}
            continue
        if not (slot.get("command") or "").strip():
            if role in REQUIRED_ROLES:
                roles[role] = {"ok": False, "reason": "必填角色未定"}
            continue
        if deep:
            # 把角色名塞进 slot 副本：probe_role 要靠它判断「这是不是评审席」
            slot_with_role = dict(slot)
            slot_with_role["role"] = role
            pending.append((role, slot_with_role, True))
        else:
            # 浅探活：只查可执行文件，不跑模型
            if is_host(slot):
                roles[role] = {"ok": True, "exe": "host", "host": True,
                               "reason": "宿主代实现：不跑命令"}
                continue
            exe = _first_token(slot.get("command") or "")
            found = shutil.which(exe) if exe else None
            roles[role] = ({"ok": True, "exe": found or exe} if (found or (exe and Path(exe).exists()))
                           else {"ok": False, "reason": f"找不到可执行文件 {exe!r}"})
    if pending:
        import concurrent.futures as _cf
        with _cf.ThreadPoolExecutor(max_workers=len(pending)) as pool:
            future_map = {pool.submit(probe_role, slot): role for role, slot, _deep in pending}
            for future, role in future_map.items():
                try:
                    roles[role] = future.result()
                except Exception as exc:  # noqa: BLE001
                    roles[role] = {"ok": False, "reason": f"探活线程炸了：{type(exc).__name__}: {exc}"}
    # 待核（ok=None）既不算通过也不算失败：整批结论只按「有真失败」判，
    # 待核另开一个键交给上层去警告（needs_reassign 已经这么分了）。
    hard_fail = [k for k, v in roles.items() if v.get("ok") is False]
    pending_host = [k for k, v in roles.items() if v.get("pending_host")]
    unverifiable = [k for k, v in roles.items() if v.get("unverifiable")]
    ok = (not hard_fail) and not missing_roles(crew)
    return {"ok": ok, "roles": roles, "deep": deep,
            "pending_host": pending_host, "unverifiable": unverifiable,
            "hard_fail": hard_fail}


def needs_reassign(crew: dict | None, probe_result: dict | None = None) -> tuple[bool, list[str]]:
    """要不要重新问角色。返回 (要不要, 原因列表)。

    ⚠️ 2026-11-25 分档（用户令换船员后）：`landing_unverifiable` **不算「不可用」**。
    它说的是「这一席跑通了、有正文，但该 harness 的回执不带模型身份字段，落档无法自证」
    （结构化 CLI 就是这种）。⛔ 把它当不可用去拦 run，等于因为「核不到」而废掉一个能用的席位；
    ⛔ 反过来把它当 ok:true，又中了 §2.384「命令里写了 --model 就算核过」的假阳性。
    正确处置：**放行，但把不可自证这件事记进原因列表**，让上层能警告、能记账。
    """
    reasons = []
    warnings = []
    miss = missing_roles(crew)
    if miss:
        reasons.append(f"必填角色未定：{', '.join(miss)}")
    if probe_result and not probe_result.get("ok"):
        for role, res in (probe_result.get("roles") or {}).items():
            if res.get("ok"):
                continue
            model_res = res.get("model") or {}
            if res.get("pending_host") or model_res.get("needs_gui_probe"):
                # 豆包 GUI 席：档位只能由宿主读界面，子进程核不到不是「不可用」。
                # 放行但点名「待核」，让上层知道这一席的档位还没被证据确认过。
                warnings.append(f"{role} 档位待宿主核（GUI 席）：{model_res.get('reason', '?')}")
                continue
            if model_res.get("landing_unverifiable"):
                warnings.append(f"{role} 落档不可自证：{model_res.get('reason', '?')}")
                continue
            reasons.append(f"{role} 不可用：{res.get('reason', '?')}")
    # 不可自证也要让调用方看见——塞进返回列表尾部，但不影响 bool(reasons) 的判定
    return (bool(reasons), reasons + warnings)


def host_seat_command(role: str, reviewer_id: str = "") -> str:
    """把某一评审席落成「宿主亲自签字」的命令（host_seat.py 已支持任意 --role）。

    为什么不是「不跑命令」：评审席与实现席不一样——实现席不跑命令就是「等人动手」，
    但评审席**必须有人投票**，否则 reviews_pass 恒为 False、ready 永不成立。
    所以「评审席＝宿主」的落地形态是：跑 host_seat.py，它不替人判，
    只看 `evidence/host-verdict.json` 有没有当前宿主的签字；没签就 abstain。
    """
    rid = reviewer_id or (role + "-host")
    return ("python3 " + str(Path(__file__).resolve().with_name("host_seat.py"))
            + " --role " + role + " --reviewer-id " + rid)


def apply_to_task(crew: dict, task: dict) -> dict:
    """把船员配置填进卡里**缺的**角色字段。卡上已有的⛔ 不覆盖。

    返回被填了哪些字段，供调用方打印。

    ⚠️ 「宿主」是相对概念（2026-12-02 用户令，语义扩到全席）：任何角色被指定为宿主，
    都是「由当前运行这张航卡的 agent 亲自做」，⛔ 不是某个固定的人／机器／模型。
    但四个角色的「亲自做」落地形态不同，⛔ 不能一刀切：

    | 角色 | 被指定为宿主时落成什么 | 为什么 |
    |---|---|---|
    | sailor（实现席） | 卡上 `implementer: "host"`，⛔ 不写 implement_command | 不跑命令＝等人动手，引擎停在 implementing 等交接单 |
    | captain／mate／second_mate（评审席） | 跑 `host_seat.py --role <角色>` | 评审席**必须有人投票**，不跑命令会让 reviews_pass 恒 False |
    """
    filled = []
    # 宿主态水手：把「谁动手」写进卡面的 implementer，⛔ 不写 implement_command。
    # 两条边界：① 卡上已声明 implementer 的，尊重卡；② 卡上写死了自己的
    # implement_command 的，也尊重卡（那是这张卡明确要用的实现器，⛔ 不静默夺走）。
    sailor_slot = crew.get("sailor") or {}
    if (is_host(sailor_slot) and "implementer" not in task
            and not str(task.get("implement_command") or "").strip()):
        task["implementer"] = "host"
        filled.append("implementer")
    # 「没写」才继承；显式 ""／[] 是用户有意置空，⛔ 不拿默认值盖回。
    sailor = "" if is_host(sailor_slot) else ((crew.get("sailor") or {}).get("command") or "")
    if sailor and "implement_command" not in task:
        task["implement_command"] = sailor
        filled.append("implement_command")
    fix = (crew.get("sailor") or {}).get("fix_command") or ""
    if fix and "fix_command" not in task:
        task["fix_command"] = fix
        filled.append("fix_command")

    inherited_review_roles = []
    if "review_commands" not in task:
        # 评审席的「宿主态」不是「没有命令」，而是「跑 host_seat 等当前宿主签字」——
        # 所以这里判「这一席有没有东西可跑」，宿主席也算有。
        def _review_ready(role):
            slot = crew.get(role) or {}
            return bool((slot.get("command") or "").strip()) or is_host(slot)

        if task.get("approval_policy") == "majority":
            inherited_review_roles = [
                role for role in ("captain", "mate", "second_mate")
                if _review_ready(role)
            ][:2]
        elif _review_ready("captain"):
            inherited_review_roles = ["captain"]
        if inherited_review_roles:
            task["review_commands"] = [
                host_seat_command(role, (crew.get(role) or {}).get("reviewer_id") or "")
                if is_host(crew.get(role) or {})
                else (crew.get(role) or {}).get("command")
                for role in inherited_review_roles
            ]
            if "reviewer_ids" not in task:
                reviewer_ids = []
                for role in inherited_review_roles:
                    slot = crew.get(role) or {}
                    if is_host(slot):
                        # 宿主席的 reviewer_id 就是「这一席的宿主」：用 <role>-host 作默认，
                        # 与 host_seat.py 的缺省口径一致（captain-host）。
                        declared = slot.get("reviewer_id")
                        reviewer_ids.append(declared.strip() if isinstance(declared, str) and declared.strip()
                                            else role + "-host")
                        continue
                    # 顺序反过来（2026-12-04）：**命令里声明的优先**，slot 里的是兜底。
                    # 票面 reviewer_id 是命令那段 JSON 自报的，注册值必须与它同源；
                    # 旧版让 slot 优先，换席后旧 id 压住新命令 ⇒ review_invalid（61203NE 实测）。
                    reviewer_id = reviewer_id_in_command(slot.get("command") or "")
                    if not reviewer_id:
                        declared = slot.get("reviewer_id")
                        reviewer_id = declared.strip() if isinstance(declared, str) else ""
                    if not reviewer_id:
                        reviewer_id = role
                    reviewer_ids.append(reviewer_id)
                task["reviewer_ids"] = reviewer_ids
            filled.append("review_commands")

    panel = []
    for role in ("mate", "second_mate"):
        slot = crew.get(role) or {}
        if is_host(slot):
            panel.append(host_seat_command(role, slot.get("reviewer_id") or ""))
            continue
        cmd = slot.get("command") or ""
        if cmd:
            panel.append(cmd)
    if panel and "panel_commands" not in task:
        task["panel_commands"] = panel
        filled.append("panel_commands")

    # 模型二元组：有就带上，让身份校验能跑（缺则回执记 skipped_no_model_declared）
    if (crew.get("sailor") or {}).get("model") and "sailor_model" not in task:
        task["sailor_model"] = crew["sailor"]["model"]
        filled.append("sailor_model")
    models = [(crew.get(role) or {}).get("model") for role in inherited_review_roles]
    if models and all(models) and "reviewer_models" not in task:
        task["reviewer_models"] = models
        filled.append("reviewer_models")
    return {"filled": filled}


def redact_command(cmd: str) -> str:
    """把命令里的凭据抹掉再给人看（A·B6，2026-11-27 加）。

    `crew show` 要能回答「现在到底用的哪条命令、哪个模型」，但 ⛔ 不能把 token／key
    打到屏幕上。只做保守替换：常见凭据形状 + 长随机串。
    ⛔ 不改配置、不回写——只影响打印。
    """
    import re as _re
    text = str(cmd or "")
    # ① `--token X` / `--api-key X` / `TOKEN=X` 这类键值对
    text = _re.sub(r"(?i)((?:--)?(?:token|api[-_]?key|secret|password|passwd|bearer)\s*[=:]\s*)(\S+)",
                   r"\1***", text)
    # ② 环境变量赋值形：`API_KEY=sk-xxx`
    text = _re.sub(r"(?i)\b([A-Z0-9_]*(?:TOKEN|KEY|SECRET|PASSWORD)[A-Z0-9_]*=)(\S+)", r"\1***", text)
    # ③ 常见前缀的长串（sk-／ghp_／xoxb- 等）
    text = _re.sub(r"\b(sk-[A-Za-z0-9_\-]{8,}|ghp_[A-Za-z0-9]{8,}|xox[bap]-[A-Za-z0-9\-]{8,})", "***", text)
    return text


def describe_effective(crew: dict | None) -> str:
    """打印生效角色配置（A·B6）：每席的命令（抹凭据）＋模型二元组。

    为什么需要：`describe` 只给一行截断的命令，人看不出「这一席到底声明了哪个模型」。
    ⛔ 不含命令里的凭据（`redact_command` 先抹一道）。
    """
    if not crew:
        return "船员：未配置（首次 run 会要求选角）"
    lines = ["船员（生效配置）"]
    for role in ("sailor", "captain", "mate", "second_mate"):
        slot = crew.get(role) or {}
        cmd = (slot.get("command") or "").strip()
        if is_host(slot):
            model = slot.get("model") if isinstance(slot.get("model"), dict) else {}
            tag = "{}/{}".format(model.get("provider"), model.get("model")) if model else "host/宿主"
            lines.append("  {:<12} {}（宿主）".format(role, tag))
            _waiting = ("等当前宿主在 evidence/host-verdict.json 签字（没签就 abstain）"
                        if role in ("captain", "mate", "second_mate")
                        else "无命令：等 evidence/implement.done.json 后 run --resume")
            lines.append("  {:<12} {}".format("", _waiting))
            continue
        if not cmd:
            lines.append("  {:<12} （未定）".format(role))
            continue
        model = slot.get("model") or {}
        tag = "{}/{}".format(model.get("provider"), model.get("model")) if model else "（未声明模型）"
        lines.append("  {:<12} {}".format(role, tag))
        lines.append("  {:<12} {}".format("", redact_command(cmd)))
        if slot.get("fix_command"):
            lines.append("  {:<12} fix: {}".format("", redact_command(slot["fix_command"])))
    if crew.get("_card_override"):
        lines.append("  （本套来自卡级覆盖，⛔ 不写回全局 crew.json）")
    return "\n".join(lines)


def describe(crew: dict | None) -> str:
    """人读的一行摘要。"""
    if not crew:
        return "船员：未配置（首次 run 会要求选角）"
    parts = []
    for role in ("sailor", "captain", "mate", "second_mate"):
        slot = crew.get(role) or {}
        cmd = (slot.get("command") or "").strip()
        if is_host(slot):
            parts.append(f"{role}=宿主")
            continue
        if cmd:
            short = cmd if len(cmd) <= 48 else cmd[:45] + "…"
            parts.append(f"{role}={short}")
    return "船员：" + ("；".join(parts) if parts else "空")
