"""角色名模糊解析：把用户随口说的名字接到真能跑的模型上。

为什么要有（2026-11-25 加，用户令）
------------------------------------
`aurora crew assign` 以前只收**完整命令**或**精确的 `--model provider/model` JSON**。
用户说「船长用 gemini」「大副随便」「水手 deepseek flash」时，要么被拒，要么得自己
拼出 `--model '{"provider":"gemini","model":"gemini-4-hydrogen"}'`——多说话、多记 id。

本件把「用户怎么称呼一个模型」与「这个模型在哪个通道叫什么」分开：
- **称呼**（alias）：`gemini`／`大副`／`flash`／`deepseek-flash`／`qwen`，随便写。
- **落档**（provider/model）：只有真跑一次回执才认，⛔ 不靠名字猜。

三条判据（内化自本地AI通道 38／45 号档）
----------------------------------------
① **在册 ≠ 可调**：清单里有这个名字，不代表现在能派。判活只认「真跑一次 + 回执落档」。
② **旧 id 漂移**：死的是名字不是能力。`longcat-2.5-preview-free` 下架了，
   `longcat-2.5-free` 还在。解析器要能给出「你说的这个可能已改名」而不是直接判死。
③ **静默回退**：有的桥对不可用模型静默回退到 auto，回 `ok:true` 但落档不是你要的。
   所以探活必须比对 `contextSnapshot.provider/modelId`，⛔ 不看 `ok:true`。

本件**不跑任何命令**——它只做名字到候选的映射。真跑由 crew.probe_model 负责。
"""

from __future__ import annotations

import channels

import re
import unicodedata

# ── 角色别名：用户怎么说「船长」「大副」 ──────────────────────────────────
# 值是 crew.json 里的键。⛔ 加新角色要同时改 CREW_SCHEMA 与这里。
ROLE_ALIASES = {
    "sailor": ("水手", "水手长", "sailor", "impl", "implementer", "实现", "实现器", "写代码的"),
    "sailor_fix": ("修", "修复", "fix", "fixer", "sailor_fix"),
    "captain": ("船长", "captain", "评审", "评审席", "reviewer", "review", "拍板的", "放行的"),
    "mate": ("大副", "mate", "first_mate", "第二眼", "复核"),
    "second_mate": ("二副", "second_mate", "secondmate", "第三个意见", "三席"),
}

# ── 模型别名：用户怎么说一个模型 ────────────────────────────────────────────
# 每条 = (匹配词, provider, model, 备注)。匹配按「词在归一化后的串里出现」算，
# 长词优先（`deepseek-v4.1-flash` 先于 `deepseek` 命中）。
# ⚠️ 这张表是**候选**，不是真相：真值在回执 contextSnapshot 里。
# ⛔ 加新模型请同时给 provider——只写 model 名会在探活时判不了「落档对不对」。
MODEL_ALIASES = (
    # 快照通道的自动档（45 号档实测：pro 落 GLM-5.1、standard 落 Qwen3.6-35B-A3B）
    ("gemini-4-hydrogen", "gemini", "gemini-4-hydrogen", "快照通道直连，45 号档实测可派"),
    ("gemini", "gemini", "gemini-4-hydrogen", "快照通道池里的 gemini 档"),
    ("氢", "gemini", "gemini-4-hydrogen", "gemini-4-hydrogen 的中文简称"),
    ("deepseek-v4.1-flash", "openrouter", "deepseek/deepseek-v4.1-flash", "45 号档实测落档"),
    ("deepseek flash", "openrouter", "deepseek/deepseek-v4.1-flash", ""),
    ("deepseek-flash", "openrouter", "deepseek/deepseek-v4.1-flash", ""),
    ("ds flash", "openrouter", "deepseek/deepseek-v4.1-flash", ""),
    ("deepseek", "openrouter", "deepseek/deepseek-v4.1-flash", "默认给 flash 档"),
    ("qwen3.6", "wandb", "Qwen/Qwen3.6-35B-A3B", "自动档落档"),
    ("qwen", "wandb", "Qwen/Qwen3.6-35B-A3B", ""),
    ("千问", "wandb", "Qwen/Qwen3.6-35B-A3B", ""),
    ("glm-5.1", "zai-org", "GLM-5.1", "自动档 pro 落档"),
    ("glm", "zai-org", "GLM-5.1", ""),
    ("智谱", "zai-org", "GLM-5.1", ""),
    # 自动档的档位名本身就是别名（--model pro 落 GLM-5.1）
    ("pro 1m", "zai-org", "GLM-5.1", "自动档 --model 'pro 1m'"),
    ("pro", "zai-org", "GLM-5.1", "自动档 --model pro"),
    ("standard", "wandb", "Qwen/Qwen3.6-35B-A3B", "自动档 --model standard"),
    ("auto", "wandb", "Qwen/Qwen3.6-35B-A3B", "自动档默认 auto"),
)

# 「随便」「都行」「你定」这类词＝让解析器自己挑，⛔ 不是错误。
ANY_WORDS = ("随便", "都行", "你定", "看着办", "任意", "any", "auto", "default",
             "默认", "随便挑", "你选", "无所谓", "whatever")

# 已知的「旧 id 已漂移」对照（38 号档）。命中时给提示，⛔ 不直接判死。
DRIFTED_IDS = {
    "longcat-2.5-preview-free": "longcat-2.5-free",
    "space-bunny-free": None,          # 已撤柜，无接任
}


