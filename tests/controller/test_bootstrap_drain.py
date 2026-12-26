"""bootstrap.drain: one digest for the whole backlog; ack only after delivery.

rtx5000 26.12 (Вл: «код после рестарта гейтвея не начинает/продолжает диалог»).
Offline smoke on a temp sqlite DB — no gateway, no network, no heavy imports
(model.connect pulls the yaml/aux chain; agent_events only needs sqlite3).
"""
import asyncio
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from controller import agent_events, bootstrap


def _conn(tmp_path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "state.db")
    conn.row_factory = sqlite3.Row  # same as model.connect()
    agent_events.ensure_schema(conn)
    return conn


def _seed(conn, n):
    for i in range(n):
        agent_events.enqueue(conn, kind=agent_events.FOLLOWUP_WAKE_KIND,
                             payload={"text": f"row-{i}"})


def test_digest_is_one_line_for_whole_backlog(tmp_path):
    conn = _conn(tmp_path)
    _seed(conn, 162)
    rows = agent_events.pending(conn)
    text = bootstrap.digest_text(rows)
    assert "\n" not in text
    assert "162" in text
    assert "row-0" in text          # heads included
    assert "…" in text              # tail truncation marker
    assert "MAY BE STALE" in text   # staleness marker (advisor risk#4)


def test_drain_acks_only_after_successful_delivery(tmp_path):
    conn = _conn(tmp_path)
    _seed(conn, 3)
    seen = []

    async def ok(text):
        seen.append(text)
        return True

    n = asyncio.run(bootstrap.drain(conn, ok))
    assert n == 3
    assert len(seen) == 1           # ONE wake, not three
    assert agent_events.pending(conn) == []


def test_failed_delivery_keeps_rows_pending(tmp_path):
    conn = _conn(tmp_path)
    _seed(conn, 2)

    async def refuse(text):
        return False

    assert asyncio.run(bootstrap.drain(conn, refuse)) == 0
    assert len(agent_events.pending(conn)) == 2


def test_raising_delivery_keeps_rows_pending(tmp_path):
    conn = _conn(tmp_path)
    _seed(conn, 1)

    async def boom(text):
        raise RuntimeError("adapter down")

    assert asyncio.run(bootstrap.drain(conn, boom)) == 0
    assert len(agent_events.pending(conn)) == 1


def test_empty_ledger_is_noop(tmp_path):
    conn = _conn(tmp_path)

    async def never(text):  # pragma: no cover - must not be called
        raise AssertionError("deliver called on empty ledger")

    assert asyncio.run(bootstrap.drain(conn, never)) == 0
