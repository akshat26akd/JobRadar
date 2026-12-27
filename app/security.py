"""Password hashing and at-rest protection for stored secrets (stdlib only)."""
import base64
import hashlib
import hmac
import os
import sys

from . import db

_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 64}


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, digest_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
    except ValueError:
        return False
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT)
    return hmac.compare_digest(digest, expected)


# ---- Secret storage: Windows DPAPI ties ciphertext to the current Windows user ----

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]

    def _to_blob(data: bytes) -> tuple[_Blob, object]:
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _from_blob(blob: _Blob) -> bytes:
        out = ctypes.string_at(blob.pbData, blob.cbData)
        _kernel32.LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))
        return out

    def _protect(data: bytes) -> bytes:
        (src, _keep), dst = _to_blob(data), _Blob()
        if not _crypt32.CryptProtectData(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(dst)):
            raise OSError("CryptProtectData failed")
        return b"dpapi:" + _from_blob(dst)

    def _unprotect(data: bytes) -> bytes:
        if not data.startswith(b"dpapi:"):
            return base64.b64decode(data[4:]) if data.startswith(b"b64:") else data
        (src, _keep), dst = _to_blob(data[6:]), _Blob()
        if not _crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(dst)):
            raise OSError("CryptUnprotectData failed")
        return _from_blob(dst)
else:
    def _protect(data: bytes) -> bytes:
        return b"b64:" + base64.b64encode(data)

    def _unprotect(data: bytes) -> bytes:
        return base64.b64decode(data[4:]) if data.startswith(b"b64:") else data


def set_secret(user_id: int, key: str, value: str | None) -> None:
    if not value:
        db.execute("DELETE FROM secrets WHERE user_id=? AND key=?", (user_id, key))
        return
    db.execute("INSERT INTO secrets (user_id, key, value) VALUES (?, ?, ?) "
               "ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value",
               (user_id, key, _protect(value.encode("utf-8"))))


def get_secret(user_id: int, key: str) -> str | None:
    row = db.one("SELECT value FROM secrets WHERE user_id=? AND key=?", (user_id, key))
    if not row:
        return None
    try:
        return _unprotect(bytes(row["value"])).decode("utf-8")
    except OSError:
        return None


def has_secret(user_id: int, key: str) -> bool:
    return db.one("SELECT 1 FROM secrets WHERE user_id=? AND key=?", (user_id, key)) is not None
