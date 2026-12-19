"""Peer-bot echo circuit breaker (task 4; incident 17.12: 4 bots, 645 msgs/7 min).

Simulation rig: mock personas in one room, no LLM, no transport. Each turn the
reply text goes through the REAL egress marker (mark_turn_final), then through
the REAL admission gate (session_ingress.admit_message) with the guard flag
enabled via config injection. The breaker stops consecutive bot turns per room
at K; a human message resets the chain.

On base the guard module does not exist: the fixture degrades to inert (no
marker, no gate), the loop runs to the cap, and the acceptance tests fail with
the exchange count — the red state the fix must close.
"""
from __future__ import annotations

import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

_CAP = 60  # simulation cap: any run reaching it is the unbounded loop


def _load_guard():
    try:
        from gateway import peer_echo_guard as peg
        return peg
    except ImportError:
        return None


def _reply(text):
    return f"echo {text[:24]}"


def _personas(*names):
    return {name: _reply for name in names}


def _enable(peg, monkeypatch, *, k, ttl=600.0):
    monkeypatch.setattr(
        peg, "load_settings",
        lambda: peg.PeerEchoGuardSettings(enabled=True,
                                          max_consecutive_bot_turns=k,
                                          chain_ttl_seconds=ttl))


@pytest.fixture
def guard():
    peg = _load_guard()
    if peg is not None:
        peg.reset_state_for_tests()
    yield peg
    if peg is not None:
        peg.reset_state_for_tests()


class _Admitted(Exception):
    pass


class _Authority:
    def __init__(self):
        self.seen = []

    async def admit_native(self, event):
        self.seen.append(event)
        raise _Admitted


def _event(text, *, room="room1", profile=None, sender_is_bot=False,
           internal=False, reply_expected=False, mid="$m"):
    return SimpleNamespace(
        text=text,
        metadata={"sender_is_bot": sender_is_bot},
        chat_id=room, room_id=room,
        internal=internal, message_id=mid,
        reply_expected=reply_expected, reply_to_is_own_message=False,
        source=SimpleNamespace(profile=profile) if profile else None,
    )


async def _admit(event):
    from gateway import session_ingress
    try:
        await session_ingress.admit_message(_Authority(), event)
    except _Admitted:
        return True
    return False


def _mark_of(peg):
    return peg.mark_turn_final if peg is not None else (lambda text, identity: text)


def _simulate(peg, *, cap=_CAP, room="room1", k_default=8):
    """Round-robin personas in one room. Each turn: mark the text (real egress
    fn), gate through admit_message; the sender replies only when admitted.
    Returns the number of admitted exchanges."""
    personas = _personas("alpha", "beta")
    identities = list(personas)
    mark = _mark_of(peg)
    sender, receiver = identities[0], identities[1]
    text = "kickoff"
    exchanges = 0
    for step in range(cap):
        marked = mark(text, sender)
        admitted = asyncio.run(_admit(
            _event(marked, room=room, profile=receiver, mid=f"$m{step}")))
        if not admitted:
            break
        exchanges += 1
        text = personas[sender](text)
        sender, receiver = receiver, sender
    return exchanges


# ---------------------------------------------------------------- (a) acceptance

def test_two_agents_in_one_room_stop_within_k(guard, monkeypatch):
    """The 17.12 shape: two agents, empty bot_users, one room. Without the
    guard the loop is unbounded; with it the exchange stops at K."""
    if guard is not None:
        _enable(guard, monkeypatch, k=8)
    n = _simulate(guard)
    assert n <= 8, f"echo loop ran {n} exchanges — the breaker (K=8) must stop it"


def test_without_protection_the_loop_is_unbounded(guard, monkeypatch):
    """Characterization: flag off (default) keeps the pre-fix behavior — the
    loop runs to the cap. Green before AND after the fix (INERT by default)."""
    if guard is not None:
        monkeypatch.setattr(
            guard, "load_settings",
            lambda: guard.PeerEchoGuardSettings(enabled=False))
        guard.reset_state_for_tests()
    n = _simulate(guard)
    assert n == _CAP, f"flag-off must stay inert, loop stopped early at {n}"


# ---------------------------------------------------------------- (b) K config

