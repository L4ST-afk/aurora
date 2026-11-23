#!/usr/bin/env python3
"""跨平台文件锁（2026-11-24 加，DX 批）。

以前 `aurora.py` 与 `selftest.py` 都裸 `import fcntl`——Windows 上连 `--help` 都跑不出来，
CI 矩阵只能把 Windows 排除在外，等于把已知缺口写进 CI 而不是修掉。

这里只做一件小事：把「拿一把排他锁」抽象成两个函数，POSIX 走 `fcntl.flock`，
Windows 走 `msvcrt.locking`。⛔ 不引入第三方依赖（`filelock` 之类），
因为本件的一个卖点就是「零依赖、拷过去就能跑」。

语义差异要明说（⛔ 别假装两个平台完全一致）：
- POSIX `flock` 是**建议锁**，锁在文件描述符上，进程退出自动释放。
- Windows `msvcrt.locking` 锁的是**字节区间**，必须锁到至少 1 个字节；
  进程崩溃时由系统释放，但**同一进程内重复加锁会失败**（不像 flock 那样可重入）。
  本件的用法是「一个进程一把锁、拿到就干活、干完就放」，不依赖可重入，所以够用。
"""

import os
import sys

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    import msvcrt
else:
    import fcntl


class LockBusy(Exception):
    """锁被别人持有。调用方据此决定是「等一下」还是「直接退出」。"""


def acquire(handle, blocking=True):
    """对已打开的文件句柄加排他锁。

    `blocking=True` 一直等到拿到；`blocking=False` 拿不到立刻抛 `LockBusy`。
    ⛔ 不吞异常：拿不到锁是调用方要判断的事实，不是可以忽略的噪音。
    """
    if IS_WINDOWS:
        # msvcrt 只能锁字节区间，从当前位置锁 1 字节；先把位置归零，保证每次锁同一段。
        handle.seek(0)
        mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
        try:
            msvcrt.locking(handle.fileno(), mode, 1)
        except OSError as exc:
            raise LockBusy(str(exc)) from exc
    else:
        flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.flock(handle, flags)
        except OSError as exc:
            raise LockBusy(str(exc)) from exc


def release(handle):
    """解锁并关闭句柄。⛔ 不因解锁失败而抛：进程都要退出了，报这个没有意义。"""
    try:
        if IS_WINDOWS:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            handle.close()
        except OSError:
            pass


def open_locked(path, blocking=True):
    """打开（或创建）一个锁文件并加锁，返回句柄。拿不到锁抛 `LockBusy`。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")
    try:
        acquire(handle, blocking=blocking)
    except LockBusy:
        handle.close()
        raise
    return handle
