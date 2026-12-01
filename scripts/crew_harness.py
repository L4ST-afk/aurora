"""harness 检测与模型推荐：先看用户手上有什么，再让他挑。

为什么要有（2026-11-25 加，用户令）
------------------------------------
用户通常**只装了一个 harness**（各家 CLI 之一）。
他指模型时说的多半是「这个 harness 里的那个」，不是全宇宙的模型名。
以前 `crew assign` 要求用户自己拼 `provider/model` 全名——等于让他背一张
他根本不需要知道的表。

本件做三件事：
① **认 harness**：看 PATH 里有哪些可执行文件，哪个是当前在跑的那个。
② **列候选**：从该 harness 自己的清单里取模型（⛔ 不用硬编码表冒充真相）。
③ **留口子**：清单之外的名字照样能填，⛔ 不因为「不在推荐里」就拒。

判据（内化自本地AI通道 38／45 号档）
------------------------------------
· **在册 ≠ 可调**：清单里有名字不代表现在能派。本件只给**候选**，
  真落档仍由 crew.probe_model 跑一次回执核。⛔ 本件不判「可用」。
· **旧 id 漂移**：清单会变。所以候选每次现取，⛔ 不缓存成常量。
· **harness 自己的报错就是清单**：不少 CLI 对未知模型名会把整张可用表吐在错误里
  （实测 2026-11-25）。这是最可靠的取法——不需要额外命令、不需要登录态解析。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

import channels

# 已知 harness：可执行名 → 人读名，全部来自本机 `~/.aurora/channels.json` 的 `harnesses`。
# ⛔ 顺序＝推荐优先级（配置里先写的越可能是用户手上的那个）；仓里不写厂商名。


def _table() -> tuple:
    out = []
    for exe, spec in (channels.harness_table() or {}).items():
        if not isinstance(spec, dict):
            continue
        out.append((exe, str(spec.get("name") or exe)))
    return tuple(out)


def _tiers_of(exe: str) -> list[str]:
    spec = (channels.harness_table() or {}).get(exe) or {}
    tiers = spec.get("tiers") or []
    return [str(x) for x in tiers] if isinstance(tiers, list) else []


def detect_harnesses() -> list[dict]:
    """PATH 里有哪些 harness。返回 [{"exe","name","path"}]，按 HARNESSES 顺序。"""
    found = []
    for exe, name in _table():
        path = shutil.which(exe)
        if path:
            found.append({"exe": exe, "name": name, "path": path})
    return found


def current_harness() -> dict | None:
    """当前在跑的是哪个 harness。

    判据：环境变量优先（宿主会设），否则取 PATH 里第一个。
    ⛔ 不猜「装了就是当前」——装了三个的时候，第一个只是最可能。
    """
    for var in ("AURORA_HARNESS", "HARNESS"):
        val = (os.environ.get(var) or "").strip().lower()
        if val:
            for exe, name in _table():
                if val == exe or val == name.lower():
                    path = shutil.which(exe)
                    return {"exe": exe, "name": name, "path": path, "source": f"env:{var}"}
    found = detect_harnesses()
    if not found:
        return None
    top = dict(found[0])
    top["source"] = "path-first"
    return top


def list_harness_models(exe: str, timeout: int = 30) -> list[str]:
    """从 harness 自己的报错里取可用模型清单。

    做法（2026-11-25 实测最可靠的一条）：故意给一个不存在的模型名，harness 会把整张表
    吐在 stderr／stdout 里，再用配置里的正则抓出来。⛔ 不花钱、不需要登录态。
    配方在本机配置：`harnesses.<exe>.models = {"cmd": [...], "regex": "..."}`；
    没配就返回空——⛔ 不用硬编码表冒充真相。
    """
    spec = (channels.harness_table() or {}).get(exe) or {}
    probe = spec.get("models") or {}
    if not isinstance(probe, dict) or not probe.get("cmd"):
        return []
    path = shutil.which(exe)
    if not path:
        return []
    argv = [path] + [str(x) for x in (probe.get("cmd") or [])]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError):
        return []
    blob = (proc.stdout or "") + "\n" + (proc.stderr or "")
    pattern = str(probe.get("regex") or "")
    if not pattern:
        return []
    m = re.search(pattern, blob)
    if not m:
        return []
    names = [n.strip() for n in m.group(1).split(",")]
    return [n for n in names if n]


def recommend(role: str, harness: dict | None = None) -> dict:
    """按角色给推荐。返回 {"harness", "tiers", "models", "note"}。

    ⛔ 推荐只是「先试这几个」，不是「只能用这些」。清单外的名字照样能填。
    """
    h = harness or current_harness()
    out = {"harness": h, "tiers": [], "models": [], "note": ""}

    if h:
        tiers = _tiers_of(h["exe"])
        if tiers:
            out["tiers"] = tiers
            out["models"] = list_harness_models(h["exe"])
            out["note"] = ("档位（standard／pro 之类）会自动落到具体模型；"
                           "想点名就写具体模型名。清单外的名字也能填，探活会告诉你落没落档。")
            return out
        return out

    if h:
        out["note"] = (f"当前 harness 是 {h['name']}。它的模型清单要它自己的命令取，"
                       "本件没接——直接填名字，探活会核。")
        return out

    out["note"] = "没认出 harness。直接填模型名，或说「随便」让我按角色挑。"
    return out


def suggest_for_role(role: str, models: list[str], limit: int = 6) -> list[str]:
    """从清单里挑适合该角色的几个。

    评审席要能读文件跑命令（⛔ 别给纯 flash 档，它常常没有工具）；
    实现器要能写文件。⛔ 这只是排序，不是判活。
    """
    if not models:
        return []
    review = role in ("captain", "mate", "second_mate")
    # 评审席偏好：强推理档（opus／sol／pro／max／ultra／thinking）
    # 实现器偏好：快档（flash／haiku／mini／lightning／starter）
    strong = ("opus", "sol", "pro", "max", "ultra", "thinking", "terra", "argon")
    fast = ("flash", "haiku", "mini", "lightning", "starter", "small", "luna")

    def score(name: str) -> tuple:
        low = name.lower()
        if review:
            return (0 if any(k in low for k in strong) else 1, len(name))
        return (0 if any(k in low for k in fast) else 1, len(name))

    return sorted(models, key=score)[:limit]


def describe(role: str | None = None) -> str:
    """人读摘要：当前 harness + 推荐候选。给 `crew assign` 开场用。"""
    h = current_harness()
    lines = []
    if h:
        lines.append(f"当前 harness：{h['name']}（{h['path'] or h['exe']}，来源 {h['source']}）")
    else:
        lines.append("当前 harness：没认出（PATH 里没有已知的可执行文件）")
    others = [x for x in detect_harnesses() if not h or x["exe"] != h["exe"]]
    if others:
        lines.append("另外还装了：" + "、".join(x["name"] for x in others))

    rec = recommend(role or "sailor", h)
    if rec["tiers"]:
        lines.append("档位（会自动落具体模型）：" + "、".join(rec["tiers"]))
    if rec["models"]:
        picks = suggest_for_role(role or "sailor", rec["models"])
        lines.append("点名候选：" + "、".join(picks))
        lines.append(f"（共 {len(rec['models'])} 个可选，清单外的名字也能填）")
    if rec["note"]:
        lines.append(rec["note"])
    return "\n".join(lines)
