"""Tests for skill_health_dispatcher: aggregator → ctl_followup (Layer B).

Covers:
- Scope-task creation (idempotent)
- Followup creation (kind=review, scope_task points to ctl_task)
- Idempotency (pending followup for same scope → no duplicate)
"""

import sqlite3
import pytest
from unittest.mock import patch
from controller import followups
from gateway.skill_health_dispatcher import dispatch_skill_health_review, SKILL_HEALTH_SCOPE


@pytest.fixture
def state_db(tmp_path):
    """Fresh state.db with ctl_task + ctl_followup schema."""
    db_path = str(tmp_path / "state.db")
    conn = sqlite3.connect(db_path)
    
    # ctl_task (minimal schema for scope-task)
    conn.execute("""
        CREATE TABLE ctl_task (
            task_id TEXT PRIMARY KEY,
            owner TEXT,
            project_id TEXT,
            workdir TEXT,
            goal TEXT,
            state TEXT,
            contract_version INTEGER,
            kanban_ref TEXT,
            created_at REAL,
            updated_at REAL
        )
    """)
    conn.execute("""
        CREATE TABLE ctl_contract_revision (
            task_id TEXT,
            version INTEGER,
            change_class TEXT,
            fields TEXT,
            supersedes TEXT,
            agreed_at TEXT
        )
    """)
    
    # ctl_followup (controller/followups.py schema — full)
    conn.execute("""
        CREATE TABLE ctl_followup (
            followup_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            scope_task TEXT NOT NULL,
            scope_project TEXT,
            due_at REAL,
            period_s INTEGER,
            rrule TEXT,
            text TEXT NOT NULL,
            recipient TEXT,
            repeat_beats INTEGER,
            max_repeats INTEGER,
            steps_json TEXT,
            check_cmd TEXT,
            created_by TEXT,
            provenance_json TEXT,
            created_at REAL,
            state TEXT DEFAULT 'pending',
            last_fired_at REAL,
            retries INTEGER DEFAULT 0,
            dispatch_ref TEXT,
            delivered_at REAL,
            acked_at REAL,
            last_error TEXT
        )
    """)
    
    conn.commit()
    conn.close()
    return db_path


def test_no_flagged_skills_no_followup(state_db):
    """When aggregator returns empty list, no followup is created."""
    with patch("gateway.skill_health_dispatcher.aggregate_skill_health", return_value=[]):
        result = dispatch_skill_health_review(state_db)
    
    assert result["flagged_skills"] == []
    assert result["followup_id"] is None
    
    # Verify no rows in ctl_followup
    conn = sqlite3.connect(state_db)
    count = conn.execute("SELECT COUNT(*) FROM ctl_followup").fetchone()[0]
    conn.close()
    assert count == 0


def test_flagged_skill_creates_followup(state_db):
    """When aggregator flags a skill, a review followup is created."""
    flagged = [
        {"skill_name": "terminal", "success_rate": 0.3, "timeout_rate": 0.1, "total": 10},
    ]
    
    with patch("gateway.skill_health_dispatcher.aggregate_skill_health", return_value=flagged):
        result = dispatch_skill_health_review(state_db)
    
    assert result["flagged_skills"] == ["terminal"]
    assert result["followup_id"] is not None
    
    # Verify followup in ctl_followup
    conn = sqlite3.connect(state_db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT followup_id, kind, scope_task, text FROM ctl_followup").fetchall()
    conn.close()
    
    assert len(rows) == 1
    assert rows[0]["kind"] == "review"
    assert "terminal" in rows[0]["text"]
    assert rows[0]["scope_task"] is not None  # task_id of the scope-task


def test_scope_task_created_idempotent(state_db):
    """Scope-task created once, reused on second dispatch."""
    flagged = [
        {"skill_name": "web_search", "success_rate": 0.4, "timeout_rate": 0.0, "total": 5},
    ]
    
    with patch("gateway.skill_health_dispatcher.aggregate_skill_health", return_value=flagged):
        # First call creates scope-task + followup
        result1 = dispatch_skill_health_review(state_db)
        
        # Second call reuses scope-task, no new followup (pending already exists)
        result2 = dispatch_skill_health_review(state_db)
    
    # Same followup (idempotent)
    assert result1["followup_id"] == result2["followup_id"]
    assert result1["flagged_skills"] == result2["flagged_skills"]
    
    # Verify only one scope-task
    conn = sqlite3.connect(state_db)
    task_count = conn.execute(
        "SELECT COUNT(*) FROM ctl_task WHERE goal = ?",
        (SKILL_HEALTH_SCOPE,)
    ).fetchone()[0]
    conn.close()
    assert task_count == 1


def test_multiple_flagged_skills_single_followup(state_db):
    """Multiple flagged skills produce one followup with all skills listed."""
    flagged = [
        {"skill_name": "terminal", "success_rate": 0.3, "timeout_rate": 0.2, "total": 10},
        {"skill_name": "read_file", "success_rate": 0.4, "timeout_rate": 0.0, "total": 5},
        {"skill_name": "web_search", "success_rate": 0.2, "timeout_rate": 0.5, "total": 8},
    ]
    
    with patch("gateway.skill_health_dispatcher.aggregate_skill_health", return_value=flagged):
        result = dispatch_skill_health_review(state_db)
    
    assert len(result["flagged_skills"]) == 3
    assert "terminal" in result["flagged_skills"]
    assert "read_file" in result["flagged_skills"]
    assert "web_search" in result["flagged_skills"]
    
    # Verify followup text lists all three
    conn = sqlite3.connect(state_db)
    row = conn.execute("SELECT text FROM ctl_followup").fetchone()
    conn.close()
    
    assert "terminal" in row[0]
    assert "read_file" in row[0]
    assert "web_search" in row[0]


def test_followup_text_contains_summary(state_db):
    """Followup text includes summary lines with metrics."""
    flagged = [
        {"skill_name": "terminal", "success_rate": 0.25, "timeout_rate": 0.15, "total": 20},
    ]
    
    with patch("gateway.skill_health_dispatcher.aggregate_skill_health", return_value=flagged):
        dispatch_skill_health_review(state_db)
    
    conn = sqlite3.connect(state_db)
    row = conn.execute("SELECT text FROM ctl_followup").fetchone()
    conn.close()
    
    # Text contains metrics
    assert "success_rate=0.25" in row[0]
    assert "timeout_rate=0.15" in row[0]
    assert "n=20" in row[0]