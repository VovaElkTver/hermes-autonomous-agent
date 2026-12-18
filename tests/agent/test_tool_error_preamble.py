"""The executor prepends one machine-readable JSON line to failed tool results
(model-facing content only); successful results and the observation/persistence
pipeline stay untouched."""

import json
from types import SimpleNamespace

import pytest

from agent.tool_executor import _ToolCallRef, _commit_tool_result
from tools.budget_config import DEFAULT_BUDGET


def _agent():
    return SimpleNamespace(
        _current_tool=None,
        verbose_logging=False,
        _touch_activity=lambda *a, **k: None,
        _subdirectory_hints=SimpleNamespace(check_tool_call=lambda name, args: ""),
        _tool_result_content_for_active_model=lambda name, content: content,
        tool_progress_callback=None,
        tool_result_metadata_callback=None,
    )


@pytest.fixture
def quiet_env(monkeypatch):
    monkeypatch.setattr("agent.tool_executor._flush_session_db_after_tool_progress", lambda *a, **k: True)
    monkeypatch.setattr("agent.tool_executor.note_tool_result", lambda *a, **k: None)
    monkeypatch.setattr("agent.tool_executor._record_persisted_path_for_stub", lambda *a, **k: None)
    monkeypatch.setattr("agent.tool_executor.observe_onboarding_result", lambda agent, name, args, result: result)
    monkeypatch.setattr("hermes_cli.observability.shared_metrics_harness.observe_tool_outcome", lambda *a, **k: None)
    monkeypatch.setattr("agent.investigation_hooks.capture_tool_result", lambda *a, **k: None)
    monkeypatch.setattr("agent.lsp.deferred.forward_to_agent", lambda *a, **k: None)
    monkeypatch.setattr("agent.plugin_live_notes.attach_to_tool_message", lambda *a, **k: None)


def _commit(ref, result, *, is_error, blocked):
    messages = []
    _commit_tool_result(
        _agent(), messages, ref, result, budget=DEFAULT_BUDGET, tool_duration=0.0,
        is_error=is_error, blocked=blocked, effect_disposition=None, observed=False,
    )
    return messages[0]["content"]


def test_failed_result_carries_one_line_preamble_then_the_body(quiet_env):
    ref = _ToolCallRef(name="terminal", args={}, task_id="t", call_id="c", trace=[])
    body = json.dumps({"output": "boom", "exit_code": 1})
    content = _commit(ref, body, is_error=True, blocked=False)

    first_line, _, rest = content.partition("\n")
    preamble = json.loads(first_line)
    assert preamble["error_type"] == "command_failed"
    assert preamble["retryable"] is True
    assert set(preamble) == {"error_type", "retryable", "cause_hint", "suggestion"}
    assert rest == body  # the raw body is preserved verbatim under the line


def test_blocked_result_uses_the_recorded_block_type(quiet_env):
    ref = _ToolCallRef(name="read_file", args={}, task_id="t", call_id="c", trace=[])
    ref.block_error_type = "guardrail_block"
    content = _commit(ref, json.dumps({"error": "blocked"}), is_error=True, blocked=True)

    preamble = json.loads(content.splitlines()[0])
    assert preamble["error_type"] == "guardrail_block"
    assert preamble["retryable"] is False


def test_successful_result_gets_no_preamble(quiet_env):
    ref = _ToolCallRef(name="read_file", args={}, task_id="t", call_id="c", trace=[])
    body = json.dumps({"content": "hello"})
    assert _commit(ref, body, is_error=False, blocked=False) == body