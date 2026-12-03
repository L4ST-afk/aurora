#!/usr/bin/env python3
"""Windows 端 bash 垫片：开箱时提示、询问、下载并校验（2026-12-03 教师令）。

为什么要有这一层：
卡里的 `build`／`test`／`smoke` 命令都是 bash 语法（`;`、`&&`、管道、`$VAR`、单引号、
`grep -c`），而裸 Windows 只有 `cmd.exe` 与 `pwsh`——`shell=True` 走的是 cmd，
这些命令**第一天就跑不通**。Git Bash 能救，但 `-lc` 一次 385 ms 的冷启动在
「一条命令一条命」的卡里是纯损耗。

可选件是 DeepSeek Harness 生态里的 `fl-bash`：单文件 Rust 解释器 `flash-sh.exe`
（约 1.7 MB，MIT，源码 github.com/LarryE135/fl-bash），随 `dsh-flash-presets` 发布。
本模块只做四件事，⛔ 不把它做成必装依赖：

1. `find_bash()`  —— 本机有没有能用的 bash（含内置件、Git Bash、PATH 上的 bash）。
2. `advice_lines()` —— 没有时给人看的三行说明（含地址与体积）。
3. `download()`   —— 取发布包、**先校验 tgz、再校验 exe**、解包并留许可证。
4. 固定的版本／地址／哈希常量，改版本必须同时改这三样（⛔ 不跟 latest 飘）。

声明口径：这是**分发第三方二进制**。MIT 要求保留版权与许可声明，所以下载时把
`NOTICE`／`THIRD_PARTY_LICENSES.md`／`THIRD_PARTY_LICENSE_TEXTS.txt` 与包级
`LICENSE`／`NOTICE` 一并落到安装目录；版本号与 sha256 写进 `PROVENANCE.json`，
⛔ 不改名后当作本件自研。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

# 钉死版本：⛔ 不写 latest、⛔ 不用 ^ 范围（上游自己踩过「误发版本被范围解析到」的坑）。
VENDOR_VERSION = "0.3.4"
RELEASE_URL = ("https://github.com/LarryE135/dsh-flash-presets/releases/download/"
               "v%s/dsh-flash-presets-%s.tgz" % (VENDOR_VERSION, VENDOR_VERSION))
# 发布包整体的 sha256（我们核过的那一包）。
TGZ_SHA256 = "a9e422df8521a4a58def18a27d8cdb58ea489c15b0533f5b07828cb7ca3ea5b6"
# 包内 flash-sh.exe 的 sha256（与上游自带的 .sha256 文件一致）。
EXE_SHA256 = "04c44cee9ad5ebbf8726fc11269f70c9b7f6bcf5d5f55ecb6ba09cac13a60cd1"
EXE_SIZE = 1725952
EXE_MEMBER = "package/vendor/win32-x64/flash-sh.exe"
KEEP_MEMBERS = (
    "package/LICENSE",
    "package/NOTICE",
    "package/vendor/win32-x64/NOTICE",
    "package/vendor/win32-x64/THIRD_PARTY_LICENSES.md",
    "package/vendor/win32-x64/THIRD_PARTY_LICENSE_TEXTS.txt",
)
UPSTREAM = "github.com/LarryE135/dsh-flash-presets"


def is_windows(platform: str | None = None) -> bool:
    return (platform or sys.platform).startswith("win")


def vendor_dir() -> Path:
    """内置件的落盘位置：%LOCALAPPDATA%\\aurora\\vendor（⛔ 不塞进技能仓）。"""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "aurora" / "vendor"


def _git_bash_candidates() -> list[Path]:
    """常见 Git Bash 位置：装了 Git for Windows 就有，不必额外下载。"""
    roots = [os.environ.get("ProgramFiles", r"C:\Program Files"),
             os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
             os.environ.get("LOCALAPPDATA", "")]
    out = []
    for root in roots:
        if not root:
            continue
        for rel in ("Git/bin/bash.exe", "Git/usr/bin/bash.exe"):
            p = Path(root) / rel
            if p.is_file():
                out.append(p)
    return out


def find_bash(platform: str | None = None, vendor: Path | None = None) -> tuple[str | None, str]:
    """(可执行的 bash 路径 或 None, 来源/原因)。⛔ 只认真的能跑 -c 的东西。"""
    if not is_windows(platform):
        # POSIX 上系统自带 /bin/sh；这一层只服务 Windows 缺 bash 的场景。
        return None, "非 Windows：系统 shell 已够用"
    vendored = (vendor or vendor_dir()) / "win32-x64" / "flash-sh.exe"
    if vendored.is_file():
        return str(vendored), "内置 fl-bash %s" % VENDOR_VERSION
    for cand in _git_bash_candidates():
        return str(cand), "Git for Windows 自带"
    onpath = shutil.which("bash")
    if onpath:
        return onpath, "PATH 上找到 bash"
    return None, "本机没有 bash（只有 cmd/pwsh）"


def advice_lines(stream=None) -> None:
    """没有 bash 时给人看的话。三行：后果、选项、代价。⛔ 不写营销词。"""
    out = stream or sys.stdout
    print("　卡里的命令是 bash 语法（; && | $VAR 单引号 grep -c），cmd/pwsh 跑不通。", file=out, flush=True)
    print("　可选件：fl_bash 单文件解释器（约 1.7 MB，MIT，随 dsh-flash-presets 发布）", file=out, flush=True)
    print("　　%s" % RELEASE_URL, file=out, flush=True)
    print("　装好后会把命令交给它执行；不装也能跑，只是 Windows 上要自己把命令改成 pwsh 语法。",
          file=out, flush=True)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download(dest: Path | None = None, timeout: float = 90.0, opener=None) -> dict:
    """下载并校验内置 bash；返回 {ok, path, reason}。⛔ 校验不过一律不落盘。

    顺序是刻意的：**整包哈希 → 解包 → 单文件哈希**。只核 exe 不核包，等于信了
    一个没核过的来源；只核包不核 exe，则挡不住包里被替换。
    """
    target = Path(dest or vendor_dir())
    open_url = opener or (lambda url: urllib.request.urlopen(url, timeout=timeout))
    try:
        with open_url(RELEASE_URL) as resp:
            blob = resp.read()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": "下载失败：%s" % exc}
    got = _sha256(blob)
    if got != TGZ_SHA256:
        return {"ok": False, "reason": "包哈希不符：期望 %s…，实得 %s…" % (TGZ_SHA256[:12], got[:12])}
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            member = tar.getmember(EXE_MEMBER)
            exe = tar.extractfile(member).read()
    except (KeyError, tarfile.TarError, OSError) as exc:
        return {"ok": False, "reason": "包内找不到 %s：%s" % (EXE_MEMBER, exc)}
    exe_hash = _sha256(exe)
    if exe_hash != EXE_SHA256:
        return {"ok": False, "reason": "exe 哈希不符：期望 %s…，实得 %s…" % (EXE_SHA256[:12], exe_hash[:12])}
    outdir = target / "win32-x64"
    outdir.mkdir(parents=True, exist_ok=True)
    exe_path = outdir / "flash-sh.exe"
    exe_path.write_bytes(exe)
    # 许可证与版权声明随二进制走（MIT 的义务，也是「这是第三方件」的凭据）。
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for name in KEEP_MEMBERS:
                try:
                    data = tar.extractfile(tar.getmember(name)).read()
                except (KeyError, tarfile.TarError):
                    continue
                (target / Path(name).name).write_bytes(data)
    except (tarfile.TarError, OSError):
        pass
    (target / "PROVENANCE.json").write_text(json.dumps({
        "component": "fl-bash (flash-sh.exe)",
        "upstream": UPSTREAM,
        "version": VENDOR_VERSION,
        "release_url": RELEASE_URL,
        "tgz_sha256": TGZ_SHA256,
        "exe_sha256": exe_hash,
        "exe_bytes": len(exe),
        "license": "MIT (upstream) + 18 permissive Rust crates, see THIRD_PARTY_LICENSES.md",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "path": str(exe_path), "reason": "已校验并落盘"}
