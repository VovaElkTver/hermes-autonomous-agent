"""Test bounded retry for transient LLM errors in curator pass.

Verifies:
- retry_count increments on exception
- Event acked after N=3 failures
- No infinite reprocessing
"""

import json
import sqlite3
import time
from unittest.mock import Mock, patch

import pytest


def test_bounded_retry_transient_failure(tmp_path):
    """Transient LLM failure → retry_count increments, event stays pending."""
    # Create test DB with ctl_agent_event schema
    state_db = tmp_path / "state.db"
    conn = sqlite3.connect(state_db)
    conn.execute("""CREATE TABLE ctl_agent_event (
        msg_id TEXT PRIMARY KEY, kind TEXT, payload TEXT,
        state TEXT DEFAULT 'pending', created_at REAL
    )""")
    
    # Seed one pending event
    payload = json.dumps({"text": "SKILL HEALTH REVIEW\n- broken_skill: error_rate=1.0"})
    conn.execute(
        "INSERT INTO ctl_agent_event (msg_id, kind, payload, state, created_at) VALUES (?, ?, ?, ?, ?)",
        ("agtev-test-1", "followup-wake", payload, "pending", time.time())
    )
    conn.commit()
    conn.close()
    
    # Mock _call_llm_curator to raise transient error
    with patch("gateway.curator_llm_pass._call_llm_curator") as mock_llm:
        mock_llm.side_effect = Exception("LLM timeout (transient)")
        
        # Import here to use patched mock
        from gateway.curator_llm_pass import run_curator_pass
        
        selection_db = tmp_path / "selection.db"
        conn = sqlite3.connect(selection_db)
        conn.execute("""CREATE TABLE selection_log (
            id INTEGER PRIMARY KEY, timestamp TEXT, query TEXT,
            selected_skill TEXT, result_status TEXT
        )""")
        conn.commit()
        conn.close()
        
        # First call → should retry (not ack)
        run_curator_pass(str(state_db), str(selection_db))
        
        # Check payload has retry_count=1
        conn = sqlite3.connect(state_db)
        row = conn.execute("SELECT payload, state FROM ctl_agent_event WHERE msg_id='agtev-test-1'").fetchone()
        conn.close()
        
        payload_dict = json.loads(row[0])
        assert payload_dict["retry_count"] == 1
        assert row[1] == "pending"  # Not acked yet


def test_bounded_retry_permanent_failure(tmp_path):
    """Permanent failure (3 retries) → event acked."""
    state_db = tmp_path / "state.db"
    conn = sqlite3.connect(state_db)
    conn.execute("""CREATE TABLE ctl_agent_event (
        msg_id TEXT PRIMARY KEY, kind TEXT, payload TEXT,
        state TEXT DEFAULT 'pending', created_at REAL
    )""")
    
    # Seed event with retry_count=2 (next failure will ack)
    payload = json.dumps({"text": "SKILL HEALTH REVIEW\n- broken_skill: error_rate=1.0", "retry_count": 2})
    conn.execute(
        "INSERT INTO ctl_agent_event (msg_id, kind, payload, state, created_at) VALUES (?, ?, ?, ?, ?)",
        ("agtev-test-2", "followup-wake", payload, "pending", time.time())
    )
    conn.commit()
    conn.close()
    
    # Mock _call_llm_curator to fail again
    with patch("gateway.curator_llm_pass._call_llm_curator") as mock_llm:
        mock_llm.side_effect = Exception("LLM timeout (permanent)")
        
        from gateway.curator_llm_pass import run_curator_pass
        
        selection_db = tmp_path / "selection.db"
        conn = sqlite3.connect(selection_db)
        conn.execute("""CREATE TABLE selection_log (
            id INTEGER PRIMARY KEY, timestamp TEXT, query TEXT,
            selected_skill TEXT, result_status TEXT
        )""")
        conn.commit()
        conn.close()
        
        run_curator_pass(str(state_db), str(selection_db))
        
        # Check event is acked
        conn = sqlite3.connect(state_db)
        row = conn.execute("SELECT state FROM ctl_agent_event WHERE msg_id='agtev-test-2'").fetchone()
        conn.close()
        
        assert row[0] == "acked"


if __name__ == "__main__":
    pytest.main([__file__, "-xvs"])