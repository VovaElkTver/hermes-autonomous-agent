"""Regression tests for the llmlog reasoning-capture module (agent/llmlog.py).

Contract: machine-only storage of filtered assistant reasoning in a separate
llmlog.db, default OFF, env-overridable, secrets redacted before write.
"""

import os
import sqlite3
import time

import pytest

from agent import llmlog


@pytest.fixture()
def temp_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_LLMLOG", raising=False)
    return tmp_path


def test_redact_masks_credentials():
    text = "use key sk-abcdefgh12345678 and api_key: hunter2 now"
    out = llmlog.redact(text)
    assert "sk-abcdefgh12345678" not in out
    assert "hunter2" not in out
    assert "[REDACTED]" in out


def test_redact_wide_coverage():
    text = (
        "sk-proj-abcdefghijklmnop1234 "
        "ghp_abcdefghijklmnopqrstuvwxyz12 "
        "github_pat_ABCDEFGHIJKLMNOPQRSTUVWX "
        "xoxb-1234567890-abcdef "
        "AKIAABCDEFGHIJKLMNOP "
        "AIza" + "z" * 35 + " "
        "hf_" + "a" * 36 + " "
        "Bearer abcdefghijklmnop12 "
        "bearer abcdefghijklmnop12"
    )
    out = llmlog.redact(text)
    leaked = [w for w in out.split() if w not in ("[REDACTED]",)]
    # every token that looks like a credential must be gone
    for frag in ("sk-proj-", "ghp_", "github_pat_", "xoxb-", "AKIA", "AIza", "hf_",
                 "Bearer abcdefghijklmnop12", "bearer abcdefghijklmnop12"):
        assert frag not in out, frag
    assert out.count("[REDACTED]") >= 8
    assert not leaked or all("[REDACTED]" in l or l == "[REDACTED]" for l in leaked)


def test_clamp_keeps_head_and_tail():
    body = "-" * 1000 + "MIDDLE" + "-" * 1000
    out = llmlog.clamp(body, max_chars=100)
    assert len(out) <= 100, f"clamp over cap: {len(out)}"
    assert out.startswith("---")
    assert out.endswith("---")
    assert "llmlog-clamp" in out
    # under budget -> unchanged
    assert llmlog.clamp("short", 100) == "short"


def test_capture_gate_disabled_by_default(temp_home):
    rid = llmlog.capture_turn("s1", reasoning_text="some thoughts")
    assert rid is None
    assert not os.path.exists(str(temp_home / "llmlog.db"))


def test_capture_explicit_enabled_writes_row(temp_home):
    rid = llmlog.capture_turn(
        "sess-9", model="glm", provider="glm-libert",
        reasoning_text="step one: sk-abcdefghijkl98765 done",
        enabled=True,
    )
    assert rid is not None
    conn = sqlite3.connect(str(temp_home / "llmlog.db"))
    row = conn.execute(
        "SELECT session_id, model, provider, reasoning FROM reasoning_turns WHERE id=?",
        (rid,),
    ).fetchone()
    conn.close()
    assert row[0] == "sess-9" and row[1] == "glm" and row[2] == "glm-libert"
    assert "sk-abcdefghijkl98765" not in row[3]
    assert "[REDACTED]" in row[3]


def test_v2_turns_row_and_linkage(temp_home):
    """v2 schema: every captured turn gets a `turns` row; reasoning FK-linked."""
    turn_id = llmlog.capture_turn(
        "sess-v2", model="glm", provider="glm-libert",
        reasoning_text="thoughts without secrets",
        enabled=True, outcome="ok", turn_exit_reason="end_turn", api_calls=3,
    )
    assert turn_id is not None
    conn = sqlite3.connect(str(temp_home / "llmlog.db"))
    trow = conn.execute("SELECT outcome, turn_exit_reason, api_calls, n_reasoning_chars,"
                        " reasoning_id FROM turns WHERE id=?", (turn_id,)).fetchone()
    (rid,) = conn.execute("SELECT id FROM reasoning_turns").fetchone()
    conn.close()
    assert trow[0] == "ok" and trow[1] == "end_turn" and trow[2] == 3
    assert trow[3] > 0 and trow[4] == rid


def test_failed_turn_captured_without_reasoning(temp_home):
    """A failed turn with no reasoning still lands in `turns` (mining surface)."""
    turn_id = llmlog.capture_turn(
        "sess-f", model="m", reasoning_text="", enabled=True,
        outcome="failed", turn_exit_reason="error", api_calls=1,
    )
    assert turn_id is not None
    conn = sqlite3.connect(str(temp_home / "llmlog.db"))
    n_reasoning = conn.execute("SELECT COUNT(*) FROM reasoning_turns").fetchone()[0]
    trow = conn.execute("SELECT outcome, reasoning_id FROM turns WHERE id=?",
                        (turn_id,)).fetchone()
    conn.close()
    assert n_reasoning == 0
    assert trow[0] == "failed" and trow[1] is None


def test_ok_turn_without_reasoning_not_recorded(temp_home):
    assert llmlog.capture_turn("s", reasoning_text="", enabled=True) is None


def test_capture_skips_empty_text(temp_home):
    assert llmlog.capture_turn("s", reasoning_text="   ", enabled=True) is None


def test_env_override_forces_on(temp_home, monkeypatch):
    monkeypatch.setenv("HERMES_LLMLOG", "1")
    rid = llmlog.capture_turn("env-sess", reasoning_text="r")
    assert rid is not None
    monkeypatch.setenv("HERMES_LLMLOG", "0")
    assert llmlog.capture_turn("env-sess", reasoning_text="r") is None


def test_retention_sweep(temp_home):
    llmlog.capture_turn("old", reasoning_text="old row", enabled=True)
    # push the row beyond the retention window (into the past)
    past = time.time() - (llmlog.DEFAULT_RETENTION_DAYS + 1) * 86400
    conn = sqlite3.connect(str(temp_home / "llmlog.db"))
    conn.execute("UPDATE reasoning_turns SET ts=?", (past,))
    conn.commit()
    conn.close()
    deleted = llmlog.sweep_retention()
    assert deleted >= 1
    conn = sqlite3.connect(str(temp_home / "llmlog.db"))
    n = conn.execute("SELECT COUNT(*) FROM reasoning_turns").fetchone()[0]
    conn.close()
    assert n == 0