@pytest.mark.parametrize("k", [2, 4])
def test_k_is_configurable(guard, monkeypatch, k):
    if guard is None:
        pytest.fail("guard module missing")
    _enable(guard, monkeypatch, k=k)
    n = _simulate(guard)
    assert n == k, f"breaker must stop at exactly K={k}, ran {n}"


# ---------------------------------------------------------------- (c) human reset

def test_human_message_resets_the_chain(guard, monkeypatch):
    if guard is None:
        pytest.fail("guard module missing")
    k = 4
    _enable(guard, monkeypatch, k=k)
    n1 = _simulate(guard)
    assert n1 == k, f"chain must trip at K={k}, ran {n1}"
    # the human gets an answer (admitted turn) ...
    assert asyncio.run(_admit(_event("hey humans", mid="$h"))) is True
    # ... and the breaker reopens: a fresh K bot turns are admitted.
    n2 = _simulate(guard)
    assert n2 == k, f"human reset must restart the chain, ran {n2}"


def test_human_quoting_marked_forms_stays_a_turn_and_resets(guard, monkeypatch):
    """v4 contract extended: quoting a marked service form OR a marked bot
    message with own words is a human turn — and resets the breaker."""
    if guard is None:
        pytest.fail("guard module missing")
    _enable(guard, monkeypatch, k=2)
    assert _simulate(guard) == 2  # tripped
    quoted_svc = "> [svc:diagnostic]\nWhat does this warning mean?"
    assert asyncio.run(_admit(_event(quoted_svc, mid="$q1"))) is True
    quoted_bot = "[bot:alpha]\nI agree with that plan."
    assert asyncio.run(_admit(_event(quoted_bot, mid="$q2"))) is True
    assert _simulate(guard) == 2  # quotes reset the chain: fresh K admitted


# ---------------------------------------------------------------- (e) multiplex

def test_three_bots_count_together_never_human(guard, monkeypatch):
    """Three distinct identities in one room: cross-profile messages are bot
    turns (never human), so the room trips once at K — not K per pair."""
    if guard is None:
        pytest.fail("guard module missing")
    k = 6
    _enable(guard, monkeypatch, k=k)
    personas = _personas("alpha", "beta", "gamma")
    mark = guard.mark_turn_final
    identities = list(personas)
    sender, receiver = identities[0], identities[1]
    text = "kickoff"
    exchanges = 0
    for step in range(30):
        admitted = asyncio.run(_admit(
            _event(mark(text, sender), profile=receiver, mid=f"$t{step}")))
        if not admitted:
            break
        exchanges += 1
        text = personas[sender](text)
        sender = receiver
        receiver = identities[(identities.index(sender) + 1) % 3]
    assert exchanges == k, f"three bots must share one chain, ran {exchanges}"


def test_self_authored_message_is_not_counted(guard, monkeypatch):
    """A profile's own marked message re-ingested at itself is not a peer turn:
    admitted, chain untouched (the TZ-echo domain is service_echo_guard's)."""
    if guard is None:
        pytest.fail("guard module missing")
    _enable(guard, monkeypatch, k=4)
    assert _simulate(guard, cap=3) == 3  # hops=3, not tripped
    before = guard.chain_hops("room1")
    assert asyncio.run(_admit(
        _event("own words\n[bot:beta]", profile="beta", mid="$self"))) is True
    assert guard.chain_hops("room1") == before


def test_internal_events_skip_accounting(guard, monkeypatch):
    if guard is None:
        pytest.fail("guard module missing")
    _enable(guard, monkeypatch, k=4)
    before = guard.chain_hops("room1")
    assert asyncio.run(_admit(
        _event("synthetic", internal=True, mid="$i"))) is True
    assert guard.chain_hops("room1") == before


# ---------------------------------------------------------------- (f) no is_bot

def test_missing_bot_flag_fails_open_as_human(guard, monkeypatch):
    """No platform flag and no marker: treated as human (fail-open). The
    breaker engages on POSITIVE bot evidence only — fail-closed would silence
    every human on platforms without a bot flag (worse than the status quo)."""
    if guard is None:
        pytest.fail("guard module missing")
    _enable(guard, monkeypatch, k=2)
    assert _simulate(guard) == 2  # tripped, hops=2
    assert guard.chain_hops("room1") == 2
    assert asyncio.run(_admit(_event("plain human", mid="$h"))) is True
    assert guard.chain_hops("room1") == 0, "no-evidence message must reset the chain"


