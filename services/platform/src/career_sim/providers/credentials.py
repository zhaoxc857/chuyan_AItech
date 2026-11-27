"""BYOK 凭据边界：仅使用 Windows Generic Credentials，禁止明文兜底。"""

from __future__ import annotations

import ctypes
import sys
from typing import Any, Protocol
from uuid import UUID

_TARGET_PREFIX = "career-sim/byok/"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168
_MAX_SECRET_BYTES = 2560


class CredentialError(Exception):
    """不包含凭据、引用或操作系统原始错误的安全异常。"""

    def __init__(self) -> None:
        super().__init__("无法访问系统安全凭据存储，未使用明文存储。")


class CredentialStore(Protocol):
    @property
    def available(self) -> bool: ...

    def write(self, reference: str, secret: str) -> None: ...

    def read(self, reference: str) -> str | None: ...

    def delete(self, reference: str) -> None: ...


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("TargetName", ctypes.c_wchar_p),
        ("Comment", ctypes.c_wchar_p),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", ctypes.c_uint32),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", ctypes.c_uint32),
        ("AttributeCount", ctypes.c_uint32),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


class _Win32API:
    def __init__(self) -> None:
        # WinDLL/get_last_error 在非 Windows 不存在；只在平台检查后惰性调用。
        library = ctypes.WinDLL("advapi32", use_last_error=True)
        credential_pointer = ctypes.POINTER(_CREDENTIALW)
        self.CredWriteW = library.CredWriteW
        self.CredWriteW.argtypes = [credential_pointer, ctypes.c_uint32]
        self.CredWriteW.restype = ctypes.c_int
        self.CredReadW = library.CredReadW
        self.CredReadW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.POINTER(credential_pointer),
        ]
        self.CredReadW.restype = ctypes.c_int
        self.CredDeleteW = library.CredDeleteW
        self.CredDeleteW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
        self.CredDeleteW.restype = ctypes.c_int
        self.CredFree = library.CredFree
        self.CredFree.argtypes = [ctypes.c_void_p]
        self.CredFree.restype = None

    def last_error(self) -> int:
        return ctypes.get_last_error()


def _load_win32_api() -> _Win32API:
    if sys.platform != "win32":
        raise CredentialError()
    try:
        return _Win32API()
    except (OSError, AttributeError):
        raise CredentialError() from None


def _target(reference: str) -> str:
    try:
        # 仅接受不含用户身份/供应商名称的 UUID；统一为带连字符的小写形式。
        if not isinstance(reference, str) or len(reference) not in (32, 36):
            raise ValueError
        return _TARGET_PREFIX + str(UUID(reference))
    except (ValueError, AttributeError, TypeError):
        raise CredentialError() from None


class WindowsCredentialStore:
    """每个引用是一枚 UUID；构造实例不加载 DLL，也不读取任何凭据。"""

    def __init__(self) -> None:
        self._api: Any = None

    def _get_api(self) -> Any:
        if self._api is None:
            self._api = _load_win32_api()
        return self._api

    @property
    def available(self) -> bool:
        """表示系统 API 可加载；实际访问失败仍会抛出 CredentialError。"""
        try:
            self._get_api()
        except CredentialError:
            return False
        return True

    def write(self, reference: str, secret: str) -> None:
        target = _target(reference)
        try:
            if not isinstance(secret, str) or not secret:
                raise CredentialError()
            encoded = secret.encode("utf-8")
            if len(encoded) > _MAX_SECRET_BYTES:
                raise CredentialError()
            api = self._get_api()
            blob = (ctypes.c_ubyte * len(encoded)).from_buffer_copy(encoded)
            credential = _CREDENTIALW(
                Type=_CRED_TYPE_GENERIC,
                TargetName=target,
                CredentialBlobSize=len(encoded),
                CredentialBlob=blob,
                Persist=_CRED_PERSIST_LOCAL_MACHINE,
            )
            try:
                if not api.CredWriteW(ctypes.pointer(credential), 0):
                    raise CredentialError()
            finally:
                ctypes.memset(blob, 0, len(blob))
        except (OSError, ValueError, UnicodeError, ctypes.ArgumentError):
            raise CredentialError() from None

    def read(self, reference: str) -> str | None:
        target = _target(reference)
        pointer = ctypes.POINTER(_CREDENTIALW)()
        try:
            api = self._get_api()
            if not api.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
                if api.last_error() == _ERROR_NOT_FOUND:
                    return None
                raise CredentialError()
            try:
                if not pointer:
                    raise CredentialError()
                credential = pointer.contents
                size = credential.CredentialBlobSize
                if not 0 < size <= _MAX_SECRET_BYTES or not credential.CredentialBlob:
                    raise CredentialError()
                return ctypes.string_at(credential.CredentialBlob, size).decode("utf-8")
            finally:
                if pointer:
                    api.CredFree(pointer)
        except (OSError, ValueError, UnicodeError, ctypes.ArgumentError):
            raise CredentialError() from None

    def delete(self, reference: str) -> None:
        target = _target(reference)
        try:
            api = self._get_api()
            if (
                not api.CredDeleteW(target, _CRED_TYPE_GENERIC, 0)
                and api.last_error() != _ERROR_NOT_FOUND
            ):
                raise CredentialError()
        except (OSError, ValueError, ctypes.ArgumentError):
            raise CredentialError() from None


__all__ = ["CredentialError", "CredentialStore", "WindowsCredentialStore"]
