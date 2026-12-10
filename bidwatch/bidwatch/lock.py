"""轮次字节锁(DATA-19/20):msvcrt.locking 文件区锁,进程退出由 OS 自动释放,无残留锁问题。

同一时刻只允许一个轮次写库/发信;拿不到锁等待 wait_s 秒后放弃(调用方以退出码 4 结束)。
"""

from __future__ import annotations

import contextlib
import msvcrt
import time
from pathlib import Path
from typing import Iterator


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
                try:
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(poll_s)
            yield acquired
        finally:
            if acquired:
                try:
                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            self._fh.close()
            self._fh = None
