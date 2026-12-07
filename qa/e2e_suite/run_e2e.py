#!/usr/bin/env python3
"""CLI runner for the opaque-box E2E test suite (`qa/e2e_suite/`).

Usage:
    python qa/e2e_suite/run_e2e.py --tier 0 -v
    python qa/e2e_suite/run_e2e.py --baseline-only -v
    python qa/e2e_suite/run_e2e.py --tier all --require-ready --json-report report.json --junit-xml report.xml
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

SUITE_DIR = Path(__file__).resolve().parent
REPO_ROOT = SUITE_DIR.parents[1]
PLATFORM_ROOT = REPO_ROOT / "services" / "platform"


def _bootstrap_paths() -> None:
    platform_dir_str = str(PLATFORM_ROOT)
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


_bootstrap_paths()

TIER_DIRS: dict[str, str] = {
    "0": "tier0_harness_self_test",
    "1": "tier1_feature_coverage",
    "2": "tier2_boundary_corner",
    "3": "tier3_cross_feature",
    "4": "tier4_real_world",
}

_CAPABILITY_RE = re.compile(r"\[capability:([^\]]+)\]\s*(.*)")


class _ReportCollectorPlugin:
    """Collects per-test outcomes and capability skips for JSON reporting & --require-ready."""

    def __init__(self) -> None:
        self.tests: list[dict[str, Any]] = []
        self.capability_skips: list[dict[str, str]] = []
        self.counts: dict[str, int] = {
            "passed": 0,
            "failed": 0,
            "skipped": 0,
            "xfailed": 0,
            "xpassed": 0,
            "errors": 0,
        }
        self._markers_by_nodeid: dict[str, list[str]] = {}

    def pytest_collection_modifyitems(self, items: list[Any]) -> None:
        for item in items:
            self._markers_by_nodeid[item.nodeid] = sorted(m.name for m in item.iter_markers())

    def pytest_runtest_logreport(self, report: Any) -> None:
        if report.when == "setup":
            if report.failed:
                self.counts["errors"] += 1
                self.tests.append(
                    {
                        "nodeid": report.nodeid,
                        "outcome": "error",
                        "durationSec": round(float(report.duration), 4),
                        "markers": self._markers_by_nodeid.get(report.nodeid, []),
                        "reason": str(report.longrepr or ""),
                    }
                )
            elif report.skipped:
                self.counts["skipped"] += 1
                reason = self._extract_reason(report)
                self._record_capability_skip(report.nodeid, reason)
                self.tests.append(
                    {
                        "nodeid": report.nodeid,
                        "outcome": "skipped",
                        "durationSec": round(float(report.duration), 4),
                        "markers": self._markers_by_nodeid.get(report.nodeid, []),
                        "reason": reason,
                    }
                )
        elif report.when == "call":
            was_xfail = hasattr(report, "wasxfail")
            if report.passed:
                outcome = "xpassed" if was_xfail else "passed"
            elif report.skipped:
                outcome = "xfailed" if was_xfail else "skipped"
                if not was_xfail:
                    self._record_capability_skip(report.nodeid, self._extract_reason(report))
            else:
                outcome = "failed"
            self.counts[outcome] += 1
            self.tests.append(
                {
                    "nodeid": report.nodeid,
                    "outcome": outcome,
                    "durationSec": round(float(report.duration), 4),
                    "markers": self._markers_by_nodeid.get(report.nodeid, []),
                    "reason": self._extract_reason(report) if outcome != "passed" else "",
                }
            )
        elif report.when == "teardown" and report.failed:
            self.counts["errors"] += 1
            self.tests.append(
                {
                    "nodeid": report.nodeid,
                    "outcome": "error",
                    "durationSec": round(float(report.duration), 4),
                    "markers": self._markers_by_nodeid.get(report.nodeid, []),
                    "reason": str(report.longrepr or ""),
                }
            )

    @staticmethod
    def _extract_reason(report: Any) -> str:
        longrepr = report.longrepr
        if isinstance(longrepr, tuple) and len(longrepr) >= 3:
            return str(longrepr[2])
        return str(longrepr or "")

    def _record_capability_skip(self, nodeid: str, reason: str) -> None:
        m = _CAPABILITY_RE.search(reason)
        if m:
            self.capability_skips.append(
                {
                    "nodeid": nodeid,
                    "capability": m.group(1),
                    "reason": m.group(2).strip(),
                }
            )


def _resolve_targets(tier: str | None, baseline_only: bool) -> list[Path]:
    if baseline_only and tier is None:
        candidates = [SUITE_DIR / TIER_DIRS[k] for k in ("0", "1", "2", "3", "4")]
        targets = [p for p in candidates if p.is_dir()]
        if not targets:
            raise FileNotFoundError("No E2E test directories found for --baseline-only")
        return targets

    chosen_tier = tier or "all"
    if chosen_tier == "all":
        targets = [SUITE_DIR / TIER_DIRS[k] for k in ("1", "2", "3", "4") if (SUITE_DIR / TIER_DIRS[k]).is_dir()]
        if not targets:
            raise FileNotFoundError("No tier1..tier4 directories exist yet under qa/e2e_suite/")
        return targets

    target = SUITE_DIR / TIER_DIRS[chosen_tier]
    if not target.is_dir():
        raise FileNotFoundError(f"Requested tier directory does not exist: {target}")
    return [target]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tier",
        choices=["0", "1", "2", "3", "4", "all"],
        default=None,
        help="Select test tier to execute (default: all, or 0+existing tiers when --baseline-only)",
    )
    parser.add_argument(
        "--baseline-only",
        action="store_true",
        help="Run only tests marked `baseline` across tier0 and existing tier1..tier4 directories.",
    )
    parser.add_argument(
        "--require-ready",
        action="store_true",
        help="Fail with non-zero exit code if any test skips due to requires_capability.",
    )
    parser.add_argument("--junit-xml", type=Path, default=None, help="Write JUnit XML report to PATH.")
    parser.add_argument("--json-report", type=Path, default=None, help="Write JSON summary report to PATH.")
    parser.add_argument("-k", dest="k_expr", default=None, help="Pytest -k filter expression.")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="Increase pytest verbosity.")
    return parser


def _ensure_loopback_no_proxy() -> None:
    existing: list[str] = []
    seen: set[str] = set()
    for key, raw in os.environ.items():
        if key.lower() != "no_proxy":
            continue
        for part in raw.split(","):
            token = part.strip()
            if token and token.lower() not in seen:
                seen.add(token.lower())
                existing.append(token)
    if "*" in seen:
        merged = "*"
    else:
        for host in ("127.0.0.1", "localhost", "::1"):
            if host.lower() not in seen:
                seen.add(host.lower())
                existing.append(host)
        merged = ",".join(existing)
    os.environ["NO_PROXY"] = merged
    os.environ["no_proxy"] = merged


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    junit_xml = args.junit_xml.resolve() if args.junit_xml else None
    json_report = args.json_report.resolve() if args.json_report else None

    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    _ensure_loopback_no_proxy()
    os.chdir(REPO_ROOT)

    try:
        targets = _resolve_targets(args.tier, args.baseline_only)
    except FileNotFoundError as exc:
        print(f"[run_e2e] {exc}", file=sys.stderr)
        return 2

    temp_root = Path(tempfile.gettempdir()).resolve()
    if not str(temp_root).isascii():
        print(f"[run_e2e] Temporary directory must be ASCII: {temp_root}", file=sys.stderr)
        return 2
    basetemp_parent = Path(tempfile.mkdtemp(prefix=f"cs_e2e_pytest_{os.getpid()}_", dir=temp_root))
    basetemp = basetemp_parent / f"work_{uuid.uuid4().hex[:6]}"
    if not str(basetemp).isascii():
        shutil.rmtree(basetemp_parent, ignore_errors=True)
        print(f"[run_e2e] Temporary directory must be ASCII: {basetemp}", file=sys.stderr)
        return 2

    pytest_args: list[str] = [
        "-c",
        str(SUITE_DIR / "pytest.ini"),
        "-p",
        "no:cacheprovider",
        "--basetemp",
        str(basetemp),
    ]
    if args.baseline_only:
        pytest_args.extend(["-m", "baseline", "--baseline-only"])
    if args.require_ready:
        pytest_args.append("--require-ready")
    if junit_xml is not None:
        junit_xml.parent.mkdir(parents=True, exist_ok=True)
        pytest_args.extend(["--junitxml", str(junit_xml)])
    if args.k_expr:
        pytest_args.extend(["-k", args.k_expr])
    if args.verbose > 0:
        pytest_args.append("-" + "v" * min(args.verbose, 3))
    pytest_args.extend(str(p) for p in targets)

    import pytest

    collector = _ReportCollectorPlugin()
    started = time.monotonic()
    try:
        exit_code = int(pytest.main(pytest_args, plugins=[collector]))
    finally:
        shutil.rmtree(basetemp_parent, ignore_errors=True)
    duration_sec = round(time.monotonic() - started, 4)

    if args.require_ready and collector.capability_skips:
        print(
            f"[run_e2e] --require-ready failed: {len(collector.capability_skips)} capability skip(s) detected.",
            file=sys.stderr,
        )
        if exit_code == 0:
            exit_code = 1

    if json_report is not None:
        json_report.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "exitCode": exit_code,
            "tier": args.tier or ("baseline" if args.baseline_only else "all"),
            "baselineOnly": bool(args.baseline_only),
            "requireReady": bool(args.require_ready),
            "durationSec": duration_sec,
            "counts": collector.counts,
            "capabilitySkips": collector.capability_skips,
            "tests": collector.tests,
        }
        json_report.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
