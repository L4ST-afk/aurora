#!/usr/bin/env python3
"""航卡自动升级（2026-12-02 用户令）。

用户原话：「由于天明渡自身的特性决定了迭代频繁，请你内化一套卡片版本自动更新机制，
在触发开航时，自动检测当前航卡是否符合当前天明渡的写卡规范、自动优化航卡内容
（为了控制阻塞和token消耗，不遍历改所有卡？）」

## 为什么不能「遍历全库」

天明渡自己迭代快，写卡规范跟着变。全库 83 张卡里，规范一变就有几十张落后。
但开航时只关心**这一张**——遍历全库改卡是拿开航的时间去还历史债，而且
改别的卡会撞上「已入港卡改卡面无效」的规矩，白改。

⇒ **只升级当前要开的那张卡**。其余卡等它自己被开航时再升级。
   每张卡一生只升一次（升级后打 `card_schema` 戳），不会重复算。

## 三档处置

| 档 | 判据 | 动作 |
|---|---|---|
| 安全 | 纯机械改写，语义不变（`capture_output` 去掉、`timeout=600` 降 300、串多根拆 `test_groups`） | **直接改**，记 `auto_upgraded` |
| 提示 | 需要人判断（旧名残留、缺 `goal_check`） | 只警告，不改 |
| 阻断 | 改不了又跑不了 | 交给 `preflight_refusals` 原有的阻断 |

⛔ 不改 `acceptance`／`description`／`goal`——那是卡的意图，机器不该替人重写。
⛔ 不改已入港（committed）的卡——`cardcheck` 规矩：改卡面无效，要开 `-p2`。

## 怎么算「符合当前规范」

规范版本号写在 `references/card-fields.md` 的 `CARD_SCHEMA_VERSION` 常量里。
卡上升级后写 `"card_schema": <版本>`。开航时比对：
  - 卡上没有 `card_schema` ⇒ 老卡，跑一次升级
  - 卡上 `card_schema` < 当前版本 ⇒ 规范变过，跑一次升级
  - 相等 ⇒ 跳过（零成本）

## 开关

`AURORA_CARD_AUTOUPGRADE=0` 关闭（默认开）。
`AURORA_CARD_AUTOUPGRADE=dry` 只报不改。
"""
import json
import os
import re
import sys

# 规范版本。改 `card-fields.md` 里任何会影响「卡能不能跑」的约定时 +1。
# 历史：
#   1 —— 初版（test_groups 落地、三条阻塞写法禁令）
#   2 —— 2026-12-02 旧名清算（配套判据库→禅院塔、内部判据库→矮凳桥、另一套判据库→大观亭）
CARD_SCHEMA_VERSION = 2

# 旧名 → 现名。与 card_sync.py 同表，但这里只做「卡内命令字段」的替换，
# 因为散文里的旧名不影响能不能跑（那是文档债，不占开航时间）。
RENAMES_COMMAND = [
    ("skills/配套判据库Zojuta", "skills/禅院塔Zojuta"),
    ("skills/配套判据库", "skills/禅院塔Zojuta"),
    ("skills/内部判据库", "skills/矮凳桥Adagium"),
    ("skills/另一套判据库Duconspectia", "skills/大观亭Duconspectia"),
    ("skills/另一套判据库", "skills/大观亭Duconspectia"),
    ("配套判据库Zojuta", "禅院塔Zojuta"),
    ("另一套判据库Duconspectia", "大观亭Duconspectia"),
    ("配套判据库", "禅院塔"),
    ("另一套判据库", "大观亭"),
    ("内部判据库", "矮凳桥"),
]

# 会被自动改写的字段（⛔ 不含 acceptance／description／goal）
COMMAND_FIELDS = ("build_command", "test_command", "goal_check", "implement_command",
                  "fix_command")


def _mode():
    raw = str(__import__("os").environ.get("AURORA_CARD_AUTOUPGRADE", "1")).strip().lower()
    if raw in ("0", "off", "false", "no"):
        return "off"
    if raw in ("dry", "report", "check"):
        return "dry"
    return "on"


def _rename(text):
    """命令里的旧名换成现名。返回 (新文本, 换了几处)。"""
    n = 0
    for old, new in RENAMES_COMMAND:
        c = text.count(old)
        if c:
            text = text.replace(old, new)
            n += c
    return text, n


def _drop_capture_output(command):
    """去掉 `capture_output=True`（连同它前面的逗号）。

    为什么安全：这条参数只是「把子进程输出收进内存」，去掉后输出直接进日志。
    对判 rc 没有任何影响——rc 照样拿得到，只是不再吞输出。
    """
    text = str(command or "")
    if "capture_output=True" not in text:
        return text, False
    # 连同前面可能有的 ", " 一起删，避免留下 `subprocess.run([...], , text=True)`
    new = re.sub(r",\s*capture_output\s*=\s*True", "", text)
    new = re.sub(r"capture_output\s*=\s*True\s*,\s*", "", new)
    new = new.replace("capture_output=True", "")
    return new, new != text


def _lower_timeout(command):
    """`timeout=600` → `timeout=300`（给静默看门狗留余量）。"""
    text = str(command or "")
    if "timeout=600" not in text:
        return text, False
    return text.replace("timeout=600", "timeout=300"), True


