"""仅写入本测试创建的随机引用与合成值，结束后删除；不枚举真实凭据。"""

from __future__ import annotations

import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from career_sim.providers.credentials import WindowsCredentialStore


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 系统凭据集成测试")
def test_windows_credentials_are_cross_process_and_removed():
    store = WindowsCredentialStore()
    assert store.available
    reference = str(uuid.uuid4())
    secret = "synthetic-byok-windows-roundtrip-not-a-real-key"
    try:
        assert store.read(reference) is None
        store.write(reference, secret)
        assert WindowsCredentialStore().read(reference) == secret
        code = (
            "import sys; sys.path.append(sys.argv[1]); "
            "from career_sim.providers.credentials import WindowsCredentialStore; "
            "assert WindowsCredentialStore().read(sys.argv[2]) == "
            "'synthetic-byok-windows-roundtrip-not-a-real-key'"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-c", code, str(Path(__file__).resolve().parents[1] / "src"), reference],
            capture_output=True, timeout=15,
        )
        assert result.returncode == 0, "独立进程无法读取本测试凭据"
        assert not result.stdout
    finally:
        store.delete(reference)
    assert store.read(reference) is None
    store.delete(reference)
