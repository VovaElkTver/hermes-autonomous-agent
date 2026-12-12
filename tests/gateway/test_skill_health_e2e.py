"""E2E integration test: dispatcher → ticker scan → ctl_agent_event → curator pass → ledger.

This test verifies the FULL skill-health feedback loop end-to-end:
1. Seed selection_log with failing skill
2. Run dispatcher → creates ctl_followup
3. Simulate ticker scan (advance clock past period_s) → ctl_agent_event + sink call
4. Run curator pass → reads ctl_agent_event, calls LLM (mocked), writes ledger
5. Verify: ledger has proposal

Run: .venv/bin/python tests/gateway/test_skill_health_e2e.py
"""

import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent.parent.parent))


def test_skill_health_e2e():
    """Full loop: selection_log → dispatcher → ctl_followup → ticker → ctl_agent_event → curator → ledger."""
    
    # Temp dir
    tmpdir = tempfile.mkdtemp()
    state_db = os.path.join(tmpdir, "state.db")
    selection_db = os.path.join(tmpdir, "selection_evaluation.db")
    
    # Schema
    from controller import followups, agent_events
    
    conn = sqlite3.connect(state_db)
    followups.ensure_schema(conn)
    agent_events.ensure_schema(conn)
    conn.close()
    
    # Seed selection_log (10 rows, 30% success)
    conn = sqlite3.connect(selection_db)
    conn.execute("""CREATE TABLE selection_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT, session_id TEXT, query TEXT, context TEXT, selected_skill TEXT,
        selection_strategy TEXT, selection_confidence REAL, alternatives TEXT,
        result_status TEXT, result_quality REAL, execution_time REAL, error_message TEXT, created_at TEXT
    )""")
    for status in ["success"] * 3 + ["error"] * 7:
        conn.execute(
            "INSERT INTO selection_log (timestamp, query, selected_skill, result_status, result_quality, execution_time, created_at) VALUES (?,?,?,?,?,?,?)",
            (time.strftime("%Y-%m-%dT%H:%M:%S"), "test query", "broken_skill", status, 1.0 if status == "success" else 0.0, 1.0, time.strftime("%Y-%m-%dT%H:%M:%S")),
        )
    conn.commit()
    conn.close()
    
    # Step 1: dispatcher
    from gateway.skill_health_dispatcher import dispatch_skill_health_review
    
    result = dispatch_skill_health_review(state_db, selection_db)
    print(f"1. dispatcher: flagged={result['flagged_skills']}, followup={result['followup_id']}")
    
    assert result["flagged_skills"] == ["broken_skill"]
    assert result["followup_id"] is not None
    
    # Step 2: ticker scan (set created_at old)
    conn = sqlite3.connect(state_db)
    conn.row_factory = sqlite3.Row
    conn.execute("UPDATE ctl_followup SET created_at = ?", (time.time() - 90000,))
    conn.commit()
    
    sink_called = []
    
    def fake_sink(text):
        sink_called.append(text)
        print(f"2. sink called: {text[:100]}")
    
    def agent_deliver(receipt):
        from controller import agent_events as ae
        
        conn2 = sqlite3.connect(state_db)
        ae.enqueue(conn2, kind=ae.FOLLOWUP_WAKE_KIND, payload={"text": receipt["text"]})
        conn2.commit()
        conn2.close()
        return True
    
    fired = followups.scan(conn, lambda r: None, now=time.time(), beat_s=1.0, agent_deliver=agent_deliver)
    conn.close()
    
    print(f"3. ticker scan: fired={fired}")
    
    assert len(fired) == 1
    
    # Step 3: check ctl_agent_event
    conn = sqlite3.connect(state_db)
    events = conn.execute("SELECT msg_id, kind, state FROM ctl_agent_event").fetchall()
    print(f"4. ctl_agent_event: {len(events)} events")
    for ev in events:
        print(f"   {ev[0]}: kind={ev[1]}, state={ev[2]}")
    conn.close()
    
    assert len(events) == 1
    assert events[0][1] == "followup-wake"
    
    # Step 4: curator pass (mock LLM)
    mock_response = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "problem": "Skill broken_skill has 70% error rate",
                            "analysis": "The skill fails consistently with errors. Likely needs review or disabling.",
                            "proposed_fix": "Disable skill or review implementation",
                            "confidence": 0.85,
                        }
                    )
                }
            }
        ]
    }
    
    mock_resp_obj = Mock()
    mock_resp_obj.status_code = 200
    mock_resp_obj.json.return_value = mock_response
    mock_resp_obj.raise_for_status.return_value = None
    
    # Patch _get_ledger_path to use tmpdir
    ledger_path = Path(tmpdir) / "skills" / ".curator_ledger.jsonl"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    
    with patch("requests.post", return_value=mock_resp_obj):
        with patch("gateway.curator_llm_pass._get_ledger_path", return_value=ledger_path):
            from gateway.curator_llm_pass import run_curator_pass
            
            processed = run_curator_pass(state_db, selection_db)
    
    print(f"5. curator pass: processed={processed}")
    
    assert processed == 1
    
    # Step 5: check ledger
    assert ledger_path.exists()
    lines = ledger_path.read_text().strip().split("\n")
    print(f"6. ledger: {len(lines)} proposals")
    for line in lines[-3:]:  # last 3
        entry = json.loads(line)
        print(f"   {entry['skill']}: confidence={entry['confidence']}")
    
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["skill"] == "broken_skill"
    assert entry["confidence"] == 0.85
    assert "problem" in entry
    assert "analysis" in entry
    assert "proposed_fix" in entry
    
    print("\n✅ E2E TEST PASSED")
    print("   Full loop verified: selection_log → dispatcher → ctl_followup → ticker → ctl_agent_event → curator → ledger")


if __name__ == "__main__":
    test_skill_health_e2e()