"""跨平台锁/凭据测试:Linux(fcntl / 本地加密)与 Windows(msvcrt / DPAPI)行为一致。"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import bidwatch
import bidwatch.paths as paths
from bidwatch import secrets
from bidwatch.lock import RoundLock


def _hold_lock_in_child(lock_path: Path) -> subprocess.Popen:
    code = textwrap.dedent(f"""
        import sys
        from bidwatch.lock import RoundLock
        with RoundLock({str(lock_path)!r}).acquire(wait_s=0) as got:
            print(got, flush=True)
            sys.stdin.readline()
    """)
    env = dict(os.environ, PYTHONPATH=str(Path(bidwatch.__file__).resolve().parent.parent))
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, env=env)
    assert p.stdout.readline().strip() == "True"
    return p


def test_lock_excludes_other_process_and_is_released_when_it_dies(tmp_path: Path):
    lock_path = tmp_path / "lock"
    child = _hold_lock_in_child(lock_path)
    try:
        with RoundLock(lock_path).acquire(wait_s=0) as got:
            assert got is False                      # 另一个进程持锁时拿不到
    finally:
        child.kill()                                 # 进程异常退出,OS 自动释放
        child.wait()
    with RoundLock(lock_path).acquire(wait_s=2, poll_s=0.05) as got:
        assert got is True


@pytest.fixture
def real_store(monkeypatch):
    monkeypatch.setattr(secrets, "load_password", secrets.real_load_password)


def test_secret_roundtrip_without_plaintext_on_disk(real_store):
    secrets.store_password("smtp_x", "a@b.c", "s3cret-密码-123")
    assert secrets.load_password("smtp_x") == ("a@b.c", "s3cret-密码-123")
    raw = (paths.RUNTIME_DIR / "secrets.json").read_text(encoding="utf-8")
    assert "s3cret" not in raw


@pytest.mark.skipif(os.name == "nt", reason="POSIX 专用")
def test_local_store_permissions_and_tamper_detection(real_store):
    secrets.store_password("smtp_x", "u", "pw-123456")
    store_file = paths.RUNTIME_DIR / "secrets.json"
    assert ((paths.RUNTIME_DIR / ".secrets.key").stat().st_mode & 0o777) == 0o600
    assert (store_file.stat().st_mode & 0o777) == 0o600
    store = json.loads(store_file.read_text(encoding="utf-8"))
    blob = bytearray(base64.b64decode(store["smtp_x"]["password_b64"]))
    blob[20] ^= 1                                    # 篡改一个密文字节
    store["smtp_x"]["password_b64"] = base64.b64encode(bytes(blob)).decode()
    store_file.write_text(json.dumps(store), encoding="utf-8")
    with pytest.raises(OSError, match="校验失败"):
        secrets.load_password("smtp_x")


@pytest.mark.skipif(os.name == "nt", reason="POSIX 专用")
def test_windows_dpapi_entry_gives_clear_error_on_posix(real_store):
    store_file = paths.RUNTIME_DIR / "secrets.json"
    store_file.parent.mkdir(parents=True, exist_ok=True)
    store_file.write_text(json.dumps({"smtp_x": {"user": "u", "password_b64": base64.b64encode(b"x").decode()}}),
                          encoding="utf-8")
    with pytest.raises(OSError, match="DPAPI"):
        secrets.load_password("smtp_x")
