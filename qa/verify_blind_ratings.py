"""Local read-only browser checks against synthetic answers. Does not use research returns."""
from __future__ import annotations

import csv
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "research"))
import blind_packet as bp
import blind_rating
from test_blind_rating import blind_sessions


def verify(target):
    sessions = blind_sessions()
    packets = [
        bp.generate_blind_packets(sessions, out_dir=target / name, seed=9, rating_page=True)
        for name in ("first", "different")
    ]
    (target / "demo.html").write_text(blind_rating.demonstration(), encoding="utf-8")
    subprocess.run(["node", str(Path(__file__).with_name("blind-rating.browser.cjs")), str(target)],
                   check=True, timeout=160)
    raters = [target / "R01.csv", target / "R02.csv"]
    with raters[0].open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2 and all(r["raterId"] == "R01" for r in rows)
    assert sum(v == "not_observed" for r in rows for v in r.values()) == 1
    assert sum(v == "not_applicable" for r in rows for v in r.values()) == 13
    result = bp.collect_rater_sheets(raters, packets[0]["blind_key_map_json"], source_sessions=sessions)
    assert result.raters == ["R01", "R02"]
    assert len(result.reconciled_sessions) == 2
    assert result.reconciled_sessions[0]["humanOverallScore"] is None
    assert result.reconciled_sessions[1]["humanOverallScore"] == 50.0
    assert result.inter_rater_overall_matrix == [[25.0, 75.0]]
    try:
        bp.collect_rater_sheets(raters, packets[1]["blind_key_map_json"])
    except bp.BlindPacketError:
        pass
    else:
        raise AssertionError("Another batch accepted the submitted sheets")
    print("Two independent synthetic CSVs, non-observation preserved, mean 50, stale batch rejected.")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Do not use -O during validation")
    with TemporaryDirectory(prefix="blind-rating-") as folder:
        verify(Path(folder))
