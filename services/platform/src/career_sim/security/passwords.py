"""口令哈希（Argon2id）。

账号口令只存哈希（docs/domain-and-api.md §3）。优先使用 ``argon2-cffi``；
未安装时退化为标准库 ``hashlib.scrypt``（仍带盐与工作因子），并在哈希串中
标注算法，便于将来迁移。哈希串自描述：``argon2id$...`` 或 ``scrypt$N$r$p$salt$hash``。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_password(password: str, *, algo: str | None = None) -> str:
    if not password:
        raise ValueError("口令不能为空")
    algo = algo or _default_algo()
    if algo == "argon2id":
        try:
            from argon2 import PasswordHasher
            from argon2.exceptions import Argon2Error
        except Exception as exc:  # pragma: no cover - 依赖缺失
            raise RuntimeError("argon2-cffi 未安装，无法生成 Argon2id 哈希") from exc
        try:
            return PasswordHasher().hash(password)
        except Argon2Error as exc:  # pragma: no cover
            raise RuntimeError(f"Argon2id 哈希失败: {exc}") from exc
    return _scrypt_hash(password)


def verify_password(password: str, hashed: str) -> bool:
    if not password or not hashed:
        return False
    if hashed.startswith("$argon2"):
        try:
            from argon2 import PasswordHasher
            from argon2.exceptions import VerificationError
        except Exception:  # pragma: no cover
            return False
        try:
            return PasswordHasher().verify(hashed, password)
        except VerificationError:
            return False
        except Exception:  # pragma: no cover
            return False
    if hashed.startswith("scrypt$"):
        parts = hashed.split("$")
        if len(parts) != 6:
            return False
        _tag, n, r, p, salt, expected = parts
        computed = _scrypt_derive(password, bytes.fromhex(salt), int(n), int(r), int(p))
        return hmac.compare_digest(computed, expected)
    return False


def needs_rehash(hashed: str) -> bool:
    """是否需要按当前参数重算（算法升级时用）。"""
    return not (hashed.startswith("$argon2id$") or hashed.startswith("scrypt$"))


def _default_algo() -> str:
    try:
        import argon2  # noqa: F401

        return "argon2id"
    except Exception:  # pragma: no cover
        return "scrypt"


def _scrypt_derive(password: str, salt: bytes, n: int, r: int, p: int) -> str:
    derived = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32
    )
    return _b64(derived)


def _scrypt_hash(password: str) -> str:
    salt = os.urandom(16)
    derived = _scrypt_derive(password, salt, _SCRYPT_N, _SCRYPT_R, _SCRYPT_P)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${derived}"


__all__ = ["hash_password", "needs_rehash", "verify_password"]
