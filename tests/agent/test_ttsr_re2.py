"""Tests for TTSR RE2 adapter (Phase 6)."""

import pytest

from agent.ttsr_re2 import (
    Re2EngineAdapter,
    Re2CompiledPattern,
    create_re2_engine,
    RE2_AVAILABLE,
)


class TestRe2Adapter:
    """Tests for RE2 adapter."""

    def test_re2_availability_check(self):
        """Can check RE2 availability."""
        engine = create_re2_engine()

        # Should be None if RE2 not available
        if not RE2_AVAILABLE:
            assert engine is None
        else:
            assert engine is not None
            assert engine.is_available() is True

    def test_fallback_when_unavailable(self):
        """Falls back gracefully when RE2 unavailable."""
        # This test works regardless of RE2 availability
        engine = create_re2_engine()

        if engine is None:
            # RE2 not available - expected behavior
            assert not RE2_AVAILABLE
        else:
            # RE2 available - test basic functionality
            assert engine.is_available()

    @pytest.mark.skipif(not RE2_AVAILABLE, reason="RE2 not installed")
    def test_re2_compile(self):
        """RE2 can compile patterns."""
        engine = Re2EngineAdapter()

        pattern = engine.compile(r"test_\w+")
        assert pattern is not None
        assert pattern.pattern() == r"test_\w+"

    @pytest.mark.skipif(not RE2_AVAILABLE, reason="RE2 not installed")
    def test_re2_search(self):
        """RE2 can search text."""
        engine = Re2EngineAdapter()

        pattern = engine.compile(r"secret_\w+")
        assert pattern is not None

        match = pattern.search("this has secret_key here")
        assert match is not None
        assert match.group(0) == "secret_key"

    @pytest.mark.skipif(not RE2_AVAILABLE, reason="RE2 not installed")
    def test_re2_unsupported_features_rejected(self):
        """RE2 rejects patterns with unsupported features."""
        engine = Re2EngineAdapter()

        # Lookaround not supported
        pattern = engine.compile(r"(?=secret)\w+")
        assert pattern is None

        # Backreferences not supported
        pattern = engine.compile(r"(secret)\1")
        assert pattern is None

    @pytest.mark.skipif(not RE2_AVAILABLE, reason="RE2 not installed")
    def test_re2_no_match(self):
        """RE2 returns None on no match."""
        engine = Re2EngineAdapter()

        pattern = engine.compile(r"notfound_\w+")
        assert pattern is not None

        match = pattern.search("text without match")
        assert match is None

    @pytest.mark.skipif(not RE2_AVAILABLE, reason="RE2 not installed")
    def test_re2_match_adapter(self):
        """RE2 match adapter works correctly."""
        engine = Re2EngineAdapter()

        pattern = engine.compile(r"(\w+)_(\d+)")
        assert pattern is not None

        match = pattern.search("test_123")
        assert match is not None
        assert match.group(0) == "test_123"
        assert match.group(1) == "test"
        assert match.group(2) == "123"

    def test_engine_with_re2_flag(self):
        """TtsrEngine can be initialized with use_re2 flag."""
        from agent.ttsr_engine import TtsrEngine

        # Should not crash even if RE2 unavailable
        engine = TtsrEngine(use_re2=True)

        # Should have _re2_engine attribute
        assert hasattr(engine, "_re2_engine")

        # If RE2 available, should be set
        if RE2_AVAILABLE:
            assert engine._re2_engine is not None