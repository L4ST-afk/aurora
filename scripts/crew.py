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
`perch run --model gemini-4-hydrogen` 回 `ok:true`、正文正常，但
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

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

CREW_FILE = "crew.json"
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
    return data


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
        if not (slot.get("command") or "").strip():
            out.append(role)
    return out


def _first_token(command: str) -> str:
    """取命令的第一个词，用来判「这个可执行文件还在不在」。

    2026-11-25 修：relay 命令形如 `AUR_PROMPT="含空格与 $PWD 的长串" python3 -c '...'`。
    旧版 `cmd.split()` 会把引号串拆碎，`$PWD` 被当首词 ⇒ 判「找不到可执行文件」。
    先把顶层引号串整体抠掉，再取剩下的第一个词。
    """
    cmd = (command or "").strip()
    if not cmd:
        return ""
    spans = _top_level_quoted_spans(cmd)
    masked = list(cmd)
    for start, end in spans:
        for i in range(start, end):
            masked[i] = " "
    for tok in "".join(masked).split():
        if "=" in tok and not tok.startswith("-"):
            continue
        return tok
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
    command = (slot or {}).get("command") or ""
    exe = _first_token(command)
    if not exe:
        return {"ok": False, "reason": "命令为空"}
    found = shutil.which(exe)
    if not found and not Path(exe).exists():
        return {"ok": False, "reason": f"找不到可执行文件 {exe!r}（PATH 里没有）"}

    result = {"ok": True, "exe": found or exe}

    # ② 模型级探活（仅在角色声明了 model 时）
    declared = (slot or {}).get("model") or None
    if declared:
        model_result = probe_model(command, declared)
        result["model"] = model_result
        if not model_result.get("ok"):
            result["ok"] = False
            result["reason"] = model_result.get("reason", "模型探活失败")

    # ③ 评审席能力探活：能不能读文件、能不能跑命令
    if (slot or {}).get("role") in REVIEW_ROLES or (slot or {}).get("needs_tools"):
        cap = probe_review_capability(command)
        result["capability"] = cap
        if not cap.get("ok"):
            result["ok"] = False
            result["reason"] = cap.get("reason", "评审席没有读/跑能力")
    return result


# 评审席角色：必须有读文件与跑命令的能力，否则评不了
REVIEW_ROLES = ("captain", "mate", "second_mate")


def probe_review_capability(command: str) -> dict:
    """检查评审命令有没有读文件/跑命令的能力。

    判据分两类，⛔ 不能一刀切（2026-11-25 修）：
    - **perch 类命令**（`perch run ...`）：能力由 `--mode` 决定。`--mode ask` 是纯问答，
      没有文件与命令工具；`--mode agents`／`plan` 有。没写 `--mode` 一律拒——
      默认档未必带工具，而「凭上下文猜」投出来的票不是证据。
    - **本地脚本**（`python3 scripts/review.py` 之类）：它自己就是跑在本机的程序，
      读文件跑命令是它的本职，⛔ 不该要求它写 `--mode`。判过。

    ⚠️ 上一版对**所有**命令都要求 `--mode agents`，会把合法的本地脚本评审判死——
    那是把「perch 的档位概念」硬套到别的执行器上。

    ⛔ 本件不跑真活验证它「真的读了」——那要花钱且要构造场景。
    它只拦最确定的一种错：把评审席放进一个明确没有工具的档位。
    """
    cmd = (command or "").strip()
    if not cmd:
        return {"ok": False, "reason": "评审命令为空"}
    # 只有 perch 类命令才有 --mode 这回事。判据：命令里出现 perch 可执行名。
    # ⚠️ 2026-11-26 修：先剔掉「本库自己的评审桥」——`review_bridge.py --provider perch …`
    # 里的 perch 是参数值，不是执行器。桥自己读 diff/证据、只向外发文本，能力由它保证。
    if "review_bridge.py" in cmd:
        return {"ok": True, "mode": "bridge",
                "note": "review_bridge.py：本地读 diff/证据再外发，工具能力由桥保证，不适用 --mode"}
    is_perch = bool(re.search(r"(^|[\s;&|/])perch(\.exe)?\s", cmd + " "))
    if not is_perch:
        return {"ok": True, "mode": "local-script",
                "note": "本地脚本评审：读文件/跑命令是它自己的事，不适用 --mode 判据"}
    if "--mode ask" in cmd:
        return {
            "ok": False,
            "reason": ("评审席跑在 --mode ask 里：没有读文件/跑命令的工具，只能凭上下文猜。"
                       "改成 --mode agents。⛔ 否则它说「看不到不能判」时退出码仍是 0，"
                       "legacy_all 会把「进程退出了」读成「评审通过了」。"),
        }
    if "--mode agents" in cmd or "--mode plan" in cmd:
        return {"ok": True, "mode": "agents" if "--mode agents" in cmd else "plan"}
    # perch 但没写 --mode：默认档未必带工具，拒。
    return {
        "ok": False,
        "reason": ("perch 评审命令没声明 --mode。默认档未必带读文件/跑命令的工具，"
                   "评审会退化成「凭上下文猜」。显式写 --mode agents。"),
    }



