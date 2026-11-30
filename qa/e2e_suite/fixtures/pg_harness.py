"""Isolated ephemeral PostgreSQL cluster harness for opaque-box E2E tests.

Creates runtime directories strictly in ASCII %TEMP%, sets Windows low-integrity
ACL so initdb.exe succeeds, copies embedded PostgreSQL binaries into ASCII runtime
dir if the repo path contains non-ASCII characters, runs Alembic migrations and
scenario seeds via subprocesses, and stops + cleans up on exit.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fixtures.ports import is_port_open, pick_free_port

REPO_ROOT = Path(__file__).resolve().parents[3]
PLATFORM_ROOT = REPO_ROOT / "services" / "platform"
PLATFORM_SRC = PLATFORM_ROOT / "src"
PLATFORM_DEPS = PLATFORM_ROOT / ".deps"
WINDOWS = os.name == "nt"


def _ensure_platform_paths() -> None:
    for p in (PLATFORM_SRC, PLATFORM_DEPS):
        s = str(p)
        if p.is_dir() and s not in sys.path:
            sys.path.append(s)


def find_pg_binaries() -> Path:
    """Locate initdb / pg_ctl / postgres binaries."""
    suffix = ".exe" if WINDOWS else ""
    candidates = [
        PLATFORM_ROOT / "packaging" / "dist" / "postgres" / "pgsql" / "bin",
        PLATFORM_ROOT / "packaging" / "dist" / "career-sim" / "postgres" / "bin",
    ]
    binaries = next((p for p in candidates if (p / f"pg_ctl{suffix}").is_file()), None)
    if binaries is None:
        pg_ctl = shutil.which(f"pg_ctl{suffix}")
        if pg_ctl is None:
            raise RuntimeError("PostgreSQL binaries not found in packaging/dist or PATH")
        binaries = Path(pg_ctl).resolve().parent
    for tool in ("initdb", "pg_ctl", "postgres"):
        if not (binaries / f"{tool}{suffix}").is_file():
            raise RuntimeError(f"Incomplete PostgreSQL bin directory {binaries}: missing {tool}{suffix}")
    return binaries.resolve()


def _sanitized_env() -> dict[str, str]:
    removed = {"DATABASE_URL", "PYTHONPATH", "PYTHONHOME", "PYTHONPYCACHEPREFIX"}
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("PLATFORM_", "PG", "PYTEST_", "COVERAGE_"))
        and k.upper() not in removed
    }
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _resolve_catalog_pack_paths(catalog_path: Path) -> list[Path]:
    """Resolve all published pack manifest paths from `content/catalog.json`."""
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    packs = catalog.get("packs") or []
    if not packs:
        raise RuntimeError(f"Content catalog {catalog_path} contains no packs")
    published = [
        item for item in packs
        if isinstance(item, dict) and item.get("status", "published") == "published"
    ]
    if not published:
        raise RuntimeError(f"No published packs found in {catalog_path}")
    resolved: list[Path] = []
    for item in published:
        rel_path = item.get("path")
        if not rel_path:
            raise RuntimeError(f"Catalog entry missing 'path': {item!r}")
        rel_str = str(rel_path)
        candidate_content = (REPO_ROOT / "content" / rel_str).resolve()
        candidate_root = (REPO_ROOT / rel_str).resolve()
        if candidate_content.is_file():
            resolved.append(candidate_content)
        elif candidate_root.is_file():
            resolved.append(candidate_root)
        else:
            raise FileNotFoundError(
                f"Published catalog pack {rel_str!r} not found at {candidate_content} or {candidate_root}"
            )
    return resolved


def _assemble_manifest_if_needed(pack_path: Path, tmp_dir: Path) -> tuple[Path, bool]:
    """Assemble a `"parts"`-based release manifest into an ephemeral inline `"content"` pack JSON."""
    raw = json.loads(pack_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise RuntimeError(f"Release manifest must be a JSON object: {pack_path}")
    if "content" in raw and "parts" not in raw:
        return pack_path, False
    if "parts" not in raw:
        return pack_path, False

    parts_map = raw.get("parts")
    if not isinstance(parts_map, dict) or not parts_map:
        raise RuntimeError(f"Manifest {pack_path} has invalid or empty 'parts'")

    assembled: dict[str, Any] = {k: v for k, v in raw.items() if k != "parts"}
    content_obj: dict[str, Any] = {}
    ordered_kinds = ("role", "scenario", "rubric", "prompt", "scorerPolicy")
    for kind in ordered_kinds:
        if kind in parts_map:
            part_file = (pack_path.parent / str(parts_map[kind])).resolve()
            if not part_file.is_file():
                raise FileNotFoundError(f"Missing content part {kind!r} at {part_file} referenced by {pack_path}")
            content_obj[kind] = json.loads(part_file.read_text(encoding="utf-8"))
    for kind, rel in parts_map.items():
        if kind not in content_obj:
            part_file = (pack_path.parent / str(rel)).resolve()
            if not part_file.is_file():
                raise FileNotFoundError(f"Missing content part {kind!r} at {part_file} referenced by {pack_path}")
            content_obj[kind] = json.loads(part_file.read_text(encoding="utf-8"))
    assembled["content"] = content_obj

    tmp_dir.mkdir(parents=True, exist_ok=True)
    out_path = tmp_dir / f"assembled_{pack_path.stem}_{uuid.uuid4().hex[:8]}.json"
    out_path.write_text(json.dumps(assembled, ensure_ascii=False), encoding="utf-8")
    return out_path, True


@dataclass(frozen=True)
class PostgresInstance:
    """Running ephemeral PostgreSQL connection metadata."""

    runtime_dir: Path
    data_dir: Path
    binaries_dir: Path
    port: int
    database: str
    database_url: str
    admin_url: str


class IsolatedPostgres:
    """Context manager managing an isolated ASCII-%TEMP% PostgreSQL cluster."""

    def __init__(
        self,
        *,
        database: str = "career_sim_e2e",
        seed_mode: str = "default",
        keep: bool = False,
    ) -> None:
        self.database = database
        self.seed_mode = seed_mode
        self.keep = keep
        self._instance: PostgresInstance | None = None
        self._env: dict[str, str] = {}
        self._started = False

    @property
    def instance(self) -> PostgresInstance:
        if self._instance is None:
            raise RuntimeError("IsolatedPostgres has not been started")
        return self._instance

    @property
    def runtime_dir(self) -> Path:
        return self.instance.runtime_dir

    @property
    def data_dir(self) -> Path:
        return self.instance.data_dir

    @property
    def binaries_dir(self) -> Path:
        return self.instance.binaries_dir

    @property
    def port(self) -> int:
        return self.instance.port

    @property
    def database_url(self) -> str:
        return self.instance.database_url

    @property
    def admin_url(self) -> str:
        return self.instance.admin_url

    def start(self) -> "IsolatedPostgres":
        if self._started:
            return self
        source_bins = find_pg_binaries()
        temp_root = Path(tempfile.gettempdir()).resolve()
        runtime_dir = temp_root / f"cs_e2e_pg_{uuid.uuid4().hex[:12]}"
        if not str(runtime_dir).isascii():
            raise RuntimeError(f"System temp directory must be ASCII on Windows: {runtime_dir}")
        runtime_dir.mkdir(parents=True, exist_ok=False)

        self._env = _sanitized_env()
        try:
            binaries = source_bins
            if not str(binaries).isascii():
                copied = runtime_dir / "postgres"
                shutil.copytree(binaries.parent, copied)
                binaries = copied / "bin"

            data_dir = runtime_dir / "data"
            logs_dir = runtime_dir / "logs"
            tmp_dir = runtime_dir / "tmp"
            for d in (data_dir, logs_dir, tmp_dir):
                d.mkdir(parents=True, exist_ok=True)
                if WINDOWS:
                    # Apply low-integrity ACL only to writable runtime dirs, never to postgres binaries/DLLs.
                    subprocess.run(
                        ["icacls", str(d), "/setintegritylevel", "(OI)(CI)L"],
                        check=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        env=self._env,
                        timeout=15,
                    )

            port = pick_free_port("127.0.0.1")
            suffix = ".exe" if WINDOWS else ""

            subprocess.run(
                [
                    str(binaries / f"initdb{suffix}"),
                    "-D",
                    str(data_dir),
                    "-U",
                    "postgres",
                    "-A",
                    "trust",
                    "--encoding=UTF8",
                    "--locale=C",
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=self._env,
                cwd=runtime_dir,
                timeout=120,
            )

            self._started = True
            self._instance = PostgresInstance(
                runtime_dir=runtime_dir,
                data_dir=data_dir,
                binaries_dir=binaries,
                port=port,
                database=self.database,
                database_url=f"postgresql+psycopg://postgres@127.0.0.1:{port}/{self.database}",
                admin_url=f"postgresql+psycopg://postgres@127.0.0.1:{port}/postgres",
            )

            pg_opts = f"-h 127.0.0.1 -p {port} -F"
            if not WINDOWS:
                pg_opts += f" -c unix_socket_directories={tmp_dir}"

            try:
                subprocess.run(
                    [
                        str(binaries / f"pg_ctl{suffix}"),
                        "-D",
                        str(data_dir),
                        "-l",
                        str(logs_dir / "postgres.log"),
                        "-o",
                        pg_opts,
                        "-w",
                        "-t",
                        "30",
                        "start",
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=self._env,
                    cwd=runtime_dir,
                    timeout=40,
                )
            except subprocess.SubprocessError as exc:
                pg_log = logs_dir / "postgres.log"
                log_tail = pg_log.read_text(encoding="utf-8", errors="replace")[-2000:] if pg_log.is_file() else ""
                raise RuntimeError(f"pg_ctl start failed: {exc}\n{log_tail}") from exc

            _ensure_platform_paths()
            from career_sim.db import ensure_database

            ensure_database(self.database_url)
            self.migrate("head", database_url=self.database_url)
            if self.seed_mode:
                self.seed(mode=self.seed_mode, database_url=self.database_url)
            return self
        except Exception:
            self.stop()
            raise

    def _subprocess_platform_env(self, database_url: str) -> dict[str, str]:
        env = dict(self._env or _sanitized_env())
        env["PYTHONPATH"] = os.pathsep.join([str(PLATFORM_SRC), str(PLATFORM_DEPS)])
        env["PLATFORM_DATABASE_URL"] = database_url
        env["PLATFORM_CONTRACTS_DIR"] = str(REPO_ROOT / "contracts")
        env["PLATFORM_ALEMBIC_INI"] = str(PLATFORM_ROOT / "alembic.ini")
        env["PLATFORM_MIGRATIONS_DIR"] = str(PLATFORM_ROOT / "migrations")
        return env

    def migrate(self, revision: str = "head", *, database_url: str | None = None) -> None:
        target_url = database_url or self.database_url
        env = self._subprocess_platform_env(target_url)
        # Note: career_sim.cli.migrate_main upgrades to head; invoke alembic directly if non-head requested.
        if revision == "head":
            cmd = [sys.executable, "-m", "career_sim", "migrate", "--database-url", target_url]
        else:
            cmd = [
                sys.executable,
                "-c",
                "from career_sim.cli import run_migrations; raise SystemExit(run_migrations(revision=%r))" % revision,
            ]
        proc = subprocess.run(
            cmd,
            cwd=PLATFORM_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"career_sim migrate failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
            )

    def seed(
        self,
        *,
        mode: str = "default",
        pack_path: Path | None = None,
        database_url: str | None = None,
    ) -> None:
        target_url = database_url or self.database_url
        env = self._subprocess_platform_env(target_url)
        contracts_dir = str(REPO_ROOT / "contracts")

        if pack_path is not None:
            if not pack_path.is_file():
                raise FileNotFoundError(f"Pack file not found: {pack_path}")
            tmp_dir = (self._instance.runtime_dir / "tmp") if self._instance is not None else Path(tempfile.gettempdir())
            resolved_pack, is_ephemeral = _assemble_manifest_if_needed(pack_path, tmp_dir)
            try:
                cmd = [
                    sys.executable,
                    "-m",
                    "career_sim.content.seed",
                    "--pack",
                    str(resolved_pack),
                    "--database-url",
                    target_url,
                    "--contracts",
                    contracts_dir,
                ]
                proc = subprocess.run(cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60, check=False)
                if proc.returncode != 0:
                    raise RuntimeError(f"seed --pack failed ({pack_path}):\n{proc.stdout}\n{proc.stderr}")
            finally:
                if is_ephemeral:
                    resolved_pack.unlink(missing_ok=True)
            return

        if mode == "all":
            catalog_path = REPO_ROOT / "content" / "catalog.json"
            if not catalog_path.is_file():
                raise FileNotFoundError(f"Content catalog not found: {catalog_path}")
            resolved_paths = _resolve_catalog_pack_paths(catalog_path)
            for p in resolved_paths:
                self.seed(pack_path=p, database_url=target_url)
            return

        cmd = [
            sys.executable,
            "-m",
            "career_sim",
            "seed",
            "--default",
            "--database-url",
            target_url,
            "--contracts",
            contracts_dir,
        ]
        proc = subprocess.run(cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"seed --default failed:\n{proc.stdout}\n{proc.stderr}")

    def create_database(
        self,
        name: str,
        *,
        migrate: bool = True,
        seed_mode: str | None = "default",
    ) -> str:
        """Create a fresh isolated database within this running PostgreSQL cluster."""
        _ensure_platform_paths()
        from career_sim.db import ensure_database

        db_url = f"postgresql+psycopg://postgres@127.0.0.1:{self.port}/{name}"
        ensure_database(db_url)
        if migrate:
            self.migrate("head", database_url=db_url)
        if seed_mode:
            self.seed(mode=seed_mode, database_url=db_url)
        return db_url

    def stop(self) -> None:
        inst = self._instance
        if inst is None:
            return
        suffix = ".exe" if WINDOWS else ""
        pg_ctl = inst.binaries_dir / f"pg_ctl{suffix}"
        if self._started and pg_ctl.is_file() and inst.data_dir.is_dir():
            for mode in ("fast", "immediate"):
                try:
                    subprocess.run(
                        [str(pg_ctl), "-D", str(inst.data_dir), "-m", mode, "-w", "-t", "10", "stop"],
                        env=self._env or _sanitized_env(),
                        cwd=inst.runtime_dir,
                        capture_output=True,
                        timeout=18,
                        check=True,
                    )
                    break
                except (OSError, subprocess.SubprocessError):
                    try:
                        status = subprocess.run(
                            [str(pg_ctl), "-D", str(inst.data_dir), "status"],
                            env=self._env or _sanitized_env(),
                            cwd=inst.runtime_dir,
                            capture_output=True,
                            timeout=5,
                            check=False,
                        )
                        if status.returncode == 3:
                            break
                    except (OSError, subprocess.SubprocessError):
                        pass
        self._started = False
        if not self.keep and inst.runtime_dir.exists():
            shutil.rmtree(inst.runtime_dir, ignore_errors=True)
        self._instance = None

    def is_listening(self) -> bool:
        if self._instance is None:
            return False
        return is_port_open("127.0.0.1", self._instance.port)

    def __enter__(self) -> "IsolatedPostgres":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


__all__ = ["IsolatedPostgres", "PostgresInstance", "find_pg_binaries"]