def _split_multiroot(command, task_id=""):
    """串多根扫 → test_groups。认不出就原样返回（⛔ 不猜）。"""
    text = str(command or "")
    # 只认 roots=[...] 字面量形态（第一批迁移器的判据）
    m = re.search(r"\broots\s*=\s*\[([^\]]*)\]", text)
    if not m:
        return None, 0
    names = re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))
    if len(names) < 2:
        return None, 0
    base_m = re.search(r"base\s*=\s*Path\(\s*['\"]([^'\"]+)['\"]\s*\)", text)
    base = base_m.group(1) if base_m else os.getcwd()
    from pathlib import Path
    groups = []
    for name in names:
        root = Path(name) if name.startswith("/") else Path(base) / name
        if (root / "scripts" / "selftest.py").is_file():
            groups.append({"name": root.name,
                           "cmd": [sys.executable, str(root / "scripts" / "selftest.py")],
                           "cwd": str(root), "tier": "slow"})
    if len(groups) < 2:
        return None, 0
    return groups, len(groups)


def upgrade_task(task, repo=None):
    """检测并就地升级一张卡。返回 (changed, notes, warnings)。

    changed —— 真的改了什么（空 dict 表示这张卡已经合规）
    notes   —— 做了什么，给人看
    warnings—— 需要人判断、机器不敢改的

    ⛔ 不改已入港的卡（state=committed）：改卡面无效，要开 -p2。
    ⛔ 不改 acceptance／description／goal。
    """
    mode = _mode()
    notes, warnings = [], []
    if mode == "off":
        return {}, [], []

    task_id = task.get("id") or "?"
    if task.get("state") == "committed":
        return {}, [], []

    # ① 规范版本比对：相等就跳过（零成本快路）
    have = task.get("card_schema")
    try:
        have_n = int(have)
    except (TypeError, ValueError):
        have_n = 0
    if have_n >= CARD_SCHEMA_VERSION:
        return {}, [], []

    changed = {}

    # ② 命令字段里的旧名
    for field in COMMAND_FIELDS:
        raw = task.get(field)
        if not isinstance(raw, str) or not raw:
            continue
        new, n = _rename(raw)
        if n:
            task[field] = new
            changed[field] = "旧名换现名 {} 处".format(n)
            notes.append("{}：旧名换现名 {} 处".format(field, n))

    # ③ 去掉 capture_output=True
    for field in ("build_command", "test_command"):
        raw = task.get(field)
        if not isinstance(raw, str) or not raw:
            continue
        new, did = _drop_capture_output(raw)
        if did:
            task[field] = new
            changed[field] = changed.get(field, "") + "；去掉 capture_output"
            notes.append("{}：去掉 capture_output（输出不再被吞，看门狗能看见心跳）".format(field))

    # ④ timeout=600 → 300
    for field in ("build_command", "test_command"):
        raw = task.get(field)
        if not isinstance(raw, str) or not raw:
            continue
        new, did = _lower_timeout(raw)
        if did:
            task[field] = new
            changed[field] = changed.get(field, "") + "；timeout 600→300"
            notes.append("{}：timeout 600→300（与看门狗阈值错开）".format(field))

    # ⑤ 串多根扫 → test_groups（只在没有 test_groups 时做）
    if not task.get("test_groups"):
        raw = task.get("test_command")
        if isinstance(raw, str) and raw:
            groups, n = _split_multiroot(raw, task_id)
            if groups:
                task["test_groups"] = groups
                task.pop("test_command", None)
                changed["test_groups"] = "串多根扫拆成 {} 组".format(n)
                notes.append("test_command → test_groups：拆成 {} 组并行（原串行总耗时是各组之和）".format(n))

    # ⑥ 需要人判断的：只警告
    for field in COMMAND_FIELDS:
        raw = task.get(field)
        if isinstance(raw, str) and "capture_output=True" in raw:
            warnings.append("{}：仍含 capture_output=True（自动改写失败，需人看）".format(field))
    if task.get("test_command") and not task.get("test_groups"):
        raw = task["test_command"]
        if re.search(r"\broots\s*=\s*\[", raw):
            warnings.append("test_command：看着像串多根扫但拆不出来（根目录列表里没有 ≥2 个带 selftest 的根），需人看")

    # ⑦ 打戳：无论改没改，都记「这张卡按 vN 检查过」
    if mode == "on":
        task["card_schema"] = CARD_SCHEMA_VERSION
        if changed:
            task["card_schema_upgraded_at"] = _now()
    elif mode == "dry":
        notes = ["[dry] " + n for n in notes]

    return changed, notes, warnings


def _now():
    import datetime
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def describe(task):
    """给人看的一行：这张卡的规范状态。"""
    have = task.get("card_schema")
    try:
        have_n = int(have)
    except (TypeError, ValueError):
        have_n = 0
    if have_n >= CARD_SCHEMA_VERSION:
        return "card_schema v{}（当前）".format(have_n)
    if have_n:
        return "card_schema v{}（当前 v{}，开航时自动升）".format(have_n, CARD_SCHEMA_VERSION)
    return "card_schema 未标（当前 v{}，开航时自动升）".format(CARD_SCHEMA_VERSION)
