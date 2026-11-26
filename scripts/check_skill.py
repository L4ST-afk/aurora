#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""天明渡Aurora · 通用 skill 体检入口（verify-skill）。

## 为什么需要它

天明渡已有 `verify-lite`（校验「判据层快照」这类仓库）。但用户手上更多是**普通 skill
目录**——要外发、要打包、要交给别人用之前，得先知道「到了别人机器上会不会坏」。
那套判据的正本在 `太玉洞Tagnodon/scripts/delivery_check.py`（八项交付面：
P1 触发面 / P3 链可达 / P4 自检可跑 / P6 无凭据 / P7 无宿主残留 / P8 说明自足 /
P9 无捆绑资产 / P10 无过程件）。

本件是**薄壳**：把 `aurora verify-skill --repo <skill目录>` 转给那套体检器，
判据一行不复制。理由与灯盏糕同：写代码的那方不许批自己（判据归口体检器）。

## 用法

    aurora verify-skill --repo <skill目录> [--report <回执.json>] [--internal]

- `--repo`     要体检的 skill 目录（含 SKILL.md 的那一层）
- `--report`   把体检器回执写到这个路径（可选）
- `--internal` 本机型档：P7/P8/P10 降为「按设计不外发」（只在明确不外发时用）

退出码：0 八项全绿；2 有硬失败或找不到体检器（fail-closed）；3 参数错。

## 体检器定位（与灯盏糕同一套约定）

1. `SKILL_AUDIT=/path/to/delivery_check.py` 显式指定——指空了不回落，直接判未体检；
2. 否则找同级目录 `../太玉洞Tagnodon/scripts/delivery_check.py`；
3. 都没有 ⇒ 硬失败退出 2，⛔ 不留「未体检也放行」的口子。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

# 体检器正本：默认找同级 skill 目录，可用 SKILL_AUDIT 覆盖（与灯盏糕同约定）。
AUDIT_REL = ("太玉洞Tagnodon", "scripts", "delivery_check.py")
SKILL_ROOT = Path(__file__).resolve().parent.parent


def audit_path():
    """返回体检器 delivery_check.py 的路径；找不到返回 None。"""
    env = os.environ.get("SKILL_AUDIT")
    if env:
        # 显式指定就必须真存在：⛔ 不「指空了就悄悄回落到默认路径」
        return env if os.path.isfile(env) else None
    cand = os.path.normpath(os.path.join(SKILL_ROOT, "..", *AUDIT_REL))
    return cand if os.path.isfile(cand) else None


def main() -> int:
    ap = argparse.ArgumentParser(
        description="天明渡 · 通用 skill 体检入口（转太玉洞八项交付面体检器）")
    ap.add_argument("--repo", required=True, help="要体检的 skill 目录（含 SKILL.md 的那一层）")
    ap.add_argument("--report", default="", help="体检回执写到这个路径（可选）")
    ap.add_argument("--internal", action="store_true",
                    help="本机型档：P7/P8/P10 降为「按设计不外发」（只在明确不外发时用）")
    args = ap.parse_args()

    skill = Path(args.repo).resolve()
    if not skill.is_dir():
        print(f"[FAIL] 不是目录：{skill}", file=sys.stderr)
        return 3
    if not (skill / "SKILL.md").is_file():
        print(f"[FAIL] 目录里没有 SKILL.md，不是 skill 目录：{skill}", file=sys.stderr)
        return 3

    checker = audit_path()
    if not checker:
        print("[FAIL] 未体检：找不到体检器 delivery_check.py。", file=sys.stderr)
        print("       把它放在同级 太玉洞Tagnodon/scripts/ 下，或设 "
              "SKILL_AUDIT=/path/to/delivery_check.py 指过去。", file=sys.stderr)
        print("       ⛔ 没有体检就不放行（不留「未体检也照过」的口子）。", file=sys.stderr)
        return 2

    argv = [sys.executable, checker, str(skill)]
    if args.report:
        argv += ["--report", args.report]
    if args.internal:
        argv += ["--internal"]

    print(f"[体检] {skill}", file=sys.stderr)
    print(f"[体检器] {checker}", file=sys.stderr)
    rc = subprocess.run(argv, check=False).returncode
    if rc == 0:
        print("[PASS] 八项交付面全绿。", file=sys.stderr)
    else:
        print(f"[FAIL] 有硬失败（体检器退出码 {rc}），按上面 P* 补件。", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