# 探活用的最小提示：只要两个字，够短，不烧钱
PROBE_PROMPT = "只回两个字：在的"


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


def _harness_of(command: str) -> str:
    """判一条角色命令走哪个 harness。⛔ 按命令内容判，不按声明的 model 猜。

    三种（2026-11-25 加，用户令「大副 mcode m3／二副 perch ds-flash／水手 oc spark」）：
    - perch：`perch run ... --json`，落档在 `contextSnapshot.provider/modelId`。
    - relay：`python3 ... 8994/mavis/.../messages`，MiniMax M3 经 :8994 直发
      （mcode CLI 本身 401，唯一可跑姿势见本地AI通道 43 号档 §七）。回执是 Anthropic
      Messages 形状，`model` 字段即落档。
    - opencode：`opencode run --model ... --format json`，落档在 JSON 行的
      `part`／`modelID` 或命令里的 `--model`（见 26/21 号档）。

    ⛔ 判据只认命令里真实出现的执行器，不认角色名——大副也可能用 perch。
    """
    cmd = (command or "").strip()
    if "AUR_GUI=1" in cmd:
        # 豆包 GUI 席（2026-11-26 加，「豆包模式」）：一席一会话，档位在界面里选，
        # 因此同一台豆包能同时跑 Kimi Pro 与「自动」两档（CLI 那条路只有全局一档）。
        # 判据看环境变量前缀 `AUR_GUI=1`；命令本体仍是 `cli-anything-doubao ask`，
        # 这样浅探活查可执行文件、断网降级都还能走 CLI，不会因为界面卡住而整席失效。
        return "doubao_gui"
    if "review_bridge.py" in cmd:
        # 评审桥席（2026-11-27 加）：命令自己就是桥，探活走 `--probe`，
        # 落档由桥打印 __AUR_LANDING__（⛔ 不读命令里的 --model）。
        return "bridge"
    if re.search(r"(^|[\s;&|/])perch(\.exe)?\s", cmd + " "):
        return "perch"
    if "8993" in cmd and ("chat/completions" in cmd or "/v1/" in cmd):
        # qoder 桥（OpenAI 形状，2026-11-26 加）：本机 :8993，实点 Qwen4-Max／
        # DeepSeek-Flash／Qwen3.8-Flash 三档。落档由命令在 AUR_PROBE=1 时自己打
        # `__AUR_LANDING__{"provider":"qoder","model":"..."}`，⛔ 不从命令里写的
        # --model／"model": 读——那正是「写了就当中了」的假阳性。
        return "qoder"
    if "8994" in cmd and ("messages" in cmd or "mavis" in cmd):
        return "relay"
    if re.search(r"(^|[\s;&|/])opencode(\.exe)?\s", cmd + " "):
        return "opencode"
    if re.search(r"(^|[\s;&|/])mcode(\.exe)?\s", cmd + " "):
        # mcode CLI 当前 401，探活也派不动；如实标出来，让上层报「这个 harness 现在不可用」
        return "mcode"
    if re.search(r"(^|[\s;&|/])cli-anything-doubao", cmd + " "):
        # 豆包桌面 harness（2026-11-26 加）：`cli-anything-doubao ask --mode work <提示>`。
        # 回执只有正文与用时，**不带模型身份字段** ⇒ 只能标 landing_unverifiable。
        return "doubao"
    return "unknown"


