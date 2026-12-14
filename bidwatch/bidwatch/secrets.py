"""凭据存取(D-20):只有当前用户可解,文件在 runtime/(gitignore)。零第三方依赖。

- Windows:DPAPI(ctypes.windll.crypt32),与原实现一致,已有的 secrets.json 照常可读。
- Linux / macOS(含 WSL):标准库加密 —— HMAC-SHA256 计数器模式生成密钥流异或加密,
  再用 HMAC-SHA256 校验完整性(先加密后认证)。随机主密钥在 runtime/.secrets.key,
  权限 0600,只有当前用户可读;secrets.json 也设为 0600。
两种密文不通用:Windows 上写入的凭据要在 Linux 上重新执行 `auth set`(反之亦然)。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path

from . import paths

SCHEME_DPAPI = "dpapi"
SCHEME_LOCAL = "local-hmac-sha256-v1"
_NONCE_LEN = 16
_TAG_LEN = 32

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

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

    _NATIVE_SCHEME = SCHEME_DPAPI
else:
    _NATIVE_SCHEME = SCHEME_LOCAL


# ---------- Linux / macOS:本地主密钥 + 标准库加密 ----------

def _key_path() -> Path:
    return paths.RUNTIME_DIR / ".secrets.key"


def _master_key(create: bool) -> bytes | None:
    p = _key_path()
    if p.exists():
        if p.stat().st_mode & 0o077:          # 权限被放宽过就收紧回 0600
            os.chmod(p, 0o600)
        key = p.read_bytes()
        if len(key) != 32:
            raise OSError(f"本机密钥文件损坏: {p}")
        return key
    if not create:
        return None
    p.parent.mkdir(parents=True, exist_ok=True)
    key = os.urandom(32)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def _subkeys(master: bytes) -> tuple[bytes, bytes]:
    return (hmac.new(master, b"bidwatch-enc", hashlib.sha256).digest(),
            hmac.new(master, b"bidwatch-mac", hashlib.sha256).digest())


def _keystream(key: bytes, nonce: bytes, n: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < n:
        out += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:n])


def _local_protect(data: bytes) -> bytes:
    enc_key, mac_key = _subkeys(_master_key(create=True))
    nonce = os.urandom(_NONCE_LEN)
    ct = bytes(a ^ b for a, b in zip(data, _keystream(enc_key, nonce, len(data))))
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    return nonce + ct + tag


def _local_unprotect(blob: bytes) -> bytes:
    master = _master_key(create=False)
    if master is None:
        raise OSError(f"找不到本机密钥 {_key_path()},请重新执行 auth set")
    if len(blob) < _NONCE_LEN + _TAG_LEN:
        raise OSError("凭据密文格式不对,请重新执行 auth set")
    enc_key, mac_key = _subkeys(master)
    nonce, ct, tag = blob[:_NONCE_LEN], blob[_NONCE_LEN:-_TAG_LEN], blob[-_TAG_LEN:]
    if not hmac.compare_digest(tag, hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()):
        raise OSError("凭据校验失败(本机密钥不匹配或 secrets.json 被改动),请重新执行 auth set")
    return bytes(a ^ b for a, b in zip(ct, _keystream(enc_key, nonce, len(ct))))


# ---------- 平台分派 ----------

def _encrypt(data: bytes) -> bytes:
    return _protect(data) if _NATIVE_SCHEME == SCHEME_DPAPI else _local_protect(data)


def _decrypt(scheme: str, blob: bytes) -> bytes:
    if scheme == SCHEME_DPAPI:
        if os.name != "nt":
            raise OSError("该凭据是在 Windows 上用 DPAPI 加密的,只能在 Windows 上解密;请在本机重新执行 auth set")
        return _unprotect(blob)
    if scheme == SCHEME_LOCAL:
        return _local_unprotect(blob)
    raise OSError(f"未知的凭据加密方式: {scheme}")


def _store_path() -> Path:
    return paths.RUNTIME_DIR / "secrets.json"


def store_password(channel: str, user: str, password: str) -> None:
    store = {}
    p = _store_path()
    if p.exists():
        store = json.loads(p.read_text(encoding="utf-8"))
    store[channel] = {"user": user,
                      "scheme": _NATIVE_SCHEME,
                      "password_b64": base64.b64encode(_encrypt(password.encode("utf-8"))).decode()}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(store, indent=1), encoding="utf-8")
    if os.name != "nt":
        os.chmod(p, 0o600)


def load_password(channel: str) -> tuple[str, str] | None:
    """返回 (user, password);未配置返回 None。没有 scheme 字段的旧条目按 DPAPI 处理。"""
    p = _store_path()
    if not p.exists():
        return None
    entry = json.loads(p.read_text(encoding="utf-8")).get(channel)
    if not entry:
        return None
    blob = base64.b64decode(entry["password_b64"])
    return entry.get("user", ""), _decrypt(entry.get("scheme", SCHEME_DPAPI), blob).decode("utf-8")
