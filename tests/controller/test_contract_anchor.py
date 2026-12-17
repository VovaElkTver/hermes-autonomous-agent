"""T1-3 — contract anchor in compaction.

Post-compaction workers must keep the acceptance criteria: the current
contract's acceptance + validation_cmd + restrictions render as a standing
block into the compaction summary (concept: donor renderTaskAnchor)."""
import sqlite3

from controller import model
from hermes_state_common import SCHEMA_SQL


def _conn(tmp_path):
    c = sqlite3.connect(tmp_path / "state.db")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA_SQL)
    return c


def _task(conn, tmp_path, **fields):
    tid = model.create_task(conn, owner="vovak", workdir=str(tmp_path), goal="g")
    model.revise_contract(conn, tid, fields, "editorial")
    return tid


def test_anchor_renders_acceptance_validation_and_restrictions(tmp_path):
    conn = _conn(tmp_path)
    tid = _task(conn, tmp_path,
                acceptance=["pytest green", "report written"],
                validation_cmd="pytest tests/controller -q",
                restrictions=["no push", "no merge"])
    out = model.render_contract_anchor(conn, tid)
    assert "pytest green" in out
    assert "report written" in out
    assert "pytest tests/controller -q" in out
    assert "no push" in out
    assert "no merge" in out
    conn.close()


def test_anchor_empty_without_contract_fields(tmp_path):
    conn = _conn(tmp_path)
    tid = _task(conn, tmp_path)  # empty _empty_contract: nothing to anchor
    assert model.render_contract_anchor(conn, tid) == ""
    assert model.render_contract_anchor(conn, "task-missing") == ""
    conn.close()


def test_compressor_section_silent_without_task_env(monkeypatch):
    monkeypatch.delenv("HERMES_TASK_ID", raising=False)
    from agent.context_compressor import _contract_anchor_section
    assert _contract_anchor_section() == ""