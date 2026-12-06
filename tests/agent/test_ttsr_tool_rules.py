"""Tests for TTSR tool rules integration."""

import pytest

from agent.tool_guardrails import ToolCallGuardrailController
from agent.ttsr_rules import TtsrRule, TtsrRegistry


class TestTtsrToolRules:
    """Tests for TTSR tool rules in ToolCallGuardrailController."""

    def test_ttsr_rule_blocks_tool_call(self):
        """TTSR rule with interrupt_mode='always' blocks tool call."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="block_secrets",
                condition=r"secret_\w+",
                sources=("tool",),
                interrupt_mode="always",
            )
        )

        controller = ToolCallGuardrailController(ttsr_registry=registry)

        # Tool call with secret in args should be blocked
        decision = controller.before_call("write_file", {"path": "/tmp/test", "content": "secret_key"})

        assert decision.action == "block"
        assert "ttsr_rule_violation_block_secrets" in decision.code

    def test_ttsr_rule_allows_when_no_match(self):
        """TTSR rule doesn't block when condition doesn't match."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="block_secrets",
                condition=r"secret_\w+",
                sources=("tool",),
                interrupt_mode="always",
            )
        )

        controller = ToolCallGuardrailController(ttsr_registry=registry)

        # Tool call without secret should be allowed
        decision = controller.before_call("write_file", {"path": "/tmp/test", "content": "normal content"})

        # Should not be blocked by TTSR (may be blocked by other guardrails)
        assert decision.action != "block" or "ttsr_rule_violation" not in decision.code

    def test_ttsr_rule_tool_specific_source(self):
        """TTSR rule with tool:<name> source only applies to that tool."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="block_terminal",
                condition=r"rm\s+-rf",
                sources=("tool:terminal",),
                interrupt_mode="always",
            )
        )

        controller = ToolCallGuardrailController(ttsr_registry=registry)

        # terminal call with rm -rf should be blocked
        decision_terminal = controller.before_call("terminal", {"command": "rm -rf /"})
        assert decision_terminal.action == "block"

        # write_file call with rm -rf should NOT be blocked (different tool)
        decision_write = controller.before_call("write_file", {"content": "rm -rf /"})
        assert decision_write.action != "block" or "ttsr_rule_violation" not in decision_write.code

    def test_ttsr_rule_path_globs(self):
        """TTSR rule with path globs only applies to matching paths."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="block_secret_files",
                condition=r".*",  # match anything
                sources=("tool",),
                globs=("/secrets/*",),
                interrupt_mode="always",
            )
        )

        controller = ToolCallGuardrailController(ttsr_registry=registry)

        # Path matching glob should be blocked
        decision_match = controller.before_call("write_file", {"path": "/secrets/api_key.txt", "content": "test"})
        assert decision_match.action == "block"

        # Path not matching glob should not be blocked
        decision_no_match = controller.before_call("write_file", {"path": "/normal/file.txt", "content": "test"})
        assert decision_no_match.action != "block" or "ttsr_rule_violation" not in decision_no_match.code

    def test_ttsr_rule_never_mode_allows(self):
        """TTSR rule with interrupt_mode='never' doesn't block."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="passive_monitor",
                condition=r"secret_\w+",
                sources=("tool",),
                interrupt_mode="never",  # passive only
            )
        )

        controller = ToolCallGuardrailController(ttsr_registry=registry)

        # Tool call with secret should NOT be blocked (passive mode)
        decision = controller.before_call("write_file", {"path": "/tmp/test", "content": "secret_key"})

        # Should not be blocked by TTSR
        assert decision.action != "block" or "ttsr_rule_violation" not in decision.code

    def test_ttsr_rule_prose_only_mode_allows_tool(self):
        """TTSR rule with interrupt_mode='prose-only' doesn't block tool calls."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="prose_only",
                condition=r"secret_\w+",
                sources=("text",),  # text source only
                interrupt_mode="prose-only",
            )
        )

        controller = ToolCallGuardrailController(ttsr_registry=registry)

        # Tool call should not be blocked (rule is for text source)
        decision = controller.before_call("write_file", {"path": "/tmp/test", "content": "secret_key"})

        # Should not be blocked by TTSR
        assert decision.action != "block" or "ttsr_rule_violation" not in decision.code

    def test_no_ttsr_registry_no_overhead(self):
        """Controller without TTSR registry works normally."""
        controller = ToolCallGuardrailController()

        # Should work normally without TTSR
        decision = controller.before_call("write_file", {"path": "/tmp/test", "content": "test"})

        # No TTSR blocking
        assert "ttsr_rule_violation" not in decision.code

    def test_disabled_ttsr_rule_ignored(self):
        """Disabled TTSR rule doesn't block."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="disabled_rule",
                condition=r"secret_\w+",
                sources=("tool",),
                interrupt_mode="always",
                enabled=False,
            )
        )

        controller = ToolCallGuardrailController(ttsr_registry=registry)

        # Tool call with secret should NOT be blocked (rule disabled)
        decision = controller.before_call("write_file", {"path": "/tmp/test", "content": "secret_key"})

        # Should not be blocked by TTSR
        assert decision.action != "block" or "ttsr_rule_violation" not in decision.code

    def test_ttsr_rule_with_multiple_conditions(self):
        """TTSR rule matches first matching condition."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="multi_match",
                condition=r"(secret|password|api_key)_\w+",
                sources=("tool",),
                interrupt_mode="always",
            )
        )

        controller = ToolCallGuardrailController(ttsr_registry=registry)

        # Should block on first match
        decision = controller.before_call("write_file", {"content": "secret_key"})
        assert decision.action == "block"

        # Should block on second alternative
        decision2 = controller.before_call("write_file", {"content": "password_123"})
        assert decision2.action == "block"

        # Should not block on non-match
        decision3 = controller.before_call("write_file", {"content": "normal_text"})
        assert decision3.action != "block" or "ttsr_rule_violation" not in decision3.code