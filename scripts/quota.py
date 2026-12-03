"""额度轴：把「谁的额度还剩多久」变成排批的一维（1.30.39，禅院塔 §2.365／§2.391 指导下加）。

为什么有这一件
--------------
1.30.16 的排批只看本机：核／负载／内存／空闲盘／在航卡。这五样都答的是「机器能吃几条」，
⛔ 没有一样答「订阅还够不够跑」——于是「全批」会按卡号与成本上限排，把最贵的卡排在
额度最紧的席位上，跑到一半撞额度、判成 `review_unavailable`（§2.391：额度耗尽不是不同意）。

这里只做一件事：给每张卡一个**额度分**（pace＝剩余 ÷ 到重置还剩几小时，越大越该先跑），
排批时作一维次序。⛔ 不改闸、不改 state、不算钱：算错的代价只是「顺序不最优」，
而「没有这一轴」的代价是按错顺序花完额度。

数据从哪来（三级，前一级没有就退下一级；都没有＝这轴缺席，⛔ 不假装 0.5）
----------------------------------------------------------------------
① `AURORA_QUOTA_JSON`：宿主直接给的 JSON（文件路径或内联），格式
   `{"<席位或模型>": {"left": 0.0–1.0, "reset_in_h": 小时数, "model": "…"}}`
② `magpie accounts --json`：本机有 magpie 且它在答，就从它的账号余额里读
   （只认 `left`/`remaining`/`used` 这类**已用量**字段；⛔ 不猜额度总量）
③ 都没有 ⇒ 返回空表 + `note` 说明缺席。调用方必须把这句印出来（§2.386：零条目不算通过）。

判据（本轮自检钉死）
--------------------
· 没有数据时 `pace()` 返回 `{}`，`plan()` 的批次序与 1.30.16 逐字一致。
· 有数据时同一批里分高的先发；分相同仍按成本降序（旧规则），⛔ 不让额度轴吃掉重卡优先。
"""
from __future__ import annotations

import errno
import json
import os
import shutil
import subprocess
from pathlib import Path

# 剩余额度低于这个比例，就算「紧」——排批时往后放，但⛔ 不拦（拦是闸的事，不是排序的事）
TIGHT_LEFT = 0.15
# 重置小时数的下限：一小时以内重置的，不因为「马上就能用」被无限抬高
MIN_RESET_H = 0.25


def _num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # NaN 也当没有


def _norm_left(entry):
    """从一条账号记录里取「还剩多少」（0–1）。三种写法都认，⛔ 不替它算总量。"""
    for key in ("left", "remaining_ratio", "left_ratio"):
        got = _num(entry.get(key))
        if got is not None:
            return min(1.0, max(0.0, got))
    used = _num(entry.get("used_ratio"))
    if used is not None:
        return min(1.0, max(0.0, 1.0 - used))
    used, total = _num(entry.get("used")), _num(entry.get("total"))
    if used is not None and total:
        return min(1.0, max(0.0, 1.0 - used / total))
    return None


def _norm_reset_h(entry):
    for key in ("reset_in_h", "resets_in_hours", "hours_to_reset"):
        got = _num(entry.get(key))
        if got is not None:
            return max(MIN_RESET_H, got)
    minutes = _num(entry.get("resets_in_minutes"))
    if minutes is not None:
        return max(MIN_RESET_H, minutes / 60.0)
    return None


def pace(entries):
    """`{key: {left, reset_in_h}}` → `{key: score}`。分＝剩余 ÷ 到重置小时数（magpie 的 pace 同一算法）。

    ⛔ 缺 left 或缺 reset 的条目直接丢：只有一半数据的「额度分」是编出来的。
    """
    out = {}
    for key, entry in (entries or {}).items():
        if not isinstance(entry, dict):
            continue
        left, reset = _norm_left(entry), _norm_reset_h(entry)
        if left is None or reset is None:
            continue
        out[str(key)] = round(left / reset, 4)
    return out


def _from_env():
    raw = os.environ.get("AURORA_QUOTA_JSON") or ""
    if not raw.strip():
        return None, "没设 AURORA_QUOTA_JSON"
    text = raw
    path = Path(raw)
    try:
        is_file = "\n" not in raw and path.is_file()
    except OSError as exc:
        if exc.errno != errno.ENAMETOOLONG:
            raise
        # 单行内联 JSON 可能超过文件名长度。此时直接按 JSON 解析。
        is_file = False
    if is_file:
        text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except ValueError as exc:
        return None, f"AURORA_QUOTA_JSON 不是合法 JSON：{exc}"
    return (data if isinstance(data, dict) else None), "来自 AURORA_QUOTA_JSON"


def _from_magpie():
    exe = shutil.which("magpie") or str(Path.home() / ".local" / "bin" / "magpie")
    if not os.path.exists(exe):
        return None, "本机没有 magpie"
    try:
        done = subprocess.run([exe, "accounts", "--json"], capture_output=True,
                              text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"magpie accounts 跑不起来：{exc}"
    text = done.stdout or ""
    start = text.find("[")
    if start < 0:
        return None, "magpie accounts 没有 JSON（网关没在跑？）"
    try:
        rows = json.loads(text[start:])
    except ValueError:
        return None, "magpie accounts 的 JSON 读不动"
    entries = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        key = row.get("agent") or row.get("provider") or row.get("user")
        if not key:
            continue
        merged = entries.setdefault(str(key), {})
        for field, value in row.items():
            if field not in merged and isinstance(value, (int, float, str)):
                merged[field] = value
    return (entries or None), "来自 magpie accounts --json"


def read(repo=None):
    """三级读法 → `(score_by_key, note)`。note 一定会说话（§2.398：空消息等于没报）。"""
    for reader in (_from_env, _from_magpie):
        entries, note = reader()
        if not entries:
            continue
        scores = pace(entries)
        if scores:
            return scores, note
        return {}, f"{note}，但没有一条同时带「剩余」和「重置时刻」⇒ 额度轴缺席"
    return {}, "额度轴缺席（AURORA_QUOTA_JSON 没设、magpie 也没数据）：本轮按负载与成本排"


def score_of(scores, *keys):
    """按给定键顺序取第一条命中的分；没有返回 None（⛔ 不给默认分）。"""
    for key in keys:
        if key and key in (scores or {}):
            return scores[key]
    return None


_CMD_PATTERNS = (
    r"AUR_TIER=([^\s\"']+)",
    r"--model[=\s]+([^\s\"']+)",
    r"(?:^|\s)-m[=\s]+([^\s\"']+)",
    r"AUR_SEAT=([^\s\"']+)",
)


def keys_of(command):
    """从实现命令里猜出「这张卡在花谁的额度」的候选键（顺序＝优先级）。

    ⛔ 不是身份证明，只是排序用的线索：一个都取不到就返回 []，调用方按「无分」处理。
    """
    import re
    text = str(command or "")
    out = []
    for pattern in _CMD_PATTERNS:
        hit = re.search(pattern, text)
        if hit and hit.group(1) not in out:
            out.append(hit.group(1))
    return out
