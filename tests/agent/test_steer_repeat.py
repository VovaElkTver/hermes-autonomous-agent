"""Red tests for task 10 item 2: SteerRepeat injection.

Trigger: 3 identical tool failures in a row (the guardrail's exact-failure
streak). One marked context-steer row appended after the last tool result —
once per streak (``== 3`` transition), never on later failures of the same
streak. Default OFF: byte-identical no-op. Master channel gate applies.
"""

from types import SimpleNamespace

import pytest

from hermes_cli.config_defaults import DEFAULT_CONFIG


def _mod():
    try:
        import agent.steer_repeat as sr
    except ImportError:
        pytest.fail("agent.steer_repeat missing (task 10 not implemented)")
    return sr


def _channel(monkeypatch, on=True):
    import agent.context_steer as cs

    monkeypatch.setattr(cs, "enabled", lambda: on)


def _agent_with_streak(count: int):
    """Fake agent whose guardrail reports one signature at *count* failures."""
    from agent.tool_guardrails import ToolCallSignature

    sig = ToolCallSignature(tool_name="web_search", args_hash="deadbeef")
    streaks = {sig: count} if count else {}
    guardrails = SimpleNamespace(exact_failure_streaks=lambda: dict(streaks))
    return SimpleNamespace(_tool_guardrails=guardrails), sig


class TestSteerRepeatInjection:
    def test_three_identical_failures_inject_once(self, monkeypatch):
        sr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(sr, "enabled", lambda: True)
        agent, _ = _agent_with_streak(3)
        messages = [{"role": "tool", "tool_call_id": "t1", "content": "Error: timeout"}]
        before = list(messages)

        sr.maybe_inject(agent, messages)

        assert len(messages) == len(before) + 1
        row = messages[-1]
        assert row["role"] == "user"
        assert row["display_kind"] == "context_steer"
        assert row["content"].startswith("[hermes-steer level=trusted kind=repeat-failure]")
        assert "web_search" in row["content"]

    def test_two_failures_no_injection(self, monkeypatch):
        sr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(sr, "enabled", lambda: True)
        agent, _ = _agent_with_streak(2)
        messages = []
        sr.maybe_inject(agent, messages)
        assert messages == []

    def test_fourth_failure_no_reinject(self, monkeypatch):
        sr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(sr, "enabled", lambda: True)
        agent, _ = _agent_with_streak(4)
        messages = []
        sr.maybe_inject(agent, messages)
        assert messages == []

    def test_flag_off_byte_identical(self, monkeypatch):
        sr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(sr, "enabled", lambda: False)
        agent, _ = _agent_with_streak(9)
        messages = [{"role": "tool", "tool_call_id": "t1", "content": "Error: timeout"}]
        sr.maybe_inject(agent, messages)
        assert len(messages) == 1

    def test_channel_off_byte_identical(self, monkeypatch):
        sr = _mod()
        _channel(monkeypatch, on=False)
        monkeypatch.setattr(sr, "enabled", lambda: True)
        agent, _ = _agent_with_streak(9)
        messages = [{"role": "tool", "tool_call_id": "t1", "content": "Error: timeout"}]
        sr.maybe_inject(agent, messages)
        assert len(messages) == 1

    def test_multiple_streaks_single_deterministic_row(self, monkeypatch):
        sr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(sr, "enabled", lambda: True)
        from agent.tool_guardrails import ToolCallSignature

        sig_a = ToolCallSignature(tool_name="web_search", args_hash="a1")
        sig_b = ToolCallSignature(tool_name="browser_navigate", args_hash="b2")
        guardrails = SimpleNamespace(exact_failure_streaks=lambda: {sig_a: 3, sig_b: 3})
        agent = SimpleNamespace(_tool_guardrails=guardrails)
        messages = []
        sr.maybe_inject(agent, messages)
        assert len(messages) == 1
        assert "browser_navigate" in messages[0]["content"]  # deterministic pick

    def test_budget_trim(self, monkeypatch):
        sr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(sr, "enabled", lambda: True)
        agent, _ = _agent_with_streak(3)
        messages = []
        sr.maybe_inject(agent, messages)
        assert len(messages[0]["content"]) <= sr.BODY_MAX_CHARS


class TestDefaults:
    def test_default_off(self):
        assert DEFAULT_CONFIG["steer_repeat"] == {"enabled": False}


class TestWiring:
    def test_finalize_tool_batch_calls_maybe_inject(self, monkeypatch):
        sr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(sr, "enabled", lambda: True)
        import agent.tool_executor as te
        from tools.budget_config import BudgetConfig

        calls = []
        monkeypatch.setattr(sr, "maybe_inject", lambda agent, messages: calls.append((agent, messages)))
        monkeypatch.setattr(te, "enforce_turn_budget", lambda *a, **k: None)
        monkeypatch.setattr(te, "get_active_env", lambda *a, **k: SimpleNamespace())
        monkeypatch.setattr(te, "sync_rewritten_tool_rows", lambda *a, **k: None)
        monkeypatch.setattr(te, "record_tool_batch", lambda *a, **k: None)
        monkeypatch.setattr(te, "plugin_live_notes",
                            SimpleNamespace(keep_after_turn_budget=lambda *a, **k: None))
        agent = SimpleNamespace(
            _apply_pending_steer_to_tool_results=lambda messages, num_tools: None,
            _tool_guardrails=SimpleNamespace(exact_failure_streaks=dict),
        )
        messages = [{"role": "assistant", "tool_calls": [SimpleNamespace(id="c1")]},
                    {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
        te._finalize_tool_batch(agent, messages, "default", 2, BudgetConfig())
        assert calls == [(agent, messages)]