"""口令哈希与 config/env 解析。"""

from __future__ import annotations

import pytest

# 注意：``test_database_url`` 名字以 test_ 开头，直接 import 会被 pytest 当成用例收集，
# 因此起别名导入。
from career_sim.config import Settings
from career_sim.config import test_database_url as platform_test_database_url
from career_sim.security.passwords import hash_password, needs_rehash, verify_password


def test_hash_and_verify_round_trip():
    hashed = hash_password("correct horse battery staple")
    assert hashed != "correct horse battery staple"
    assert verify_password("correct horse battery staple", hashed)
    assert not verify_password("wrong password", hashed)


def test_hash_is_salted():
    first = hash_password("same-password")
    second = hash_password("same-password")
    assert first != second
    assert verify_password("same-password", first)
    assert verify_password("same-password", second)


def test_empty_password_rejected():
    with pytest.raises(ValueError):
        hash_password("")


def test_needs_rehash_detects_foreign_format():
    assert needs_rehash("plaintext")
    assert not needs_rehash("scrypt$1$2$3$aa$bb")


def test_verify_password_rejects_garbage():
    assert not verify_password("x", "")
    assert not verify_password("", "hash")
    assert not verify_password("x", "not-a-known-format")


def test_scrypt_fallback_is_used_when_argon2_missing(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):  # noqa: ANN001
        if name == "argon2":
            raise ImportError("no argon2")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    hashed = hash_password("fallback-password")
    assert hashed.startswith("scrypt$")
    assert verify_password("fallback-password", hashed)
    assert not verify_password("other", hashed)


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


def test_settings_from_env_defaults():
    settings = Settings.from_env({})
    assert settings.environment == "local"
    assert settings.worker_lease_seconds == 30
    assert settings.provider_mode == "mock"
    assert "training.actor_turn" in settings.worker_types


def test_settings_reads_prefixed_env():
    settings = Settings.from_env(
        {
            "PLATFORM_DATABASE_URL": "postgresql+psycopg://u:p@h:5432/d",
            "PLATFORM_API_PORT": "9001",
            "PLATFORM_WORKER_LEASE_SECONDS": "45",
            "PLATFORM_LOG_JSON": "true",
            "PLATFORM_PROVIDER_MODE": "MOCK",
        }
    )
    assert settings.database_url.endswith("/d")
    assert settings.api_port == 9001
    assert settings.worker_lease_seconds == 45
    assert settings.log_json is True
    assert settings.provider_mode == "mock"


def test_test_database_url_default():
    expected = "postgresql+psycopg://postgres:postgres@localhost:5432/career_sim_test"
    assert platform_test_database_url({}) == expected
    assert platform_test_database_url({"PLATFORM_TEST_DATABASE_URL": "x"}) == "x"


def test_resolve_database_url_prefers_explicit_value():
    from career_sim.config import resolve_database_url

    sqlite = "sqlite+pysqlite:///./x.db"
    assert resolve_database_url(sqlite, {"PLATFORM_DATABASE_URL": "postgresql://env"}) == sqlite
    assert resolve_database_url("  ", {"PLATFORM_DATABASE_URL": "postgresql://env"}) == (
        "postgresql://env"
    )
    assert resolve_database_url(None, {"PLATFORM_DATABASE_URL": "postgresql://env"}) == (
        "postgresql://env"
    )
    assert resolve_database_url(None, {}) == (
        "postgresql+psycopg://postgres:postgres@localhost:5432/career_sim"
    )


def test_settings_rejects_non_numeric():
    with pytest.raises(ValueError):
        Settings.from_env({"PLATFORM_API_PORT": "not-a-number"})
