"""Tests for skill_health_aggregator: selection_log → failure_patterns."""

import sqlite3
import pytest
from datetime import datetime
from gateway.skill_health_aggregator import SkillHealthAggregator, SUCCESS_RATE_FLOOR


@pytest.fixture
def aggregator(tmp_path):
    """Fresh aggregator on a temp DB."""
    db_path = str(tmp_path / "selection_evaluation.db")
    return SkillHealthAggregator(db_path), db_path


def _seed_selection_log(db_path: str, rows: list[dict]):
    """Seed selection_log with test data."""
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS selection_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            selected_skill TEXT,
            result_status TEXT,
            result_quality REAL,
            execution_time REAL,
            error_message TEXT,
            created_at TEXT
        )
    """)
    for row in rows:
        conn.execute("""
            INSERT INTO selection_log (session_id, selected_skill, result_status, 
                                      result_quality, execution_time, error_message, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            row.get("session_id", "test-session"),
            row["skill"],
            row["status"],
            row.get("quality", 1.0),
            row.get("time", 1.0),
            row.get("error", None),
            row.get("timestamp", datetime.utcnow().isoformat()),
        ))
    conn.commit()
    conn.close()


def test_no_flagging_below_min_samples(aggregator):
    """Skills with < 5 selections are not flagged."""
    agg, db_path = aggregator
    _seed_selection_log(db_path, [
        {"skill": "skill_a", "status": "error"},
        {"skill": "skill_a", "status": "error"},
        {"skill": "skill_a", "status": "error"},  # only 3 samples
    ])
    flagged = agg.aggregate(min_samples=5)
    assert len(flagged) == 0


def test_flags_skill_below_success_floor(aggregator):
    """Skill with success_rate < 50% is flagged."""
    agg, db_path = aggregator
    _seed_selection_log(db_path, [
        {"skill": "skill_x", "status": "success", "quality": 1.0},
        {"skill": "skill_x", "status": "success", "quality": 1.0},
        {"skill": "skill_x", "status": "error", "quality": 0.0, "error": "boom"},
        {"skill": "skill_x", "status": "error", "quality": 0.0, "error": "boom"},
        {"skill": "skill_x", "status": "timeout", "quality": 0.0},  # 2/5 = 40% success
    ])
    flagged = agg.aggregate(success_rate_floor=0.5)
    assert len(flagged) == 1
    assert flagged[0]["skill_name"] == "skill_x"
    assert flagged[0]["success_rate"] == 0.4  # 2/5


def test_flags_skill_high_timeout_rate(aggregator):
    """Skill with timeout_rate > 30% is flagged."""
    agg, db_path = aggregator
    _seed_selection_log(db_path, [
        {"skill": "skill_y", "status": "timeout"},
        {"skill": "skill_y", "status": "timeout"},
        {"skill": "skill_y", "status": "timeout"},
        {"skill": "skill_y", "status": "success"},
        {"skill": "skill_y", "status": "success"},  # 3/5 = 60% timeout
    ])
    flagged = agg.aggregate(timeout_rate_ceiling=0.3)
    assert len(flagged) == 1
    assert flagged[0]["skill_name"] == "skill_y"
    assert flagged[0]["timeout_rate"] == 0.6


def test_does_not_flag_healthy_skill(aggregator):
    """Skill with success_rate ≥ 50% and timeout_rate ≤ 30% is not flagged."""
    agg, db_path = aggregator
    _seed_selection_log(db_path, [
        {"skill": "skill_z", "status": "success"},
        {"skill": "skill_z", "status": "success"},
        {"skill": "skill_z", "status": "success"},
        {"skill": "skill_z", "status": "error"},
        {"skill": "skill_z", "status": "success"},  # 4/5 = 80% success
    ])
    flagged = agg.aggregate(success_rate_floor=0.5)
    assert len(flagged) == 0


