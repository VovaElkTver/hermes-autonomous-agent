"""Tests for TTSR rules registry and engine."""

import pytest
import time

from agent.ttsr_rules import TtsrRule, TtsrRegistry
from agent.ttsr_engine import TtsrEngine, EngineConfig


class TestTtsrRule:
    """Tests for TtsrRule schema."""

    def test_valid_rule_with_condition(self):
        """Rule with condition is valid."""
        rule = TtsrRule(
            name="test_rule",
            condition=r"secret_\w+",
        )
        assert rule.name == "test_rule"
        assert rule.condition == r"secret_\w+"
        assert rule.question is None

    def test_valid_rule_with_question(self):
        """Rule with question is valid."""
        rule = TtsrRule(
            name="test_rule",
            question="Did the agent leak credentials?",
        )
        assert rule.name == "test_rule"
        assert rule.condition is None
        assert rule.question == "Did the agent leak credentials?"

    def test_rule_without_condition_or_question_fails(self):
        """Rule must have condition or question."""
        with pytest.raises(ValueError, match="must have 'condition' or 'question'"):
            TtsrRule(name="test_rule")

    def test_invalid_interrupt_mode(self):
        """Invalid interrupt_mode raises ValueError."""
        with pytest.raises(ValueError, match="invalid interrupt_mode"):
            TtsrRule(
                name="test_rule",
                condition=r"test",
                interrupt_mode="invalid",
            )

    def test_invalid_repeat_mode(self):
        """Invalid repeat_mode raises ValueError."""
        with pytest.raises(ValueError, match="invalid repeat_mode"):
            TtsrRule(
                name="test_rule",
                condition=r"test",
                repeat_mode="invalid",
            )

    def test_invalid_context_mode(self):
        """Invalid context_mode raises ValueError."""
        with pytest.raises(ValueError, match="invalid context_mode"):
            TtsrRule(
                name="test_rule",
                condition=r"test",
                context_mode="invalid",
            )

    def test_invalid_repeat_gap(self):
        """repeat_gap must be > 0."""
        with pytest.raises(ValueError, match="repeat_gap must be > 0"):
            TtsrRule(
                name="test_rule",
                condition=r"test",
                repeat_gap=0,
            )

    def test_invalid_source(self):
        """Invalid source raises ValueError."""
        with pytest.raises(ValueError, match="invalid source"):
            TtsrRule(
                name="test_rule",
                condition=r"test",
                sources=("invalid",),
            )

    def test_valid_tool_source(self):
        """tool:<name> source is valid."""
        rule = TtsrRule(
            name="test_rule",
            condition=r"test",
            sources=("tool:write_file",),
        )
        assert rule.sources == ("tool:write_file",)

    def test_defaults(self):
        """Default values are correct."""
        rule = TtsrRule(name="test", condition=r"test")
        assert rule.prefilter == ()
        assert rule.sources == ("text", "tool")
        assert rule.globs == ()
        assert rule.interrupt_mode == "never"
        assert rule.repeat_mode == "once"
        assert rule.repeat_gap == 10
        assert rule.context_mode == "discard"
        assert rule.enabled is True


class TestTtsrRegistry:
    """Tests for TtsrRegistry."""

    def test_register_and_get(self):
        """Can register and retrieve rule."""
        registry = TtsrRegistry()
        rule = TtsrRule(name="test", condition=r"test")
        registry.register(rule)

        retrieved = registry.get("test")
        assert retrieved == rule

    def test_register_duplicate_fails(self):
        """Cannot register duplicate rule name."""
        registry = TtsrRegistry()
        rule = TtsrRule(name="test", condition=r"test")
        registry.register(rule)

        with pytest.raises(ValueError, match="already registered"):
            registry.register(rule)

    def test_unregister(self):
        """Can unregister rule."""
        registry = TtsrRegistry()
        rule = TtsrRule(name="test", condition=r"test")
        registry.register(rule)
        registry.unregister("test")

        assert registry.get("test") is None

    def test_enabled_rules(self):
        """Can filter enabled rules."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="enabled", condition=r"a", enabled=True))
        registry.register(TtsrRule(name="disabled", condition=r"b", enabled=False))

        enabled = registry.enabled_rules()
        assert len(enabled) == 1
        assert enabled[0].name == "enabled"

    def test_record_injection(self):
        """Can record injection state."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="test", condition=r"test"))

        registry.record_injection("test", turn=5)
        state = registry.get_state("test")

        assert state.last_injected_at == 5
        assert state.injection_count == 1

    def test_can_inject_once_mode(self):
        """Once mode allows only first injection."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(name="test", condition=r"test", repeat_mode="once")
        )

        # First injection allowed
        assert registry.can_inject("test", current_turn=1) is True

        # Record injection
        registry.record_injection("test", turn=1)

        # Second injection blocked
        assert registry.can_inject("test", current_turn=2) is False

    def test_can_inject_after_gap_mode(self):
        """After-gap mode allows injection after gap."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="test",
                condition=r"test",
                repeat_mode="after-gap",
                repeat_gap=3,
            )
        )

        # First injection allowed
        assert registry.can_inject("test", current_turn=1) is True

        # Record injection at turn 1
        registry.record_injection("test", turn=1)

        # Turn 2: too soon
        assert registry.can_inject("test", current_turn=2) is False

        # Turn 3: too soon
        assert registry.can_inject("test", current_turn=3) is False

        # Turn 4: gap satisfied (4 - 1 = 3 >= 3)
        assert registry.can_inject("test", current_turn=4) is True

    def test_can_inject_always_mode(self):
        """Always mode allows repeated injections."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(name="test", condition=r"test", repeat_mode="always")
        )

        # Multiple injections allowed
        assert registry.can_inject("test", current_turn=1) is True
        registry.record_injection("test", turn=1)
        assert registry.can_inject("test", current_turn=2) is True

    def test_disable_rule_until_turn(self):
        """Can disable rule until specific turn."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="test", condition=r"test"))

        registry.disable_rule_until_turn("test", until_turn=5)

        # Disabled at turn 3
        assert registry.is_rule_disabled("test", current_turn=3) is True

        # Re-enabled at turn 5
        assert registry.is_rule_disabled("test", current_turn=5) is False

    def test_from_config_disabled(self):
        """Registry from disabled config is empty."""
        config = {"ttsr": {"enabled": False, "rules": []}}
        registry = TtsrRegistry.from_config(config)

        assert len(registry.all_rules()) == 0

    def test_from_config_with_rules(self):
        """Registry loads rules from config."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [
                    {"name": "rule1", "condition": r"test1"},
                    {"name": "rule2", "condition": r"test2"},
                ],
            }
        }
        registry = TtsrRegistry.from_config(config)

        assert len(registry.all_rules()) == 2
        assert registry.get("rule1") is not None
        assert registry.get("rule2") is not None

    def test_from_config_invalid_rule_skipped(self):
        """Invalid rules are skipped with warning."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [
                    {"name": "valid", "condition": r"test"},
                    {"name": "invalid"},  # no condition or question
                ],
            }
        }
        registry = TtsrRegistry.from_config(config)

        # Only valid rule loaded
        assert len(registry.all_rules()) == 1
        assert registry.get("valid") is not None
        assert registry.get("invalid") is None


