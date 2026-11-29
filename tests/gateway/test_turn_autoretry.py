"""Д3 auto-retry ledger semantics (fleet, 29.11).

The nj incident demanded: exactly one machine retry per failed turn, a per-session
budget, and NEVER a resend on rate-limit. These are the ledger's whole contract.
"""

from gateway.turn_autoretry import (
    AutoretryLedger, BACKOFF_SECONDS, SESSION_BUDGET_SECONDS,
)


def _ledger():
    t = {"now": 1000.0}
    return AutoretryLedger(clock=lambda: t["now"]), t


def _decide(ledger, now, *, session="s1", key="k1", reason="server_error",
            retryable=True, generation=0):
    return ledger.decide(session_id=session, failure_key=key, failure_reason=reason,
                         retryable=retryable, generation=generation, now=now)


def test_retryable_server_failure_gets_one_retry():
    ledger, t = _ledger()
    allowed, why = _decide(ledger, t["now"])
    assert allowed, why
    ledger.record("s1", "k1", now=t["now"])
    allowed2, why2 = _decide(ledger, t["now"] + 10)
    assert not allowed2 and "already got its one" in why2


def test_non_retryable_never_scheduled():
    ledger, t = _ledger()
    allowed, why = _decide(ledger, t["now"], retryable=False)
    assert not allowed and "not retryable" in why


def test_rate_limit_class_never_auto_resends():
    ledger, t = _ledger()
    for reason in ("rate_limit", "upstream_rate_limit"):
        allowed, why = _decide(ledger, t["now"], reason=reason, key=f"k-{reason}")
        assert not allowed and "rate-limit" in why, reason


def test_second_generation_is_terminal():
    ledger, t = _ledger()
    allowed, why = _decide(ledger, t["now"], generation=1)
    assert not allowed and "generation" in why


def test_session_budget_serializes_retries():
    ledger, t = _ledger()
    allowed, _ = _decide(ledger, t["now"], key="k1")
    assert allowed
    ledger.record("s1", "k1", now=t["now"])
    allowed2, why2 = _decide(ledger, t["now"] + SESSION_BUDGET_SECONDS - 1, key="k2")
    assert not allowed2 and "budget" in why2
    allowed3, _ = _decide(ledger, t["now"] + SESSION_BUDGET_SECONDS + 1, key="k3")
    assert allowed3


def test_budget_is_per_session():
    ledger, t = _ledger()
    allowed, _ = _decide(ledger, t["now"], session="a", key="k1")
    assert allowed
    ledger.record("a", "k1", now=t["now"])
    allowed2, why2 = _decide(ledger, t["now"], session="b", key="k2")
    assert allowed2, why2


def test_backoff_floor_is_thirty_seconds():
    assert BACKOFF_SECONDS >= 30.0