def _model_ok(actual: str, expect: str) -> bool:
    """落档模型名比对：允许网关前缀不同，模型名必须逐字相等。

    `openrouter/deepseek/deepseek-v4.1-flash` 与 `deepseek/deepseek-v4.1-flash`
    是同一模型走不同网关；⛔ 放宽的是前缀，不是名字。
    """
    if actual == expect:
        return True
    return bool(actual) and (actual.endswith("/" + expect) or expect.endswith("/" + actual))


def _landing_from_output(harness: str, output: str) -> tuple[str, str, bool]:
    """从一次探活输出里读出 (实际 provider, 实际 model, 这一跑成没成)。

    三种 harness 的回执形状不同，⛔ 不共用一套字段假设——这正是 1.22.0
    「答案在哪个字段」那条坑（§2.389）。读错字段，再好的比对也是空的。
    """
    text = output or ""
    if harness == "perch":
        payload = _extract_json(text)
        if payload is None:
            return "", "", False
        if not payload.get("ok"):
            return "", "", False
        snap = payload.get("contextSnapshot") or {}
        return (str(snap.get("provider") or ""),
                str(snap.get("modelId") or ""), True)
    if harness == "relay":
        # 评审命令 print 裸正文（票能被 extract_assistant_text 抽到）；探活时
        # _build_probe_command 加 AUR_PROBE=1，内联代码多打一行
        # `__AUR_LANDING__{"model":"..."}`。只认这行标记，⛔ 不把正文里的 JSON 当落档。
        for line in reversed(text.splitlines()):
            if line.startswith("__AUR_LANDING__"):
                try:
                    obj = json.loads(line[len("__AUR_LANDING__"):])
                except ValueError:
                    return "", "", False
                return ("minimax", str(obj.get("model") or ""), True)
        return "", "", False
    if harness == "bridge":
        for line in reversed(text.splitlines()):
            if line.startswith("__AUR_LANDING__"):
                try:
                    obj = json.loads(line[len("__AUR_LANDING__"):])
                except ValueError:
                    return "", "", False
                return (str(obj.get("provider") or ""), str(obj.get("model") or ""), True)
        return "", "", False
    if harness == "qoder":
        # qoder 桥：OpenAI 形状回执，`model` 字段由桥原样回（qwen4-max 等）。
        # 探活时命令多打一行落档标记，provider 由标记给——⛔ 不写死成 minimax。
        for line in reversed(text.splitlines()):
            if line.startswith("__AUR_LANDING__"):
                try:
                    obj = json.loads(line[len("__AUR_LANDING__"):])
                except ValueError:
                    return "", "", False
                return (str(obj.get("provider") or "qoder"),
                        str(obj.get("model") or ""), True)
        return "", "", False
    if harness == "opencode":
        # ⚠️ 实测（2026-11-25）：opencode --format json 的流只有 step_start／text／
        # step_finish 三类，**不带任何模型身份字段**。所以无法从回执核落档——
        # ⛔ 不能把「命令里写了 --model」当成「落档核到了」，那是 §2.384 的假阳性。
        # 这里返回 ran_ok=True（进程跑通、有正文），但 model 留空 ⇒ probe_model 会
        # 判 landing_unverifiable，如实告诉调用方「这一席跑通了，但落档无法自证」。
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
        return ("opencode", "", has_text)
    if harness == "doubao_gui":
        # GUI 席的落档不是「命令说自己用了哪档」，而是「会话头部标签写着哪档」。
        # 宿主派活后在读回文件末行补一行 `__AUR_LANDING__{"provider":"doubao","model":"<标签>"}`
        # ⇒ 这里能真核到模型名（比 CLI 那条 landing_unverifiable 强一档）。
        # ⛔ 没有这一行就老老实实返回 False，不拿 crew.json 里声明的 tier 顶替。
        for line in reversed(text.splitlines()):
            if line.startswith("__AUR_LANDING__"):
                try:
                    obj = json.loads(line[len("__AUR_LANDING__"):])
                except ValueError:
                    return "", "", False
                return (str(obj.get("provider") or "doubao"),
                        str(obj.get("model") or ""), True)
        return "", "", False
    if harness == "doubao":
        # 豆包 CLI 回执是「答案正文 + 一行『· 用时 …／后端 …』」，没有 provider/model。
        # 有正文即已跑通；model 留空 ⇒ probe_model 判 landing_unverifiable。
        # ⛔ 不拿「命令里没写 --model，档位在 App 里」当理由去报 ok:true。
        has_text = bool(text.strip())
        return ("doubao", "", has_text)
    return "", "", False


