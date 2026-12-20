"""Authorized context-steer injections — the marking primitive (task 10 item 1).

A context-steer injection is harness-authored context that rides in the
conversation (never the system prompt): a canonical marker line, a level, a
kind slug, and a body. The marker is a trust boundary, so its shape is
byte-exact and only :func:`mark` (harness write) ever produces it — content
that merely quotes or decorates the marker does not verify, which is what
keeps model/tool output from forging harness authority.

Levels:
  * ``trusted`` — harness-authored operational context (repeat-failure
    reminders, compaction task reminders).
  * ``user-attested`` — reserved for owner-approved channels; no seam in
    this task writes it.

Gated by ``context_steer.enabled`` (default OFF, fail-closed). Items 2–3
(the behavioral injections) additionally require the channel flag: the
primitive is the channel, not a feature on its own.
"""

from __future__ import annotations

import re

MARKER_PREFIX = "[hermes-steer"
LEVELS = ("trusted", "user-attested")
# Byte-exact canonical first line: fixed field order, single spaces, lowercase
# kind slug. Anything else (case, spacing, extra fields, decoration) is not a
# marker — see verify().
MARKER_RE = re.compile(
    r"^\[hermes-steer level=(trusted|user-attested) kind=([a-z][a-z-]*)\]$")
_KIND_RE = re.compile(r"^[a-z][a-z-]*$")
# display_kind for injected rows: not the human /steer kind (that would grant
# full user authority), so the compressor treats the row as non-human context.
DISPLAY_KIND = "context_steer"
MAX_TOKENS = 200


def enabled() -> bool:
    """``context_steer.enabled`` — default OFF (INERT), fail-closed."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        block = cfg.get("context_steer") or {}
        return bool(block.get("enabled"))
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: an unreadable config must never silently enable the injection channel
        return False


def mark(level: str, kind: str, body: str) -> str:
    """The ONLY harness write path: canonical marker first line + trimmed body."""
    if level not in LEVELS:
        raise ValueError(f"invalid steer level: {level!r}")
    if not _KIND_RE.match(kind):
        raise ValueError(f"invalid steer kind: {kind!r}")
    return f"[hermes-steer level={level} kind={kind}]\n{body.strip()}"


def verify(text: str) -> tuple[str, str, str] | None:
    """``(level, kind, body)`` when *text* starts with a byte-exact marker line.

    ``None`` for anything else — a marker quoted mid-content, decorated, or
    case-shifted is model/tool output, not harness context.
    """
    if not isinstance(text, str):
        return None
    first, _sep, rest = text.partition("\n")
    m = MARKER_RE.match(first)
    if m is None:
        return None
    return m.group(1), m.group(2), rest


def trim_to_budget(text: str, max_tokens: int = MAX_TOKENS) -> str:
    """Clip to the injection budget (chars/4), cut on a word boundary, marked."""
    limit = max_tokens * 4
    if len(text) <= limit:
        return text
    clipped = text[:limit]
    if " " in clipped:
        clipped = clipped.rsplit(" ", 1)[0]
    return clipped.rstrip(",;: ") + "…"


def steer_row(body: str, level: str, kind: str) -> dict:
    """Conversation row carrying a marked injection: harness context, not
    human input. Append-only (never merged into a tool row)."""
    return {"role": "user", "content": mark(level, kind, body), "display_kind": DISPLAY_KIND}