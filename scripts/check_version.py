#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对外状态串一致性闸：仓内只有一处版本真值。

踩过的坑：同一个仓曾在同一周出现四个版本号——组织页写 1.35.0-beta、
About 写 1.35.1-beta、README 写 1.35.4-beta、脚本里 VERSION 还是 1.35.3。
根因不是谁写错，而是版本号被手抄到多处、又没有一道闸把它们钉在一起。

判据：
  V1 `scripts/aurora.py` 的 VERSION 是唯一真值，格式 X.Y.Z
  V2 README.md 顶部状态行含 `<VERSION>-beta`（预发布）或 `<VERSION>`（正式版）
  V3 README.en.md 与 README.md 写的是同一个串
  V4 SKILL.md 里出现的最新功能版本号 ⛔ 不超过 VERSION（功能不该跑在版本号前面）

退出码：0 全绿／1 有失败。用法：python3 scripts/check_version.py [仓根]
"""
from __future__ import annotations

import os
import re
import sys

VERSION_RE = re.compile(r'^VERSION\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"', re.M)
STATUS_RE = re.compile(r"([0-9]+\.[0-9]+\.[0-9]+)(?:-beta)?")


def read(p: str) -> str:
    with open(p, encoding="utf-8") as fh:
        return fh.read()


def main() -> int:
    root = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    fails = []

    # V1
    ver_src = os.path.join(root, "scripts", "aurora.py")
    m = VERSION_RE.search(read(ver_src))
    if not m:
        print("VERSION_FAIL 1\n  ✗ V1 scripts/aurora.py 里找不到 VERSION = \"X.Y.Z\"")
        return 1
    version = m.group(1)

    # V2 / V3
    seen = {}
    for name, must_beta in (("README.md", True), ("README.en.md", True)):
        p = os.path.join(root, name)
        if not os.path.exists(p):
            fails.append(f"V2 缺 {name}")
            continue
        head = "\n".join(read(p).splitlines()[:8])
        hit = STATUS_RE.search(head)
        if not hit:
            fails.append(f"V2 {name} 前 8 行没有版本号状态行")
            continue
        if hit.group(1) != version:
            fails.append(f"V2 {name} 写 {hit.group(1)}，真值 {version}")
        if must_beta and "-beta" not in head:
            fails.append(f"V3 {name} 状态行没标 -beta（预发布须明写）")
        seen[name] = hit.group(1)
    if len(seen) == 2 and seen["README.md"] != seen["README.en.md"]:
        fails.append(f"V3 中英不一致：{seen['README.md']} vs {seen['README.en.md']}")

    # V4
    skill = os.path.join(root, "SKILL.md")
    if os.path.exists(skill):
        vers = [(int(a), int(b), int(c)) for a, b, c in re.findall(r"\b(1)\.(3[0-9])\.([0-9]+)\b", read(skill))]
        if vers:
            top = max(vers)
            cur = tuple(int(x) for x in version.split("."))
            if top > cur:
                fails.append(f"V4 SKILL.md 写到 {'.'.join(map(str, top))}，VERSION 仍是 {version}（功能跑在版本号前面）")

    if fails:
        print(f"VERSION_FAIL {len(fails)}（真值 {version}）")
        for f in fails:
            print("  ✗", f)
        return 1
    print(f"VERSION_OK {version}-beta")
    return 0


if __name__ == "__main__":
    sys.exit(main())