def probe_model(command: str, declared: dict, timeout: int = 180) -> dict:
    """真跑一次，比对回执里的落档模型与声明是否一致。

    做法：把角色命令里的任务替换成最小提示，按 harness 构造探活命令，
    从**该 harness 自己的回执字段**读落档，与声明比对。
    ⛔ 不改角色的其它参数（--model / --mode 原样保留）。
    ⛔ 不看退出码、不看 ok:true——只看落档（本地AI通道 45 号档）。
    """
    expect_provider = str(declared.get("provider") or "")
    expect_model = str(declared.get("model") or "")
    if not expect_provider or not expect_model:
        return {"ok": False, "reason": "model 声明缺 provider 或 model"}

    harness = _harness_of(command)
    if harness == "mcode":
        return {"ok": False, "reason": ("mcode CLI 当前 401 派不动（本地AI通道 43 号档 §七）；"
                                        "M3 要经 :8994 relay 直发，把命令换成 relay 配方")}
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

    _say(f"探活 {harness} {expect_provider}/{expect_model}（最多 {timeout}s，边跑边报）")
    try:
        _out, _err, _rc = _run_streaming(cmd, timeout, "probe")
    except subprocess.TimeoutExpired:
        _say(f"探活超时（{timeout}s）")
        return {"ok": False, "reason": f"模型探活超时（{timeout}s）"}
    except Exception as exc:  # noqa: BLE001
        _say(f"探活起不来：{exc}")
        return {"ok": False, "reason": f"模型探活起不来：{exc}"}

    actual_provider, actual_model, ran_ok = _landing_from_output(harness, _out or "")
    if harness == "perch" and not ran_ok:
        # perch 特有：ok:false 要报原文（上游忙／额度／报错）
        payload = _extract_json(_out or "")
        if payload is not None and not payload.get("ok"):
            err = str(payload.get("error") or payload.get("status") or "未知")
            return {"ok": False, "reason": f"探活回执 ok:false：{err[:120]}"}
    if not ran_ok:
        head = (_out or "").strip().splitlines()
        hint = head[0][:120] if head else "（无输出）"
        return {"ok": False, "reason": f"探活没回可解析的落档：{hint}"}

    if harness in ("opencode", "doubao") and not actual_model:
        # 跑通了但回执不报模型身份 ⇒ 落档无法自证。⛔ 不报 ok:true 冒充核过。
        return {"ok": False, "landing_unverifiable": True,
                "reason": (f"{harness} 回执不带模型身份字段，无法核落档 "
                           f"（声明 {expect_provider}/{expect_model}）；"
                           "这一席跑通了，但「落档对不对」不能自证——"
                           "⛔ 别把命令里写了 --model 当成核过")}

    if actual_model and _model_ok(actual_model, expect_model):
        return {"ok": True, "provider": actual_provider, "model": actual_model,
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

    角色命令形如：perch run "<长任务>" --model X --mode ask --cwd "$PWD" --json < /dev/null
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

    if harness in ("relay", "qoder"):
        # relay／qoder 命令：prompt 在 `AUR_PROMPT="..."` 环境变量里，真正的代码在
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

    if harness == "opencode":
        # opencode run --model X ... "<prompt>"：prompt 是位置参数（最长的顶层引号串）。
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
        if "--json" not in rebuilt:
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
    if repo is not None and crew is not None:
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


def probe(crew: dict | None, deep: bool = True) -> dict:
    """逐角色探活。返回 {role: {ok, ...}} 与整体结论。

    `deep=True`（默认）跑模型级探活；`deep=False` 只查可执行文件（自检用，省钱）。
    """
    if not crew:
        return {"ok": False, "roles": {}, "reason": "还没有船员配置"}
    roles = {}
    for role in ("sailor", "captain", "mate", "second_mate"):
        slot = crew.get(role) or {}
        if not (slot.get("command") or "").strip():
            if role in REQUIRED_ROLES:
                roles[role] = {"ok": False, "reason": "必填角色未定"}
            continue
        if deep:
            # 把角色名塞进 slot 副本：probe_role 要靠它判断「这是不是评审席」
            slot_with_role = dict(slot)
            slot_with_role["role"] = role
            roles[role] = probe_role(slot_with_role)
        else:
            # 浅探活：只查可执行文件，不跑模型
            exe = _first_token(slot.get("command") or "")
            found = shutil.which(exe) if exe else None
            roles[role] = ({"ok": True, "exe": found or exe} if (found or (exe and Path(exe).exists()))
                           else {"ok": False, "reason": f"找不到可执行文件 {exe!r}"})
    ok = all(v.get("ok") for v in roles.values()) and not missing_roles(crew)
    return {"ok": ok, "roles": roles, "deep": deep}


def needs_reassign(crew: dict | None, probe_result: dict | None = None) -> tuple[bool, list[str]]:
    """要不要重新问角色。返回 (要不要, 原因列表)。

    ⚠️ 2026-11-25 分档（用户令换船员后）：`landing_unverifiable` **不算「不可用」**。
    它说的是「这一席跑通了、有正文，但该 harness 的回执不带模型身份字段，落档无法自证」
    （opencode 就是这种）。⛔ 把它当不可用去拦 run，等于因为「核不到」而废掉一个能用的席位；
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
            if model_res.get("needs_gui_probe"):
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


def apply_to_task(crew: dict, task: dict) -> dict:
    """把船员配置填进卡里**缺的**角色字段。卡上已有的⛔ 不覆盖。

    返回被填了哪些字段，供调用方打印。
    """
    filled = []
    sailor = (crew.get("sailor") or {}).get("command") or ""
    if sailor and not task.get("implement_command"):
        task["implement_command"] = sailor
        filled.append("implement_command")
    fix = (crew.get("sailor") or {}).get("fix_command") or ""
    if fix and not task.get("fix_command"):
        task["fix_command"] = fix
        filled.append("fix_command")

    captain = (crew.get("captain") or {}).get("command") or ""
    if captain and not (task.get("review_commands") or []):
        task["review_commands"] = [captain]
        if not task.get("reviewer_ids"):
            task["reviewer_ids"] = ["captain"]
        # 只有一条评审 ⇒ legacy_all（majority 要 2–3 席）
        if task.get("approval_policy") == "majority":
            task["approval_policy"] = "legacy_all"
        filled.append("review_commands")

    panel = []
    for role in ("mate", "second_mate"):
        cmd = (crew.get(role) or {}).get("command") or ""
        if cmd:
            panel.append(cmd)
    if panel and not (task.get("panel_commands") or []):
        task["panel_commands"] = panel
        filled.append("panel_commands")

    # 模型二元组：有就带上，让身份校验能跑（缺则回执记 skipped_no_model_declared）
    if (crew.get("sailor") or {}).get("model") and not task.get("sailor_model"):
        task["sailor_model"] = crew["sailor"]["model"]
        filled.append("sailor_model")
    models = []
    for role in ("captain", "mate", "second_mate"):
        m = (crew.get(role) or {}).get("model")
        if m:
            models.append(m)
    if models and not task.get("reviewer_models"):
        task["reviewer_models"] = models
        filled.append("reviewer_models")
    return {"filled": filled}


def describe(crew: dict | None) -> str:
    """人读的一行摘要。"""
    if not crew:
        return "船员：未配置（首次 run 会要求选角）"
    parts = []
    for role in ("sailor", "captain", "mate", "second_mate"):
        slot = crew.get(role) or {}
        cmd = (slot.get("command") or "").strip()
        if cmd:
            short = cmd if len(cmd) <= 48 else cmd[:45] + "…"
            parts.append(f"{role}={short}")
    return "船员：" + ("；".join(parts) if parts else "空")
