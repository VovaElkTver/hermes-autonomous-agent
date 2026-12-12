"""E2E test for skill-health periodic handler (curator_pass).

Tests the new architecture (12.12.2026):
- curator_pass() registered as Periodic event (hourly)
- Gate: skill_health.curator.enabled (default false)
- State-file gate: ~/.hermes/events/curator_pass.state (3600s)

This test verifies:
1. Handler registration (register_skill_health_handlers)
2. Gate check (_get_curator_gate_enabled)
3. State-file interval logic
4. Integration with run_curator_pass
"""

import json
import sqlite3
import time
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from hermes_events.dispatcher_handlers import curator_pass, register_skill_health_handlers


class MockRegistry:
    """Mock hermes_events Registry for testing."""
    
    def __init__(self):
        self._events = {}
    
    def get(self, event_id):
        return self._events.get(event_id)
    
    def register(self, **kwargs):
        self._events[kwargs["id"]] = Mock(**kwargs)


@pytest.fixture
def temp_home(tmp_path):
    """Temp HERMES_HOME with events dir."""
    home = tmp_path / ".hermes"
    home.mkdir()
    (home / "events").mkdir()
    (home / "cache").mkdir()
    
    # Create selection_evaluation.db
    selection_db = home / "cache" / "selection_evaluation.db"
    conn = sqlite3.connect(selection_db)
    conn.execute("""CREATE TABLE selection_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT, query TEXT, selected_skill TEXT,
        result_status TEXT, result_quality REAL, execution_time REAL,
        error_message TEXT, created_at TEXT
    )""")
    # Seed one failure
    conn.execute("""INSERT INTO selection_log 
        (timestamp, query, selected_skill, result_status, result_quality, execution_time, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (time.strftime("%Y-%m-%dT%H:%M:%S"), "test", "broken_skill", "error", 0.0, 1.0,
         time.strftime("%Y-%m-%dT%H:%M:%S")))
    conn.commit()
    conn.close()
    
    # Create state.db with one followup-wake event
    state_db = home / "state.db"
    conn = sqlite3.connect(state_db)
    conn.execute("""CREATE TABLE ctl_agent_event (
        msg_id TEXT PRIMARY KEY, kind TEXT, payload TEXT,
        state TEXT DEFAULT 'pending', created_at REAL
    )""")
    payload = json.dumps({"text": "SKILL HEALTH REVIEW\n- broken_skill: error_rate=1.0"})
    conn.execute("INSERT INTO ctl_agent_event (msg_id, kind, payload, state, created_at) VALUES (?, ?, ?, ?, ?)",
                 ("agtev-test", "followup-wake", payload, "pending", time.time()))
    conn.commit()
    conn.close()
    
    return home


def test_curator_pass_handler_registered():
    """Handler registers both dispatch + curator events."""
    registry = MockRegistry()
    
    register_skill_health_handlers(registry)
    
    # Check dispatch registered
    dispatch = registry.get("skill_health_dispatch")
    assert dispatch is not None
    assert dispatch.period_s == 86400.0
    
    # Check curator registered
    curator = registry.get("skill_health_curator")
    assert curator is not None
    assert curator.period_s == 3600.0


def test_curator_pass_gate_disabled(temp_home):
    """Gate false → handler exits without calling LLM."""
    with patch("hermes_cli.config.load_config_readonly") as mock_config:
        mock_config.return_value = {"skill_health": {"curator": {"enabled": False}}}
        
        with patch("gateway.curator_llm_pass.run_curator_pass") as mock_run:
            curator_pass(time.time())
            
            # LLM should NOT be called
            mock_run.assert_not_called()


def test_curator_pass_interval_check(temp_home):
    """State-file interval (3600s) prevents repeated calls."""
    home = temp_home
    events_dir = home / "events"
    state_file = events_dir / "curator_pass.state"
    
    # Ensure events dir exists (fixture creates home, but not events subdir)
    events_dir.mkdir(parents=True, exist_ok=True)

    # Write state file with recent ts
    recent_ts = time.time() - 1800  # 30 min ago
    state_file.write_text(json.dumps({"ts": recent_ts}))

    with patch("hermes_cli.config.load_config_readonly") as mock_config:
        mock_config.return_value = {"skill_health": {"curator": {"enabled": True}}}
        
        # Patch get_hermes_home to return temp_home
        with patch("hermes_constants.get_hermes_home", return_value=home):
            with patch("gateway.curator_llm_pass.run_curator_pass") as mock_run:
                # Call with ts less than 3600s after state ts
                curator_pass(recent_ts + 1800)

                # Should NOT call (interval not elapsed)
                mock_run.assert_not_called()

                # Call with ts > 3600s after state ts
                curator_pass(recent_ts + 3601)

                # SHOULD call (interval elapsed)
                mock_run.assert_called_once()


if __name__ == "__main__":
    pytest.main([__file__, "-xvs"])