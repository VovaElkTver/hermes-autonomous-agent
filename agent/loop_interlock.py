"""Loop interlock: flag-off hard-stop + per-turn budget over turn_shadow scores.

Donor: bmdhodl/agent47 LoopGuard/BudgetGuard semantics (loop_guard.py,
_instrument_stream_budget.py) adapted to our turn_shadow scoring surface —
we do NOT run parallel stuck-detection: the interlock reuses turn_shadow's
deterministic score (identical repeats / fail runs / read pressure) and adds
the two things the shadow deliberately lacks: a hard stop (phase 2 of the
shadow only injects a text wrap-up, which a stuck run may ignore) and a
per-turn tool-call budget.

Flags (env > config key > default; with all of them off/unset-and-shadow-off
``check`` returns None on the first branch — no state writes, no I/O,
byte-identical behavior):

- ``HERMES_LOOP_INTERLOCK`` / ``turn_shadow.hard_stop_enabled`` — default
  follows ``turn_shadow.enabled`` (02.12: hard stop arrives with the update
  on shadow-on nodes). When armed and the shadow score is >= FIRE for
  HARD_STOP_CONSECUTIVE consecutive tool rounds, the current round ends the
  turn (``loop_hard_stop``) instead of starting the next one.
- ``HERMES_TURN_BUDGET`` / ``turn_shadow.budget_enabled`` (+ optional
  ``turn_shadow.budget_max_calls``, default 400) — same defaulting;
  cumulative tool calls in the turn trip the budget
  (``turn_budget_exhausted``) before execution.

Provenance: agent47 LoopGuard (max_repeats/window, no-progress streaks) and
stream budget guards; turn_shadow (TZ-memdoor-5090-v2) as the local scoring
surface. Porting discipline: pure module, guarded chokepoint hook in
``agent/turn_tool_round.py``, config default off.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

HARD_STOP_CONSECUTIVE = 3  # consecutive fire-scoring rounds before the hard stop
DEFAULT_BUDGET_MAX_CALLS = 400

_LOOP_HARD_STOP_MESSAGE = (
    "[loop-interlock] The tool-call loop keeps scoring stuck "
    "(identical/repeated work, no progress) for "
    f"{HARD_STOP_CONSECUTIVE} consecutive rounds. The turn ends here; "
    "re-run with a corrected approach after the wrap-up summary."
)
_BUDGET_EXHAUSTED_MESSAGE = (
    "[turn-budget] The per-turn tool-call budget was reached. "
    "The turn ends here; report progress and stop calling tools."
)


def _cfg() -> dict:
    try:
        from hermes_cli.config import load_config_readonly
        return load_config_readonly() or {}
    except Exception:
        return {}


def _env_flag(name: str) -> Optional[bool]:
    env = os.environ.get(name)
    if env is None:
        return None
    return env.strip().lower() in ("1", "true", "yes", "on")


def hard_stop_enabled() -> bool:
    """True when the loop hard-stop interlock is armed (and the shadow scores).

    Default (no env, no explicit key) follows ``turn_shadow.enabled``: nodes
    with the shadow scorer on get the hard stop right after update (Вл 02.12
    decision: the hard mechanisms must not stay dead by default).
    """
    flag = _env_flag("HERMES_LOOP_INTERLOCK")
    if flag is not None:
        return flag
    ts = _cfg().get("turn_shadow", {})
    return bool(ts.get("hard_stop_enabled", ts.get("enabled", False)))


def budget_enabled() -> bool:
    flag = _env_flag("HERMES_TURN_BUDGET")
    if flag is not None:
        return flag
    ts = _cfg().get("turn_shadow", {})
    return bool(ts.get("budget_enabled", ts.get("enabled", False)))


def budget_max_calls() -> int:
    raw = os.environ.get("HERMES_TURN_BUDGET_MAX_CALLS")
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    val = _cfg().get("turn_shadow", {}).get("budget_max_calls")
    try:
        return max(1, int(val))
    except (TypeError, ValueError):
        return DEFAULT_BUDGET_MAX_CALLS


def _shadow_score(messages: list) -> float:
    """Turn_shadow's deterministic score for the current window (0.0 on any error)."""
    from agent.turn_shadow import recent_calls, score_calls
    return score_calls(recent_calls(messages or []))["score"]


def check(
    agent: Any,
    assistant_message: Any,
    api_call_count: Any,
    messages: list,
) -> Optional[dict[str, str]]:
    """Interlock check at the top of a tool round, BEFORE execution.

    Returns ``None`` (continue) or ``{"reason", "message"}`` (end the turn).
    With both flags off this is one env read + two getattr's and returns
    None — no agent state, no I/O.
    """
    if not hard_stop_enabled() and not budget_enabled():
        return None

    # Per-turn state, lazily created; reset on a new turn (api_call_count drops).
    prev_iter = getattr(agent, "_li_prev_iter", None)
    if prev_iter is not None and api_call_count is not None and api_call_count < prev_iter:
        agent._li_streak = 0
        agent._li_calls = 0
    agent._li_prev_iter = api_call_count

    if budget_enabled():
        limit = budget_max_calls()
        if getattr(agent, "_li_calls", 0) >= limit:
            return {"reason": "turn_budget_exhausted",
                    "message": _BUDGET_EXHAUSTED_MESSAGE}
        calls = len(getattr(assistant_message, "tool_calls", None) or [])
        agent._li_calls = getattr(agent, "_li_calls", 0) + calls

    if hard_stop_enabled():
        from agent.turn_shadow import FIRE_SCORE, turn_shadow_enabled
        if not turn_shadow_enabled():
            return None  # the interlock reuses the shadow scorer; no shadow, no score
        score = _shadow_score(messages)
        if score >= FIRE_SCORE:
            agent._li_streak = getattr(agent, "_li_streak", 0) + 1
        else:
            agent._li_streak = 0
        if agent._li_streak >= HARD_STOP_CONSECUTIVE:
            return {"reason": "loop_hard_stop",
                    "message": _LOOP_HARD_STOP_MESSAGE}
    return None


__all__ = [
    "DEFAULT_BUDGET_MAX_CALLS",
    "HARD_STOP_CONSECUTIVE",
    "budget_enabled",
    "budget_max_calls",
    "check",
    "hard_stop_enabled",
]
