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
# Level-B rule registry per-evaluation budget (agent/steering_rules.py): at most
# MAX_INSERTS_PER_TURN rows and ~MAX_TOKENS_PER_TURN tokens of steering text per
# seam evaluation, so re-injection can never scale with tool-call count.
MAX_INSERTS_PER_TURN = 3
MAX_TOKENS_PER_TURN = 600
# Level-C phase cap: per seam evaluation (one tool-batch finalize / one pre-API
# prep) at most one soft steer-row insert fires — the highest-priority candidate.
# The global budgets above stay on top as the second stage.
MAX_SOFT_INSERTS_PER_PHASE = 1


def enabled() -> bool:
    """``context_steer.enabled`` — default OFF (INERT), fail-closed."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        block = cfg.get("context_steer") or {}
        return bool(block.get("enabled"))
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: an unreadable config must never silently enable the injection channel
        return False


def reminders_enabled() -> bool:
    """``steering_reminders_enabled`` — master flag for the <system-reminder> tag
    (system-prompt declaration + wrapping of marked injections). Default OFF, fail-closed."""
    return steering_flag("steering_reminders_enabled")


def steering_flag(name: str) -> bool:
    """Top-level boolean steering flag *name* from config.yaml — default OFF, fail-closed."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        return bool(cfg.get(name))
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: an unreadable config must never silently enable a steering feature
        return False


TAG_OPEN = "<system-reminder>"
TAG_CLOSE = "</system-reminder>"


def tag(text: str) -> str:
    """Wrap a harness steering block in the <system-reminder> tag when
    ``steering_reminders_enabled`` is on; the text unchanged otherwise.

    The wrapped text keeps its own trust marker as the FIRST line inside the
    tag, so byte-exact verification survives (verify() peels exactly this
    wrapper shape).
    """
    if not reminders_enabled():
        return text
    return f"{TAG_OPEN}\n{text}\n{TAG_CLOSE}"


def mark(level: str, kind: str, body: str) -> str:
    """The ONLY harness write path: canonical marker first line + trimmed body."""
    if level not in LEVELS:
        raise ValueError(f"invalid steer level: {level!r}")
    if not _KIND_RE.match(kind):
        raise ValueError(f"invalid steer kind: {kind!r}")
    return f"[hermes-steer level={level} kind={kind}]\n{body.strip()}"


def verify(text: str) -> tuple[str, str, str] | None:
    """``(level, kind, body)`` when *text* starts with a byte-exact marker line.

    Accepts the optional <system-reminder> wrapper produced by :func:`tag`
    (first line ``<system-reminder>``, last line ``</system-reminder>``); the
    peeled inner text must still be a canonical marker-first block. Anything
    else — a marker quoted mid-content, decorated, or case-shifted — is
    model/tool output, not harness context.
    """
    if not isinstance(text, str):
        return None
    if text.startswith(f"{TAG_OPEN}\n") and text.endswith(f"\n{TAG_CLOSE}"):
        text = text[len(TAG_OPEN) + 1:-len(TAG_CLOSE) - 1]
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
    human input. Append-only (never merged into a tool row). With
    ``steering_reminders_enabled`` the marked block rides inside a
    <system-reminder> tag (marker stays the first line inside the tag)."""
    return {"role": "user", "content": tag(mark(level, kind, body)), "display_kind": DISPLAY_KIND}