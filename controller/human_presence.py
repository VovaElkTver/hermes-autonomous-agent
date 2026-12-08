"""controller.human_presence — track human availability and activity for autonomy gating.

The controller must not block indefinitely on a human who is absent or asleep:
this module provides deterministic signals about whether the human is available
to respond to gates, approvals, and interactive prompts.

Timestamps are persisted in a dedicated file (not state.db) to keep the idle
beat zero-SQL (doctrine 28.10), mirroring the wake.py pattern.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

# Sleep detection: if no activity for this many seconds, treat as sleeping.
# Default 4 hours (14400s) — conservative threshold that distinguishes "brief
# absence" (meeting, lunch) from "gone for the night".
SLEEP_THRESHOLD_S = 14400.0

# File path for activity tracking (same pattern as wake.py: overrideable for tests)
ENV_OVERRIDE = "HERMES_CONTROLLER_HUMAN_PRESENCE"


def _activity_path() -> Path:
    """Resolve the activity file path (test override or production default)."""
    override = os.environ.get(ENV_OVERRIDE)
    if override:
        return Path(override)
    from hermes_constants import get_hermes_home
    return get_hermes_home() / "controller.human_activity"


def last_activity() -> float:
    """Return the timestamp of the last observed human activity.

    Reads a single float (unix timestamp) from the activity file. If the file
    is missing or unreadable, returns 0.0 (epoch = never seen).

    This is deliberately cheap: one tiny file read, no SQL, no blocking.
    """
    try:
        text = _activity_path().read_text(encoding="ascii").strip()
        return float(text)
    except (OSError, ValueError):
        return 0.0


def record_activity(timestamp: float | None = None) -> None:
    """Record human activity at the given timestamp (default: now).

    Called by the gateway or CLI whenever we observe human input (message sent,
    command received, approval given, etc.). Writes atomically (tmp + rename)
    so concurrent readers never see a partial file.
    """
    if timestamp is None:
        timestamp = time.time()
    p = _activity_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(str(timestamp), encoding="ascii")
        os.replace(tmp, p)
    except OSError:
        # Best-effort: if we can't record activity, don't crash the caller.
        pass


def available() -> bool:
    """Return True if the human is considered available for interaction.

    A human is available if they have been active within the last
    ``SLEEP_THRESHOLD_S`` seconds. This is a coarse gate: the controller
    uses it to decide whether to wait for human input or proceed with
    autonomous fallbacks (e.g., defer gates, escalate to alternate approver).

    Returns False if activity was never recorded (0.0) or is too old.
    """
    ts = last_activity()
    if ts <= 0.0:
        return False
    age = time.time() - ts
    return age < SLEEP_THRESHOLD_S


def is_sleeping() -> bool:
    """Return True if the human appears to be sleeping or long absent.

    Inverse of ``available()`` with explicit naming for code clarity:
    the controller treats sleeping humans as offline for gating purposes
    (no blocking waits, defer to queue, skip interactive prompts).
    """
    return not available()