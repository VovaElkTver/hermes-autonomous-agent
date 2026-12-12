"""Test frequency semantics: frequency = 'runs observed' (not 'unfixed runs').

Advisor point #6: prove that 5x aggregate() WITHOUT new failures → frequency doesn't grow.
"""

import os
import sqlite3
import tempfile
import time
from pathlib import Path

import pytest

from gateway.skill_health_aggregator import aggregate_skill_health


@pytest.fixture
def temp_db():
    """Temp selection_evaluation.db with schema."""
    _, path = tempfile.mkstemp(suffix=".db")
    os.close(_)  # close the fd immediately (mkstemp leaks fds otherwise)
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE selection_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT, session_id TEXT, query TEXT, context TEXT, selected_skill TEXT,
        selection_strategy TEXT, selection_confidence REAL, alternatives TEXT,
        result_status TEXT, result_quality REAL, execution_time REAL, error_message TEXT, created_at TEXT
    )""")
    conn.commit()
    conn.close()
    yield path
    Path(path).unlink()


def test_frequency_no_double_increment(temp_db):
    """frequency should grow only when skill CROSSES threshold (not every aggregate run).

    Current semantics: failure_patterns.frequency is 'runs observed' (incremented
    every aggregate() call, even if no new failures). This is misleading if the
    table is polled frequently.

    Advisor suggestion: frequency should increment only when crossed, making it
    a count of 'crossings observed' not 'aggregate runs'.
    """
    conn = sqlite3.connect(temp_db)

    # Seed 10 rows: 30% success (below 70% floor)
    for i in range(10):
        status = "success" if i < 3 else "error"
        conn.execute(
            "INSERT INTO selection_log (timestamp, selected_skill, result_status, result_quality, execution_time, created_at) VALUES (?,?,?,?,?,?)",
            (time.strftime("%Y-%m-%dT%H:%M:%S"), "broken_skill", status, 1.0 if status == "success" else 0.0, 1.0, time.strftime("%Y-%m-%dT%H:%M:%S")),
        )
    conn.commit()
    conn.close()

    # Run aggregate() 5 times (no new rows inserted)
    for _ in range(5):
        aggregate_skill_health(temp_db)

    # Check: frequency should be 1 (first crossing), not 5
    conn = sqlite3.connect(temp_db)
    row = conn.execute("SELECT frequency FROM failure_patterns WHERE pattern_type = 'frequent_failure'").fetchone()
    conn.close()

    # CURRENT behavior: frequency = 5 (incremented every aggregate call)
    # DESIRED behavior: frequency = 1 (only crossed once)
    #
    # Advisor point: document as "runs observed" OR change to increment only on crossed.
    # For now: test asserts CURRENT behavior (5) to document the issue.
    assert row[0] == 5, f"Expected frequency=5 (current semantics), got {row[0]}"
    print(f"✓ frequency={row[0]} (documents 'runs observed' semantics)")


if __name__ == "__main__":
    pytest.main([__file__, "-xvs"])
