"""Content gate for advisor (aside) notes — the B1 passive-advisor queue.

Advisor notes travel from a background fan-out (``agent/moa_shadow.py``) to the NEXT
turn's request copy (``agent/turn_request_assembly.py``) through a session-scoped
queue. A degenerate advisor output — raw tool-call text, a truncated JSON fragment,
control-character mush, an oversized dump — is not advice; delivering it pollutes
the context as a trusted "advisor note" (the 10.12 live-tick incident).

This is CONTENT VALIDATION, deliberately separate from the encoding sanitizers
(``agent/message_sanitization.py``, ``agent._sanitize_api_messages``): those fix
surrogates and orphaned tool results but never judge what a note says. Both sides
of the queue validate — the producer at ``append_aside_note`` (queue entry) and the
delivery side at request assembly (last gate before the request copy). A rejected
note is dropped with a ``logger.warning`` naming the reason, never delivered and
never re-queued. Note CONTENT is never logged: notes can echo conversation PII
(cf. ``moa.privacy_filter``), so warnings carry the advisor label and the reason
code only.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# Advisor notes are advice for the next turn, not documents: anything past this is
# a dump, not advice. Generous for real guidance (≈2k tokens), far below an API
# context.
MAX_ADVISOR_NOTE_CHARS = 8192

# A note whose shortest meaningful form is a tool-call serialization: XML-style
# call wrappers, or a ``{"name": …, "arguments": …}`` call envelope. Both shapes
# mean the advisor emitted a call as text instead of prose.
_TOOL_CALL_MARKER = re.compile(
    r"<\s*/?\s*(tool_call|function_calls?|invoke|parameter_calls?)\b", re.IGNORECASE)
_CALL_ENVELOPE = re.compile(r'"name"\s*:\s*"[^"]*"\s*,\s*"arguments"\s*:', re.IGNORECASE)

# C0 controls other than tab/LF/CR plus DEL: terminal/control noise, never prose.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# A note of ≤2 distinct characters over ≥32 chars ("aaaaaaaa…", "ababab…") is
# repetition mush, not advice.
_MUSH_MIN_LEN = 32


def validate_advisor_note(text: Any) -> tuple[bool, str]:
    """``(ok, reason)`` for one advisor note; ``reason`` is "" on success.

    Rejection criteria (first hit wins; the reason code is log-safe — no content):
    ``not-text`` / ``empty`` / ``too-long`` / ``control-chars`` / ``no-content`` /
    ``mush`` / ``tool-call-text`` / ``broken-json`` / ``json-blob``. A note that is
    pure JSON (parseable or truncated) is a machine artifact, not advice: prose
    advice never *is* a JSON dump. Code quoted inside a fence is fine — the JSON
    rule only fires when the note itself starts with ``{`` or ``[``.
    """
    if not isinstance(text, str):
        return False, "not-text"
    stripped = text.strip()
    if not stripped:
        return False, "empty"
    if len(text) > MAX_ADVISOR_NOTE_CHARS:
        return False, "too-long"
    if _CONTROL_CHARS.search(text):
        return False, "control-chars"
    if not any(c.isalnum() for c in text):
        return False, "no-content"
    if _TOOL_CALL_MARKER.search(text) or _CALL_ENVELOPE.search(text):
        return False, "tool-call-text"
    if stripped[0] in "{[":
        try:
            json.loads(stripped)
        except (json.JSONDecodeError, ValueError):
            return False, "broken-json"
        return False, "json-blob"
    if len(stripped) >= _MUSH_MIN_LEN and len(set(stripped)) <= 2:
        return False, "mush"
    return True, ""


def filter_deliverable_notes(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Delivery-side gate: keep only queue entries whose note passes validation.

    Rejected entries are dropped — never delivered, never re-queued — with a
    ``logger.warning`` naming advisor label + reason, never the content. Non-dict
    entries (a corrupted queue write) are dropped the same way.
    """
    kept: list[dict[str, Any]] = []
    for entry in notes:
        if not isinstance(entry, dict):
            logger.warning("advisor note entry rejected at delivery (not-an-object); dropped")
            continue
        ok, reason = validate_advisor_note(entry.get("note"))
        if ok:
            kept.append(entry)
        else:
            logger.warning("advisor note from %s rejected at delivery (%s); dropped",
                           str(entry.get("advisor") or "?"), reason)
    return kept