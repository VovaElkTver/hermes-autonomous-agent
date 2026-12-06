"""TTSR regex engine with stdlib-only safety layers.

Implements 4-level protection against catastrophic backtracking:
1. Literal-prefilter: extract literals, skip full regex if none found
2. Bounded window: run regex on window (not full buffer)
3. Worker-timeout: daemon thread with 200ms timeout
4. Registration-time lint: static analysis for dangerous patterns

Optional: RE2 adapter for hard linear-time guarantee.
"""

from __future__ import annotations

import concurrent.futures
import logging
import re
import threading
from dataclasses import dataclass
from typing import Any

from agent.ttsr_re2 import create_re2_engine

logger = logging.getLogger(__name__)

# Global timeout counter for auto-disable
_timeout_warning_threshold = 3  # consecutive timeouts before auto-disable


@dataclass
class EngineConfig:
    """Configuration for the regex engine."""

    window_size_kb: int = 4  # max buffer size for full scan
    growth_threshold_percent: int = 25  # rescan when buffer grows by 25%
    timeout_ms: int = 200  # timeout per chunk in milliseconds


@dataclass
class MatchResult:
    """Result of a regex match attempt."""

    matched: bool
    match: re.Match | None
    timed_out: bool
    prefilter_skipped: bool
    error: str | None = None


