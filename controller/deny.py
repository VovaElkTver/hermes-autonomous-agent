"""Structured deny contract — single assembly point for all gates (TZ deny→grant,
mechanism A; plan-v1 PR1).

Feature flag: ``controller.deny_contract.enabled`` (default OFF → every gate keeps its
legacy byte-identical text). When ON, every gate returns the SAME block shape::

    {gate, denied: {...}, scope, rule_missing, options: [...]}

rendered as ``"[deny] {json}"`` so string-consumers (route.error, hook messages) keep
working unchanged and tests parse the payload back via :func:`parse`.

The epoch guard (mechanism A, read-side of I3) lives here too: the fork already has a
monotonic per-scope revision — ``ctl_autonomy_permission.execution_epoch`` (bumped by
``model.set_permission``; grants under an older epoch are dead, §36) — so the
generation-guard is a comparison, NOT a new counter (a second counter would be a second
source of truth and would drift mid-turn).
"""
from __future__ import annotations

import json
import threading

DENY_PREFIX = "[deny]"

#: Marker injected into the first tool result of a turn whose scope epoch advanced
#: since the turn started (generation-guard, read-side).
POLICY_RELOADED_MARKER = (
    "[policy_reloaded:true] Scope policy revision advanced since this turn started — "
    "re-check permissions before retrying a refused call; do not blind-retry."
)

#: Upper bound on EpochGuard stamp entries (advisory state; oldest evicted).
_MAX_STAMPS = 4096


def emit_deny_event(gate: str, denied: dict, scope: str, conn=None) -> None:
    """Audit the deny so the deny→grant trace is reconstructable (omp-review-v2
    Q1: without this, 'which deny spawned which grant' is not recoverable).
    Best-effort: never disturbs dispatch (same contract as the guard hooks).
    ``conn``: caller's connection (gate's own db) — used without close; omit →
    default state.db, opened+closed here."""
    try:
        from controller import model as _m
        own = conn is None
        if own:
            conn = _m.connect()
        try:
            _m.emit(conn, kind="deny", origin="agent",
                    payload={"gate": gate, "denied": denied, "scope": scope},
                    idempotency_key=f"deny:{gate}:{scope}:{json.dumps(denied, sort_keys=True, default=str)}")
            if own:
                conn.commit()
        finally:
            if own:
                conn.close()
    except Exception:
        pass


def _flag_on() -> bool:
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        dc = (cfg.get("controller") or {}).get("deny_contract") or {}
        return bool(dc.get("enabled", True))  # owner 14.12: default ON
    except Exception:
        return False


def deny_contract_enabled() -> bool:
    """True when the structured-deny feature flag is on (default ON, owner 14.12)."""
    return _flag_on()


def deny_block(gate: str, denied: dict, scope, rule_missing: str, options=None) -> dict:
    """One structured refusal. ``rule_missing`` is the machine-readable 'what would
    let it through' — the part that turns deny from a dead end into a contract."""
    return {
        "gate": gate,
        "denied": dict(denied or {}),
        "scope": scope,
        "rule_missing": rule_missing,
        "options": list(options or []),
    }


def render(block: dict) -> str:
    return DENY_PREFIX + " " + json.dumps(block, ensure_ascii=False, sort_keys=True)


def parse(message):
    """Parse a rendered deny block; returns the dict or None (non-deny / malformed /
    missing keys). Keys are checked against the contract, not substring-grepped."""
    if not message or not isinstance(message, str) or not message.startswith(DENY_PREFIX):
        return None
    try:
        obj = json.loads(message[len(DENY_PREFIX):].strip())
    except Exception:
        return None
    if not isinstance(obj, dict) or not {"gate", "denied", "scope", "rule_missing", "options"} <= set(obj):
        return None
    return obj


class EpochGuard:
    """Per-session policy-revision stamps; read-side of the generation guard (I3).

    ``observe`` stamps the session's epoch on its first tool call of a turn and
    returns True (→ marker pending) when the scope epoch has since advanced.
    ``take`` consumes the pending marker once. Never raises into the dispatch path
    by itself (callers wrap in try/except); state is in-memory per gateway process —
    a restart re-stamps fresh, which is the safe direction (no stale silent pass:
    a restart also resets the epoch source it compares against)."""

    def __init__(self):
        self._stamp: dict[str, int] = {}
        self._pending: set[str] = set()
        self._lock = threading.Lock()

    def observe(self, session_id: str, current_epoch: int) -> bool:
        if not session_id:
            return False
        with self._lock:
            if session_id not in self._stamp:
                if len(self._stamp) >= _MAX_STAMPS:
                    # Evict the oldest (insertion-ordered); advisory state only —
                    # losing a stamp costs at most one advisory marker (omp §3.4).
                    for old in list(self._stamp)[:len(self._stamp) - _MAX_STAMPS + 1]:
                        self._stamp.pop(old, None)
                        self._pending.discard(old)
                self._stamp[session_id] = current_epoch
                return False
            if self._stamp[session_id] != current_epoch:
                self._stamp[session_id] = current_epoch
                self._pending.add(session_id)
                return True
            return False

    def take(self, session_id: str) -> bool:
        """Consume-once: True exactly once after a mismatched observation."""
        if not session_id:
            return False
        with self._lock:
            if session_id in self._pending:
                self._pending.discard(session_id)
                return True
            return False