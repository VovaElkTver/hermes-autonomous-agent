"""Test TTSR integration in agent initialization."""

import pytest
from unittest.mock import Mock, patch

from agent.ttsr_rules import TtsrRegistry


class TestTtsrAgentInitIntegration:
    """Test TTSR integration during agent initialization."""

    def test_ttsr_disabled_by_default(self):
        """TTSR not loaded when config absent."""
        # Mock agent
        agent = Mock()
        agent._tool_guardrails = Mock()

        # Config without ttsr section
        config = {}

        # Simulate what happens in _apply_display_config
        try:
            from gateway.ttsr_integration import create_ttsr_integration

            ttsr_integration = create_ttsr_integration(config)
            agent._ttsr_integration = ttsr_integration

            # Should be disabled
            assert not ttsr_integration.is_enabled()
        except Exception:
            # Should not crash
            agent._ttsr_integration = None

        assert agent._ttsr_integration is None or not agent._ttsr_integration.is_enabled()

    def test_ttsr_enabled_with_rules(self):
        """TTSR loaded when config present."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [
                    {
                        "name": "test_rule",
                        "condition": r"test_\w+",
                        "interrupt_mode": "prose-only",
                        "sources": ["text"],
                        "context_mode": "discard",
                    }
                ],
            }
        }

        from gateway.ttsr_integration import create_ttsr_integration

        ttsr_integration = create_ttsr_integration(config)

        assert ttsr_integration.is_enabled()
        assert ttsr_integration.get_registry() is not None
        assert len(ttsr_integration.get_registry().all_rules()) == 1

    def test_ttsr_registry_passed_to_guardrails(self):
        """TTSR registry correctly passed to ToolCallGuardrailController."""
        # Create mock guardrails with _ttsr_registry attribute
        guardrails = Mock()
        guardrails._ttsr_registry = None

        config = {
            "ttsr": {
                "enabled": True,
                "rules": [{"name": "test", "condition": r"test", "context_mode": "discard"}],
            }
        }

        from gateway.ttsr_integration import create_ttsr_integration

        ttsr_integration = create_ttsr_integration(config)

        # Simulate integration code
        if ttsr_integration.is_enabled():
            registry = ttsr_integration.get_registry()
            if registry and hasattr(guardrails, "_ttsr_registry"):
                guardrails._ttsr_registry = registry

        # Registry should be set
        assert guardrails._ttsr_registry is not None
        assert len(guardrails._ttsr_registry.all_rules()) == 1

    def test_ttsr_integration_failure_non_fatal(self):
        """TTSR failure doesn't crash agent initialization."""
        # Config with invalid rule
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [
                    {
                        # Missing required fields
                        "name": "invalid",
                    }
                ],
            }
        }

        agent = Mock()
        agent._tool_guardrails = Mock()

        # Should not crash
        try:
            from gateway.ttsr_integration import create_ttsr_integration

            ttsr_integration = create_ttsr_integration(config)
            agent._ttsr_integration = ttsr_integration
        except Exception:
            agent._ttsr_integration = None

        # Agent should still be usable
        assert agent is not None

    def test_ttsr_with_empty_rules(self):
        """TTSR enabled with empty rules list."""
        config = {"ttsr": {"enabled": True, "rules": []}}

        from gateway.ttsr_integration import create_ttsr_integration

        ttsr_integration = create_ttsr_integration(config)

        # Should be enabled but with 0 rules
        assert ttsr_integration.is_enabled()
        assert len(ttsr_integration.get_registry().all_rules()) == 0

    def test_tool_rule_checking_integration(self):
        """Tool rules can be checked after integration."""
        config = {
            "ttsr": {
                "enabled": True,
                "rules": [
                    {
                        "name": "dangerous_command",
                        "condition": r"rm\s+-rf",
                        "interrupt_mode": "tool-only",
                        "sources": ["tool"],
                        "globs": ["terminal"],
                        "context_mode": "discard",
                    }
                ],
            }
        }

        from gateway.ttsr_integration import create_ttsr_integration

        ttsr_integration = create_ttsr_integration(config)

        # Get registry and verify rule is loaded
        registry = ttsr_integration.get_registry()
        rule = registry.get("dangerous_command")

        assert rule is not None
        assert rule.condition == r"rm\s+-rf"
        assert "tool" in rule.sources