"""Bounded relays for agent-to-agent rooms (hermes-hive mechanism port).

One routing seam with three bounds: hop budget per room per window, fan-out cap
on distinct mentions per message, and self-exclusion. Suppressions are counted
and logged, never silent (hive PROTOCOL discipline). Pure functions + a
per-process room counter; the ingress gate lives in session_ingress.admit_message.
"""
from __future__ import annotations

import re
import time
from collections import deque
from typing import Optional

WINDOW_S = 60.0
MAX_RELAY_HOPS = 8          # admitted peer-bot turns per room per window
FANOUT_CAP = 3              # distinct mentions in one message
MENTION_RE = re.compile(r"@([\w.:-]+)")

_ROOM_HOPS: dict[str, deque] = {}
_SUPPRESSIONS: dict[str, int] = {}


def _now() -> float:
    return time.monotonic()


def relay_gate(room: str, text: str, *, self_id: Optional[str] = None,
               now: Optional[float] = None) -> Optional[str]:
    """Return None to admit, or a suppression reason. Counts a hop only when
    admitted (a suppressed relay must not consume the budget it breached)."""
    now = _now() if now is None else now
    mentions = set(MENTION_RE.findall(text or ""))
    if self_id and self_id in mentions:
        _SUPPRESSIONS[room] = _SUPPRESSIONS.get(room, 0) + 1
        return "self-exclusion"
    if len(mentions) > FANOUT_CAP:
        _SUPPRESSIONS[room] = _SUPPRESSIONS.get(room, 0) + 1
        return "fan-out cap"
    dq = _ROOM_HOPS.setdefault(room, deque())
    while dq and now - dq[0] > WINDOW_S:
        dq.popleft()
    if len(dq) >= MAX_RELAY_HOPS:
        _SUPPRESSIONS[room] = _SUPPRESSIONS.get(room, 0) + 1
        return "hop budget"
    dq.append(now)
    return None


def suppressions() -> dict[str, int]:
    """Visible suppression counters (hive: suppressions are shown, never silent)."""
    return dict(_SUPPRESSIONS)