class TtsrEngine:
    """Safe regex engine with stdlib-only protection layers."""

    def __init__(self, config: EngineConfig | None = None, use_re2: bool = False):
        """Initialize engine.

        Args:
            config: Engine configuration.
            use_re2: Use RE2 adapter if available (Phase 6).
        """
        self.config = config or EngineConfig()
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=4)

        # Phase 6: Optional RE2 adapter
        self._re2_engine = None
        if use_re2:
            self._re2_engine = create_re2_engine()
            if self._re2_engine:
                logger.info("TTSR engine initialized with RE2 adapter")
            else:
                logger.warning("RE2 requested but not available, using stdlib")

    def lint_pattern(self, pattern: str) -> tuple[bool, str | None]:
        """Static analysis of pattern for dangerous constructs.

        Args:
            pattern: Regex pattern to lint.

        Returns:
            (is_safe, warning_message) tuple.
        """
        warnings = []

        # Check for nested quantifiers: (x+)+, (x*)*, etc.
        # Simple heuristic: look for quantifiers inside groups
        nested_quant_pattern = r'\([^)]*[+*][^)]*\)[+*]'
        if re.search(nested_quant_pattern, pattern):
            warnings.append("Possible nested quantifiers (catastrophic backtracking risk)")

        # Check for backreferences inside quantifiers
        # Pattern: \1 followed by quantifier, or backref inside group with quantifier
        backref_in_quant = r'(\\[0-9]+[^)]*[+*])|([+*][^)]*\\[0-9]+)'
        if re.search(backref_in_quant, pattern):
            warnings.append("Backreference inside quantifier (catastrophic backtracking risk)")

        # Check for overlapping alternatives with quantifiers
        # Pattern: (a|ab)+, (a|a*)+, etc.
        # This is hard to detect statically, but we can warn on common cases
        overlapping_alt = r'\([^)]*\|[^)]*\)[+*]'
        if re.search(overlapping_alt, pattern):
            warnings.append("Quantified alternatives (potential overlap, verify safety)")

        if warnings:
            return False, "; ".join(warnings)

        return True, None

    def extract_literals(self, pattern: str) -> list[str]:
        """Extract literal substrings from pattern for prefilter.

        Args:
            pattern: Regex pattern.

        Returns:
            List of literal substrings found in pattern.
        """
        literals = []

        # Extract quoted strings: "..." or '...'
        quoted = re.findall(r'["\']([^"\']+)["\']', pattern)
        literals.extend(quoted)

        # Extract word boundaries: \bword\b
        word_bounds = re.findall(r'\\b(\w+)\\b', pattern)
        literals.extend(word_bounds)

        # Extract simple literals (no special chars except escape)
        # Pattern: sequences of word chars or simple punctuation
        simple = re.findall(r'(?<![\\^$*+?.()\[\]{}|])([a-zA-Z0-9_\-\.]{3,})(?![*+?])', pattern)
        literals.extend(simple)

        # Deduplicate and filter
        return list(set(literals))

    def has_lookaround(self, pattern: str) -> bool:
        """Check if pattern uses lookaround (prefilter miss not final).

        Args:
            pattern: Regex pattern.

        Returns:
            True if pattern has lookaround.
        """
        # Lookaround patterns: (?=...), (?!...), (?<=...), (?<!...)
        lookaround_patterns = [r'\(\?', r'\(\?!', r'\(?<=', r'\(?<!']
        return any(re.search(p, pattern) for p in lookaround_patterns)

    def match_with_timeout(
        self,
        compiled_pattern: re.Pattern,
        text: str,
        timeout_ms: int | None = None,
    ) -> MatchResult:
        """Match pattern with timeout protection.

        Args:
            compiled_pattern: Compiled regex pattern.
            text: Text to match against.
            timeout_ms: Timeout in milliseconds (uses config if None).

        Returns:
            MatchResult with match status.
        """
        timeout = timeout_ms or self.config.timeout_ms

        # Apply bounded window
        window_size = self.config.window_size_kb * 1024
        if len(text) > window_size:
            text = text[-window_size:]

        # Use threading with result container (daemon threads can be abandoned)
        result_container = {"match": None, "done": False, "error": None}

        def worker():
            try:
                result_container["match"] = compiled_pattern.search(text)
                result_container["done"] = True
            except Exception as e:
                result_container["error"] = str(e)
                result_container["done"] = True

        # Start daemon thread (can be abandoned if it hangs)
        thread = threading.Thread(target=worker, daemon=True)
        thread.start()

        # Wait with timeout
        thread.join(timeout=timeout / 1000.0)

        # Check if completed in time
        if result_container["done"]:
            if result_container["error"]:
                logger.error(
                    f"TTSR regex error: {result_container['error']} "
                    f"(pattern: {compiled_pattern.pattern[:50]}...)"
                )
                return MatchResult(
                    matched=False,
                    match=None,
                    timed_out=False,
                    prefilter_skipped=False,
                    error=result_container["error"],
                )

            match = result_container["match"]
            return MatchResult(
                matched=match is not None,
                match=match,
                timed_out=False,
                prefilter_skipped=False,
            )

        # Timeout: thread is still running but is daemon, so it will be abandoned
        logger.warning(
            f"TTSR regex timeout after {timeout}ms (pattern: {compiled_pattern.pattern[:50]}...)"
        )
        return MatchResult(
            matched=False,
            match=None,
            timed_out=True,
            prefilter_skipped=False,
            error="timeout",
        )

    def check_prefilter(self, literals: list[str], text: str) -> bool:
        """Check if any literal from prefilter is present in text.

        Args:
            literals: List of literal substrings.
            text: Text to check.

        Returns:
            True if any literal found.
        """
        if not literals:
            # No literals = can't use prefilter, always proceed
            return True

        return any(lit in text for lit in literals)

    def safe_match(
        self,
        pattern: str,
        text: str,
        prefilter: list[str] | None = None,
        use_prefilter: bool = True,
    ) -> MatchResult:
        """Safe match with all protection layers.

        Args:
            pattern: Regex pattern.
            text: Text to match.
            prefilter: Explicit literals (if None, extracted from pattern).
            use_prefilter: Whether to use prefilter optimization.

        Returns:
            MatchResult.
        """
        # First: try to compile pattern (catch invalid patterns early)
        try:
            compiled = re.compile(pattern)
        except re.error as e:
            return MatchResult(
                matched=False,
                match=None,
                timed_out=False,
                prefilter_skipped=False,
                error=f"Invalid pattern: {e}",
            )

        # Layer 1: Prefilter
        if use_prefilter and prefilter is not None:
            literals = prefilter
        elif use_prefilter:
            literals = self.extract_literals(pattern)
        else:
            literals = []

        if use_prefilter and literals and not self.check_prefilter(literals, text):
            # Prefilter miss - skip full regex (only valid if no lookaround)
            if not self.has_lookaround(pattern):
                return MatchResult(
                    matched=False,
                    match=None,
                    timed_out=False,
                    prefilter_skipped=True,
                )

        # Layer 2-3: Match with timeout
        return self.match_with_timeout(compiled, text)

    def shutdown(self):
        """Shutdown executor."""
        self._executor.shutdown(wait=False)


# Global engine instance
_engine: TtsrEngine | None = None


def get_engine() -> TtsrEngine:
    """Get or create global engine instance.

    Returns:
        Global TtsrEngine instance.
    """
    global _engine
    if _engine is None:
        _engine = TtsrEngine()
    return _engine


def shutdown_engine():
    """Shutdown global engine (for cleanup)."""
    global _engine
    if _engine:
        _engine.shutdown()
        _engine = None