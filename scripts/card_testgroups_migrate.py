#!/usr/bin/env python3
"""把卡面上「串多根扫」的 test_command 改写成 test_groups（2026-12-02 用户令「全批」）。

为什么要有它：
`references/card-fields.md` 早就写着「多根／慢测试写 test_groups」，但写卡 agent 面前
只有一条路——内联 `python3 -c` 串扫多个根。实测 29 张卡这样写，7 根扫 434 秒，
其中天明渡一根占 428 秒，其余六根加起来 6 秒。真正的病不是「测试慢」，是
「串行 + capture_output 把心跳饿死 + 一根慢拖死整张卡」。

本件只做**机械可判**的那部分：从 `test_command` 里认出根目录列表，拆成每组一个根。
认不出的一律**不动**并说清为什么——⛔ 不猜、⛔ 不重写测试逻辑。

用法：
    python3 card_testgroups_migrate.py --dry-run          # 只报，不写
    python3 card_testgroups_migrate.py --apply            # 真写（卡面 + tasks.json）
    python3 card_testgroups_migrate.py --apply --only <id> [...]

退出码：0 全部处理完／1 有卡认不出而跳过（不算失败）／2 参数错
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
LIB_ROOT = SKILL_ROOT.parent.parent
CARDS_DIR = SKILL_ROOT / "cards"
TASKS_JSON = LIB_ROOT / ".aurora" / "tasks.json"

# 卡面里 json 块的位置：```json ... ```
JSON_BLOCK = re.compile(r"```json\s*\n(.*?)\n```", re.S)


def _root_list(text):
    """从命令里认出根目录列表。返回 (变量名, [根...]) 或 (None, [])。

    只认「列表字面量」这一种能机械取的形态：
        roots=['a','b']  /  pyselft=[base/'a/scripts/selftest.py', ...]
    ⛔ 不认 glob、不认运行时拼出来的列表——那些认不出就该跳过，不猜。
    """
    for var in ("roots", "pyselft", "ROOTS"):
        m = re.search(r"\b" + var + r"\s*=\s*\[([^\]]*)\]", text)
        if not m:
            continue
        body = m.group(1)
        # 形态一：纯字符串列表 roots=['a','b']
        items = re.findall(r"['\"]([^'\"]+)['\"]", body)
        if items:
            return var, items
        # 形态二：base/'x/scripts/selftest.py' 这种 Path 拼接
        items = re.findall(r"['\"]([^'\"]+/scripts/selftest\.py)['\"]", body)
        if items:
            return var, [i.rsplit("/scripts/selftest.py", 1)[0] for i in items]
    return None, []


def _normalize_root(root, text):
    """把根目录规范成绝对路径。命令里有 base=Path('/...') 就用它拼。"""
    if root.startswith("/"):
        return root
    m = re.search(r"base\s*=\s*Path\(\s*['\"]([^'\"]+)['\"]\s*\)", text)
    base = m.group(1) if m else str(LIB_ROOT / "skills")
    return str(Path(base) / root)


def _has_selftest(root):
    return (Path(root) / "scripts" / "selftest.py").is_file()


def build_groups(command):
    """把一条串扫命令拆成 test_groups。返回 (groups, note)。

    groups 为 None 表示认不出／不该动，note 说清原因。
    """
    text = str(command or "")
    var, roots = _root_list(text)
    if not roots:
        return None, "认不出根目录列表（不是 roots=[...] 这种字面量形态）"
    if len(roots) < 2:
        return None, "只有 {} 个根，不算串扫".format(len(roots))
    groups = []
    missing = []
    for raw in roots:
        root = _normalize_root(raw, text)
        if not _has_selftest(root):
            missing.append(root)
            continue
        groups.append({
            "name": Path(root).name,
            "cmd": [sys.executable, str(Path(root) / "scripts" / "selftest.py")],
            "cwd": root,
            "tier": "slow",
        })
    if not groups:
        return None, "所有根都没有 scripts/selftest.py"
    note = "拆成 {} 组".format(len(groups))
    if missing:
        note += "；跳过 {} 个没有 selftest 的根：{}".format(
            len(missing), "、".join(Path(m).name for m in missing[:3]))
    return groups, note


def _load_card_json(path):
    """从卡面 markdown 里取出 json 块并解析。返回 (data, span) 或 (None, None)。"""
    text = path.read_text(encoding="utf-8")
    m = JSON_BLOCK.search(text)
    if not m:
        return None, None
    try:
        return json.loads(m.group(1)), (m.start(1), m.end(1))
    except json.JSONDecodeError:
        return None, None


def _card_paths():
    out = {}
    for p in list(CARDS_DIR.rglob("*.md")) + list(CARDS_DIR.rglob("*.json")):
        out[p.stem] = p
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真写（默认只报）")
    ap.add_argument("--dry-run", action="store_true", help="只报不写（默认行为）")
    ap.add_argument("--only", nargs="*", help="只处理这些 id")
    args = ap.parse_args()
    apply = args.apply and not args.dry_run

    sys.path.insert(0, str(SKILL_ROOT / "scripts"))
    import aurora  # noqa: E402

    data = json.loads(TASKS_JSON.read_text(encoding="utf-8"))
    tasks = data.get("tasks") or []
    by_id = {t.get("id"): t for t in tasks}
    cards = _card_paths()

    targets = []
    for t in tasks:
        codes = [c for _, c, _, _ in aurora.card_blocking_command_issues(t)]
        if "card_command_serial_multiroot" in codes:
            targets.append(t)
    if args.only:
        want = set(args.only)
        targets = [t for t in targets if t.get("id") in want]

    print("待处理 {} 张（串多根扫）".format(len(targets)))
    done, skipped, refused = [], [], []
    for t in targets:
        tid = t.get("id")
        state = t.get("state")
        if state == "committed":
            refused.append((tid, "已入港（committed）：改卡面无效，须开 -p2 supersede 新卡"))
            continue
        path = cards.get(tid)
        if not path:
            skipped.append((tid, "找不到卡面文件"))
            continue
        card, span = _load_card_json(path)
        if card is None:
            skipped.append((tid, "卡面里没有可解析的 json 块"))
            continue
        command = card.get("test_command") or t.get("test_command") or ""
        groups, note = build_groups(command)
        if not groups:
            skipped.append((tid, note))
            continue
        done.append((tid, path, card, span, groups, note, command))

    print()
    for tid, path, card, span, groups, note, _cmd in done:
        print("✓ {}\n    {}\n    {}".format(
            tid, note, " / ".join(g["name"] for g in groups)))
    for tid, why in skipped:
        print("· {} 跳过：{}".format(tid, why))
    for tid, why in refused:
        print("⛔ {} 不动：{}".format(tid, why))
    print("\n可改 {} 张 / 跳过 {} 张 / 拒改 {} 张".format(len(done), len(skipped), len(refused)))

    if not apply:
        print("\n（--dry-run：没写盘。加 --apply 才真改。）")
        return 0

    # 真写：先备份，再改卡面 + tasks.json
    backup = LIB_ROOT / ".aurora" / "backup-card-testgroups-20261202"
    backup.mkdir(parents=True, exist_ok=True)
    (backup / "tasks.json").write_text(TASKS_JSON.read_text(encoding="utf-8"), encoding="utf-8")

    written = 0
    for tid, path, card, span, groups, note, command in done:
        text = path.read_text(encoding="utf-8")
        bdir = backup / "cards" / path.parent.name
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / path.name).write_text(text, encoding="utf-8")

        card["test_groups"] = groups
        card.pop("test_command", None)
        new_json = json.dumps(card, ensure_ascii=False, indent=2)
        start, end = span
        path.write_text(text[:start] + new_json + text[end:], encoding="utf-8")

        live = by_id.get(tid)
        if live is not None:
            live["test_groups"] = groups
            live.pop("test_command", None)
        written += 1

    TASKS_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n✓ 已写 {} 张卡面 + tasks.json；备份在 {}".format(written, backup))
    return 0


if __name__ == "__main__":
    sys.exit(main())
