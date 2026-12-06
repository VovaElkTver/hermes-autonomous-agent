"""TTSR rules registry and schema.

Rule schema for Time-Traveling Stream Rules (TTSR) guardrails.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TtsrRule:
    """TTSR rule schema.

    Attributes:
        name: Unique rule name (required).
        condition: Regex pattern for deterministic layer (Python re syntax).
        question: Natural language question for judged layer.
        prefilter: Explicit literal substrings for prefilter optimization.
        sources: Which streams to monitor (text|thinking|tool|tool:<name>).
        globs: Path filters for tool-scope rules.
        interrupt_mode: When to abort (always|prose-only|tool-only|never).
        repeat_mode: Repeat policy (once|after-gap|always).
        repeat_gap: Gap in completed turns for after-gap mode.
        context_mode: How to handle partial output (discard|keep).
        enabled: Whether rule is active.
    """

    name: str
    condition: str | None = None
    question: str | None = None
    prefilter: tuple[str, ...] = ()
    sources: tuple[str, ...] = ("text", "tool")
    globs: tuple[str, ...] = ()
    interrupt_mode: str = "never"
    repeat_mode: str = "once"
    repeat_gap: int = 10
    context_mode: str = "discard"
    enabled: bool = True

    def __post_init__(self):
        """Validate rule schema."""
        # Must have either condition or question
        if not self.condition and not self.question:
            raise ValueError(f"Rule '{self.name}': must have 'condition' or 'question'")

        # Validate interrupt_mode
        valid_interrupt_modes = {"always", "prose-only", "tool-only", "never"}
        if self.interrupt_mode not in valid_interrupt_modes:
            raise ValueError(
                f"Rule '{self.name}': invalid interrupt_mode '{self.interrupt_mode}', "
                f"must be one of {valid_interrupt_modes}"
            )

        # Validate repeat_mode
        valid_repeat_modes = {"once", "after-gap", "always"}
        if self.repeat_mode not in valid_repeat_modes:
            raise ValueError(
                f"Rule '{self.name}': invalid repeat_mode '{self.repeat_mode}', "
                f"must be one of {valid_repeat_modes}"
            )

        # Validate context_mode
        valid_context_modes = {"discard", "keep"}
        if self.context_mode not in valid_context_modes:
            raise ValueError(
                f"Rule '{self.name}': invalid context_mode '{self.context_mode}', "
                f"must be one of {valid_context_modes}"
            )

        # Validate repeat_gap > 0
        if self.repeat_gap <= 0:
            raise ValueError(f"Rule '{self.name}': repeat_gap must be > 0, got {self.repeat_gap}")

        # Validate sources
        valid_sources = {"text", "thinking", "tool"}
        for source in self.sources:
            if not source.startswith("tool:") and source not in valid_sources:
                raise ValueError(
                    f"Rule '{self.name}': invalid source '{source}', "
                    f"must be one of {valid_sources} or 'tool:<name>'"
                )


@dataclass
class TtsrRuleState:
    """Runtime state for a TTSR rule.

    Tracks:
        last_injected_at: Turn number when rule last injected (None if never).
        injection_count: Total number of injections.
        disabled_until_turn: Turn number when rule auto-disables (None if not disabled).
        timeout_count: Consecutive timeout count (for auto-disable).
    """

    last_injected_at: int | None = None
    injection_count: int = 0
    disabled_until_turn: int | None = None
    timeout_count: int = 0


class TtsrRegistry:
    """TTSR rules registry with validation and state tracking."""

    def __init__(self):
        """Initialize empty registry."""
        self._rules: dict[str, TtsrRule] = {}
        self._states: dict[str, TtsrRuleState] = {}

    def register(self, rule: TtsrRule) -> None:
        """Register a rule.

        Args:
            rule: Rule to register.

        Raises:
            ValueError: If rule name already exists.
        """
        if rule.name in self._rules:
            raise ValueError(f"Rule '{rule.name}' already registered")

        self._rules[rule.name] = rule
        self._states[rule.name] = TtsrRuleState()
        logger.debug(f"Registered TTSR rule: {rule.name}")

    def unregister(self, name: str) -> None:
        """Unregister a rule by name.

        Args:
            name: Rule name to unregister.
        """
        if name in self._rules:
            del self._rules[name]
            if name in self._states:
                del self._states[name]
            logger.debug(f"Unregistered TTSR rule: {name}")

    def get(self, name: str) -> TtsrRule | None:
        """Get a rule by name.

        Args:
            name: Rule name.

        Returns:
            Rule or None if not found.
        """
        return self._rules.get(name)

    def get_state(self, name: str) -> TtsrRuleState | None:
        """Get runtime state for a rule.

        Args:
            name: Rule name.

        Returns:
            State or None if not found.
        """
        return self._states.get(name)

    def all_rules(self) -> list[TtsrRule]:
        """Get all registered rules.

        Returns:
            List of all rules (enabled and disabled).
        """
        return list(self._rules.values())

    def enabled_rules(self) -> list[TtsrRule]:
        """Get all enabled rules.

        Returns:
            List of enabled rules.
        """
        return [rule for rule in self._rules.values() if rule.enabled]

    def reset_for_turn(self) -> None:
        """Reset per-turn state (called at start of each turn).

        Currently no-op, but provides hook for future per-turn logic.
        """
        # Future: could reset timeout counters, etc.
        pass

    def record_injection(self, rule_name: str, turn: int) -> None:
        """Record that a rule was injected.

        Args:
            rule_name: Name of the rule.
            turn: Current turn number.
        """
        state = self._states.get(rule_name)
        if state:
            state.last_injected_at = turn
            state.injection_count += 1

    def record_timeout(self, rule_name: str) -> None:
        """Record a timeout for a rule.

        Args:
            rule_name: Name of the rule.
        """
        state = self._states.get(rule_name)
        if state:
            state.timeout_count += 1

    def reset_timeout_count(self, rule_name: str) -> None:
        """Reset timeout counter for a rule.

        Args:
            rule_name: Name of the rule.
        """
        state = self._states.get(rule_name)
        if state:
            state.timeout_count = 0

    def disable_rule_until_turn(self, rule_name: str, until_turn: int) -> None:
        """Disable a rule until a specific turn.

        Args:
            rule_name: Name of the rule.
            until_turn: Turn number to re-enable at.
        """
        state = self._states.get(rule_name)
        if state:
            state.disabled_until_turn = until_turn

    def is_rule_disabled(self, rule_name: str, current_turn: int) -> bool:
        """Check if a rule is currently disabled.

        Args:
            rule_name: Name of the rule.
            current_turn: Current turn number.

        Returns:
            True if rule is disabled.
        """
        state = self._states.get(rule_name)
        if not state or state.disabled_until_turn is None:
            return False
        return current_turn < state.disabled_until_turn

    def can_inject(self, rule_name: str, current_turn: int) -> bool:
        """Check if a rule can inject based on repeat policy.

        Args:
            rule_name: Name of the rule.
            current_turn: Current turn number.

        Returns:
            True if rule can inject.
        """
        rule = self._rules.get(rule_name)
        state = self._states.get(rule_name)

        if not rule or not state:
            return False

        # Check if disabled
        if self.is_rule_disabled(rule_name, current_turn):
            return False

        # Check repeat policy
        if rule.repeat_mode == "once":
            return state.last_injected_at is None
        elif rule.repeat_mode == "after-gap":
            if state.last_injected_at is None:
                return True
            return (current_turn - state.last_injected_at) >= rule.repeat_gap
        elif rule.repeat_mode == "always":
            # Can inject, but only once per turn (handled by caller)
            return True

        return False

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "TtsrRegistry":
        """Build registry from config dict.

        Args:
            config: Config dict with 'ttsr' section.

        Returns:
            Registry with loaded rules.
        """
        registry = cls()
        ttsr_config = config.get("ttsr", {})

        if not ttsr_config or not ttsr_config.get("enabled", False):
            logger.info("TTSR is disabled in config")
            return registry

        rules = ttsr_config.get("rules", [])
        for rule_dict in rules:
            try:
                rule = TtsrRule(**rule_dict)
                registry.register(rule)
            except (TypeError, ValueError) as e:
                logger.warning(f"Skipping invalid TTSR rule: {e}")
                continue

        logger.info(f"Loaded {len(registry.all_rules())} TTSR rules from config")
        return registry