def test_idempotency_cursor(aggregator):
    """Windowed recompute: same data → same flagged list (idempotent on content)."""
    agg, db_path = aggregator
    _seed_selection_log(db_path, [
        {"skill": "skill_c", "status": "error"},
        {"skill": "skill_c", "status": "error"},
        {"skill": "skill_c", "status": "error"},
        {"skill": "skill_c", "status": "error"},
        {"skill": "skill_c", "status": "error"},  # 100% error
    ])
    first_run = agg.aggregate(success_rate_floor=0.5)
    assert len(first_run) == 1
    
    second_run = agg.aggregate(success_rate_floor=0.5)  # no new rows, window recompute
    # Windowed recompute returns SAME flagged skills (data unchanged)
    assert len(second_run) == 1
    assert second_run[0]["skill_name"] == "skill_c"
    # But frequency incremented (we ran aggregate twice on same data)
    conn = sqlite3.connect(db_path)
    freq = conn.execute("SELECT frequency FROM failure_patterns WHERE description LIKE '%skill_c%'").fetchone()[0]
    conn.close()
    assert freq >= 2  # incremented on second run


def test_aggregation_accumulates_metrics(aggregator):
    """Multiple runs accumulate metrics correctly."""
    agg, db_path = aggregator
    # First batch: 5 rows, 40% success
    _seed_selection_log(db_path, [
        {"skill": "skill_d", "status": "success"},
        {"skill": "skill_d", "status": "success"},
        {"skill": "skill_d", "status": "error"},
        {"skill": "skill_d", "status": "error"},
        {"skill": "skill_d", "status": "error"},
    ])
    first = agg.aggregate(success_rate_floor=0.5)
    assert len(first) == 1
    assert first[0]["success_rate"] == 0.4

    # Second batch: 5 more rows, 80% success (cumulative: 6/10 = 60%)
    conn = sqlite3.connect(db_path)
    for status in ["success", "success", "success", "success", "error"]:
        conn.execute("""
            INSERT INTO selection_log (session_id, selected_skill, result_status, 
                                      result_quality, execution_time, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, ("test", "skill_d", status, 1.0 if status == "success" else 0.0, 1.0, datetime.utcnow().isoformat()))
    conn.commit()
    conn.close()

    second = agg.aggregate(success_rate_floor=0.5)
    # Windowed recompute: cumulative 6/10 = 60% ≥ 50% → NOT flagged (below threshold)
    assert len(second) == 0  # 6/10 = 60% success, above floor
    # failure_patterns description updated to cumulative metrics
    conn = sqlite3.connect(db_path)
    row = conn.execute("SELECT description, frequency FROM failure_patterns WHERE description LIKE '%skill_d%'").fetchone()
    conn.close()
    # Cumulative: 6/10 = 60% success, n=10
    assert row is not None
    assert "success_rate=0.60" in row[0]  # cumulative over window
    assert row[1] >= 2  # frequency incremented (first + second run)


def test_gap_registry_written(aggregator):
    """Flagged skills are written to skill_gap_registry."""
    agg, db_path = aggregator
    _seed_selection_log(db_path, [
        {"skill": "skill_e", "status": "error"},
        {"skill": "skill_e", "status": "error"},
        {"skill": "skill_e", "status": "error"},
        {"skill": "skill_e", "status": "error"},
        {"skill": "skill_e", "status": "error"},  # 0% success
    ])
    agg.aggregate(success_rate_floor=0.5)

    # Read from gap registry (new schema: confidence, description)
    flagged = agg.get_flagged_skills()
    assert len(flagged) == 1
    assert "skill_e" in flagged[0]["description"]
    assert flagged[0]["gap_type"] == "frequent_failure"
    assert flagged[0]["confidence"] == 1.0  # 1.0 - 0.0 success_rate


def test_resolve_skill(aggregator):
    """Resolving a skill marks it in both tables."""
    agg, db_path = aggregator
    _seed_selection_log(db_path, [
        {"skill": "skill_f", "status": "error"},
        {"skill": "skill_f", "status": "error"},
        {"skill": "skill_f", "status": "error"},
        {"skill": "skill_f", "status": "error"},
        {"skill": "skill_f", "status": "error"},
    ])
    agg.aggregate(success_rate_floor=0.5)

    # Initially flagged
    flagged = agg.get_flagged_skills()
    assert len(flagged) == 1

    # Resolve
    agg.resolve_skill("skill_f")

    # No longer in gap registry
    flagged_after = agg.get_flagged_skills()
    assert len(flagged_after) == 0