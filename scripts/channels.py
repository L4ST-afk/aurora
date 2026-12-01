"""通道目录：仓里只出现中性 id，厂商名、端点与凭据路径都在本机 `~/.aurora/channels.json`。

为什么单列一个模块：`review_bridge.py` 与 `crew.py` 都要回答三个问题——「这个名字对应哪个
通道」「它的端点和身份头从哪来」「这个执行器是什么形状的回执」。过去这三件事写在代码里，
等于把「我用哪家、走哪个端口、key 放哪」一起公开。现在代码只认中性 id（`ide`／`gui`／
`gui2`／`cli`），真实取值全部落本机配置；clone 下来的人读到的是机制，不是别人的环境。

本机配置结构（缺省项可省略）：

    {
      "aliases":  {"<历史名>": "<中性 id>"},
      "channels": {
        "ide":  {"endpoint": "http://127.0.0.1:PORT/v1/chat/completions"},
        "gui":  {"endpoint": "https://…", "auth": {"mode": "bearer_file", "file": "~/.app/auth.json",
                                                    "path": ["session"]}},
        "gui2": {"endpoint": "https://…", "auth": {"mode": "key", "env": "AURORA_GUI2_API_KEY",
                                                    "secrets": "~/.secrets/api-keys.env"}}
      },
      "cli": {"node": "/path/to/node", "script": "/path/to/cli.js",
              "model_prefix": "<provider>/<id>", "relay": "http://127.0.0.1:PORT/…/messages"},
      "harnesses": {"<可执行文件名>": {"kind": "json_cli|plain|marked|relay", "name": "<中性名>"}}
    }

⛔ 本文件不写任何厂商名、域名或本机绝对值；缺配置就报「没配」，⛔ 拿缺省值冒充可用。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# 配置目录可覆盖（测试隔离用，仿 `AURORA_CREW_HOME`／`FLUENSAND_HOME`）：
# 自检把临时夹具写进 `$AURORA_CHANNELS_HOME/channels.json`，就不必依赖作者本机那份。
CONFIG_PATH = Path(os.environ.get("AURORA_CHANNELS_HOME") or (Path.home() / ".aurora")) / "channels.json"

# 中性通道与它们的缺省形状。缺省只放「本机回环」这种不指向任何外部主体的写法。
DEFAULTS: dict[str, Any] = {
    "aliases": {},
    "channels": {
        "ide": {"endpoint": "http://127.0.0.1:8993/v1/chat/completions", "auth": {"mode": "none"}},
        "gui": {"endpoint": "", "auth": {"mode": "bearer_file", "file": "", "path": ["session"]}},
        "gui2": {"endpoint": "", "auth": {"mode": "key", "env": "AURORA_GUI2_API_KEY",
                                          "secrets": "~/.secrets/api-keys.env"}},
        "cli": {"endpoint": "", "auth": {"mode": "none"}},
    },
    "cli": {"node": "", "script": "", "model_prefix": "", "relay": "",
            # 快照型执行器的命令模板；留空即用 crew_resolve 里的通用缺省。
            "command_template": ""},
    "harnesses": {"cli-anything-doubao": {"kind": "cli", "name": "豆包 CLI"}},
    # 工具一开就自建的运行时目录（不是实现器的改动，⛔ 不进提交闸）。
    "tool_dirs": [".claude/", ".cursor/", ".idea/", ".vscode/"],
}


def _expand(value: str) -> Path | None:
    text = str(value or "").strip()
    if not text:
        return None
    return Path(os.path.expanduser(os.path.expandvars(text)))


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, value in (over or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load() -> dict:
    """本机配置；读不到就只用缺省（缺省里没有任何外部主体）。"""
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return _merge(DEFAULTS, raw)


def canon(name: str) -> str:
    """把历史名或别名折成中性 id；认不出就原样返回（调用方自己报错）。"""
    text = str(name or "").strip()
    aliases = load().get("aliases") or {}
    return str(aliases.get(text) or text)


def endpoint(name: str) -> str:
    """端点：环境变量 `AURORA_<ID>_ENDPOINT` ＞ 本机配置 ＞ 缺省（只给本机回环）。"""
    ident = canon(name)
    env = os.environ.get("AURORA_%s_ENDPOINT" % ident.upper().replace("-", "_"))
    if env:
        return env.strip()
    spec = (load().get("channels") or {}).get(ident) or {}
    return str(spec.get("endpoint") or "").strip()


def auth_spec(name: str) -> dict:
    ident = canon(name)
    spec = (load().get("channels") or {}).get(ident) or {}
    mode = spec.get("auth") or {"mode": "none"}
    return mode if isinstance(mode, dict) else {"mode": "none"}


def channel_ids() -> list[str]:
    """可用的中性 id（按配置里出现的顺序，`ide` 在前当缺省）。"""
    ids = list((load().get("channels") or {}).keys())
    preferred = "ide"
    if preferred in ids:
        ids.remove(preferred)
        ids.insert(0, preferred)
    return ids


def exe_of_kind(kind: str) -> str:
    """本机执行器表里第一个指定形状的可执行文件名（认不出返回空串）。"""
    for exe, spec in (harness_table() or {}).items():
        if isinstance(spec, dict) and str(spec.get("kind") or "") == kind:
            return str(exe)
    return ""


def tool_dirs() -> tuple:
    """工具自建的运行时目录（带尾斜杠）。本机配置 `tool_dirs` 覆盖缺省。"""
    dirs = load().get("tool_dirs")
    if not isinstance(dirs, list) or not dirs:
        dirs = DEFAULTS["tool_dirs"]
    return tuple(str(d) if str(d).endswith("/") else str(d) + "/" for d in dirs)


def cli_spec() -> dict:
    return dict(load().get("cli") or {})


def harness_table() -> dict:
    """执行器表：{可执行文件名 or 片段: {kind, name}}。仅本机配置里有。"""
    table = load().get("harnesses") or {}
    return table if isinstance(table, dict) else {}


def read_secret(spec: dict) -> str:
    """按 auth 规格取身份串。⛔ 取不到就抛，让调用方报「没配」，不空手发请求。"""
    mode = str(spec.get("mode") or "none")
    if mode == "none":
        return ""
    if mode == "bearer_file":
        path = _expand(spec.get("file") or "")
        if path is None or not path.exists():
            raise SystemExit("通道身份文件没配：请在 ~/.aurora/channels.json 的 "
                             "channels.<id>.auth.file 写路径")
        data = json.loads(path.read_text(encoding="utf-8"))
        value: Any = data
        for key in (spec.get("path") or []):
            if not isinstance(value, dict):
                return ""
            value = value.get(key)
        return str(value or "")
    if mode == "key":
        env_name = str(spec.get("env") or "").strip()
        if env_name:
            env_value = os.environ.get(env_name)
            if env_value:
                return env_value.strip()
        secrets = _expand(spec.get("secrets") or "")
        if secrets is not None and secrets.exists():
            wanted = {env_name} if env_name else set()
            for line in secrets.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                if key.strip() in wanted:
                    return value.strip().strip('"').strip("'")
        raise SystemExit("通道密钥没配：请在 ~/.aurora/channels.json 的 channels.<id>.auth 里"
                         "写 env 或 secrets 路径，或把密钥放进密钥库")
    raise SystemExit(f"不认识的通道身份模式：{mode}")
