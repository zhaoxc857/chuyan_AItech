#!/usr/bin/env python3
"""契约测试计时：逐用例 wall time，用于 t12 提速前后对比。

用法：
    python scripts/time_contract_tests.py [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TARGETS = [
    "services/platform/tests/test_api_contract.py",
    "services/platform/tests/test_report_endpoints.py",
    "services/platform/tests/test_evaluation_pipeline.py",
    "services/platform/tests/test_scoring_pipeline.py",
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", default=None)
    parser.add_argument("--durations", type=int, default=0)
    args = parser.parse_args()

    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "run-tests.py"),
        *TARGETS,
        "--tb=no",
        "-q",
        "-p",
        "no:cacheprovider",
    ]
    if args.durations:
        cmd += ["--durations", str(args.durations)]

    started = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    elapsed = time.perf_counter() - started

    stdout = proc.stdout or ""
    Path("services/platform/tmp-contract-tests.log").write_text(
        stdout + "\n=== STDERR ===\n" + (proc.stderr or ""), encoding="utf-8"
    )
    # durations 段 + 汇总行
    keep = [
        line
        for line in stdout.splitlines()
        if ("s " in line and ("call" in line or "setup" in line or "teardown" in line))
        or line.startswith("=")
        or "passed" in line
        or "failed" in line
    ]
    print("\n".join(keep[-30:]))
    print(f"---- wall={elapsed:.1f}s exit={proc.returncode}")

    if args.json:
        Path(args.json).write_text(
            json.dumps({"wall": elapsed, "exit": proc.returncode, "keep": keep[-30:]}, indent=2),
            encoding="utf-8",
        )
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
