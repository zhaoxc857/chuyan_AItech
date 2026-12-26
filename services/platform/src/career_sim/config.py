"""进程配置：全部来自环境变量（前缀 ``PLATFORM_``），无第三方依赖。

本地开发复制 ``.env.example`` 为 ``.env`` 后自行加载（或用 direnv / 手动 export）；
部署到别机时由目标环境注入同名变量。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ENV_PREFIX = "PLATFORM_"

DEFAULT_WORKER_TYPES: tuple[str, ...] = (
    "training.actor_turn",
    "training.asr_transcribe",
    "assessment.judge_score",
    "assessment.report_build",
    "maintenance.purge_audio",
    "maintenance.purge_privacy",
    "demo.echo",
)

DEFAULT_DATABASE_URL = "postgresql+psycopg://postgres:postgres@localhost:5432/career_sim"


@dataclass(frozen=True)
class Settings:
    """平台进程配置。"""

    # 数据库
    database_url: str = DEFAULT_DATABASE_URL

    # 进程
    environment: str = "local"
    log_level: str = "INFO"
    log_json: bool = False
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    # 内容契约目录（OpenAPI / JSON Schema / golden fixtures）
    contracts_dir: Path | None = None

    # 桌面同源模式：静态 UI（Next.js 静态导出）目录。未设置时 API 只提供
    # /api/v1 与探测端点，UI 由外部服务器/反向代理提供（见 api/app.py）。
    ui_dir: str | None = None

    # 租约队列（ADR-03）
    worker_poll_interval_seconds: float = 1.0
    worker_lease_seconds: int = 30
    worker_heartbeat_seconds: float = 10.0
    worker_max_runtime_seconds: int = 600
    worker_batch: int = 1
    worker_types: tuple[str, ...] = DEFAULT_WORKER_TYPES
    # 仅由桌面服务进程在模型通道明确支持并发时启用。
    allow_parallel_judges: bool = False
    job_backoff_base_seconds: float = 2.0
    job_backoff_cap_seconds: float = 300.0
    job_backoff_jitter_ratio: float = 0.25
    job_default_max_attempts: int = 5
    job_reap_interval_seconds: float = 5.0

    # 供应商适配器
    provider_mode: str = "mock"
    provider_actor: str = "mock"
    provider_judge: str = "mock"
    provider_asr: str = "auto"
    provider_tts: str = "auto"
    provider_http_base_url: str = ""
    provider_http_api_key: str = ""
    provider_http_timeout_ms: int = 20000
    provider_actor_model: str = ""
    provider_judge_model: str = ""
    provider_asr_model: str = ""
    allow_local_provider_urls: bool = False
    mock_tts_fault: str = ""

    # 内置本地语音模型（ASR / TTS）
    asr_model_dir: Path | None = None
    asr_auto_download: bool = True
    asr_num_threads: int = 2
    asr_language: str = "auto"
    tts_timeout_ms: int = 10000

    # 音频暂存（M2.2 语音链路使用）
    audio_staging_dir: Path | None = None
    audio_ttl_hours: int = 24

    # 演练/演示
    allow_demo_jobs: bool = True

    extra: dict[str, str] = field(default_factory=dict)

    # ---- 派生属性 -------------------------------------------------------
    @property
    def is_local(self) -> bool:
        return self.environment in {"local", "test", "dev"}

    def resolved_contracts_dir(self) -> Path | None:
        if self.contracts_dir is not None:
            return self.contracts_dir
        from career_sim.contracts_path import default_contracts_dir

        return default_contracts_dir()

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> Settings:
        env = os.environ if environ is None else environ

        def get(name: str) -> str | None:
            raw = env.get(ENV_PREFIX + name)
            if raw is None:
                return None
            raw = raw.strip()
            return raw or None

        def get_int(name: str, default: int) -> int:
            raw = get(name)
            return default if raw is None else int(raw)

        def get_float(name: str, default: float) -> float:
            raw = get(name)
            return default if raw is None else float(raw)

        def get_bool(name: str, default: bool) -> bool:
            raw = get(name)
            return default if raw is None else raw.lower() in {"1", "true", "yes", "on"}

        def get_csv(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
            raw = get(name)
            if raw is None:
                return default
            return tuple(p.strip() for p in raw.split(",") if p.strip())

        contracts_raw = get("CONTRACTS_DIR")
        audio_staging_raw = get("AUDIO_STAGING_DIR")
        asr_model_dir_raw = get("ASR_MODEL_DIR")
        return cls(
            database_url=get("DATABASE_URL") or DEFAULT_DATABASE_URL,
            environment=get("ENVIRONMENT") or "local",
            log_level=(get("LOG_LEVEL") or "INFO").upper(),
            log_json=get_bool("LOG_JSON", False),
            api_host=get("API_HOST") or "0.0.0.0",
            api_port=get_int("API_PORT", 8000),
            contracts_dir=Path(contracts_raw).expanduser() if contracts_raw else None,
            ui_dir=get("UI_DIR"),
            worker_poll_interval_seconds=get_float("WORKER_POLL_INTERVAL_SECONDS", 1.0),
            worker_lease_seconds=get_int("WORKER_LEASE_SECONDS", 30),
            worker_heartbeat_seconds=get_float("WORKER_HEARTBEAT_SECONDS", 10.0),
            worker_max_runtime_seconds=get_int("WORKER_MAX_RUNTIME_SECONDS", 600),
            worker_batch=get_int("WORKER_BATCH", 1),
            worker_types=get_csv("WORKER_TYPES", DEFAULT_WORKER_TYPES),
            allow_parallel_judges=get_bool("ALLOW_PARALLEL_JUDGES", False),
            job_backoff_base_seconds=get_float("JOB_BACKOFF_BASE_SECONDS", 2.0),
            job_backoff_cap_seconds=get_float("JOB_BACKOFF_CAP_SECONDS", 300.0),
            job_backoff_jitter_ratio=get_float("JOB_BACKOFF_JITTER_RATIO", 0.25),
            job_default_max_attempts=get_int("JOB_DEFAULT_MAX_ATTEMPTS", 5),
            job_reap_interval_seconds=get_float("JOB_REAP_INTERVAL_SECONDS", 5.0),
            provider_mode=(get("PROVIDER_MODE") or "mock").lower(),
            provider_actor=(get("PROVIDER_ACTOR") or "mock").lower(),
            provider_judge=(get("PROVIDER_JUDGE") or "mock").lower(),
            provider_asr=(get("PROVIDER_ASR") or "auto").lower(),
            provider_tts=(get("PROVIDER_TTS") or "auto").lower(),
            provider_http_base_url=get("PROVIDER_HTTP_BASE_URL") or get("OPENAI_BASE_URL") or "",
            provider_http_api_key=get("PROVIDER_HTTP_API_KEY") or get("OPENAI_API_KEY") or "",
            provider_http_timeout_ms=get_int("PROVIDER_HTTP_TIMEOUT_MS", 20000),
            provider_actor_model=get("PROVIDER_ACTOR_MODEL") or "",
            provider_judge_model=get("PROVIDER_JUDGE_MODEL") or "",
            provider_asr_model=get("PROVIDER_ASR_MODEL") or "",
            allow_local_provider_urls=get_bool("ALLOW_LOCAL_PROVIDER_URLS", False),
            mock_tts_fault=(get("MOCK_TTS_FAULT") or "").lower(),
            asr_model_dir=Path(asr_model_dir_raw).expanduser() if asr_model_dir_raw else None,
            asr_auto_download=get_bool("ASR_AUTO_DOWNLOAD", True),
            asr_num_threads=max(1, get_int("ASR_NUM_THREADS", 2)),
            asr_language=get("ASR_LANGUAGE") or "auto",
            tts_timeout_ms=max(200, get_int("TTS_TIMEOUT_MS", 10000)),
            audio_staging_dir=Path(audio_staging_raw).expanduser() if audio_staging_raw else None,
            audio_ttl_hours=max(1, get_int("AUDIO_TTL_HOURS", 24)),
            allow_demo_jobs=get_bool("ALLOW_DEMO_JOBS", True),
        )


def resolve_database_url(
    explicit: str | None = None, environ: dict[str, str] | None = None
) -> str:
    """连接串优先级：**显式传入**（CLI / Alembic 配置）> ``PLATFORM_DATABASE_URL`` > 默认值。

    以前 Alembic 的 ``env.py`` 只读环境变量，导致通过 ``--database-url`` /
    ``smoke.py`` 传进去的 URL 被静默忽略（实测踩过：传了 SQLite 却连上了
    localhost:5432）。所有入口统一走这个函数。
    """
    if explicit and explicit.strip():
        return explicit.strip()
    env = os.environ if environ is None else environ
    value = (env.get(ENV_PREFIX + "DATABASE_URL") or "").strip()
    return value or DEFAULT_DATABASE_URL


def test_database_url(environ: dict[str, str] | None = None) -> str:
    """集成测试库 URL；未设置时默认指向本地 career_sim_test。"""
    env = os.environ if environ is None else environ
    return (
        env.get(ENV_PREFIX + "TEST_DATABASE_URL")
        or env.get("PLATFORM_TEST_DATABASE_URL")
        or "postgresql+psycopg://postgres:postgres@localhost:5432/career_sim_test"
    )


__all__ = [
    "DEFAULT_WORKER_TYPES",
    "ENV_PREFIX",
    "Settings",
    "resolve_database_url",
    "test_database_url",
]
