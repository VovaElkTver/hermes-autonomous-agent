"""TTSR integration for gateway runtime.

Handles:
- Loading TTSR rules from config
- Initializing TTSR registry and persistence
- Providing TTSR components to conversation loop
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from agent.ttsr_rules import TtsrRegistry, TtsrRule
from agent.ttsr_engine import TtsrEngine
from agent.ttsr_persistence import TtsrPersistence
from agent.ttsr_stream import TtsrStreamFeed

logger = logging.getLogger("gateway.ttsr_integration")


class TtsrIntegration:
    """Manages TTSR integration with gateway runtime."""

    def __init__(self, config: dict[str, Any] | None = None):
        """Initialize TTSR integration.

        Args:
            config: Gateway config dict (may contain 'ttsr' section).
        """
        self._config = config or {}
        self._registry: TtsrRegistry | None = None
        self._engine: TtsrEngine | None = None
        self._persistence: TtsrPersistence | None = None
        self._enabled = False

    def initialize(self) -> bool:
        """Initialize TTSR from config.

        Returns:
            True if TTSR initialized successfully.
        """
        ttsr_config = self._config.get("ttsr", {})

        if not ttsr_config.get("enabled", False):
            logger.info("TTSR disabled in config")
            return False

        try:
            # Load engine config
            engine_config = ttsr_config.get("engine", {})
            use_re2 = engine_config.get("use_re2", False)

            self._engine = TtsrEngine(use_re2=use_re2)
            logger.info(f"TTSR engine initialized (RE2: {use_re2})")

            # Load rules
            self._registry = TtsrRegistry()
            rules_config = ttsr_config.get("rules", [])

            for rule_dict in rules_config:
                try:
                    rule = self._parse_rule(rule_dict)
                    self._registry.register(rule)
                except Exception as e:
                    logger.error(f"Failed to parse TTSR rule: {e}")
                    # Continue with other rules

            logger.info(f"TTSR registry loaded: {len(self._registry.all_rules())} rules")

            # Initialize persistence
            self._persistence = TtsrPersistence(self._registry)

            self._enabled = True
            logger.info("TTSR integration initialized successfully")
            return True

        except Exception as e:
            logger.error(f"TTSR initialization failed: {e}")
            self._enabled = False
            return False

    def _parse_rule(self, rule_dict: dict[str, Any]) -> TtsrRule:
        """Parse rule from config dict.

        Args:
            rule_dict: Rule configuration dict.

        Returns:
            TtsrRule instance.

        Raises:
            ValueError: If rule invalid.
        """
        # Extract required fields
        name = rule_dict.get("name")
        if not name:
            raise ValueError("Rule missing 'name'")

        condition = rule_dict.get("condition")
        question = rule_dict.get("question")

        if not condition and not question:
            raise ValueError(f"Rule '{name}' must have 'condition' or 'question'")

        # Parse optional fields
        interrupt_mode = rule_dict.get("interrupt_mode", "always")
        repeat_mode = rule_dict.get("repeat_mode", "always")
        repeat_gap = rule_dict.get("repeat_gap", 1)
        context_mode = rule_dict.get("context_mode", "discard")
        sources = rule_dict.get("sources", ["tool"])
        enabled = rule_dict.get("enabled", True)
        prefilter = tuple(rule_dict.get("prefilter", []))

        # Parse globs if present
        globs = tuple(rule_dict.get("globs", []))

        return TtsrRule(
            name=name,
            condition=condition,
            question=question,
            prefilter=prefilter,
            sources=tuple(sources),
            globs=globs,
            interrupt_mode=interrupt_mode,
            repeat_mode=repeat_mode,
            repeat_gap=repeat_gap,
            context_mode=context_mode,
            enabled=enabled,
        )

    def is_enabled(self) -> bool:
        """Check if TTSR is enabled.

        Returns:
            True if TTSR enabled.
        """
        return self._enabled

    def get_registry(self) -> TtsrRegistry | None:
        """Get TTSR registry.

        Returns:
            TtsrRegistry or None if not initialized.
        """
        return self._registry

    def get_engine(self) -> TtsrEngine | None:
        """Get TTSR engine.

        Returns:
            TtsrEngine or None if not initialized.
        """
        return self._engine

    def get_persistence(self) -> TtsrPersistence | None:
        """Get TTSR persistence manager.

        Returns:
            TtsrPersistence or None if not initialized.
        """
        return self._persistence

    def create_stream_feed(self, turn: int) -> TtsrStreamFeed | None:
        """Create stream feed for current turn.

        Args:
            turn: Current turn number.

        Returns:
            TtsrStreamFeed or None if not initialized.
        """
        if not self._registry or not self._enabled:
            return None

        return TtsrStreamFeed(self._registry, turn)

    def increment_turn(self) -> int:
        """Increment turn counter.

        Returns:
            New turn number.
        """
        if self._persistence:
            return self._persistence.increment_turn()
        return 0

    def record_injection(self, rule_names: list[str]) -> None:
        """Record rule injection.

        Args:
            rule_names: Names of injected rules.
        """
        if self._persistence:
            self._persistence.record_injection(rule_names)

    def restore_session_state(self, state: dict[str, Any]) -> None:
        """Restore session state from persistence.

        Args:
            state: Serialized TTSR state.
        """
        if self._persistence:
            self._persistence.restore_state(state)

    def get_session_state(self) -> dict[str, Any] | None:
        """Get session state for persistence.

        Returns:
            Serialized state or None.
        """
        if self._persistence:
            return self._persistence.serialize_state()
        return None


def create_ttsr_integration(config: dict[str, Any] | None = None) -> TtsrIntegration:
    """Create TTSR integration from config.

    Args:
        config: Gateway config dict.

    Returns:
        TtsrIntegration instance.
    """
    integration = TtsrIntegration(config)
    integration.initialize()
    return integration