def _norm(text: str) -> str:
    """归一化：全角转半角、去多余空白、小写。⛔ 不去中文。"""
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def parse_role(text: str) -> str | None:
    """从一句话里认出角色键。认不出返回 None（⛔ 不猜成 sailor）。"""
    s = _norm(text)
    if not s:
        return None
    # 长词优先：`second_mate` 先于 `mate`，否则「二副」会被 `mate` 抢走
    hits = []
    for role, aliases in ROLE_ALIASES.items():
        for alias in aliases:
            if _norm(alias) in s:
                hits.append((len(alias), role))
    if not hits:
        return None
    hits.sort(reverse=True)
    return hits[0][1]


def wants_any(text: str) -> bool:
    """用户是不是说了「随便／你定」。"""
    s = _norm(text)
    return any(_norm(w) in s for w in ANY_WORDS)


def parse_model(text: str) -> dict | None:
    """从一句话里认出模型候选。认不出返回 None。

    返回 {"provider", "model", "matched", "note"}。⛔ 这是候选不是真值——
    真值只有探活回执能给。
    """
    s = _norm(text)
    if not s:
        return None
    # 长词优先：`deepseek-v4.1-flash` 先于 `deepseek`
    best = None
    for alias, provider, model, note in MODEL_ALIASES:
        key = _norm(alias)
        if key and key in s:
            if best is None or len(key) > len(_norm(best[0])):
                best = (alias, provider, model, note)
    if best is None:
        return None
    alias, provider, model, note = best
    return {"provider": provider, "model": model, "matched": alias, "note": note}


def drift_hint(text: str) -> str | None:
    """用户说的名字是不是已知的旧 id。是则返回提示串。"""
    s = _norm(text)
    for old, new in DRIFTED_IDS.items():
        if _norm(old) in s:
            if new:
                return f"`{old}` 已改名 `{new}`（旧 id 漂移，死的是名字不是能力）"
            return f"`{old}` 已下架，无接任档"
    return None


def resolve(text: str, role: str | None = None) -> dict:
    """把一句话解析成「给哪个角色配哪个模型」。

    返回：
      {"ok": bool, "role": str|None, "model": dict|None,
       "any": bool, "hint": str|None, "reason": str|None}

    ⛔ 本函数不跑命令、不写配置。它只回答「用户这句话我读成了什么」，
    好让调用方在**真跑之前**把理解摆给用户看一眼。
    """
    role_key = parse_role(text) or role
    any_word = wants_any(text)
    model = parse_model(text)
    hint = drift_hint(text)

    if model is None and not any_word:
        return {"ok": False, "role": role_key, "model": None, "any": False,
                "hint": hint,
                "reason": ("这句话里没认出模型名。给个名字就行（gemini／deepseek／qwen／glm／"
                           "pro／standard），或者说「随便」让我自己挑。")}
    if role_key is None:
        return {"ok": False, "role": None, "model": model, "any": any_word,
                "hint": hint,
                "reason": "没认出这是给哪个角色配的（水手／船长／大副／二副）。"}
    return {"ok": True, "role": role_key, "model": model, "any": any_word,
            "hint": hint, "reason": None}


def candidates_for_any(role: str) -> list[dict]:
    """用户说「随便」时给什么。

    按角色给默认：评审席要能读文件跑命令（⛔ 别给纯问答档），实现器要能写文件。
    返回按偏好排序的候选，调用方逐个探活，第一个真落档的胜出。
    """
    if role in ("captain", "mate", "second_mate"):
        # 评审席：优先跨供应商，避免同源自评
        return [
            {"provider": "gemini", "model": "gemini-4-hydrogen", "why": "快照通道直连，跨供应商"},
            {"provider": "zai-org", "model": "GLM-5.1", "why": "自动档 pro 池"},
            {"provider": "wandb", "model": "Qwen/Qwen3.6-35B-A3B", "why": "自动档 standard 池"},
        ]
    return [
        {"provider": "openrouter", "model": "deepseek/deepseek-v4.1-flash", "why": "快且便宜"},
        {"provider": "gemini", "model": "gemini-4-hydrogen", "why": "快照通道直连"},
        {"provider": "wandb", "model": "Qwen/Qwen3.6-35B-A3B", "why": "自动档 standard 池"},
    ]


def build_command(role: str, provider: str, model: str, mode: str = "agents") -> str:
    """按角色拼一条能跑的命令。

    ⛔ 评审席必须 `--mode agents`：ask 档没有读文件/跑命令的工具，
    它说「看不到不能判」时退出码仍是 0（§2.385）。
    实现器用 agents（要写文件）。

    **2026-11-25 修**：任务串里 ⛔ 不写双引号。旧版把 JSON 示例原样塞进任务串
    （`{"verdict":"pass|fail"}`），那些裸引号在 shell 层面就把任务串截断了——
    命令看着像对的，实际跑起来是两段。改用中文书名号与单引号表达同一意思，
    任务串里一个 `"` 都没有，探活替换时也不会错位。
    """
    review = role in ("captain", "mate", "second_mate")
    if review:
        task = ("你是评审席。读 $PWD 下被改的文件与 .aurora/tasks/<id>/evidence/ 的回执，"
                "按 acceptance 逐条判。末行只输出一行 JSON，键为 reviewer_id、verdict、reason，"
                "verdict 取 pass 或 fail。")
    else:
        task = "按卡上的 acceptance 实现。改完自己跑 build 与 test，把结果说清楚。"
    # 命令模板读本机配置（执行器名、参数、权限旗标都在本机），⛔ 仓里不写谁家 CLI。
    exe = channels.exe_of_kind("json_snapshot")
    tmpl = str(channels.cli_spec().get("command_template") or
               '<exe> run "{task}" --model {model} --mode {mode} --json < /dev/null')
    return tmpl.format(exe=exe or "<exe>", task=task, model=model, mode=mode)
