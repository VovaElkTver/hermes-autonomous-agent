"""Bounded-relay gate: hop budget, fan-out cap, self-exclusion, visible counters."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from gateway.relay_budget import (FANOUT_CAP, MAX_RELAY_HOPS,
                                  relay_gate, suppressions)


def _fresh(room):
    import gateway.relay_budget as rb
    rb._ROOM_HOPS.pop(room, None)
    rb._SUPPRESSIONS.pop(room, None)
    return rb


def test_hop_budget_caps_then_window_slides():
    rb = _fresh("r1")
    t0 = 1000.0
    for i in range(MAX_RELAY_HOPS):
        assert rb.relay_gate("r1", "@a hi", now=t0 + i) is None
    assert rb.relay_gate("r1", "@a hi", now=t0 + MAX_RELAY_HOPS) == "hop budget"
    # after the window slides, budget frees up
    assert rb.relay_gate("r1", "@a hi", now=t0 + 61 + MAX_RELAY_HOPS) is None


def test_fanout_cap_and_self_exclusion():
    _fresh("r2")
    four = " ".join(f"@agent{i}" for i in range(FANOUT_CAP + 1))
    assert relay_gate("r2", four, now=1.0) == "fan-out cap"
    assert relay_gate("r2", "@me and @agent1", self_id="me", now=2.0) == "self-exclusion"
    assert relay_gate("r2", "@agent1 ok", now=3.0) is None


def test_suppressions_visible_not_silent():
    rb = _fresh("r3")
    rb.relay_gate("r3", "@me", self_id="me", now=1.0)
    rb.relay_gate("r3", "@me", self_id="me", now=2.0)
    assert rb.suppressions().get("r3") == 2