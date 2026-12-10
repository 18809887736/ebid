"""P0 字节锁测试:独占、等待超时返回 False、释放后可再取(DATA-19/20)。"""

from __future__ import annotations

from pathlib import Path

from bidwatch.lock import RoundLock


def test_lock_exclusive_then_releasable(tmp_path: Path):
    lock_path = tmp_path / "lock"
    with RoundLock(lock_path).acquire(wait_s=0) as got:
        assert got is True
        with RoundLock(lock_path).acquire(wait_s=0) as got2:
            assert got2 is False  # 独占期内第二次立即失败
    with RoundLock(lock_path).acquire(wait_s=0) as got3:
        assert got3 is True  # 释放后可再取


def test_lock_timeout_yields_false(tmp_path: Path):
    lock_path = tmp_path / "lock"
    with RoundLock(lock_path).acquire(wait_s=30) as holder:
        assert holder is True
        with RoundLock(lock_path).acquire(wait_s=0.2, poll_s=0.05) as waiter:
            assert waiter is False  # 等待超时 → 调用方以退出码 4 结束
