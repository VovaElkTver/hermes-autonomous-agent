"""SteerRepeat injection (task 10 item 2).

Trigger: a tool fails 3 times with identical arguments (the guardrail's
exact-failure streak). Effect: one marked context-steer row appended after
the last tool result of the batch — a template reminder of the retry rule
for that tool. One injection per streak: the guardrail counter increments by
one per failure and resets on success/progress, so firing on the ``== 3``
transition is deterministic, deduplicated per streak, and never repeats on
later failures of the same streak.

Gated by ``context_steer.enabled`` (channel) AND ``steer_repeat.enabled``,
both default OFF — with either off, messages are byte-identical.
"""

from __future__ import annotations

import logging

from agent import context_steer

logger = logging.getLogger(__name__)

THRESHOLD = 3
KIND = "repeat-failure"
BODY_MAX_CHARS = context_steer.MAX_TOKENS * 4


def enabled() -> bool:
    """``steer_repeat.enabled`` — default OFF (INERT), fail-closed."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        block = cfg.get("steer_repeat") or {}
        return bool(block.get("enabled"))
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: an unreadable config must never silently enable the injection
        return False


def remind_text(tool_name: str, count: int) -> str:
    """Template reminder of the retry rule (the system prompt carries no
    per-tool rule text today; the spec pins this as a template phrase)."""
    return (
        f"Tool '{tool_name}' failed {count} times with identical arguments. "
        "Rule: stop retrying unchanged — change strategy, fix the root cause, "
        "or surface the blocker to the user."
    )


def maybe_inject(agent, messages: list) -> None:
    """Append the repeat-failure steer row when a streak crosses the threshold.

    Called from ``_finalize_tool_batch`` after the last tool result exists.
    Multiple streaks at the threshold in one batch produce ONE row: the
    deterministic pick is the lowest ``(tool_name, args_hash)``.
    """
    if not (context_steer.enabled() and enabled()):
        return
    streaks = agent._tool_guardrails.exact_failure_streaks()
    triggered = sorted(
        (sig for sig, count in streaks.items() if count == THRESHOLD),
        key=lambda sig: (sig.tool_name, sig.args_hash),
    )
    if not triggered:
        return
    sig = triggered[0]
    messages.append(
        context_steer.steer_row(
            context_steer.trim_to_budget(remind_text(sig.tool_name, THRESHOLD)),
            "trusted", KIND,
        )
    )
    logger.debug("steer_repeat: injected repeat-failure steer for %s", sig.tool_name)