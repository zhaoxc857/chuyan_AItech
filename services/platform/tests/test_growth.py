"""成长读模型的分值口径回归测试。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from career_sim.domain.scoring import weighted_dimension_score
from career_sim.enums import CriterionStatus
from career_sim.usecases.growth import _dimension_scores_for_rubric, _rubric_binds_dimension

ROOT = Path(__file__).resolve().parents[3]
RUBRIC = json.loads(
    (ROOT / "content" / "c01" / "rubric.c01-rubric.v4.json").read_text(
        encoding="utf-8"
    )
)


def _row(code: str, level: int, *, status: str = CriterionStatus.OBSERVED.value):
    return SimpleNamespace(
        criterion_code=code,
        status=status,
        level=level,
    )


def test_growth_dimension_scores_use_weighted_percent_scale() -> None:
    dimension = next(item for item in RUBRIC["dimensions"] if item["code"] == "D1")
    rows = [_row("D1.1", 2), _row("D1.2", 5)]

    actual = _dimension_scores_for_rubric(RUBRIC, rows)

    assert actual["D1"] == weighted_dimension_score(
        dimension, {"D1.1": 2, "D1.2": 5}
    )
    assert actual["D1"] == 62.5
    assert actual["D1"] != 2.0


def test_growth_dimension_scores_stay_unobserved_when_required_criterion_missing() -> None:
    actual = _dimension_scores_for_rubric(RUBRIC, [_row("D1.2", 5)])

    assert actual["D1"] is None
    assert actual["D2"] is None


def test_rubric_binds_dimension_checks_bound_flags() -> None:
    assert _rubric_binds_dimension(RUBRIC["dimensions"], "D1") is True
    assert _rubric_binds_dimension(RUBRIC["dimensions"], "D4") is True
    assert _rubric_binds_dimension(RUBRIC["dimensions"], "D9") is False
