"""Tests for shared tool result classification helpers."""

import json

from agent.tool_result_classification import (
    error_preamble,
    file_mutation_result_landed,
)


def test_write_file_with_nested_lint_error_counts_as_landed():
    result = json.dumps({
        "bytes_written": 12,
        "lint": {"status": "error", "output": "SyntaxError: invalid syntax"},
    })

    assert file_mutation_result_landed("write_file", result) is True






def test_side_effect_classification_keeps_session_mutations():
    from agent.tool_result_classification import tool_may_have_side_effect

    assert tool_may_have_side_effect("todo") is True
    assert tool_may_have_side_effect("memory") is True
    assert tool_may_have_side_effect("write_file") is True
    assert tool_may_have_side_effect("mcp_unknown") is True
    assert tool_may_have_side_effect("read_file") is False
    assert tool_may_have_side_effect("web_search") is False


def _preamble(result, **kwargs):
    return json.loads(error_preamble(result, **kwargs))


def test_error_preamble_is_one_compact_json_line_with_four_keys():
    line = error_preamble("Error executing tool 'terminal': boom")
    assert "\n" not in line
    assert set(json.loads(line)) == {"error_type", "retryable", "cause_hint", "suggestion"}


def test_blocked_calls_carry_their_block_type_and_are_not_retryable():
    for block_type in ("guardrail_block", "tool_scope_block", "plugin_block",
                       "suspected_pruned_tool_arguments"):
        preamble = _preamble('{"error": "blocked"}', blocked=True, block_error_type=block_type)
        assert preamble["error_type"] == block_type
        assert preamble["retryable"] is False


def test_blocked_without_recorded_type_still_classifies():
    preamble = _preamble('{"error": "blocked"}', blocked=True)
    assert preamble["error_type"] == "tool_blocked"
    assert preamble["retryable"] is False


def test_approval_denial_shape_is_not_retryable():
    denial = json.dumps({"approved": False, "message": "BLOCKED: ...", "user_consent": False})
    preamble = _preamble(denial)
    assert preamble["error_type"] == "approval_denied"
    assert preamble["retryable"] is False


def test_rate_limited_result_is_retryable():
    preamble = _preamble(json.dumps({"error": "rate limited", "retry_after": 30}))
    assert preamble["error_type"] == "rate_limit"
    assert preamble["retryable"] is True


def test_synthesized_timeout_is_retryable():
    preamble = _preamble("Error executing tool 'web_search': timed out after 30.0s")
    assert preamble["error_type"] == "tool_timeout"
    assert preamble["retryable"] is True


def test_nonzero_exit_code_is_command_failed_and_retryable():
    preamble = _preamble(json.dumps({"output": "x", "exit_code": 2}))
    assert preamble["error_type"] == "command_failed"
    assert preamble["retryable"] is True


def test_generic_failure_falls_back_to_tool_error():
    preamble = _preamble("Error executing tool 'patch': hunk did not apply")
    assert preamble["error_type"] == "tool_error"
    assert preamble["retryable"] is True
    assert preamble["cause_hint"] and preamble["suggestion"]