def test_platform_bot_flag_counts_without_marker(guard, monkeypatch):
    """sender_is_bot=True (Telegram/Discord/Slack/Mattermost flag, no marker):
    still a bot turn — both identity sources feed the same breaker."""
    if guard is None:
        pytest.fail("guard module missing")
    _enable(guard, monkeypatch, k=2)
    assert asyncio.run(_admit(
        _event("plain", sender_is_bot=True, reply_expected=True, mid="$b1"))) is True
    assert asyncio.run(_admit(
        _event("plain2", sender_is_bot=True, reply_expected=True, mid="$b2"))) is True
    assert asyncio.run(_admit(
        _event("plain3", sender_is_bot=True, reply_expected=True, mid="$b3"))) is False
    assert guard.cause_counts()["breaker"] >= 1


# ---------------------------------------------------------------- marker units

def test_mark_appends_canonical_tail_once(guard, monkeypatch):
    if guard is None:
        pytest.fail("guard module missing")
    _enable(guard, monkeypatch, k=8)
    marked = guard.mark_turn_final("hello room", "alpha")
    assert marked == "hello room\n[bot:alpha]"
    assert guard.mark_turn_final(marked, "alpha") == marked  # idempotent
    assert guard.mark_turn_final("", "alpha") == ""          # empty stays unmarked
    from gateway.service_echo_guard import mark_service_notice
    svc_marked = mark_service_notice("status text", "diagnostic")
    assert guard.mark_turn_final(svc_marked, "alpha") == svc_marked  # svc marker wins


def test_marker_identity_readback(guard):
    if guard is None:
        pytest.fail("guard module missing")
    assert guard.peer_marker_identity("text\n[bot:alpha]") == "alpha"
    assert guard.peer_marker_identity("[bot:alpha]\nwords after") is None
    assert guard.peer_marker_identity("plain human text") is None


def test_cause_metrics_marker_and_regex(guard, monkeypatch):
    """svc drop counts by marked/unmarked cause; breaker drop counts 'breaker'."""
    if guard is None:
        pytest.fail("guard module missing")
    _enable(guard, monkeypatch, k=2)
    before = guard.cause_counts()
    from gateway.service_echo_guard import mark_service_notice
    asyncio.run(_admit(_event(mark_service_notice("copy", "shutdown"), mid="$s1")))
    assert guard.cause_counts()["marker"] == before["marker"] + 1
    asyncio.run(_admit(_event(
        "Stopped before this turn started. Your message was not processed.", mid="$s2")))
    assert guard.cause_counts()["regex"] == before["regex"] + 1


# ---------------------------------------------------------------- (g) svc-note neutrality (task 7b)

def test_svc_note_is_neutral_in_chain(guard, monkeypatch):
    """K-1 bot turns → marked svc-note → one more bot turn: the breaker trips at
    K and the svc-note counts as neither bot turn nor human. The marked notice
    is dropped by the service guard BEFORE admit_gate runs (session_ingress.py:
    service drop at admit_message:74-82 precedes _peer_echo_drop at :83), so
    note_human never sees it. Reordering the admission funnel breaks this test:
    the svc-note would fall into the fail-open human branch and reset the chain.
    """
    if guard is None:
        pytest.fail("guard module missing")
    k = 4
    _enable(guard, monkeypatch, k=k)
    from gateway.service_echo_guard import mark_service_notice
    for i in range(k - 1):
        assert asyncio.run(_admit(
            _event(f"turn {i}\n[bot:alpha]", profile="beta", mid=f"$b{i}")))
    assert guard.chain_hops("room1") == k - 1
    assert asyncio.run(_admit(
        _event(mark_service_notice("restarting", "task-stalled"), mid="$s"))) is False
    assert guard.chain_hops("room1") == k - 1  # neutral: no count, no reset
    assert asyncio.run(_admit(
        _event(f"turn {k}\n[bot:alpha]", profile="beta", mid=f"$b{k}")))
    assert guard.chain_hops("room1") == k  # trips at exactly K
    assert asyncio.run(_admit(
        _event("after trip\n[bot:alpha]", profile="beta", mid="$bX"))) is False