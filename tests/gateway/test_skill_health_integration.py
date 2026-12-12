"""Integration tests for skill-health loop: dispatcher → ticker scan → wake delivered.

These tests verify that the dispatcher's ctl_followup row actually FIRES (not just exists).
The previous tests only checked existence; these check behavior.
"""

import os
import sqlite3
import tempfile
import time

import pytest

from controller import agent_events, followups
from gateway.skill_health_dispatcher import dispatch_skill_health_review


@pytest.fixture
def test_dbs():
    """Temp state.db + selection_evaluation.db with canonical schema."""
    tmpdir = tempfile.mkdtemp()
    state_db = os.path.join(tmpdir, "state.db")
    selection_db = os.path.join(tmpdir, "selection_evaluation.db")

    # State schema: canonical DDL from hermes_state_common (ctl_task, ctl_followup, ctl_agent_event)
    conn = sqlite3.connect(state_db)
    from hermes_state_common import SCHEMA_SQL
    conn.executescript(SCHEMA_SQL)
    conn.close()

    # Selection schema (full live schema)
    conn = sqlite3.connect(selection_db)
    conn.execute("""CREATE TABLE selection_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT, session_id TEXT, query TEXT, context TEXT, selected_skill TEXT,
        selection_strategy TEXT, selection_confidence REAL, alternatives TEXT,
        result_status TEXT, result_quality REAL, execution_time REAL, error_message TEXT, created_at TEXT
    )""")
    conn.commit()
    conn.close()

    return state_db, selection_db


def test_dispatcher_creates_firing_followup(test_dbs):
    """Dispatcher → ctl_followup → followups.scan fires immediately (rrule carrier)."""
    state_db, selection_db = test_dbs

    # Seed 30% success (below floor)
    conn = sqlite3.connect(selection_db)
    for status in ["success"] * 3 + ["error"] * 7:
        conn.execute(
            "INSERT INTO selection_log (timestamp, selected_skill, result_status, result_quality, execution_time, created_at) VALUES (?,?,?,?,?,?)",
            (time.strftime("%Y-%m-%dT%H:%M:%S"), "broken_skill", status, 1.0 if status == "success" else 0.0, 1.0, time.strftime("%Y-%m-%dT%H:%M:%S")),
        )
    conn.commit()
    conn.close()

    # Dispatch
    result = dispatch_skill_health_review(state_db, selection_db)
    assert result["flagged_skills"] == ["broken_skill"]
    assert result["followup_id"] is not None

    # Scan immediately (rrule carrier should fire NOW, not after 24h)
    conn = sqlite3.connect(state_db)
    conn.row_factory = sqlite3.Row

    wake_texts = []

    def fake_deliver(receipt):
        wake_texts.append(receipt["text"])
        return True

    fired = followups.scan(conn, lambda r: None, now=time.time(), beat_s=1.0, agent_deliver=fake_deliver)

    # Assertions: the row FIRED (not just exists)
    assert len(fired) == 1, f"Expected 1 fired, got {len(fired)}"
    assert len(wake_texts) == 1, f"Expected 1 wake, got {len(wake_texts)}"
    assert "broken_skill" in wake_texts[0], "Wake text missing skill name"

    # Check: state='pending' (rrule re-plated), retries reset
    row = conn.execute("SELECT state, retries, due_at FROM ctl_followup").fetchone()
    assert row["state"] == "pending", "rrule row should re-plate to pending"
    assert row["retries"] == 0, "rrule row should reset retries"

    conn.close()


def test_dispatcher_rrule_not_period_s(test_dbs):
    """Carrier is rrule, not period_s (period_s=86400 made first fire after 24h)."""
    state_db, selection_db = test_dbs

    # Seed failing skill
    conn = sqlite3.connect(selection_db)
    for _ in range(10):
        conn.execute(
            "INSERT INTO selection_log (timestamp, selected_skill, result_status, result_quality, execution_time, created_at) VALUES (?,?,?,?,?,?)",
            (time.strftime("%Y-%m-%dT%H:%M:%S"), "broken_skill", "error", 0.0, 1.0, time.strftime("%Y-%m-%dT%H:%M:%S")),
        )
    conn.commit()
    conn.close()

    # Dispatch
    dispatch_skill_health_review(state_db, selection_db)

    # Check: carrier is rrule (not period_s)
    conn = sqlite3.connect(state_db)
    conn.row_factory = sqlite3.Row  # ← add this
    row = conn.execute("SELECT rrule, period_s FROM ctl_followup").fetchone()
    conn.close()

    assert row["rrule"] == "FREQ=DAILY", f"Expected rrule='FREQ=DAILY', got {row['rrule']}"
    assert row["period_s"] is None, f"Expected period_s=None, got {row['period_s']}"


if __name__ == "__main__":
    pytest.main([__file__, "-xvs"])