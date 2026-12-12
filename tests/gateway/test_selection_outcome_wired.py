"""Selection outcome wiring: a finished turn writes its outcome back to selection_evaluation.db.

Phase 4 logs every skill selection to ``selection_log``; these tests verify the outcome side is
actually *called*: ``GatewayTurnMixin._log_selection_outcome`` runs after tool execution and
writes the result (success/error/timeout, quality, wall time, error message) onto the selection
row via ``SelectionStrategies.log_result``, so the curator can learn from real results. Each
test mocks a tool-execution outcome (a failed ``agent_result``) and asserts ``log_result`` was
invoked — not merely defined — and that the row in the database carries the outcome.
"""

import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from gateway import selection_strategies
from gateway.run_turn import GatewayTurnMixin

SELECTION_DB_NAME = "selection_evaluation.db"


@pytest.fixture()
def selection_system(tmp_path, monkeypatch):
    """Real SelectionStrategies on a temp DB, bound as the module global (never ~/.hermes)."""
    system = selection_strategies.SelectionStrategies(str(tmp_path / SELECTION_DB_NAME))
    monkeypatch.setattr(selection_strategies, "_selection_system", system)
    return system


def _logged_selection(system, session_id: str) -> dict:
    """Run one real selection (the Phase 4 side of the loop) and return its result."""
    result = system.select_skill(
        query="run a terminal command to check disk usage",
        available_skills=["terminal", "read_file", "web_search"],
        session_id=session_id,
    )
    assert result.get("selection_id") is not None, (
        "select_skill must expose the selection_log row id for outcome write-back"
    )
    return result


def _runner_with_selection(session_id: str, selection: dict) -> SimpleNamespace:
    """Minimal runner stand-in carrying the Phase 4 context slot keyed by session_key."""
    return SimpleNamespace(_phase4_context={session_id: {"selection": selection}})


def _outcome_row(tmp_path, selection_id: int):
    conn = sqlite3.connect(tmp_path / SELECTION_DB_NAME)
    try:
        return conn.execute(
            "SELECT result_status, result_quality, execution_time, error_message "
            "FROM selection_log WHERE id = ?",
            (selection_id,),
        ).fetchone()
    finally:
        conn.close()


def test_failed_tool_execution_logs_error_result(tmp_path, selection_system, monkeypatch):
    session_id = "sel-outcome-error"
    selection = _logged_selection(selection_system, session_id)
    log_spy = Mock(wraps=selection_system)
    monkeypatch.setattr(selection_strategies, "_selection_system", log_spy)

    failed_tool_execution = {
        "completed": False,
        "failed": True,
        "error": "tool 'terminal' exited with code 1: command not found",
        "failure_reason": "format_error",
    }

    GatewayTurnMixin._log_selection_outcome(
        _runner_with_selection(session_id, selection), session_id, failed_tool_execution, 3.5,
    )

    # The call actually happened — not just that log_result is defined.
    log_spy.log_result.assert_called_once()
    args, kwargs = log_spy.log_result.call_args
    assert args[0] == selection["selection_id"]
    assert args[1] == "error"
    assert kwargs["quality"] == 0.0
    assert kwargs["execution_time"] == 3.5
    assert "command not found" in kwargs["error_message"]

    # And it landed in selection_evaluation.db, keyed to the selection row.
    status, quality, execution_time, error_message = _outcome_row(tmp_path, selection["selection_id"])
    assert status == "error"
    assert quality == 0.0
    assert execution_time == 3.5
    assert "command not found" in error_message


def test_successful_turn_logs_success_result(tmp_path, selection_system):
    session_id = "sel-outcome-success"
    selection = _logged_selection(selection_system, session_id)

    GatewayTurnMixin._log_selection_outcome(
        _runner_with_selection(session_id, selection), session_id,
        {"completed": True, "failed": False, "final_response": "disk usage: 42%"},
        1.25,
    )

    status, quality, execution_time, error_message = _outcome_row(tmp_path, selection["selection_id"])
    assert status == "success"
    assert quality == 1.0
    assert execution_time == 1.25
    assert error_message is None


def test_timeout_failure_logs_timeout_status(tmp_path, selection_system):
    session_id = "sel-outcome-timeout"
    selection = _logged_selection(selection_system, session_id)

    GatewayTurnMixin._log_selection_outcome(
        _runner_with_selection(session_id, selection), session_id,
        {
            "completed": False,
            "failed": True,
            "error": "model request timed out",
            "failure_reason": "timeout",
            "turn_exit_reason": "context_compression_timeout",
        },
        30.0,
    )

    status, _, _, _ = _outcome_row(tmp_path, selection["selection_id"])
    assert status == "timeout"


def test_turn_without_logged_selection_is_noop(tmp_path, selection_system, monkeypatch):
    """Phase 4 gate off: no selection row exists, so nothing may be written (and no raise)."""
    log_spy = Mock(wraps=selection_system)
    monkeypatch.setattr(selection_strategies, "_selection_system", log_spy)

    GatewayTurnMixin._log_selection_outcome(
        SimpleNamespace(), "sel-outcome-none", {"failed": True, "error": "boom"}, 1.0,
    )

    log_spy.log_result.assert_not_called()