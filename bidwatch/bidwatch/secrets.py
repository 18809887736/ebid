"""凭据存取(D-20):Windows DPAPI 加密,当前用户可解,文件在 runtime/(gitignore)。

零第三方依赖(ctypes.windll.crypt32)。与「不上云、单机单人」约束一致。
"""

from __future__ import annotations

import base64
import ctypes
import json
from ctypes import wintypes
from pathlib import Path

from . import paths


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _protect(data: bytes) -> bytes:
    blob_in = _DATA_BLOB(len(data), ctypes.cast(ctypes.c_char_p(data), ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        raise OSError("CryptProtectData 失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _unprotect(data: bytes) -> bytes:
    blob_in = _DATA_BLOB(len(data), ctypes.cast(ctypes.c_char_p(data), ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        raise OSError("CryptUnprotectData 失败(须由同一 Windows 用户执行)")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _store_path() -> Path:
    return paths.RUNTIME_DIR / "secrets.json"


def store_password(channel: str, user: str, password: str) -> None:
    store = {}
    p = _store_path()
    if p.exists():
        store = json.loads(p.read_text(encoding="utf-8"))
    store[channel] = {"user": user,
                      "password_b64": base64.b64encode(_protect(password.encode("utf-8"))).decode()}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(store, indent=1), encoding="utf-8")


def load_password(channel: str) -> tuple[str, str] | None:
    """返回 (user, password);未配置返回 None。"""
    p = _store_path()
    if not p.exists():
        return None
    entry = json.loads(p.read_text(encoding="utf-8")).get(channel)
    if not entry:
        return None
    return entry.get("user", ""), _unprotect(base64.b64decode(entry["password_b64"])).decode("utf-8")
