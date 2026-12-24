"""Empty-result nudge (level A detector).

Trigger: N consecutive empty tool results (content empty/whitespace) across
batch finalizations. Effect: ONE soft context-steer row after the last tool
result — "result empty N times — verify path/arguments" — so the model checks
its arguments instead of re-issuing the same call blind.

Latch per streak: any non-empty result resets the counter; a re-insertion no
earlier than ``COOLDOWN_TURNS`` batch-finalizations after the previous one
(fired at streak 3, the earliest repeat is streak 6 on a never-resetting
streak). State lives on the agent instance (``_empty_result_*`` attributes),
like the run-budget wrap-up latch.

Gated by ``context_steer.enabled`` (channel) AND ``steering_empty_result_nudge``,
both default OFF — with either off, messages are byte-identical and no state
is touched.
"""

from __future__ import annotations

import logging

from agent import context_steer

logger = logging.getLogger(__name__)

THRESHOLD = 3
COOLDOWN_TURNS = 3
KIND = "empty-result"


def enabled() -> bool:
    """``steering_empty_result_nudge`` — default OFF (INERT), fail-closed."""
    return context_steer.steering_flag("steering_empty_result_nudge")


def _is_empty(message: dict) -> bool:
    """A tool result counts as empty when its content is missing or whitespace only.
    Non-string content (multimodal blocks) is treated as non-empty — fail inert."""
    content = message.get("content")
    return isinstance(content, str) and not content.strip()


def maybe_inject(agent, messages: list, batch: list) -> None:
    """Update the empty-result streak with this finalized tool batch and append the
    one-per-cooldown steer row when the threshold crossing allows it.

    ``batch`` is the just-finalized slice of tool-result rows (post budget
    enforcement — what the model actually sees); ``messages`` the live
    conversation list it was sliced from. Called from ``_finalize_tool_batch``
    right after the steer-repeat injection.
    """
    if not (context_steer.enabled() and enabled()):
        return
    empties = sum(1 for message in batch if isinstance(message, dict) and _is_empty(message))
    if empties < len(batch):
        # Any non-empty result breaks the streak (batch-granular consecutive count).
        agent._empty_result_streak = 0
        agent._empty_result_last_fired = 0
        return
    streak = getattr(agent, "_empty_result_streak", 0) + empties
    last_fired = getattr(agent, "_empty_result_last_fired", 0)
    agent._empty_result_streak = streak
    if streak < THRESHOLD or streak - last_fired < COOLDOWN_TURNS:
        return
    # Alternation: a standalone user row is legal only directly after tool rows; if another
    # injector already appended a user tail this batch, skip — the cooldown gate re-fires later.
    last = messages[-1] if messages else None
    if isinstance(last, dict) and last.get("role") == "user":
        return
    agent._empty_result_last_fired = streak
    messages.append(
        context_steer.steer_row(
            context_steer.trim_to_budget(
                f"Tool result empty {streak} times in a row — verify the path/arguments "
                "and adjust the call before retrying."
            ),
            "trusted", KIND,
        )
    )
    logger.debug("empty_result_nudge: injected after %s consecutive empty results", streak)
