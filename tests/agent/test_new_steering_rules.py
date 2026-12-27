"""Red tests: two new steering rules (retry-with-diff, verify-before-declare).

retry-with-diff (scope=TOOL_BATCH): the same (tool_name, args_hash) failed twice
in a row → suggest changing arguments instead of blind retry.

verify-before-declare (scope=PRE_API): the newest assistant message sounds
confident ('готово'/'работает'/'done') AND the turn produced zero tool results
→ inject a verify reminder.

Both rules are INERT unless explicitly enabled per-rule:
  steering.rules.<id>.enabled: true
(even with master steering.enabled=true, absence of the per-rule key ⇒ off).
"""
import sys

import pytest

from agent.steering_rules import (
    SCOPE_PRE_API,
    SCOPE_TOOL_BATCH,
    SteeringState,
    rule_overrides,
)


def _registry():
    import importlib
    return importlib.import_module("agent.steering_rules_registry")


def _rule(rid: str):
    for r in _registry().SEED_RULES:
        if r.id == rid:
            return r
    pytest.fail(f"rule {rid!r} not registered in SEED_RULES")


@pytest.fixture(autouse=True)
def _registry_isolation():
    """Restore pre-test sys.modules so TestMasterOff's invariant ('registry
    module never imported while master off') survives test ordering."""
    yield
    sys.modules.pop("agent.steering_rules_registry", None)


class _Agent:
    def __init__(self, streaks: dict | None = None, api_calls: int = 4):
        self._tool_guardrails = type(
            "G", (), {"exact_failure_streaks": lambda s: dict(streaks or {})}
        )()
        self._api_call_count = api_calls


@pytest.fixture
def state_factory():
    def _make(agent, messages):
        return SteeringState(agent=agent, messages=messages)

    return _make


# ── registration & scope �─────────────────────────────────────────────────────

def test_retry_with_diff_registered_tool_batch():
    assert _rule("retry-with-diff").scope == SCOPE_TOOL_BATCH


def test_verify_before_declare_registered_pre_api():
    assert _rule("verify-before-declare").scope == SCOPE_PRE_API


# ── inertness by default (per-rule enable required) ─────────────────────────

def test_rules_inert_without_explicit_enable(state_factory, monkeypatch):
    """Master ON + no per-rule override → when() is False (fail-closed)."""
    import agent.context_steer as cs

    reg = _registry()
    monkeypatch.setattr(reg, "rule_overrides", lambda rid: {})
    monkeypatch.setattr(cs, "enabled", lambda: True)
    rule_rd = _rule("retry-with-diff")
    agent_rd = _Agent({"read_file:abc": 2})
    assert rule_rd.when(state_factory(agent_rd, [])) is False

    rule_vd = _rule("verify-before-declare")
    agent_vd = _Agent({}, api_calls=4)
    msgs = [{"role": "assistant", "content": "Готово! Всё работает."}]
    assert rule_vd.when(state_factory(agent_vd, msgs)) is False


# ── retry-with-diff behavior (when enabled) ──────────────────────────────────

def test_retry_with_diff_fires_on_double_same_failure(state_factory, monkeypatch):
    import agent.context_steer as cs

    monkeypatch.setattr(cs, "enabled", lambda: True)
    import agent.steering_rules_registry as _reg

    monkeypatch.setattr(_reg, "rule_overrides", lambda rid: {"enabled": True})
    rule = _rule("retry-with-diff")
    agent = _Agent({"read_file:abc123": 2, "other:xyz": 1})
    text = rule.text(state_factory(agent, []))
    assert text and ("аргумент" in text.lower() or "argument" in text.lower())


def test_retry_with_diff_silent_on_single_failure(state_factory, monkeypatch):
    import agent.context_steer as cs

    monkeypatch.setattr(cs, "enabled", lambda: True)
    import agent.steering_rules_registry as _reg

    monkeypatch.setattr(_reg, "rule_overrides", lambda rid: {"enabled": True})
    rule = _rule("retry-with-diff")
    agent = _Agent({"read_file:abc123": 1})
    state = state_factory(agent, [])
    assert rule.when(state) is False


def test_retry_with_diff_external_derived_stays_untrusted_message(
    state_factory, monkeypatch
):
    """Text never claims trust authority — advisory only."""
    import agent.context_steer as cs

    monkeypatch.setattr(cs, "enabled", lambda: True)
    import agent.steering_rules_registry as _reg

    monkeypatch.setattr(_reg, "rule_overrides", lambda rid: {"enabled": True})
    rule = _rule("retry-with-diff")
    agent = _Agent({"read_file:h1": 3})
    text = rule.text(state_factory(agent, []))
    assert "[hermes-steer]" in text and "user_explicit" not in text


# ── verify-before-declare behavior (when enabled) ────────────────────────────

def test_verify_before_declare_needs_confident_and_no_tools(
    state_factory, monkeypatch
):
    import agent.context_steer as cs

    monkeypatch.setattr(cs, "enabled", lambda: True)
    import agent.steering_rules_registry as _reg

    monkeypatch.setattr(_reg, "rule_overrides", lambda rid: {"enabled": True})
    rule = _rule("verify-before-declare")
    agent = _Agent(api_calls=4)
    msgs = [{"role": "assistant", "content": "Готово! Всё работает."}]
    state = state_factory(agent, msgs)
    import agent.steering_rules_registry as reg_mod
    # явные подусловия: канал, per-rule override, формат сообщения, фраза
    assert cs.enabled() is True
    assert reg_mod.rule_overrides("verify-before-declare").get("enabled") is True
    assert state.messages[-1].get("role") == "assistant"
    content = str(state.messages[-1].get("content") or "").lower()
    assert any(p in content for p in ("готово", "сделано", "работает", "завершено", "done"))
    assert rule.when(state) is True
    text = rule.text(state)
    assert text and "провер" in text.lower()


def test_verify_before_declare_silent_when_tools_were_used(
    state_factory, monkeypatch
):
    import agent.context_steer as cs

    monkeypatch.setattr(cs, "enabled", lambda: True)
    import agent.steering_rules_registry as _reg

    monkeypatch.setattr(_reg, "rule_overrides", lambda rid: {"enabled": True})
    rule = _rule("verify-before-declare")
    agent = _Agent(api_calls=4)
    msgs = [
        {"role": "assistant", "content": "Готово! Всё работает."},
        {"role": "tool", "content": "verification output"},
    ]
    state = state_factory(agent, msgs)
    assert rule.when(state) is False


def test_verify_before_declare_silent_without_confident_phrase(
    state_factory, monkeypatch
):
    import agent.context_steer as cs

    monkeypatch.setattr(cs, "enabled", lambda: True)
    import agent.steering_rules_registry as _reg

    monkeypatch.setattr(_reg, "rule_overrides", lambda rid: {"enabled": True})
    rule = _rule("verify-before-declare")
    agent = _Agent(api_calls=4)
    msgs = [{"role": "assistant", "content": "Проверяю ещё раз..."}]
    state = state_factory(agent, msgs)
    assert rule.when(state) is False
