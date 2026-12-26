"""退避与租约判定的纯逻辑（无数据库）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from career_sim.clock import FixedClock, deterministic_jitter
from career_sim.jobs.backoff import (
    backoff_is_capped,
    compute_backoff_schedule,
    compute_backoff_seconds,
    is_exhausted,
)
from career_sim.jobs.lease import (
    LeaseLostError,
    WritebackRejection,
    evaluate_heartbeat,
    evaluate_writeback,
)

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


def test_exponential_growth_without_jitter():
    values = [
        compute_backoff_seconds(attempt, base_seconds=1.0, cap_seconds=100.0, jitter_ratio=0.0)
        for attempt in range(1, 6)
    ]
    assert values == [1.0, 2.0, 4.0, 8.0, 16.0]


def test_cap_is_respected():
    value = compute_backoff_seconds(
        10, base_seconds=2.0, cap_seconds=30.0, jitter_ratio=0.0
    )
    assert value == 30.0
    assert backoff_is_capped(10, base_seconds=2.0, cap_seconds=30.0)


def test_jitter_stays_within_ratio():
    jitter = deterministic_jitter(7)
    for attempt in range(1, 8):
        value = compute_backoff_seconds(
            attempt,
            base_seconds=4.0,
            cap_seconds=1000.0,
            jitter_ratio=0.25,
            jitter=jitter,
        )
        base = 4.0 * (2 ** (attempt - 1))
        assert base * 0.75 <= value <= base * 1.25


def test_zero_attempt_is_treated_as_first():
    assert compute_backoff_seconds(0, base_seconds=2.0, jitter_ratio=0.0) == 2.0


def test_schedule_length():
    schedule = compute_backoff_schedule(4, base_seconds=1.0, jitter_ratio=0.0)
    assert schedule == [1.0, 2.0, 4.0, 8.0]


def test_is_exhausted():
    assert not is_exhausted(1, 5)
    assert not is_exhausted(4, 5)
    assert is_exhausted(5, 5)
    assert is_exhausted(9, 5)


def _writeback(**overrides):
    params = dict(
        job_exists=True,
        state="leased",
        lease_token="token-a",
        expected_lease_token="token-a",
        lease_until=NOW + timedelta(seconds=30),
        now=NOW,
        generation=3,
        expected_generation=3,
    )
    params.update(overrides)
    return evaluate_writeback(**params)


def test_writeback_allowed_for_valid_lease():
    assert _writeback().ok


def test_writeback_rejected_when_lease_expired():
    decision = _writeback(lease_until=NOW - timedelta(seconds=1))
    assert not decision.ok
    assert decision.reason is WritebackRejection.LEASE_EXPIRED


def test_writeback_rejected_for_stale_generation():
    decision = _writeback(expected_generation=2)
    assert not decision.ok
    assert decision.reason is WritebackRejection.STALE_GENERATION


def test_writeback_rejected_for_token_mismatch():
    decision = _writeback(expected_lease_token="token-b")
    assert not decision.ok
    assert decision.reason is WritebackRejection.LEASE_MISMATCH


def test_writeback_rejected_for_wrong_state():
    decision = _writeback(state="succeeded")
    assert not decision.ok
    assert decision.reason is WritebackRejection.WRONG_STATE


def test_writeback_rejected_for_missing_job():
    decision = _writeback(job_exists=False)
    assert not decision.ok
    assert decision.reason is WritebackRejection.JOB_MISSING


def test_writeback_grace_window():
    decision = _writeback(
        lease_until=NOW - timedelta(seconds=5), lease_grace_seconds=10
    )
    assert decision.ok


def test_heartbeat_requires_same_token_and_leased_state():
    assert evaluate_heartbeat(
        job_exists=True,
        state="leased",
        lease_token="t",
        expected_lease_token="t",
    ).ok
    assert not evaluate_heartbeat(
        job_exists=True,
        state="pending",
        lease_token="t",
        expected_lease_token="t",
    ).ok
    assert not evaluate_heartbeat(
        job_exists=True,
        state="leased",
        lease_token="other",
        expected_lease_token="t",
    ).ok


def test_lease_lost_error_carries_reason():
    error = LeaseLostError(WritebackRejection.LEASE_EXPIRED)
    assert "lease_expired" in str(error)


def test_fixed_clock_advances():
    clock = FixedClock(NOW)
    assert clock.now() == NOW
    clock.advance(30)
    assert clock.now() == NOW + timedelta(seconds=30)
