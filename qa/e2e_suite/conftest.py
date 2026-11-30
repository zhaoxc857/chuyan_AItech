"""Pytest configuration, sys.path bootstrap, capability gating, and shared E2E fixtures."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

SUITE_DIR = Path(__file__).resolve().parent
REPO_ROOT = SUITE_DIR.parents[1]
PLATFORM_ROOT = REPO_ROOT / "services" / "platform"


def bootstrap_sys_path() -> None:
    """Append platform/src, .deps, research, and e2e_suite without shadowing stdlib `platform`."""
    platform_dir_str = str(PLATFORM_ROOT)
    # Remove services/platform itself if accidentally added, so `import platform` stays stdlib.
    while platform_dir_str in sys.path:
        sys.path.remove(platform_dir_str)
    for extra in (
        PLATFORM_ROOT / "src",
        PLATFORM_ROOT / ".deps",
        REPO_ROOT / "research",
        SUITE_DIR,
    ):
        s = str(extra)
        if extra.is_dir() and s not in sys.path:
            sys.path.append(s)


bootstrap_sys_path()

from fixtures.app_harness import ApiClient, PlatformProcessHarness  # noqa: E402
from fixtures.capability import ProbeResult, probe_capability, require_capability  # noqa: E402
from fixtures.pg_harness import IsolatedPostgres  # noqa: E402
from fixtures.ports import pick_free_port  # noqa: E402
from stubs.openai_stub import OpenAIStubServer  # noqa: E402

CAPABILITY_SKIP_PREFIX = "[capability:"


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("career_sim_e2e")
    group.addoption(
        "--require-ready",
        action="store_true",
        default=os.environ.get("CS_E2E_REQUIRE_READY") == "1",
        help="Fail with non-zero exit code if any test skips due to requires_capability.",
    )
    group.addoption(
        "--baseline-only",
        action="store_true",
        default=False,
        help="Suite is running in baseline-only mode.",
    )


def pytest_configure(config: pytest.Config) -> None:
    config._e2e_capability_skips = []  # type: ignore[attr-defined]


def pytest_runtest_setup(item: pytest.Item) -> None:
    for marker in item.iter_markers(name="requires_capability"):
        if not marker.args:
            raise pytest.UsageError(f"{item.nodeid}: @pytest.mark.requires_capability requires a capability name")
        cap_name = str(marker.args[0])
        require_capability(cap_name)


def _extract_skip_reason(report: pytest.TestReport) -> str:
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) >= 3:
        return str(longrepr[2])
    return str(longrepr or "")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Iterator[None]:
    outcome = yield
    report: pytest.TestReport = outcome.get_result()
    if report.skipped:
        reason = _extract_skip_reason(report)
        if CAPABILITY_SKIP_PREFIX in reason:
            skips = getattr(item.config, "_e2e_capability_skips", None)
            if isinstance(skips, list):
                skips.append({"nodeid": item.nodeid, "reason": reason})


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if session.config.getoption("--require-ready"):
        skips = getattr(session.config, "_e2e_capability_skips", [])
        if skips:
            session.exitstatus = 1


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def free_port() -> Callable[[], int]:
    return pick_free_port


@pytest.fixture(scope="session")
def capability_checker() -> Callable[[str], ProbeResult]:
    return probe_capability


@pytest.fixture
def openai_stub() -> Iterator[OpenAIStubServer]:
    with OpenAIStubServer() as stub:
        yield stub


@pytest.fixture
def pg_harness_factory() -> Iterator[Callable[..., IsolatedPostgres]]:
    created: list[IsolatedPostgres] = []

    def _factory(**kwargs: object) -> IsolatedPostgres:
        pg = IsolatedPostgres(**kwargs)  # type: ignore[arg-type]
        pg.start()
        created.append(pg)
        return pg

    try:
        yield _factory
    finally:
        for pg in reversed(created):
            pg.stop()


@pytest.fixture(scope="session")
def pg_instance() -> Iterator[IsolatedPostgres]:
    require_capability("has_pg_binaries")
    with IsolatedPostgres() as pg:
        yield pg


@pytest.fixture(scope="session")
def api_client_factory() -> Callable[[str, str | None], ApiClient]:
    def _factory(base_url: str, origin: str | None = None) -> ApiClient:
        return ApiClient(base_url, origin=origin)

    return _factory


@pytest.fixture
def app_server_factory() -> Iterator[Callable[..., PlatformProcessHarness]]:
    created: list[PlatformProcessHarness] = []

    def _factory(**kwargs: object) -> PlatformProcessHarness:
        harness = PlatformProcessHarness(**kwargs)  # type: ignore[arg-type]
        created.append(harness)
        return harness

    try:
        yield _factory
    finally:
        for harness in reversed(created):
            harness.stop()
