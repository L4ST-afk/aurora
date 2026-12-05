#!/usr/bin/env python3
"""把「混合型」串扫命令拆成 test_groups（2026-12-02 用户令「全批」第二批）。

第一批 `card_testgroups_migrate.py` 只认纯 `roots=[...]` 形态，22 张卡已迁。
剩下 4 张卡的命令是**三段拼起来**的：

    pyselft=[base/'A/scripts/selftest.py', ...]   # ① 各根 selftest
    for q in ['B', 'C']:                          # ② glob tests/test_*.py
        t = list(qd.glob('tests/test_*.py')) + list(qd.glob('scripts/selftest.py'))
    f = base/'D'                                  # ③ node --test

机械转换会丢测试，所以第一批跳过了它们。本件逐段认，认出的段各成一组，
认不出的段**原样保留**并单独成组（⛔ 不删、不改写、不猜）。

用法：
    python3 card_mixed_migrate.py --dry-run
    python3 card_mixed_migrate.py --apply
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


def _base_dir(text):
    m = re.search(r"base\s*=\s*Path\(\s*['\"]([^'\"]+)['\"]\s*\)", text)
    return Path(m.group(1)) if m else LIB_ROOT / "skills"


def _pyselft_groups(text, base):
    """① pyselft=[base/'X/scripts/selftest.py', ...] → 每组一个根。"""
    m = re.search(r"pyselft\s*=\s*\[([^\]]*)\]", text)
    if not m:
        return [], []
    names = re.findall(r"['\"]([^'\"]+)/scripts/selftest\.py['\"]", m.group(1))
    groups, skipped = [], []
    for name in names:
        root = base / name
        if (root / "scripts" / "selftest.py").is_file():
            groups.append({"name": Path(name).name, "cmd": [sys.executable,
                           str(root / "scripts" / "selftest.py")],
                           "cwd": str(root), "tier": "slow"})
        else:
            skipped.append(str(name))
    return groups, skipped


def _glob_groups(text, base):
    """② for q in ['B','C']: glob('tests/test_*.py') + glob('scripts/selftest.py')。"""
    m = re.search(r"for\s+q\s+in\s+\[([^\]]*)\]", text)
    if not m:
        return [], []
    names = re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))
    groups, skipped = [], []
    for name in names:
        root = base / name
        if not root.is_dir():
            skipped.append(str(name))
            continue
        has_tests = bool(list(root.glob("tests/test_*.py")))
        has_selftest = (root / "scripts" / "selftest.py").is_file()
        if has_tests:
            groups.append({"name": Path(name).name + "-unittest",
                           "cmd": [sys.executable, "-m", "unittest", "discover",
                                   "-s", "tests", "-q"],
                           "cwd": str(root), "tier": "slow"})
        if has_selftest:
            groups.append({"name": Path(name).name + "-selftest",
                           "cmd": [sys.executable, str(root / "scripts" / "selftest.py")],
                           "cwd": str(root), "tier": "slow"})
        if not has_tests and not has_selftest:
            skipped.append(str(name))
    return groups, skipped


def _node_groups(text, base):
    """③ f = base/'D'; node --test（自动发现）→ 一组。"""
    m = re.search(r"f\s*=\s*base\s*/\s*['\"]([^'\"]+)['\"]", text)
    if not m:
        return [], []
    name = m.group(1)
    root = base / name
    if not (root / "test").is_dir():
        return [], [str(name)]
    # ⛔ 不能写 `node --test test/`（2026-12-04 实测 Node 24.22.2）：`test/` 会被当成
    # 模块路径 ⇒ `Cannot find module '<cwd>/test'` ⇒ rc=1，而测试本身可能全绿。
    # 迁移脚本一旦写错，会把这个坏写法复制进每一张被迁移的卡（realm-lingering-photo-p1
    # 就是这么来的：水手两轮干净退出却判 tests_fail）。
    # 正确形态：`node --test` 自动发现 test/ 下全部用例。
    return [{"name": Path(name).name + "-node",
             "cmd": ["node", "--test"],
             "cwd": str(root), "tier": "slow"}], []


def _unittest_discover(text, base):
    """④ 单独的 unittest discover 段（realm 卡里的教院塔）。"""
    m = re.search(r"'unittest',\s*'discover'.{0,80}?cwd\s*=\s*str\(\s*base\s*/\s*['\"]([^'\"]+)['\"]",
                  text, re.S)
    if not m:
        return [], []
    name = m.group(1)
    root = base / name
    if not (root / "tests").is_dir():
        return [], [str(name)]
    return [{"name": Path(name).name + "-unittest",
             "cmd": [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"],
             "cwd": str(root), "tier": "slow"}], []


def build_groups(command):
    text = str(command or "")
    base = _base_dir(text)
    groups, skipped = [], []
    for fn in (_pyselft_groups, _glob_groups, _unittest_discover, _node_groups):
        g, s = fn(text, base)
        groups.extend(g)
        skipped.extend(s)
    # 去重（同一根可能被两段都认出）
    seen, uniq = set(), []
    for g in groups:
        key = (g["name"], tuple(g["cmd"]))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(g)
    return uniq, skipped


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    apply = args.apply and not args.dry_run

    sys.path.insert(0, str(SKILL_ROOT / "scripts"))
    import aurora  # noqa: E402

    data = json.loads(TASKS_JSON.read_text(encoding="utf-8"))
    tasks = data.get("tasks") or []
    by_id = {t.get("id"): t for t in tasks}
    cards = {}
    for p in list(CARDS_DIR.rglob("*.md")) + list(CARDS_DIR.rglob("*.json")):
        cards[p.stem] = p

    # 只处理「仍报串多根、且不是纯 roots=[...] 形态」的卡
    targets = []
    for t in tasks:
        codes = [c for _, c, _, _ in aurora.card_blocking_command_issues(t)]
        if "card_command_serial_multiroot" not in codes:
            continue
        if t.get("state") == "committed":
            continue
        cmd = t.get("test_command") or ""
        if re.search(r"\broots\s*=\s*\[", cmd):
            continue  # 第一批已处理
        targets.append(t)

    print("混合型待处理 {} 张".format(len(targets)))
    done, skipped_cards = [], []
    for t in targets:
        tid = t.get("id")
        path = cards.get(tid)
        if not path:
            skipped_cards.append((tid, "找不到卡面"))
            continue
        text = path.read_text(encoding="utf-8")
        m = JSON_BLOCK.search(text)
        if not m:
            skipped_cards.append((tid, "卡面无 json 块"))
            continue
        try:
            card = json.loads(m.group(1))
        except json.JSONDecodeError:
            skipped_cards.append((tid, "json 解析失败"))
            continue
        groups, skipped = build_groups(card.get("test_command") or t.get("test_command"))
        if not groups:
            skipped_cards.append((tid, "一段都认不出"))
            continue
        done.append((tid, path, card, m, groups, skipped))

    print()
    for tid, path, card, m, groups, skipped in done:
        print("✓ {}".format(tid))
        for g in groups:
            print("    [{}] {} ← {}".format(g["tier"], g["name"], Path(g["cwd"]).name))
        if skipped:
            print("    跳过（目录不存在或无测试）：{}".format("、".join(skipped)))
    for tid, why in skipped_cards:
        print("· {} 跳过：{}".format(tid, why))
    print("\n可改 {} 张 / 跳过 {} 张".format(len(done), len(skipped_cards)))

    if not apply:
        print("\n（--dry-run：没写盘。）")
        return 0

    backup = LIB_ROOT / ".aurora" / "backup-card-mixed-20261202"
    backup.mkdir(parents=True, exist_ok=True)
    shutil.copy2(TASKS_JSON, backup / "tasks.json")

    for tid, path, card, m, groups, skipped in done:
        text = path.read_text(encoding="utf-8")
        bdir = backup / "cards" / path.parent.name
        bdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, bdir / path.name)

        card["test_groups"] = groups
        card.pop("test_command", None)
        new_json = json.dumps(card, ensure_ascii=False, indent=2)
        path.write_text(text[:m.start(1)] + new_json + text[m.end(1):], encoding="utf-8")

        live = by_id.get(tid)
        if live is not None:
            live["test_groups"] = groups
            live.pop("test_command", None)

    TASKS_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n✓ 已写 {} 张卡面 + tasks.json；备份在 {}".format(len(done), backup))
    return 0


if __name__ == "__main__":
    sys.exit(main())
