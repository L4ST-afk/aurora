#!/usr/bin/env python3
"""卡面同步与旧名修正（2026-12-02 用户令「再次遍历和优化航卡」）。

两个独立问题，同一次遍历里查出来：

① **旧名残留**：`配套判据库Zojuta`／`内部判据库`／`另一套判据库Duconspectia` 是
   三个 skill 的旧称，现名分别是 `禅院塔Zojuta`／`矮凳桥Adagium`／`大观亭Duconspectia`。
   `.aurora/tasks.json`（真源）已全部改完（0 张残留），但 `cards/*.md` 卡面还有 30 张。
   卡面是写卡 agent 真正读的东西，指向不存在的目录 ⇒ 写出来的命令必然跑不动。

② **卡面漂移**：卡面 json 块与 `.aurora/tasks.json` 同 id 的字段不一致（23 张）。
   真源是 `.aurora/tasks.json`（SKILL.md:189「任务卡只读主仓库副本」），
   卡面是写卡时的原始稿。漂移方向实测都是**真源新、卡面旧**。

⛔ 本件只做这两件事，不碰卡面散文、不改 acceptance、不动 state。
⛔ 已 committed 的卡：只修旧名（那是错字），不同步字段（那是改卡面，无效）。

用法：
    python3 card_sync.py --dry-run
    python3 card_sync.py --apply
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
LIB_ROOT = SKILL_ROOT.parent.parent
CARDS_DIR = SKILL_ROOT / "cards"
TASKS_JSON = LIB_ROOT / ".aurora" / "tasks.json"
JSON_BLOCK = re.compile(r"```json\s*\n(.*?)\n```", re.S)

# 旧名 → 现名。顺序有意义：**长的先换**，否则 `配套判据库Zojuta` 会被
# `配套判据库` 先吃掉，剩下一个孤零零的 `Zojuta`。
#
# ⚠️ 两种形态都要处理（2026-12-02 实测）：带后缀的（`配套判据库Zojuta` 132 处）
#    和裸名的（`配套判据库` 241 处，后面接空格、顿号、斜杠、括号或句末）。
#    第一版只换了带后缀的，结果卡面还残留 21 张、死链 94 条。
#
# ⚠️ 裸名分两种语境，必须分开换（否则路径会变成不存在的目录）：
#    ① **路径**：`skills/内部判据库/references/` → 必须补全名 `矮凳桥Adagium`
#    ② **散文**：`内部判据库管概念结构` → 用简称 `矮凳桥` 更自然
#    所以路径规则排在前面，且带 `skills/` 前缀。
RENAMES = [
    # ① 路径（先做，带 skills/ 前缀，换全名）
    ("skills/配套判据库Zojuta", "skills/禅院塔Zojuta"),
    ("skills/配套判据库", "skills/禅院塔Zojuta"),
    ("skills/内部判据库", "skills/矮凳桥Adagium"),
    ("skills/另一套判据库Duconspectia", "skills/大观亭Duconspectia"),
    ("skills/另一套判据库", "skills/大观亭Duconspectia"),
    # ② 带后缀的散文（换全名）
    ("配套判据库Zojuta", "禅院塔Zojuta"),
    ("另一套判据库Duconspectia", "大观亭Duconspectia"),
    # ③ 裸名散文（换简称）
    ("配套判据库", "禅院塔"),
    ("另一套判据库", "大观亭"),
    ("内部判据库", "矮凳桥"),
]

# 同步哪些字段：只同步「命令类」字段——它们是可执行物，漂移了会真跑错。
# ⛔ 不同步 description／acceptance 等散文，那是写卡时的意图记录，改了会丢信息。
SYNC_FIELDS = ("build_command", "test_command", "test_groups", "goal_check",
               "implement_command", "fix_command")


def _fix_names(text):
    n = 0
    for old, new in RENAMES:
        c = text.count(old)
        if c:
            text = text.replace(old, new)
            n += c
    return text, n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    apply = args.apply and not args.dry_run

    data = json.loads(TASKS_JSON.read_text(encoding="utf-8"))
    live = {t.get("id"): t for t in (data.get("tasks") or [])}

    renamed, synced, skipped = [], [], []
    plan = []  # (path, new_text, tid, did_rename, did_sync)

    for p in sorted(CARDS_DIR.rglob("*.md")):
        text = p.read_text(encoding="utf-8")
        m = JSON_BLOCK.search(text)
        if not m:
            continue
        try:
            card = json.loads(m.group(1))
        except json.JSONDecodeError:
            skipped.append((p.name, "json 解析失败"))
            continue
        tid = card.get("id")
        lt = live.get(tid)
        if not lt:
            skipped.append((p.name, "真源里没有这张卡"))
            continue

        # ⚠️ 顺序要紧（2026-12-02 修）：先比对字段、再改旧名。
        #    反过来做的话，旧名一换两边都变新名、比对相等，同步就被静默跳过了
        #    （实测 zojuta-volume-downsize-p1 等 21 张这样漏掉）。
        did_sync = False
        if lt.get("state") != "committed":
            changed = False
            for k in SYNC_FIELDS:
                if card.get(k) != lt.get(k):
                    if k in lt:
                        card[k] = lt[k]
                    else:
                        card.pop(k, None)
                    changed = True
            if changed:
                did_sync = True

        # 改旧名：对整张卡面文本做（散文里也有旧名，那些也要改）
        new_text, n_rename = _fix_names(text)
        did_rename = n_rename > 0

        if did_sync:
            # 字段已改在 card 对象上，把整个 json 块重写一遍
            m2 = JSON_BLOCK.search(new_text)
            new_json = json.dumps(card, ensure_ascii=False, indent=2)
            new_text = new_text[:m2.start(1)] + new_json + new_text[m2.end(1):]

        if did_rename or did_sync:
            plan.append((p, new_text, tid, did_rename, did_sync))
            if did_rename:
                renamed.append((p.name, n_rename))
            if did_sync:
                synced.append(p.name)

    print("旧名修正 {} 张（共 {} 处）".format(len(renamed), sum(n for _, n in renamed)))
    for name, n in renamed:
        print("    {}  {} 处".format(name, n))
    print()
    print("字段同步 {} 张（未入港卡，只同步命令类字段）".format(len(synced)))
    for name in synced:
        print("    {}".format(name))
    if skipped:
        print()
        print("跳过 {} 张：".format(len(skipped)))
        for name, why in skipped:
            print("    {}  {}".format(name, why))

    if not apply:
        print("\n（--dry-run：没写盘。）")
        return 0

    backup = LIB_ROOT / ".aurora" / "backup-card-sync-20261202"
    backup.mkdir(parents=True, exist_ok=True)
    for p, new_text, tid, did_rename, did_sync in plan:
        bdir = backup / "cards" / p.parent.name
        bdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, bdir / p.name)
        p.write_text(new_text, encoding="utf-8")

    print("\n✓ 已写 {} 张卡面；备份在 {}".format(len(plan), backup))
    return 0


if __name__ == "__main__":
    sys.exit(main())
