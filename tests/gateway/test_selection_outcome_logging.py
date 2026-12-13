"""Selection -> outcome loop: ``_log_selection_outcome`` writes the finished turn's result
back to ``selection_log`` via ``gateway.selection_strategies.log_result``.

Closes the loop opened by ``select_skill`` (which stores the row id in
``phase4_result['selection']['selection_id']``): without this write-back the curator's
failure_patterns / skill_gap_registry tables stay empty. Hermetic: ``log_result`` is
replaced by a recorder, so no database and no network is touched.
"""

import pytest

import gateway.selection_strategies
from gateway.run_turn import GatewayTurnMixin


class _LogResultRecorder:
    """Stand-in for ``gateway.selection_strategies.log_result``; counts calls + args."""

    def __init__(self):
        self.calls = []
        self.exc = None

    def __call__(self, selection_id, status, quality=None, execution_time=None, error_message=None):
        self.calls.append((selection_id, status, quality, execution_time, error_message))
        if self.exc is not None:
            raise self.exc
        return True


@pytest.fixture
def runner(monkeypatch):
    recorder = _LogResultRecorder()
    monkeypatch.setattr(gateway.selection_strategies, "log_result", recorder)
    return GatewayTurnMixin(), recorder


def test_successful_turn_logs_success_outcome(runner):
    r, rec = runner
    r._phase4_context = {"session-1": {"selection": {"selection_id": 42}}}
    r._log_selection_outcome("session-1", {"final_response": "ok"}, 3.5, failed=False)
    assert rec.calls == [(42, "success", None, 3.5, None)]


def test_failed_agent_result_logs_error_outcome(runner):
    r, rec = runner
    r._phase4_context = {"session-1": {"selection": {"selection_id": 7}}}
    r._log_selection_outcome(
        "session-1", {"failed": True, "error": "boom"}, 1.25, failed=True, error_message="boom",
    )
    assert rec.calls == [(7, "error", None, 1.25, "boom")]


def test_error_field_on_agent_result_alone_logs_error(runner):
    r, rec = runner
    r._phase4_context = {"session-1": {"selection": {"selection_id": 9}}}
    r._log_selection_outcome("session-1", {"error": "429 rate limited"}, 0.5, failed=False)
    assert rec.calls == [(9, "error", None, 0.5, None)]


def test_without_selection_id_is_noop(runner):
    r, rec = runner
    # No _phase4_context attribute at all (Phase 4 disabled / never ran).
    r._log_selection_outcome("session-1", {"final_response": "ok"}, 1.0, failed=False)
    assert rec.calls == []
    # Phase 4 ran but stored an empty result (its own failure path).
    r._phase4_context = {"session-1": {}}
    r._log_selection_outcome("session-1", {}, 1.0, failed=False)
    # Selection present but None / without an id (selection system not initialized).
    r._phase4_context = {"session-1": {"selection": None}}
    r._log_selection_outcome("session-1", {}, 1.0, failed=False)
    r._phase4_context = {"session-1": {"selection": {"skill": "x"}}}
    r._log_selection_outcome("session-1", {}, 1.0, failed=False)
    # The id belongs to a different session key.
    r._phase4_context = {"session-2": {"selection": {"selection_id": 1}}}
    r._log_selection_outcome("session-1", {}, 1.0, failed=False)
    assert rec.calls == []


def test_log_result_exception_does_not_escape(runner):
    r, rec = runner
    rec.exc = RuntimeError("db on fire")
    r._phase4_context = {"session-1": {"selection": {"selection_id": 3}}}
    # Must not raise: outcome logging is non-blocking for the turn.
    r._log_selection_outcome("session-1", {"final_response": "ok"}, 1.0, failed=False)
    assert rec.calls == [(3, "success", None, 1.0, None)]