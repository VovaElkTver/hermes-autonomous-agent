"""controller.agent_events — the AGENT channel (TZ controller-wake-syscalls v1, S2/E).

The delivery-level filter: machine text (DECIDE digests, agent-directed followup
wakes, pump replays) NEVER reaches the user's chat. It lands in ``ctl_agent_event``
— a durable per-profile queue — and is drained by an operator-installed sink
(the gateway's internal-notification injection). Chat keeps exactly two alert
classes: human-gates (waiting on the owner's word) and run failures
(DEAD-NO-METRICS).

Properties:
- Durable: enqueue commits before the watermark advances — a crash between the
  two loses nothing, duplicates at worst (at-least-once, the house rule).
- Idempotent: enqueue with an explicit msg_id is a no-op for an existing id
  (crash-seam dedupe: a re-firing tick produces the same digest id).
- Read seam: ``pending`` rows are surfaced in ctl_status, so any agent turn
  (whatever its source) sees the queued machine material in its tool channel.
"""
from __future__ import annotations

import json
import sqlite3
import time

from . import model

#: Canonical digest id for the DECIDE digest as of a given scan ts.
DECIDE_EVENT_KIND = "decide-digest"
FOLLOWUP_WAKE_KIND = "followup-wake"
PUMP_REPLAY_KIND = "pump-replay"
#: TZ rtx5090-reflect-wake-class v1: the heartbeat-initiative wake carrying an
#: inbound snapshot payload (durable, agent channel only).
REFLECT_EVENT_KIND = "reflect-wake"


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ctl_agent_event (
          msg_id TEXT PRIMARY KEY,
          kind TEXT NOT NULL,
          payload TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','acked')),
          created_at REAL NOT NULL,
          acked_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_agent_event_pending
          ON ctl_agent_event(state, created_at);
        """
    )


def new_msg_id(prefix: str = "agtev") -> str:
    from . import model
    return model.new_id(prefix)


def enqueue(conn: sqlite3.Connection, *, kind: str, payload: dict,
            msg_id: str | None = None, now: float | None = None) -> str:
    """Enqueue one agent-channel event. Durable commit; idempotent on msg_id.
    Returns the stored msg_id (the caller's or the generated one)."""
    now = now if now is not None else time.time()
    ensure_schema(conn)
    msg_id = msg_id or new_msg_id()
    body = json.dumps(payload, ensure_ascii=False)
    with conn:
        conn.execute(
            """INSERT OR IGNORE INTO ctl_agent_event
               (msg_id, kind, payload, state, created_at)
               VALUES (?,?,?,?,?)""",
            (msg_id, kind, body, "pending", now))
    return msg_id


def pending(conn: sqlite3.Connection) -> list[dict]:
    """All pending events, oldest first (FIFO — the digest that queued first
    is the one the agent absorbs first)."""
    ensure_schema(conn)
    rows = conn.execute(
        "SELECT msg_id, kind, payload, created_at FROM ctl_agent_event"
        " WHERE state='pending' ORDER BY created_at, msg_id").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["payload"] = json.loads(d["payload"])
        except (TypeError, ValueError):
            pass
        out.append(d)
    return out


def ack(conn: sqlite3.Connection, msg_ids: list[str], now: float | None = None) -> int:
    """Mark delivered (a drain that actually injected the events). Returns the
    number of rows actually acked (a re-ack of unknown ids is a no-op, not an
    error — drains are idempotent)."""
    if not msg_ids:
        return 0
    now = now if now is not None else time.time()
    ensure_schema(conn)
    marks = ",".join("?" for _ in msg_ids)
    cur = conn.execute(
        f"UPDATE ctl_agent_event SET state='acked', acked_at=? "
        f"WHERE msg_id IN ({marks}) AND state='pending'", [now, *msg_ids])
    conn.commit()
    return cur.rowcount


def digest_msg_id(scan_ts: float) -> str:
    """The DECIDE digest's dedupe key: one digest per scan timestamp — a
    re-firing tick on the same watermark produces the same id, and the
    enqueue is a no-op for it (at-least-once without duplicate wakes)."""
    return f"fupdecide-{int(scan_ts)}"
