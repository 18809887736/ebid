"""轮次字节锁(DATA-19/20):文件锁,进程退出由 OS 自动释放,无残留锁问题。

- Windows:msvcrt.locking 文件区锁(与原实现一致)。
- Linux / macOS(含 WSL):fcntl.flock 独占锁。flock 按打开的文件描述归属,
  同一进程里两次 open 也互斥,与 Windows 行为一致。

同一时刻只允许一个轮次写库/发信;拿不到锁等待 wait_s 秒后放弃(调用方以退出码 4 结束)。
"""

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path
from typing import Iterator

if os.name == "nt":
    import msvcrt

    def _try_lock(fh) -> bool:
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(fh) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fh) -> bool:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _unlock(fh) -> None:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class RoundLock:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._fh = None

    @contextlib.contextmanager
    def acquire(self, wait_s: float = 300.0, poll_s: float = 1.0) -> Iterator[bool]:
        """yield True=拿到锁(用完自动释放);yield False=等待超时未拿到。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+b")
        deadline = time.monotonic() + wait_s
        acquired = False
        try:
            while True:
                if _try_lock(self._fh):
                    acquired = True
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(poll_s)
            yield acquired
        finally:
            if acquired:
                try:
                    _unlock(self._fh)
                except OSError:
                    pass
            self._fh.close()
            self._fh = None
