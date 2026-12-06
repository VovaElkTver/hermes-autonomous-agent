"""TTSR persistence and repeat policy management.

Handles:
- ttsr_injection entry type in session persistence
- Restore on session load (age reset)
- Survives context compaction
- Turn counter for repeat policies
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from agent.ttsr_rules import TtsrRegistry

logger = logging.getLogger("agent.ttsr_persistence")


@dataclass
class TtsrInjectionEntry:
    """Entry for TTSR injection in session persistence.

    Attributes:
        rule_names: List of rule names that were injected.
        turn: Turn number when injection occurred.
        timestamp: Unix timestamp of injection.
    """

    rule_names: list[str]
    turn: int
    timestamp: float


class TtsrPersistence:
    """Manages TTSR state persistence and repeat policies."""

    def __init__(self, registry: TtsrRegistry):
        """Initialize persistence manager.

        Args:
            registry: TtsrRegistry instance.
        """
        self._registry = registry
        self._turn_counter = 0
        self._injection_history: list[TtsrInjectionEntry] = []

    def increment_turn(self) -> int:
        """Increment turn counter and return new value.

        Called at the start of each turn.

        Returns:
            New turn number.
        """
        self._turn_counter += 1
        return self._turn_counter

    def get_current_turn(self) -> int:
        """Get current turn number.

        Returns:
            Current turn number.
        """
        return self._turn_counter

    def record_injection(self, rule_names: list[str]) -> TtsrInjectionEntry:
        """Record that rules were injected.

        Args:
            rule_names: Names of injected rules.

        Returns:
            Injection entry.
        """
        import time

        entry = TtsrInjectionEntry(
            rule_names=rule_names,
            turn=self._turn_counter,
            timestamp=time.time(),
        )

        self._injection_history.append(entry)

        # Update registry state
        for rule_name in rule_names:
            self._registry.record_injection(rule_name, self._turn_counter)

        logger.debug(f"Recorded TTSR injection: {rule_names} at turn {self._turn_counter}")
        return entry

    def get_injection_history(self) -> list[TtsrInjectionEntry]:
        """Get injection history.

        Returns:
            List of injection entries.
        """
        return self._injection_history.copy()

    def serialize_state(self) -> dict[str, Any]:
        """Serialize TTSR state for persistence.

        Returns:
            Dict with TTSR state.
        """
        return {
            "turn_counter": self._turn_counter,
            "injection_history": [
                {
                    "rule_names": entry.rule_names,
                    "turn": entry.turn,
                    "timestamp": entry.timestamp,
                }
                for entry in self._injection_history
            ],
        }

    def restore_state(self, state: dict[str, Any]) -> None:
        """Restore TTSR state from persistence.

        Args:
            state: Serialized state dict.
        """
        self._turn_counter = state.get("turn_counter", 0)

        # Restore injection history
        self._injection_history = []
        for entry_dict in state.get("injection_history", []):
            entry = TtsrInjectionEntry(
                rule_names=entry_dict.get("rule_names", []),
                turn=entry_dict.get("turn", 0),
                timestamp=entry_dict.get("timestamp", 0.0),
            )
            self._injection_history.append(entry)

            # Update registry state (age reset per spec)
            for rule_name in entry.rule_names:
                self._registry.record_injection(rule_name, entry.turn)

        logger.info(f"Restored TTSR state: turn={self._turn_counter}, history={len(self._injection_history)} entries")

    def can_inject_rule(self, rule_name: str) -> bool:
        """Check if a rule can inject based on repeat policy.

        Args:
            rule_name: Name of the rule.

        Returns:
            True if rule can inject.
        """
        return self._registry.can_inject(rule_name, self._turn_counter)

    def get_rule_last_injection(self, rule_name: str) -> int | None:
        """Get turn number when rule last injected.

        Args:
            rule_name: Name of the rule.

        Returns:
            Turn number or None if never injected.
        """
        state = self._registry.get_state(rule_name)
        return state.last_injected_at if state else None

    def reset_for_compaction(self) -> None:
        """Reset state that should not survive compaction.

        Per spec: injected-state should survive compaction,
        but per-turn counters may need reset.
        """
        # Currently: no-op (injected state survives)
        # Future: could reset timeout counters, etc.
        pass