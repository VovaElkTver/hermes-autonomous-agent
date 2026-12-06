"""Tests for TTSR gateway integration."""

import pytest

from gateway.ttsr_integration import TtsrIntegration, create_ttsr_integration


class TestTtsrIntegration:
    """Tests for TtsrIntegration."""

    def test_disabled_by_default(self):
        """TTSR disabled when not in config."""
        config = {}
        integration = TtsrIntegration(config)

        assert integration.initialize() is False
        assert integration.is_enabled() is False

    def test_explicitly_disabled(self):
        """TTSR disabled when enabled=false."""
        config = {"ttsr": {"enabled": False}}
        integration = TtsrIntegration(config)

        assert integration.initialize() is False
        assert integration.is_enabled() is False

    def test_enable_with_empty_rules(self):
        """Can enable with empty rules list."""
        config = {"ttsr": {"enabled": True, "rules": []}}
        integration = TtsrIntegration(config)

        assert integration.initialize() is True
        assert integration.is_enabled() is True
        assert integration.get_registry() is not None
        assert len(integration.get_registry().all_rules()) == 0

    def test_load_single_rule(self):
        """Can load single rule from config."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [
                    {
                        "name": "test_rule",
                        "condition": r"secret_\w+",
                        "interrupt_mode": "always",
                        "sources": ["tool"],
                        "context_mode": "discard",
                    }
                ],
            }
        }
        integration = TtsrIntegration(config)

        assert integration.initialize() is True
        assert len(integration.get_registry().all_rules()) == 1

        rule = integration.get_registry().get("test_rule")
        assert rule is not None
        assert rule.name == "test_rule"
        assert rule.condition == r"secret_\w+"

    def test_load_multiple_rules(self):
        """Can load multiple rules."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [
                    {"name": "rule1", "condition": r"pattern1", "context_mode": "discard"},
                    {"name": "rule2", "condition": r"pattern2", "context_mode": "discard"},
                    {"name": "rule3", "condition": r"pattern3", "context_mode": "discard"},
                ],
            }
        }
        integration = TtsrIntegration(config)

        assert integration.initialize() is True
        assert len(integration.get_registry().all_rules()) == 3

    def test_invalid_rule_skipped(self):
        """Invalid rules are skipped, others load."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [
                    {"name": "valid_rule", "condition": r"test", "context_mode": "discard"},
                    {"name": "invalid_rule"},  # missing condition/question
                    {"condition": r"test"},  # missing name
                ],
            }
        }
        integration = TtsrIntegration(config)

        # Should still initialize
        assert integration.initialize() is True

        # Only valid rule loaded
        assert len(integration.get_registry().all_rules()) == 1

    def test_question_rule(self):
        """Can load question-based rule."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [
                    {
                        "name": "question_rule",
                        "question": r"secret",
                        "interrupt_mode": "prose-only",
                        "context_mode": "discard",
                    }
                ],
            }
        }
        integration = TtsrIntegration(config)

        assert integration.initialize() is True

        rule = integration.get_registry().get("question_rule")
        assert rule is not None
        assert rule.question == r"secret"

    def test_engine_config(self):
        """Engine config loaded correctly."""
        config = {
            "ttsr": {
                "enabled": True,
                "engine": {"use_re2": False, "window_size_kb": 8, "timeout_ms": 300},
                "rules": [],
            }
        }
        integration = TtsrIntegration(config)

        assert integration.initialize() is True
        assert integration.get_engine() is not None

    def test_turn_counter(self):
        """Turn counter works."""
        config = {"ttsr": {"enabled": True, "rules": []}}
        integration = TtsrIntegration(config)
        integration.initialize()

        assert integration.increment_turn() == 1
        assert integration.increment_turn() == 2
        assert integration.increment_turn() == 3

    def test_create_stream_feed(self):
        """Can create stream feed."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [{"name": "test", "condition": r"secret", "sources": ["text"]}],
            }
        }
        integration = TtsrIntegration(config)
        integration.initialize()

        feed = integration.create_stream_feed(turn=1)
        assert feed is not None

    def test_record_injection(self):
        """Can record injection."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [{"name": "test", "condition": r"secret"}],
            }
        }
        integration = TtsrIntegration(config)
        integration.initialize()

        integration.increment_turn()
        integration.record_injection(["test"])

        # Should not crash
        assert integration.get_persistence() is not None

    def test_session_state_serialization(self):
        """Session state can be serialized and restored."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [{"name": "test", "condition": r"secret"}],
            }
        }
        integration = TtsrIntegration(config)
        integration.initialize()

        integration.increment_turn()
        integration.record_injection(["test"])

        # Serialize
        state = integration.get_session_state()
        assert state is not None
        assert state["turn_counter"] == 1

        # Restore in new integration
        integration2 = TtsrIntegration(config)
        integration2.initialize()
        integration2.restore_session_state(state)

        assert integration2.increment_turn() == 2

    def test_create_ttsr_integration_factory(self):
        """Factory function works."""
        config = {"ttsr": {"enabled": True, "rules": []}}
        integration = create_ttsr_integration(config)

        assert integration is not None
        assert integration.is_enabled() is True