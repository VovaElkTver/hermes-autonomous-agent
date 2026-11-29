"""Deterministic ledger for failed-turn auto-retry (fleet Д3, 29.11).

Incident record: the nj snapshot carried 12 user turns that died and only got
the "Your request was not processed. Send it again…" boundary copy — the retry
was pushed onto the human, who often came back hours later. Policy agreed with
the WSL coordinator (29.11):

* exactly ONE machine retry per failed turn, backoff >= ``BACKOFF_SECONDS``;
* session budget: at most one auto-retry started per ``SESSION_BUDGET_SECONDS``
  (a crash-looping provider must not become a retry storm);
* NEVER auto-resend on rate-limit (429 class): the resend amplifies the storm —
  the user-facing form for that case is the failed-turn notice already sent;
* a retried turn that fails again is terminal for auto-retry (the plain
  "send it again" form is the second-failure notice; no machine third attempt).

The scheduler owns the asyncio task; this module is pure decision state so the
semantics are unit-testable and the gateway hook stays three lines.
"""

from __future__ import annotations

import time
from typing import Callable, Optional, Tuple

# FailoverReason values whose correct response is NOT "resend the same request":
# rate_limit/upstream_rate_limit are the 429 class (the lesson from the Win
# 429 retry-storm of 29.11: ~14 attempts/min made the block worse).
RETRY_FORBIDDEN_REASONS = frozenset({"rate_limit", "upstream_rate_limit"})

BACKOFF_SECONDS = 30.0
SESSION_BUDGET_SECONDS = 60.0


class AutoretryLedger:
    """Per-gateway-process ledger: which failures may auto-retry, and when."""

    def __init__(self, clock: Optional[Callable[[], float]] = None) -> None:
        self._clock = clock or time.monotonic
        self._last_started: dict[str, float] = {}   # session_id -> clock of last scheduled retry
        self._retried: dict[str, float] = {}        # failure_key -> clock it was scheduled

    def decide(self, *, session_id: str, failure_key: str, failure_reason: str,
               retryable: bool, generation: int = 0,
               now: Optional[float] = None) -> Tuple[bool, str]:
        """(allowed, reason). Pure read: does not consume budget — call
        :meth:`record` when the retry task is actually scheduled."""
        now = self._clock() if now is None else now
        if generation >= 1:
            return False, f"generation {generation} is already an auto-retry"
        if not retryable:
            return False, f"failure {failure_reason} is not retryable"
        if failure_reason in RETRY_FORBIDDEN_REASONS:
            return False, f"{failure_reason}: auto-resend forbidden on rate-limit"
        if failure_key in self._retried:
            return False, "this failed turn already got its one auto-retry"
        last = self._last_started.get(session_id)
        if last is not None and now - last < SESSION_BUDGET_SECONDS:
            return False, f"session budget: last retry {now - last:.0f}s ago (< {SESSION_BUDGET_SECONDS:.0f}s)"
        return True, "one retry allowed"

    def record(self, session_id: str, failure_key: str,
               now: Optional[float] = None) -> None:
        now = self._clock() if now is None else now
        self._last_started[session_id] = now
        self._retried[failure_key] = now
        # Bound memory: the ledger only needs recent history for its invariants.
        cutoff = now - max(SESSION_BUDGET_SECONDS, 3600.0)
        stale = [k for k, ts in self._retried.items() if ts < cutoff]
        for k in stale:
            del self._retried[k]
        stale = [k for k, ts in self._last_started.items() if ts < cutoff]
        for k in stale:
            del self._last_started[k]
