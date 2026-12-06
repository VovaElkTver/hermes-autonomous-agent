"""Optional RE2 adapter for TTSR engine.

Provides RE2-based regex matching with hard linear-time guarantee.
Requires google-re2 or system RE2 library.

If RE2 is unavailable, gracefully falls back to stdlib engine.
"""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger("agent.ttsr_re2")

# Try to import RE2
try:
    import google.re2 as re2

    RE2_AVAILABLE = True
    logger.info("RE2 adapter available (google.re2)")
except ImportError:
    try:
        import re2

        RE2_AVAILABLE = True
        logger.info("RE2 adapter available (re2)")
    except ImportError:
        RE2_AVAILABLE = False
        logger.debug("RE2 not available, using stdlib fallback")


class Re2EngineAdapter:
    """RE2-based engine adapter with stdlib fallback.

    RE2 provides:
    - Hard linear-time guarantee
    - No backtracking (no catastrophic backtracking possible)
    - No lookaround or backreferences support

    If RE2 is unavailable, falls back to stdlib re module.
    """

    def __init__(self):
        """Initialize RE2 adapter."""
        self._use_re2 = RE2_AVAILABLE
        if not self._use_re2:
            logger.warning("RE2 adapter initialized but RE2 unavailable, using stdlib")

    def compile(self, pattern: str) -> Re2CompiledPattern | None:
        """Compile regex pattern.

        Args:
            pattern: Regex pattern string.

        Returns:
            Re2CompiledPattern if RE2 available, None otherwise.
        """
        if not self._use_re2:
            return None

        try:
            # RE2 doesn't support lookaround/backrefs
            # Pre-check for unsupported features
            if self._has_unsupported_features(pattern):
                logger.warning(f"Pattern has unsupported RE2 features: {pattern}")
                return None

            compiled = re2.compile(pattern)
            return Re2CompiledPattern(compiled, pattern, use_re2=True)
        except Exception as e:
            logger.error(f"RE2 compile failed for {pattern}: {e}")
            return None

    def _has_unsupported_features(self, pattern: str) -> bool:
        """Check if pattern uses features RE2 doesn't support.

        RE2 doesn't support:
        - Lookaround (?=, ?!, ?<=, ?<!)
        - Backreferences (\\1, \\k<name>)
        - Lookahead assertions in some forms

        Args:
            pattern: Regex pattern.

        Returns:
            True if pattern has unsupported features.
        """
        # Check for lookaround
        if re.search(r"\(\?[=!]", pattern):
            return True

        # Check for backreferences
        if re.search(r"\\[1-9]", pattern) or re.search(r"\\k<", pattern):
            return True

        return False

    def is_available(self) -> bool:
        """Check if RE2 is available.

        Returns:
            True if RE2 is available.
        """
        return self._use_re2


class Re2CompiledPattern:
    """Compiled RE2 pattern wrapper."""

    def __init__(self, compiled: Any, pattern_str: str, use_re2: bool):
        """Initialize compiled pattern.

        Args:
            compiled: Compiled RE2 pattern object.
            pattern_str: Original pattern string.
            use_re2: Whether RE2 is used.
        """
        self._compiled = compiled
        self._pattern_str = pattern_str
        self._use_re2 = use_re2

    def search(self, text: str) -> re.Match | None:
        """Search for pattern in text.

        Args:
            text: Text to search.

        Returns:
            Match object if found, None otherwise.
        """
        try:
            if self._use_re2:
                match = self._compiled.search(text)
                if match:
                    # Convert RE2 match to stdlib Match-like object
                    return Re2MatchAdapter(match, text, self._pattern_str)
                return None
            else:
                # Fallback to stdlib
                return re.search(self._pattern_str, text)
        except Exception as e:
            logger.error(f"RE2 search failed: {e}")
            return None

    def pattern(self) -> str:
        """Get pattern string.

        Returns:
            Pattern string.
        """
        return self._pattern_str


class Re2MatchAdapter:
    """Adapter to make RE2 match look like stdlib re.Match."""

    def __init__(self, re2_match: Any, text: str, pattern: str):
        """Initialize match adapter.

        Args:
            re2_match: RE2 match object.
            text: Original text.
            pattern: Pattern string.
        """
        self._re2_match = re2_match
        self._text = text
        self._pattern = pattern

    def group(self, n: int = 0) -> str | None:
        """Get group by number or name.

        Args:
            n: Group number or name.

        Returns:
            Group string or None.
        """
        try:
            if isinstance(n, int):
                return self._re2_match.group(n)
            else:
                return self._re2_match.group(n)
        except Exception:
            return None

    def start(self, n: int = 0) -> int:
        """Get start position of group.

        Args:
            n: Group number or name.

        Returns:
            Start position.
        """
        try:
            return self._re2_match.start(n)
        except Exception:
            return -1

    def end(self, n: int = 0) -> int:
        """Get end position of group.

        Args:
            n: Group number or name.

        Returns:
            End position.
        """
        try:
            return self._re2_match.end(n)
        except Exception:
            return -1

    def span(self, n: int = 0) -> tuple[int, int]:
        """Get span of group.

        Args:
            n: Group number or name.

        Returns:
            (start, end) tuple.
        """
        return (self.start(n), self.end(n))

    def groupdict(self) -> dict[str, str]:
        """Get all named groups as dict.

        Returns:
            Dict of group name -> value.
        """
        try:
            # RE2 doesn't have groupdict, manually extract
            # This is a limitation
            return {}
        except Exception:
            return {}


def create_re2_engine() -> Re2EngineAdapter | None:
    """Create RE2 engine adapter if available.

    Returns:
        Re2EngineAdapter if RE2 available, None otherwise.
    """
    if not RE2_AVAILABLE:
        return None

    return Re2EngineAdapter()