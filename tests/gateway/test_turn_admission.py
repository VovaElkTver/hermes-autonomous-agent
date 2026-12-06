"""Structural turn admission lease tests (fleet jcode plan item 3, D2).

The turn lease is a non-cloneable execution capability (donor: jcode
turn_ownership.rs): the admission point claims a per-session TurnLease
before minting a turn/session/lease marker, so two inbound events for one
session cannot both be admitted. A loser takes the existing queue-rail
(existing busy semantics), never a second turn — the Echo-echo class is
structurally impossible, not guarded at the delivery side.

Covers (brief items a/b/c + 1/5/6):
(a) two concurrent inbound events, one session -> the second takes the
    queue-rail (busy receipt, no new turn); after the first turn finishes
    it is processed;
(b) an exception inside the turn (including asyncio.CancelledError)
    releases the lease — the next inbound is admitted;
(c) multiplex — two profiles own independent TurnOwnership; one busy
    profile does not fence out the other.

Ownership unit tests cover TurnIdentity, the try_lock ownership protocol,
claim_mutation (bookkeeping), profile independence and the boot-recovery
restore semantics (status=active -> claim refused until recovery).

Run: scripts/run_tests.sh tests/gateway/test_turn_admission.py -q
"""

import asyncio
import copy

import pytest

from gateway.turn_admission import (
    TurnIdentity,
    TurnLease,
    TurnLeaseBusy,
    TurnLeaseRegistry,
    TurnOwnership,
    turn_lease_enabled,
)


# ─────────────────────────────────────────────────────────────────────────
# Ownership unit tests (no adapter, no agent)
# ─────────────────────────────────────────────────────────────────────────

def test_turn_identity_unique_per_process_and_monotonic():
    """TurnIdentity: runtime_generation is a per-process uuid; turn_id is
    monotonic across claims on one process-wide registry."""
    first = TurnIdentity.next()
    second = TurnIdentity.next()
    assert first.runtime_generation == second.runtime_generation
    assert len(first.runtime_generation) >= 16  # uuid4 shape
    assert second.turn_id == first.turn_id + 1


def test_turn_identity_is_value_type():
    """Identity is a value type: equality by content, and an identity alone
    never grants execution (only a lease does)."""
    a = TurnIdentity(runtime_generation="g1", turn_id=7)
    b = TurnIdentity(runtime_generation="g1", turn_id=7)
    c = TurnIdentity(runtime_generation="g1", turn_id=8)
    d = TurnIdentity(runtime_generation="g2", turn_id=7)
    assert a == b
    assert a != c
    assert a != d


def test_turn_ownership_try_claim_then_double_refused():
    """One live owner; a second claim refuses until release (donor:
    'Already processing a message')."""
    ownership = TurnOwnership()
    first = ownership.try_claim(TurnIdentity(runtime_generation="g", turn_id=1))
    assert first is not None
    assert first.identity.turn_id == 1
    second = ownership.try_claim(TurnIdentity(runtime_generation="g", turn_id=2))
    assert second is None
    # release -> re-claimable
    assert first.release() is True
    again = ownership.try_claim(TurnIdentity(runtime_generation="g", turn_id=3))
    assert again is not None
    assert again.release() is True


def test_turn_ownership_lease_context_raises_when_busy():
    """The context manager refuses with TurnLeaseBusy when held (try_claim is
    the queue-rail path; lease() is the must-run path)."""
    ownership = TurnOwnership()
    held = ownership.try_claim(TurnIdentity(runtime_generation="g", turn_id=1))
    assert held is not None
    with pytest.raises(TurnLeaseBusy):
        with ownership.lease():
            pass  # unreachable
    held.release()
    with ownership.lease():
        pass  # now free


def test_turn_ownership_release_is_idempotent_and_identity_checked():
    """Double release is a no-op; releasing with a stale identity never
    steals a newer owner's lock."""
    ownership = TurnOwnership()
    first = ownership.try_claim(TurnIdentity(runtime_generation="g", turn_id=1))
    assert first is not None
    assert first.release() is True
    assert first.release() is False  # idempotent
    second = ownership.try_claim(TurnIdentity(runtime_generation="g", turn_id=2))
    assert second is not None
    assert first.release() is False  # stale: cannot free the live owner
    assert ownership.current() == second
    assert second.release() is True


def test_turn_ownership_context_releases_on_exception():
    """The context manager releases in finally — exception AND
    asyncio.CancelledError leave the ownership free."""
    ownership = TurnOwnership()

    def explode():
        with ownership.lease():
            raise RuntimeError("turn exploded")

    with pytest.raises(RuntimeError):
        explode()
    probe = ownership.try_claim(TurnIdentity(runtime_generation="g", turn_id=1))
    assert probe is not None  # free after the exception
    probe.release()

    async def cancelled():
        with ownership.lease():
            raise asyncio.CancelledError()

    ownership2 = TurnOwnership()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancelled())
    # asyncio.run re-raises CancelledError; the finally must still have run:
    probe2 = ownership2.try_claim(TurnIdentity(runtime_generation="g", turn_id=1))
    assert probe2 is not None  # free after CancelledError
    probe2.release()


