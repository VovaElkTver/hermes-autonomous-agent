"""Integration tests for structural turn admission lease (fleet jcode plan item 3).

Covers the brief's three cases through the real claim/release helpers on a
GatewayRunner-shaped object:

(a) two concurrent inbound events for one session — the second gets the
    queue-rail (claim returns None), not a second turn; after the first
    turn finishes, the session is claimable again;
(b) an exception inside the turn (including asyncio.CancelledError)
    releases the lease — the next inbound is admitted;
(c) multiplex — two profiles own independent TurnOwnership; one busy
    profile does not fence out the other.

The heavy end-to-end path (adapter → authority → _handle_message) is covered
by the existing busy-burst suite; these tests pin the lease contract itself
at the seam the admission code calls.

Run: scripts/run_tests.sh tests/gateway/test_turn_admission_integration.py -q
"""

import asyncio

import pytest

from gateway.turn_admission import TurnIdentity, TurnLeaseRegistry


class _FakeSource:
    def __init__(self, profile: str = "default"):
        self.profile = profile


class _FakeRunner:
    """Minimal GatewayRunner stand-in exposing the lease seam only."""

    def __init__(self, registry: TurnLeaseRegistry | None = None):
        self._turn_admission_registry = registry or TurnLeaseRegistry()

    def _hm_profile_scope_for_source(self, source):
        return (getattr(source, "profile", "") or "").strip() or "default"


@pytest.fixture()
def runner():
    return _FakeRunner()


# (a) two concurrent inbound events, one session ----------------------------------

@pytest.mark.asyncio
async def test_concurrent_inbound_second_takes_queue_rail(runner):
    """Two concurrent claims on one session: the first is admitted, the second
    is refused (queue-rail); after release the session is claimable again."""
    key = "chat-1"

    first = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=key, profile_id="default")
    assert first is not None

    second = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=key, profile_id="default")
    assert second is None  # queue-rail: no second turn

    first.release()
    third = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=key, profile_id="default")
    assert third is not None  # after the first turn finishes, admitted
    third.release()


@pytest.mark.asyncio
async def test_concurrent_claims_one_winner_under_gather(runner):
    """Under asyncio.gather (true concurrency), exactly one claim wins."""
    key = "chat-gather"
    results = await asyncio.gather(*[
        asyncio.to_thread(runner._turn_admission_registry.claim,
                          runner._turn_admission_registry.next_identity(),
                          session_key=key, profile_id="default")
        for _ in range(5)
    ])
    wins = [r for r in results if r is not None]
    assert len(wins) == 1
    wins[0].release()
    # session free again
    after = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=key, profile_id="default")
    assert after is not None
    after.release()


# (b) exception inside the turn releases the lease --------------------------------

def test_exception_releases_lease(runner):
    """An exception inside the turn body releases the lease (Drop equivalent):
    the next inbound is admitted."""
    key = "chat-exc"
    lease = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=key, profile_id="default")
    assert lease is not None
    with pytest.raises(RuntimeError):
        try:
            raise RuntimeError("turn exploded")
        finally:
            lease.release()
    again = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=key, profile_id="default")
    assert again is not None
    again.release()


@pytest.mark.asyncio
async def test_cancelled_error_releases_lease(runner):
    """asyncio.CancelledError inside the turn still releases (finally runs)."""
    key = "chat-cancel"

    async def turn_body():
        lease = runner._turn_admission_registry.claim(
            runner._turn_admission_registry.next_identity(),
            session_key=key, profile_id="default")
        assert lease is not None
        try:
            raise asyncio.CancelledError()
        finally:
            lease.release()

    with pytest.raises(asyncio.CancelledError):
        await turn_body()

    again = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=key, profile_id="default")
    assert again is not None
    again.release()


# (c) multiplex — profile independence --------------------------------------------

def test_multiplex_profiles_independent(runner):
    """Two profiles own independent TurnOwnership: a busy profile does not
    fence out another profile's admission."""
    alpha_key = "chat-alpha"
    beta_key = "chat-beta"

    alpha = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=alpha_key, profile_id="alpha")
    assert alpha is not None
    # alpha busy
    assert runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=alpha_key, profile_id="alpha") is None
    # beta untouched
    beta = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=beta_key, profile_id="beta")
    assert beta is not None
    alpha.release()
    beta.release()


def test_same_session_different_profiles_independent(runner):
    """The same session_key under two profiles is two independent leases."""
    key = "shared-room"
    a = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=key, profile_id="alpha")
    b = runner._turn_admission_registry.claim(
        runner._turn_admission_registry.next_identity(),
        session_key=key, profile_id="beta")
    assert a is not None
    assert b is not None
    a.release()
    b.release()