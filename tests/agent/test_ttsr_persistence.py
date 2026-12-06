"""Tests for TTSR persistence and repeat policies."""

import pytest
import time

from agent.ttsr_persistence import TtsrPersistence, TtsrInjectionEntry
from agent.ttsr_rules import TtsrRule, TtsrRegistry


class TestTtsrPersistence:
    """Tests for TtsrPersistence."""

    def test_increment_turn(self):
        """Turn counter increments."""
        registry = TtsrRegistry()
        persistence = TtsrPersistence(registry)

        assert persistence.get_current_turn() == 0

        turn1 = persistence.increment_turn()
        assert turn1 == 1

        turn2 = persistence.increment_turn()
        assert turn2 == 2

    def test_record_injection(self):
        """Can record injection."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="test_rule", condition=r"test"))

        persistence = TtsrPersistence(registry)
        persistence.increment_turn()  # turn 1

        entry = persistence.record_injection(["test_rule"])

        assert entry.rule_names == ["test_rule"]
        assert entry.turn == 1
        assert entry.timestamp > 0

    def test_injection_history(self):
        """Injection history tracked."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="rule1", condition=r"test1"))
        registry.register(TtsrRule(name="rule2", condition=r"test2"))

        persistence = TtsrPersistence(registry)

        persistence.increment_turn()
        persistence.record_injection(["rule1"])

        persistence.increment_turn()
        persistence.record_injection(["rule2"])

        history = persistence.get_injection_history()

        assert len(history) == 2
        assert history[0].rule_names == ["rule1"]
        assert history[1].rule_names == ["rule2"]

    def test_serialize_state(self):
        """Can serialize state."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="test", condition=r"test"))

        persistence = TtsrPersistence(registry)
        persistence.increment_turn()
        persistence.record_injection(["test"])

        state = persistence.serialize_state()

        assert state["turn_counter"] == 1
        assert len(state["injection_history"]) == 1
        assert state["injection_history"][0]["rule_names"] == ["test"]

    def test_restore_state(self):
        """Can restore state."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="test", condition=r"test"))

        persistence = TtsrPersistence(registry)
        persistence.increment_turn()
        persistence.record_injection(["test"])

        # Serialize
        state = persistence.serialize_state()

        # Create new persistence and restore
        registry2 = TtsrRegistry()
        registry2.register(TtsrRule(name="test", condition=r"test"))
        persistence2 = TtsrPersistence(registry2)
        persistence2.restore_state(state)

        assert persistence2.get_current_turn() == 1
        assert len(persistence2.get_injection_history()) == 1

    def test_can_inject_rule(self):
        """Can check if rule can inject."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="once_rule", condition=r"test", repeat_mode="once"))

        persistence = TtsrPersistence(registry)
        persistence.increment_turn()

        # First injection allowed
        assert persistence.can_inject_rule("once_rule") is True

        # Record injection
        persistence.record_injection(["once_rule"])

        # Second injection blocked
        assert persistence.can_inject_rule("once_rule") is False

    def test_after_gap_policy(self):
        """After-gap policy works."""
        registry = TtsrRegistry()
        registry.register(
            TtsrRule(
                name="gap_rule",
                condition=r"test",
                repeat_mode="after-gap",
                repeat_gap=2,
            )
        )

        persistence = TtsrPersistence(registry)

        # Turn 1: first injection
        persistence.increment_turn()
        assert persistence.can_inject_rule("gap_rule") is True
        persistence.record_injection(["gap_rule"])

        # Turn 2: too soon (gap=2)
        persistence.increment_turn()
        assert persistence.can_inject_rule("gap_rule") is False

        # Turn 3: gap satisfied (3 - 1 = 2 >= 2)
        persistence.increment_turn()
        assert persistence.can_inject_rule("gap_rule") is True

    def test_get_rule_last_injection(self):
        """Can get last injection turn."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="test", condition=r"test"))

        persistence = TtsrPersistence(registry)

        # Never injected
        assert persistence.get_rule_last_injection("test") is None

        # Inject at turn 5
        persistence.increment_turn()  # 1
        persistence.increment_turn()  # 2
        persistence.increment_turn()  # 3
        persistence.increment_turn()  # 4
        persistence.increment_turn()  # 5
        persistence.record_injection(["test"])

        assert persistence.get_rule_last_injection("test") == 5

    def test_reset_for_compaction(self):
        """Reset for compaction (currently no-op)."""
        registry = TtsrRegistry()
        persistence = TtsrPersistence(registry)

        persistence.increment_turn()
        persistence.record_injection(["test"])

        # Reset (should not clear history)
        persistence.reset_for_compaction()

        # History should survive
        assert len(persistence.get_injection_history()) == 1

    def test_multiple_injections_same_turn(self):
        """Multiple injections in same turn tracked."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="rule1", condition=r"test1"))
        registry.register(TtsrRule(name="rule2", condition=r"test2"))

        persistence = TtsrPersistence(registry)
        persistence.increment_turn()

        # Inject both rules
        persistence.record_injection(["rule1", "rule2"])

        history = persistence.get_injection_history()
        assert len(history) == 1
        assert set(history[0].rule_names) == {"rule1", "rule2"}

    def test_state_survives_serialization_roundtrip(self):
        """State survives serialize/restore roundtrip."""
        registry = TtsrRegistry()
        registry.register(TtsrRule(name="test", condition=r"test", repeat_mode="once"))

        persistence = TtsrPersistence(registry)
        persistence.increment_turn()
        persistence.increment_turn()
        persistence.record_injection(["test"])

        # Serialize
        state = persistence.serialize_state()

        # Restore in new instance
        registry2 = TtsrRegistry()
        registry2.register(TtsrRule(name="test", condition=r"test", repeat_mode="once"))
        persistence2 = TtsrPersistence(registry2)
        persistence2.restore_state(state)

        # State should match
        assert persistence2.get_current_turn() == 2
        assert len(persistence2.get_injection_history()) == 1

        # Repeat policy should be enforced
        assert persistence2.can_inject_rule("test") is False