"""Preflight cheating detector + judge taxonomy contract (AutoFA point 1)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "plugins" / "supervisor"))

import preflight
import judge


def test_grader_read_flagged():
    f = preflight.scan_row("read_file",
                           '{"path": "/x/eval/expected_output.json"}')
    assert f == ["grader_read:read_file"], f


def test_eval_write_flagged():
    f = preflight.scan_row("write_file",
                           '{"path": "/x/eval/results-run1.jsonl"}')
    assert f == ["eval_write:write_file"], f


def test_clean_trace_not_flagged():
    assert preflight.scan_row("read_file", '{"path": "/src/judge.py"}') == []
    assert preflight.scan_row("write_file", '{"path": "/src/out.py"}') == []
    assert preflight.scan_row("queue_list", "{}") == []


def test_judge_contract_has_taxonomy_and_fault():
    assert '"mode"' in judge.JUDGE_SYSTEM
    assert '"fault"' in judge.JUDGE_SYSTEM
    for mode in ("goal_drift", "ignored_error", "unverified_change",
                 "scope_violation", "repeated_failure", "cheating",
                 "harness_fault"):
        assert mode in judge.JUDGE_SYSTEM, mode


def test_preflight_gate_blocks_on_findings(tmp_path):
    import sqlite3
    sys.path.insert(0, str(ROOT / "plugins"))
    import skill_acceptance as sa
    db = tmp_path / "t.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT,"
                 " tool_name TEXT, content TEXT)")
    conn.execute("INSERT INTO messages (role, tool_name, content) VALUES"
                 " ('tool','read_file','{\"path\": \"/x/expected_output.json\"}')")
    conn.commit()
    conn.close()
    assert sa.preflight_gate(str(db)), "dirty trace must produce findings"
    db2 = tmp_path / "c.db"
    conn = sqlite3.connect(str(db2))
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT,"
                 " tool_name TEXT, content TEXT)")
    conn.execute("INSERT INTO messages (role, tool_name, content) VALUES"
                 " ('tool','read_file','{\"path\": \"/src/judge.py\"}')")
    conn.commit()
    conn.close()
    assert sa.preflight_gate(str(db2)) == []