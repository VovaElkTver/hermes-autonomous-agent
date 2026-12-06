"""Safe compaction cutoff for ContextCompressor: the summarised window must never strand a
tool result whose ``assistant(tool_calls)`` partner would be summarised away.

Ported pattern from the jcode ``safe_compaction_cutoff`` reference (donor audit), adapted to
Hermes message shapes: a forward scan collects kept-suffix results whose pair is missing, a
backward walk extends the kept suffix over the partner rounds until every pair is closed, and
a result whose pair exists nowhere in the transcript refuses the cut (``None``) instead of
letting ``_sanitize_tool_pairs`` delete the orphan post-hoc (silent data loss).
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from agent.message_sanitization import tool_call_id_variants, tool_result_id_variants

logger = logging.getLogger(__name__)

# Consecutive refusals after which compress() falls back to the legacy path (WARN logged).
_SAFE_CUTOFF_FALLBACK_AFTER = 3
# Default bound of the backward walk (rows), when the caller does not pass one.
_SAFE_CUTOFF_DEFAULT_MAX_BACK = 64


def _tool_call_ids(msg: dict[str, Any]) -> frozenset[str]:
    """Every pairing id an assistant tool-call round carries (empty for non-round rows)."""
    if msg.get("role") != "assistant" or not msg.get("tool_calls"):
        return frozenset()
    ids: set[str] = set()
    for tc in msg["tool_calls"]:
        ids |= tool_call_id_variants(tc)
    return frozenset(ids)


def _tool_result_ids(msg: dict[str, Any]) -> frozenset[str]:
    """Pairing id variants of a ``role=tool`` row (empty when it carries none)."""
    if msg.get("role") != "tool":
        return frozenset()
    return tool_result_id_variants(msg.get("tool_call_id"))


def safe_compaction_cutoff(
    messages: list[dict[str, Any]], cutoff: int, *,
    max_back: int = _SAFE_CUTOFF_DEFAULT_MAX_BACK,
) -> Optional[int]:
    """Consistent summarisation boundary at or before ``cutoff``, or ``None`` to refuse.

    ``messages[cutoff:]`` is the kept suffix. Tool results in it whose assistant partner sits
    in the summarised region move the boundary backward over the partner's round (a result
    may chain through earlier rounds) until every kept result is paired. A result whose pair
    exists nowhere within ``max_back`` rows of ``cutoff`` — or not at all — returns ``None``
    so the caller skips this compaction instead of letting ``_sanitize_tool_pairs`` drop the
    orphan post-hoc (silent data loss).
    """
    n = len(messages)
    start = max(0, min(int(cutoff), n))
    floor = max(0, start - max(0, int(max_back)))

    def _scan(rows: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
        """(assistant ids, unpaired results) seen across *rows*, in order."""
        available: set[str] = set()
        missing: set[str] = set()
        for msg in rows:
            ids = _tool_call_ids(msg)
            available |= ids
            missing -= ids
            res = _tool_result_ids(msg)
            if res and not (res & available):
                missing |= res
        return available, missing

    # Forward scan of the kept suffix: results whose partner is missing from the suffix.
    available, missing = _scan(messages[start:])
    if not missing:
        return start
    # Backward walk over the summarised region: extend the kept suffix row by row until
    # every missing result is paired. ``cutoff`` is exclusive of the scanned region, so the
    # first absorbed row lands the boundary at its own index.
    for idx in range(start - 1, floor - 1, -1):
        msg = messages[idx]
        ids = _tool_call_ids(msg)
        available |= ids
        missing -= ids
        res = _tool_result_ids(msg)
        if res and not (res & available):
            missing |= res
        if not missing:
            return idx
    # Pairs may exist further back than the walk bound: refuse rather than guess.
    return None
