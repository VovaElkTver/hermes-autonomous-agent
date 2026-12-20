"""CompactionTaskReminder injection (task 10 item 3).

Trigger: a compaction evicted the original task statement — the first real
user message of the pre-compaction transcript survives nowhere in the
compressed output (not in the protected head/tail, and not restored by the
in-flight-task reappend). Effect: 2–3 lines of that original request, marked
``kind=compaction-task``, appended INSIDE the summary carrier immediately
after ``_SUMMARY_END_MARKER`` — no new conversation row, so role alternation
and the consecutive-user merge pass are untouched.

Dedup is the trigger itself: if the task text is present anywhere in the
compressed output, nothing is injected. Called once per compression event
(after ``_reappend_inflight_user_task``), never per tick.

Gated by ``context_steer.enabled`` (channel) AND
``compaction_task_reminder.enabled``, both default OFF — with either off the
compressed output is byte-identical.
"""

from __future__ import annotations

import logging

from agent import context_steer

logger = logging.getLogger(__name__)

KIND = "compaction-task"
# The probe must be distinctive enough to survive summary paraphrase, short
# enough to match a head/tail/inflight copy byte-wise.
PROBE_CHARS = 160
EXCERPT_LINES = 3
EXCERPT_LINE_CHARS = 120


def enabled() -> bool:
    """``compaction_task_reminder.enabled`` — default OFF (INERT), fail-closed."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        block = cfg.get("compaction_task_reminder") or {}
        return bool(block.get("enabled"))
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: an unreadable config must never silently enable the injection
        return False


def _row_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            part.get("text", "") for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def _first_real_user_text(pre_messages: list) -> str:
    """The session's original request: the first real user message (not
    scaffolding) of the pre-compaction transcript."""
    from agent.conversation_compression import _is_real_user_message

    for message in pre_messages:
        if _is_real_user_message(message):
            return _row_text(message).strip()
    return ""


def _excerpt(task: str) -> str:
    lines = [line.strip()[:EXCERPT_LINE_CHARS] for line in task.splitlines() if line.strip()]
    return "\n".join(lines[:EXCERPT_LINES])


def maybe_append_task_reminder(compressed: list, pre_messages: list) -> list:
    """Append the task reminder to the summary carrier when the original task
    was evicted. Returns *compressed* (mutated in place when injected); no new
    rows are ever added."""
    if not (context_steer.enabled() and enabled()):
        return compressed
    task = _first_real_user_text(pre_messages)
    if not task:
        return compressed
    probe = " ".join(task.split())[:PROBE_CHARS]
    joined = "\n".join(_row_text(message) for message in compressed)
    if probe and probe in joined:
        return compressed  # task survived — no reminder
    from agent.context_compressor import COMPRESSED_SUMMARY_METADATA_KEY, _SUMMARY_END_MARKER

    carrier = next(
        (row for row in reversed(compressed)
         if row.get(COMPRESSED_SUMMARY_METADATA_KEY)
         and _SUMMARY_END_MARKER in str(row.get("content") or "")),
        None,
    )
    if carrier is None:
        return compressed  # no standalone carrier (e.g. merged-into-tail): leave bytes untouched
    body = context_steer.trim_to_budget(_excerpt(task))
    block = context_steer.mark("trusted", KIND, body)
    carrier["content"] = str(carrier["content"]) + "\n\n" + block
    logger.debug("compaction_task_reminder: injected task reminder into summary carrier")
    return compressed