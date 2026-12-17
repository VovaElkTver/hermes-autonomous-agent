"""Sensorium-lite: dimensions + breach rule on synthetic state; recompute gate."""
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from controller import sensorium


def _conn(tmp_path, approvals=(), messages=()):
    db = tmp_path / "s.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT,"
                 " content TEXT, timestamp REAL)")
    conn.execute("CREATE TABLE pending_approvals (approval_id TEXT PRIMARY KEY,"
                 " state TEXT, created_at REAL)")
    now = time.time()
    for i, (role, content, dt) in enumerate(messages):
        conn.execute("INSERT INTO messages (role, content, timestamp) VALUES (?,?,?)",
                     (role, content, now + dt))
    for i, (state, dt) in enumerate(approvals):
        conn.execute("INSERT INTO pending_approvals (approval_id, state, created_at)"
                     " VALUES (?,?,?)", (f"a{i}", state, now + dt))
    conn.commit()
    return conn


def test_clean_state_no_breach(tmp_path):
    conn = _conn(tmp_path, approvals=[("pending", -10.0)],
                 messages=[("tool", '{"ok": true}', -5.0)])
    m = sensorium.compute(conn)
    assert m["breach"] == []
    assert m["approval_pressure"] == 1 and m["stale_approvals"] == 0


def test_stale_approval_breaches(tmp_path):
    conn = _conn(tmp_path, approvals=[("pending", -7200.0)])
    m = sensorium.compute(conn)
    assert "stale_approvals" in m["breach"]


def test_error_share_breaches(tmp_path):
    conn = _conn(tmp_path, messages=[("tool", '{"error": "x"}', -1.0)] * 8
                 + [("user", "hi", -2.0)])
    m = sensorium.compute(conn)
    assert "error_share" in m["breach"] or "error_rate" in m["breach"]


def test_recompute_gate(tmp_path):
    sys.path.insert(0, str(ROOT / "hermes-internals-mcp" / "eval"))
    import importlib
    rec = importlib.import_module("recompute")
    p = tmp_path / "r.jsonl"
    p.write_text(json.dumps({"choice_ok": True, "fields_ok": True}) + "\n"
                 + json.dumps({"choice_ok": False, "fields_ok": False}) + "\n")
    got = rec.recompute(str(p))
    assert got == {"n": 2, "choice_ok": 1, "fields_ok": 1}