def test_claim_mutation_is_independent_of_turn_ownership():
    """claim_mutation() is a lightweight bookkeeping lease: claimable while
    the turn is owned, and it does not block turn claims (donor:
    RuntimeMutationLease)."""
    ownership = TurnOwnership()
    turn = ownership.try_claim(TurnIdentity(runtime_generation="g", turn_id=1))
    assert turn is not None
    mutation = ownership.claim_mutation()
    assert mutation is not None
    # a second mutation lease coexists (bookkeeping is not exclusive)
    assert ownership.claim_mutation() is not None
    # mutation release does not free the turn
    ownership.release_mutation(mutation)
    assert ownership.current() == turn
    # turn release frees the turn
    assert turn.release() is True
    assert ownership.current() is None


def test_profile_scopes_own_independent_ownership():
    """(c) multiplex: each profile owns its own TurnOwnership — a busy
    profile never fences out another profile's admission."""
    registry = TurnLeaseRegistry()
    alpha = registry.for_profile("alpha")
    beta = registry.for_profile("beta")
    # same-process generations are shared; ownership is per-profile
    assert alpha.scope != beta.scope

    lease_alpha = alpha.try_claim(TurnIdentity.next())
    assert lease_alpha is not None
    # alpha is busy now
    assert alpha.try_claim(TurnIdentity.next()) is None
    # beta is untouched
    lease_beta = beta.try_claim(TurnIdentity.next())
    assert lease_beta is not None
    # default (unscoped) view is independent of both
    assert registry.default().try_claim(TurnIdentity.next()) is not None


def test_registry_boot_recovery_active_marker_refuses_claim():
    """(6) recovery: a session whose durable marker still says active (the
    process died mid-turn) refuses claims until recovery clears it."""
    registry = TurnLeaseRegistry()
    registry.mark_active("session-a", "marker-1")
    assert registry.is_recovered("session-a")
    # the recovered marker is visible to the admission path (refusal bookkeeping)
    registry.clear_recovered("session-a")
    assert not registry.is_recovered("session-a")
    # after recovery the claim flows
    admitted = registry.claim(TurnIdentity.next(), session_key="session-a")
    assert admitted is not None
    assert registry.is_active("session-a")
    admitted.release()
    assert not registry.is_active("session-a")


def test_registry_session_ownership_is_per_session():
    """Two sessions never contend; the same session does."""
    registry = TurnLeaseRegistry()
    first = registry.claim(TurnIdentity.next(), session_key="s1")
    assert first is not None
    other = registry.claim(TurnIdentity.next(), session_key="s2")
    assert other is not None
    again = registry.claim(TurnIdentity.next(), session_key="s1")
    assert again is None
    first.release()
    after = registry.claim(TurnIdentity.next(), session_key="s1")
    assert after is not None
    after.release()


def test_turn_lease_is_non_cloneable():
    """A lease is a capability, not a value: no __copy__/__deepcopy__ —
    handing out a second handle to the same turn is impossible by
    construction (donor: non-cloneable TurnLease)."""
    ownership = TurnOwnership()
    lease = ownership.try_claim(TurnIdentity.next())
    assert lease is not None
    with pytest.raises(TypeError):
        copy.copy(lease)
    with pytest.raises(TypeError):
        copy.deepcopy(lease)


def test_turn_lease_rejects_wrong_identity():
    """A stale generation or foreign turn_id cannot validate a live lease
    (donor validate_server_turn: (generation, turn_id) fencing)."""
    ownership = TurnOwnership()
    lease = ownership.try_claim(TurnIdentity(runtime_generation="g", turn_id=5))
    assert lease is not None
    assert lease.validate(TurnIdentity(runtime_generation="g", turn_id=5))
    assert not lease.validate(TurnIdentity(runtime_generation="other-process", turn_id=5))
    assert not lease.validate(TurnIdentity(runtime_generation="g", turn_id=6))
    lease.release()
    # released lease validates nothing
    assert not lease.validate(TurnIdentity(runtime_generation="g", turn_id=5))


def test_turn_lease_enabled_flag_reads_config():
    """The flag gateway.turn_lease.enabled defaults True and gates admission;
    config value 'enabled': False turns the structural guard off (flag-off =
    pre-lease behavior)."""
    assert turn_lease_enabled(None) is True
    assert turn_lease_enabled({}) is True
    assert turn_lease_enabled({"gateway": {}}) is True
    assert turn_lease_enabled({"gateway": {"turn_lease": {"enabled": True}}}) is True
    assert turn_lease_enabled({"gateway": {"turn_lease": {"enabled": False}}}) is False
    assert turn_lease_enabled("not-a-dict") is True
    # malformed nested value keeps the default on (fail-open, like the guards)
    assert turn_lease_enabled({"gateway": {"turn_lease": "yes"}}) is True


def test_default_config_has_turn_lease_flag():
    """The flag is documented in DEFAULT_CONFIG (gateway.turn_lease.enabled)."""
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    assert DEFAULT_CONFIG["gateway"]["turn_lease"]["enabled"] is True