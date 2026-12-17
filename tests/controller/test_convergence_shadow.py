"""T1-2 — under-explored convergence shadow: pure telemetry.

Complex acceptance + fast turns + zero breadth tools -> one ctl_event row
(kind convergence_shadow). Everything else -> silence, no behavior change."""
import json
import sqlite3

import pytest

from controller import convergence_shadow, model
from hermes_state_common import SCHEMA_SQL


@pytest.fixture()
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "state.db")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA_SQL)
    yield c
    c.close()


def _task_with_runs(conn, tmp_path, n_acceptance, n_turns, tools):
    tid = model.create_task(conn, owner="v", workdir=str(tmp_path), goal="g")
    acc = [f"c{i}" for i in range(n_acceptance)]
    if acc:
        model.revise_contract(conn, tid, {"acceptance": acc}, "editorial")
    sid = model.add_step(conn, tid, kind="do", title="s")
    for _ in range(n_turns):
        model.start_run(conn, task_id=tid, step_id=sid, contract_version=1,
                        execution_epoch=1, worker_id="t")
    artifacts = [{"tool": t, "stdout_tail": "x", "returncode": 0} for t in tools]
    emitted = convergence_shadow.maybe_emit_after_step(
        conn, task_id=tid, artifacts=artifacts)
    rows = conn.execute("SELECT payload FROM ctl_event WHERE kind='convergence_shadow'"
                        " AND task_id=?", (tid,)).fetchall()
    return emitted, rows


def test_complex_fast_nobreadth_emits(conn, tmp_path):
    emitted, rows = _task_with_runs(conn, tmp_path, 3, 2, ["edit_file", "bash"])
    assert emitted is True
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload"])
    assert payload["acceptance_count"] == 3
    assert payload["turns_used"] == 2
    assert payload["tool_diversity"] == 2
    assert "edit_file" in payload["tools"]


def test_simple_task_does_not_emit(conn, tmp_path):
    emitted, rows = _task_with_runs(conn, tmp_path, 1, 2, ["edit_file"])
    assert emitted is False
    assert len(rows) == 0


def test_slow_convergence_does_not_emit(conn, tmp_path):
    emitted, rows = _task_with_runs(conn, tmp_path, 3, 5, ["edit_file"])
    assert emitted is False
    assert len(rows) == 0


def test_breadth_tool_does_not_emit(conn, tmp_path):
    emitted, rows = _task_with_runs(conn, tmp_path, 3, 2, ["edit_file", "web_search"])
    assert emitted is False
    assert len(rows) == 0


def test_emit_is_idempotent_per_task(conn, tmp_path):
    tid = model.create_task(conn, owner="v", workdir=str(tmp_path), goal="g")
    model.revise_contract(conn, tid, {"acceptance": ["a", "b", "c"]}, "editorial")
    sid = model.add_step(conn, tid, kind="do", title="s")
    model.start_run(conn, task_id=tid, step_id=sid, contract_version=1,
                    execution_epoch=1, worker_id="t")
    arts = [{"tool": "edit_file"}]
    assert convergence_shadow.maybe_emit_after_step(conn, task_id=tid, artifacts=arts)
    # second pass-step on the same task: absorbed by the idempotency key
    assert convergence_shadow.maybe_emit_after_step(conn, task_id=tid, artifacts=arts) is False
    n = conn.execute("SELECT COUNT(*) AS n FROM ctl_event WHERE kind='convergence_shadow'"
                     " AND task_id=?", (tid,)).fetchone()["n"]
    assert n == 1


def test_is_breadth_registry_names():
    assert convergence_shadow.is_breadth("web_search")
    assert convergence_shadow.is_breadth("session_search")
    assert convergence_shadow.is_breadth("ccr_retrieve")
    assert not convergence_shadow.is_breadth("edit_file")
    assert not convergence_shadow.is_breadth("bash")