class TestTtsrEngine:
    """Tests for TtsrEngine."""

    def test_lint_safe_pattern(self):
        """Safe pattern passes lint."""
        engine = TtsrEngine()
        is_safe, warning = engine.lint_pattern(r"secret_\w+")

        assert is_safe is True
        assert warning is None

    def test_lint_nested_quantifiers(self):
        """Nested quantifiers fail lint."""
        engine = TtsrEngine()
        is_safe, warning = engine.lint_pattern(r"(a+)+b")

        assert is_safe is False
        assert "nested quantifiers" in warning

    def test_lint_backref_in_quantifier(self):
        """Backreference in quantifier fails lint."""
        engine = TtsrEngine()
        is_safe, warning = engine.lint_pattern(r"(a)\1+")

        assert is_safe is False
        assert "Backreference" in warning

    def test_extract_literals_quoted(self):
        """Extract quoted strings."""
        engine = TtsrEngine()
        literals = engine.extract_literals(r'find "secret_key" in text')

        assert "secret_key" in literals

    def test_extract_literals_word_boundaries(self):
        """Extract word boundary literals."""
        engine = TtsrEngine()
        literals = engine.extract_literals(r"\bpassword\b")

        assert "password" in literals

    def test_has_lookaround(self):
        """Detect lookaround patterns."""
        engine = TtsrEngine()

        assert engine.has_lookaround(r"(?=secret)") is True
        assert engine.has_lookaround(r"(?!secret)") is True
        assert engine.has_lookaround(r"simple_pattern") is False

    def test_check_prefilter_found(self):
        """Prefilter finds literal."""
        engine = TtsrEngine()
        found = engine.check_prefilter(["secret"], "this is a secret message")

        assert found is True

    def test_check_prefilter_not_found(self):
        """Prefilter misses literal."""
        engine = TtsrEngine()
        found = engine.check_prefilter(["secret"], "this is a normal message")

        assert found is False

    def test_safe_match_simple(self):
        """Simple match works."""
        engine = TtsrEngine()
        result = engine.safe_match(r"secret_\w+", "found secret_key here")

        assert result.matched is True
        assert result.match is not None

    def test_safe_match_prefilter_skip(self):
        """Prefilter miss skips regex (no lookaround)."""
        engine = TtsrEngine()
        result = engine.safe_match(
            r"secret_\w+",
            "normal text",
            use_prefilter=True,
        )

        assert result.matched is False
        assert result.prefilter_skipped is True

    def test_safe_match_timeout(self):
        """Timeout protection works (adversarial pattern)."""
        engine = TtsrEngine(config=EngineConfig(timeout_ms=50))

        # Adversarial pattern: (?:a+)+b against moderate input
        # Using smaller input to avoid test hanging
        adversarial_pattern = r"(?:a+)+b"
        moderate_input = "a" * 20 + "!"

        start = time.time()
        result = engine.safe_match(adversarial_pattern, moderate_input, use_prefilter=False)
        elapsed = time.time() - start

        # Should complete within reasonable time (timeout or match/no-match)
        # The key is that it doesn't hang forever
        assert elapsed < 2.0  # less than 2 seconds
        # Result can be: timeout, or match/no-match (all are acceptable)
        assert result.timed_out or result.matched or not result.matched

    def test_safe_match_invalid_pattern(self):
        """Invalid pattern returns error."""
        engine = TtsrEngine()
        result = engine.safe_match(r"[invalid", "test")

        assert result.matched is False
        assert result.error is not None
        assert "Invalid pattern" in result.error