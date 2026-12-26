"""The code half of «resume the dialogue after a gateway restart» (Вл 26.12).

The ctl_agent_event ledger is durable, but consumption was passive: the
transform_tool_result seam only absorbs pending rows while a turn is already
running, and the ticker's agent_event_sink was never wired. After a restart no
turn exists, so the backlog never became a wake and the dialogue died with the
old generation. This module is the missing code: ONE digest wake for the whole
backlog (storm cap by construction), ack only after the injection was accepted.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Awaitable, Callable

from . import agent_events

logger = logging.getLogger(__name__)

_DIGEST_HEADS = 5
_HEAD_CHARS = 160


def digest_text(rows: list[dict]) -> str:
    """One line for the whole backlog: counter + kinds + first heads (storm cap).

    Staleness marker (advisor 26.12 risk#4): the receiver cannot know how old
    the backlog is — carry the oldest created_at so freshness is judgeable.
    """
    by_kind: dict[str, int] = {}
    for r in rows:
        k = str(r.get("kind") or "?")
        by_kind[k] = by_kind.get(k, 0) + 1
    kinds = ", ".join(f"{k}×{v}" for k, v in sorted(by_kind.items()))
    heads = []
    for r in rows[:_DIGEST_HEADS]:
        p = r.get("payload")
        t = p.get("text") if isinstance(p, dict) else None
        # one line by construction: newlines would break the digest envelope
        heads.append(str(t if t is not None else p).replace("\n", " ")[:_HEAD_CHARS])
    tail = " …" if len(rows) > _DIGEST_HEADS else ""
    oldest = min((r.get("created_at") or 0) for r in rows) if rows else 0
    stale = ""
    if oldest > 0:
        from datetime import datetime
        stale = f" (backlog starts {datetime.fromtimestamp(oldest):%Y-%m-%d %H:%M} — MAY BE STALE, check freshness)"
    return (f"[bootstrap-drain] {len(rows)} pending agent event(s){stale} ({kinds}): "
            + " | ".join(heads) + tail)


async def drain(conn: sqlite3.Connection,
                deliver_fn: Callable[[str], Awaitable[bool]]) -> int:
    """pending → digest → deliver_fn(text) → ack the delivered rows.

    Returns the number of rows acked. 0 with rows still pending means the
    delivery was not accepted — the ledger stays authoritative for the next
    boot (done semantics close a row only after a real injection)."""
    rows = agent_events.pending(conn)
    if not rows:
        return 0
    text = digest_text(rows)
    try:
        ok = await deliver_fn(text)
    except Exception:
        logger.warning("bootstrap drain: deliver raised; rows stay pending", exc_info=True)
        return 0
    if not ok:
        logger.warning("bootstrap drain: digest not delivered; %d row(s) stay pending", len(rows))
        return 0
    n = agent_events.ack(conn, [str(r["msg_id"]) for r in rows])
    logger.info("bootstrap drain: acked %d row(s) after digest wake", n)
    return n
