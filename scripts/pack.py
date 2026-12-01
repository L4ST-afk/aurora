#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""天明渡Aurora · 打包脚本（P7）。

把技能目录打成 tar.gz，打包时按 ignore 规则剔除宿主残留：

    工具自建目录    宿主 MCP 配置残留（如 <工具目录>/mcp.json），非本件产物
    __pycache__/   Python 字节码缓存目录
    *.pyc          Python 字节码文件
    .DS_Store      macOS 目录元数据

用法：
    python3 scripts/pack.py [--out /tmp/xxx.tar.gz] [--skill-dir <目录>]

- 默认输出 /tmp/aurora-pack-<时间戳>.tar.gz，不写仓库；--out 给目录则在其下自动命名。
- 只做「打包面剔除」：宿主上的工具目录/mcp.json 等文件原样保留，⛔ 不删除。
- --skill-dir 仅供测试/复跑（默认取本脚本所在的技能目录）。
- 退出码：0 成功，1 失败。
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import sys
import tarfile
from datetime import datetime
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent

# 规则表：(匹配模式, 类型, 剔除理由)。
# 类型 dir＝目录名精确匹配（整棵跳过），file＝文件名 fnmatch 匹配。
# 工具自建目录（本机配置 `tool_dirs`）与 __pycache__/、*.pyc、*.DS_Store 同级显式列出。
def _configured_tool_dirs() -> list[str]:
    """本机配置里的工具自建目录（`channels.tool_dirs()`）；读不到就当没有。"""
    try:
        import channels  # noqa: PLC0415
        return [str(d) for d in channels.tool_dirs()]
    except Exception:  # noqa: BLE001
        return []


IGNORE_RULES: list[tuple[str, str, str]] = [
    *[(d.strip("/"), "dir", f"宿主 MCP 配置残留（如 {d.strip('/')}/mcp.json），非本件产物")
      for d in _configured_tool_dirs()],
    ("__pycache__", "dir", "Python 字节码缓存目录"),
    ("*.pyc", "file", "Python 字节码文件"),
    (".DS_Store", "file", "macOS 目录元数据"),
]


def rule_matches(pattern: str, kind: str, name: str) -> bool:
    """目录规则按目录名精确匹配；文件规则按 fnmatch 通配。"""
    if kind == "dir":
        return name == pattern
    return fnmatch.fnmatch(name, pattern)


def collect(skill_dir):
    """遍历技能目录，返回 (included, excluded)。

    included:  [(相对路径, 字节数), ...]，按相对路径排序
    excluded:  [(相对路径, 剔除理由), ...]，目录命中时整棵跳过、记目录本身
    """
    skill_dir = Path(skill_dir)
    included: list[tuple[str, int]] = []
    excluded: list[tuple[str, str]] = []
    for root, dirs, files in os.walk(skill_dir):
        root_path = Path(root)
        rel_root = root_path.relative_to(skill_dir).as_posix()
        rel_prefix = f"{rel_root}/" if rel_root != "." else ""

        # 目录级剔除：命中即整棵跳过，并把目录本身记进剔除清单
        kept_dirs = []
        for d in sorted(dirs):
            hit = next(
                (r for r in IGNORE_RULES if r[1] == "dir" and rule_matches(r[0], "dir", d)),
                None,
            )
            if hit:
                excluded.append((f"{rel_prefix}{d}/", hit[2] + "（整棵目录跳过）"))
            else:
                kept_dirs.append(d)
        dirs[:] = kept_dirs

        for f in sorted(files):
            hit = next(
                (r for r in IGNORE_RULES if r[1] == "file" and rule_matches(r[0], "file", f)),
                None,
            )
            rel = f"{rel_prefix}{f}"
            if hit:
                excluded.append((rel, hit[2]))
            else:
                included.append((rel, (root_path / f).stat().st_size))

    included.sort(key=lambda x: x[0])
    excluded.sort(key=lambda x: x[0])
    return included, excluded


def build_tar(included, skill_dir, out_path) -> int:
    """把 included 里的文件按相对路径打进 tar.gz，返回打包总字节数。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with tarfile.open(out_path, "w:gz") as tar:
        for rel, size in included:
            tar.add(Path(skill_dir) / rel, arcname=rel)
            total += size
    return total


def default_out_name() -> str:
    return datetime.now().strftime("aurora-pack-%Y%m%d-%H%M%S.tar.gz")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="天明渡Aurora 打包：打成 tar.gz，按规则剔除宿主残留（不删宿主文件）"
    )
    parser.add_argument(
        "--out",
        help="输出 tar.gz 路径；给目录（或以 / 结尾）则在其下自动命名（默认 /tmp）",
    )
    parser.add_argument(
        "--skill-dir",
        help="技能目录（默认取本脚本所在技能目录；测试/复跑用）",
    )
    args = parser.parse_args(argv)

    skill_dir = Path(args.skill_dir).resolve() if args.skill_dir else SKILL_DIR
    if not (skill_dir / "SKILL.md").is_file():
        print(f"[pack] 错误：{skill_dir} 下没有 SKILL.md，不像技能目录", file=sys.stderr)
        return 1

    if args.out:
        out = Path(args.out)
        if out.is_dir() or str(args.out).endswith("/"):
            out = out / default_out_name()
    else:
        out = Path("/tmp") / default_out_name()
    out = out.resolve()

    included, excluded = collect(skill_dir)

    print(f"[pack] 技能目录：{skill_dir}")
    print("[pack] ignore 规则：" + "、".join(
        [d for d, _, _ in IGNORE_RULES]) + "（含工具自建目录）")
    print(f"[pack] 按规则剔除 {len(excluded)} 项：")
    for rel, reason in excluded:
        print(f"  - {rel}（{reason}）")

    total = build_tar(included, skill_dir, out)
    print(f"[pack] 打包 {len(included)} 个文件，共 {total} 字节")
    print(f"[pack] 输出：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
