"""多发布包目录发现、分部清单组装与 seed CLI 单元测试（无需 PostgreSQL）。"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import func, select

from career_sim import cli
from career_sim.content.loader import load_and_validate_pack, load_catalog_pack_paths
from career_sim.content.seed import main as seed_main
from career_sim.content_path import default_content_dir, is_content_dir
from career_sim.db import make_engine, make_session_factory
from career_sim.domain.models import Release
from career_sim.usecases.release_content import release_pack_from_db


def _sqlite_url(name: str) -> str:
    base = Path(tempfile.gettempdir()) / "career-sim-tests"
    os.makedirs(base, exist_ok=True)
    path = base / name
    if path.exists():
        path.unlink()
    return f"sqlite+pysqlite:///{path.as_posix()}"


def _cleanup(name: str) -> None:
    (Path(tempfile.gettempdir()) / "career-sim-tests" / name).unlink(missing_ok=True)


def test_content_path_discovers_repo_content_from_root_and_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PLATFORM_CONTENT_DIR", raising=False)
    repo_root = Path(__file__).resolve().parents[3]
    monkeypatch.chdir(repo_root)
    from_root = default_content_dir()
    assert from_root is not None
    assert is_content_dir(from_root)
    assert (from_root / "catalog.json").is_file()

    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    from_platform = default_content_dir()
    assert from_platform == from_root


def test_load_and_validate_split_parts_manifest(contracts) -> None:
    content_dir = default_content_dir()
    assert content_dir is not None
    pack, report = load_and_validate_pack(content_dir / "i01" / "release.i01.json", contracts)
    assert report.ok, report.errors
    assert pack.stable_key == "i01"
    assert pack.role["name"] == "面试官"


def test_load_catalog_pack_paths_returns_all_22_published_packs() -> None:
    content_dir = default_content_dir()
    assert content_dir is not None
    paths = load_catalog_pack_paths(content_dir / "catalog.json")
    assert len(paths) == 22
    assert all(path.is_file() for path in paths)


def test_seed_check_all_and_missing_catalog_exit_2() -> None:
    assert seed_main(["--check", "--all"]) == 0
    assert seed_main(["--check", "--catalog"]) == 0
    missing = Path(tempfile.gettempdir()) / "career-sim-tests" / "definitely-missing-content"
    assert seed_main(["--check", "--all", "--content", str(missing)]) == 2
    assert seed_main(["--check", "--catalog", str(missing / "catalog.json")]) == 2


def test_bootstrap_seeds_all_22_packs_idempotently_to_sqlite() -> None:
    url = _sqlite_url("seed-all-22.db")
    try:
        assert cli.main(["bootstrap", "--database-url", url]) == 0
        assert cli.main(["bootstrap", "--database-url", url]) == 0
        engine = make_engine(url)
        factory = make_session_factory(engine)
        with factory() as session:
            releases = list(session.scalars(select(Release)).all())
            assert len(releases) == 22
            by_key = {item.stable_key: item for item in releases}
            assert len(by_key) == 22
            assert {"i07", "i08", "i09", "c07"} <= by_key.keys()
            i01 = release_pack_from_db(session, by_key["i01"].id)
            p01 = release_pack_from_db(session, by_key["p01"].id)
            assert i01.role_name == "面试官"
            assert p01.role_name == "项目经理"
        engine.dispose()
    finally:
        _cleanup("seed-all-22.db")


def test_seed_default_falls_back_to_c01_fixture_when_content_dir_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = _sqlite_url("seed-fallback-c01.db")
    monkeypatch.setattr("career_sim.content.seed.default_content_dir", lambda: None)
    try:
        assert cli.main(["migrate", "--database-url", url]) == 0
        assert seed_main(["--default", "--database-url", url]) == 0
        engine = make_engine(url)
        factory = make_session_factory(engine)
        with factory() as session:
            assert session.scalar(select(func.count()).select_from(Release)) == 1
            release = session.scalar(select(Release))
            assert release is not None and release.stable_key == "c01"
        engine.dispose()
    finally:
        _cleanup("seed-fallback-c01.db")
