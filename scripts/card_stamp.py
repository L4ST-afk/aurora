#!/usr/bin/env python3
"""给全库航卡打 `card_schema` 戳（2026-12-02）。

## 为什么要有这一步

`card_upgrade.py` 的设计是「只升当前要开的那张卡」——这是用户令
（「为了控制阻塞和token消耗，不遍历改所有卡？」）。

但**打戳**和**升级**是两件事：
- 升级要读命令、拆组、改名，有成本，只该发生在开航那一刻
- 打戳只是写一个数字，零成本，可以一次做完

不打戳的后果：每张卡第一次开航时都会跑一遍升级逻辑。虽然大多是幂等的空转，
但那仍然是「开航时多做一次全字段扫描」——而开航本来就是最不该有额外开销的时刻。

⇒ 用这个工具一次性把全库卡标到当前版本。之后每张卡开航都走零成本快路。
   规范再变（`CARD_SCHEMA_VERSION` +1）时，戳变旧的卡自然会在自己开航时被升。

## ⛠ 用法

    python3 card_stamp.py --dry-run     # 只看会改几张，不写
    python3 card_stamp.py --apply       # 写戳

## ⛠ 边界

- ⛔ 不改任何卡的命令字段——只写 `card_schema` 一个数字
- ⛔ 不碰已入港（committed）的卡：它们改卡面无效，戳了也没意义
- ⛔ 不动卡集 JSON 结构：只改每条记录的 `card_schema` 键
- 已等于当前版本的卡跳过（幂等）
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import card_upgrade  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="给全库航卡打 card_schema 戳")
    ap.add_argument("--apply", action="store_true", help="真的写（不给就只报）")
    # 默认值从脚本位置现推（D15：clone 到别人机器必须能跑）：
    # 本文件在 <库根>/skills/<技能名>/scripts/，库根 = parents[2]
    _lib_root = Path(__file__).resolve().parents[2]
    ap.add_argument("--store", default=str(_lib_root / ".aurora" / "tasks.json"))
    args = ap.parse_args()

    path = Path(args.store)
    if not path.exists():
        print("找不到卡集：{}".format(path))
        return 2

    body = json.loads(path.read_text(encoding="utf-8"))
    tasks = body["tasks"] if isinstance(body, dict) else body
    version = card_upgrade.CARD_SCHEMA_VERSION

    stamp, skip_committed, skip_current = [], [], []
    for item in tasks:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if item.get("state") == "committed":
            skip_committed.append(item["id"])
            continue
        if item.get("card_schema") == version:
            skip_current.append(item["id"])
            continue
        stamp.append(item["id"])

    print("当前规范版本 v{}".format(version))
    print("  待打戳  {} 张".format(len(stamp)))
    print("  已最新  {} 张（跳过）".format(len(skip_current)))
    print("  已入港  {} 张（⛔ 不动）".format(len(skip_committed)))

    if not args.apply:
        print("\n[dry-run] 未写盘。加 --apply 执行。")
        return 0

    if isinstance(body, dict):
        body["tasks"] = tasks
    for item in tasks:
        if item.get("id") in set(stamp):
            item["card_schema"] = version
    path.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n已给 {} 张卡打上 card_schema v{}".format(len(stamp), version))
    return 0


if __name__ == "__main__":
    sys.exit(main())