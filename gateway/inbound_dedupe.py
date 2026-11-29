"""Windowed inbound dedupe for user turns (fleet Д4, 29.11).

The nj state.db snapshot (28.11) showed two duplicate classes: 11 zero-gap
double writes and late redeliveries (minutes to ~10 days). The old guard was a
bare ``has_platform_message_id`` probe: ANY row with the id, no window, no
content comparison — a legitimate re-ask carrying a reused platform id (the
same id observed 9.9 days apart with different content) was silently dropped,
and a duplicate could only be caught on the transient-failure path.

Policy (WSL coordinator 29.11, ratified by holder rtx5090):
* duplicate = same (session, platform_message_id) + same content digest + row
  written inside ``DUPE_WINDOW_SECONDS``  ->  skip the re-persist;
* id reuse  = same id, different digest (or outside the window)  ->  persist as
  a fresh turn and emit an ``id-reuse``/``late-dupe`` diag line, never silent.

Pure helpers live here so the store keeps one dumb query and the verdict is
unit-testable without a database.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Optional

# Covers reconnect redelivery (observed gaps <= 48 min) with a wide margin,
# while staying far below id-reuse gaps (observed: 9.9 days).
DUPE_WINDOW_SECONDS = 24 * 3600.0


def content_digest(content: Any) -> str:
    """Stable digest of a stored user-row content for dedupe comparison."""
    if isinstance(content, bytes):
        data = content
    else:
        data = str(content if content is not None else "").encode("utf-8", "replace")
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class DedupeVerdict:
    action: str  # "skip_duplicate" | "persist" | "persist_id_reuse"
    reason: str  # human-readable classification for the diag line
    diag_kind: Optional[str] = None  # None | "late-dupe" | "id-reuse"


def classify_existing(existing: Any, *, now: float, digest: str,
                      window: float = DUPE_WINDOW_SECONDS) -> DedupeVerdict:
    """Verdict for an inbound user row given the newest stored row sharing its
    ``platform_message_id``.

    ``existing`` is a sqlite Row / mapping with ``timestamp`` + ``content``, or
    None when no row carries the id. A lookup failure must pass None (fail
    open: a broken probe re-persists a message instead of losing it — the
    pre-Д4 behavior for the first-seen case)."""
    if existing is None:
        return DedupeVerdict("persist", "first-seen")
    try:
        row_ts = float(existing["timestamp"])
    except (TypeError, ValueError, KeyError, IndexError):
        return DedupeVerdict("persist_id_reuse", "existing row carries no usable timestamp",
                             diag_kind="id-reuse")
    try:
        existing_content = existing["content"]
    except (KeyError, IndexError, TypeError):
        existing_content = None
    if content_digest(existing_content) != digest:
        return DedupeVerdict("persist_id_reuse", "same id, different content", diag_kind="id-reuse")
    gap = now - row_ts
    if 0 <= gap <= window:
        return DedupeVerdict("skip_duplicate", f"duplicate within {gap:.0f}s")
    return DedupeVerdict("persist_id_reuse",
                         f"same id+content, gap {gap:.0f}s outside window",
                         diag_kind="late-dupe")
