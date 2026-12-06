"""TTSR regex layer with streaming support.

Feed-based regex matching during streaming output, with throttling
and bounded windows per spec section 1.1.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from agent.ttsr_engine import get_engine
from agent.ttsr_rules import TtsrRegistry

logger = logging.getLogger("agent.ttsr_stream")


@dataclass
class StreamMatchResult:
    """Result of streaming regex match."""

    matched: bool
    rule_name: str | None = None
    match_text: str | None = None
    timed_out: bool = False


class TtsrStreamFeed:
    """Streaming TTSR regex matcher with throttling.

    Feeds streaming text chunks and checks regex rules with:
    - Bounded windows (rescan only when buffer grows 25%)
    - Line-based window for rules without \\n
    - Final whole-buffer check on block end
    """

    def __init__(
        self,
        registry: TtsrRegistry,
        turn: int,
        window_size_kb: int = 4,
        growth_threshold_percent: int = 25,
    ):
        """Initialize stream feed.

        Args:
            registry: TtsrRegistry with text rules.
            turn: Current turn number.
            window_size_kb: Max buffer size for full scan.
            growth_threshold_percent: Rescan when buffer grows by this %.
        """
        self._registry = registry
        self._turn = turn
        self._window_size = window_size_kb * 1024
        self._growth_threshold = growth_threshold_percent / 100.0

        # Buffer state
        self._buffer = ""
        self._last_full_scan_len = 0
        self._last_line_start = 0

        # Get text rules
        self._text_rules = [
            rule for rule in registry.enabled_rules()
            if "text" in rule.sources or "thinking" in rule.sources
        ]

    def feed(self, chunk: str) -> StreamMatchResult | None:
        """Feed a streaming chunk and check rules.

        Args:
            chunk: New text chunk from stream.

        Returns:
            StreamMatchResult if rule matched, None otherwise.
        """
        if not self._text_rules:
            # No text rules = no overhead
            return None

        self._buffer += chunk

        # Throttling: only rescan when buffer grows enough
        buffer_growth = len(self._buffer) - self._last_full_scan_len
        if buffer_growth < self._window_size * self._growth_threshold:
            # Not enough growth, check only new content from last line start
            check_from = self._last_line_start
        else:
            # Enough growth, full scan
            check_from = 0

        # Check rules
        for rule in self._text_rules:
            if not self._registry.can_inject(rule.name, self._turn):
                continue

            # Extract text to check (bounded window)
            text_to_check = self._buffer[check_from:]
            if len(text_to_check) > self._window_size:
                text_to_check = text_to_check[-self._window_size:]

            # Match with engine
            engine = get_engine()
            result = engine.safe_match(rule.condition, text_to_check, use_prefilter=True)

            if result.matched:
                # Rule matched
                self._last_full_scan_len = len(self._buffer)

                # Check interrupt mode
                if rule.interrupt_mode in ("always", "prose-only"):
                    return StreamMatchResult(
                        matched=True,
                        rule_name=rule.name,
                        match_text=result.match.group(0) if result.match else None,
                        timed_out=result.timed_out,
                    )
                # else: interrupt_mode="never" - passive only, don't abort

        # Update line start for next check
        last_newline = self._buffer.rfind("\n")
        if last_newline != -1:
            self._last_line_start = last_newline + 1

        return None

    def finalize(self) -> StreamMatchResult | None:
        """Final whole-buffer check on block end.

        Catches cross-line matches that were missed during streaming.

        Returns:
            StreamMatchResult if rule matched, None otherwise.
        """
        if not self._text_rules:
            return None

        # Full buffer scan
        for rule in self._text_rules:
            if not self._registry.can_inject(rule.name, self._turn):
                continue

            engine = get_engine()
            result = engine.safe_match(rule.condition, self._buffer, use_prefilter=True)

            if result.matched:
                if rule.interrupt_mode in ("always", "prose-only"):
                    return StreamMatchResult(
                        matched=True,
                        rule_name=rule.name,
                        match_text=result.match.group(0) if result.match else None,
                        timed_out=result.timed_out,
                    )

        return None

    def reset(self):
        """Reset buffer state for new stream."""
        self._buffer = ""
        self._last_full_scan_len = 0
        self._last_line_start = 0