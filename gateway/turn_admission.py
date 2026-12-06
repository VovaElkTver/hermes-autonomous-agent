"""Structural turn admission lease — one execution capability per turn (fleet jcode D2).

The admission point claims a non-cloneable :class:`TurnLease` before the turn mints a
session/lease marker (donor: jcode ``turn_ownership.rs`` TurnLease / RuntimeMutationLease /
``impl Drop for Reservation``). Two inbound events for one session cannot both hold the
lease: the loser takes the EXISTING queue-rail (busy handling), never a second turn — the
Echo-echo class becomes structurally impossible instead of guarded at the delivery side.

Layering (deliberate, three layers with different jobs):
- this module: STRUCTURAL exclusion at admission — who may run a turn at all;
- ``gateway.turn_lease.SessionTurnLeaseRegistry``: serialization of the transcript
  region per resolved session_id (#64934);
- ``gateway.service_echo_guard``: delivery-side echo defense — untouched, stays layer 2.

The marker pair ``event._gateway_active_turn_token`` / ``_gateway_active_turn_session_key``
becomes DERIVED from this lease: the lease is the source of truth, the durable marker is
its persist shadow (recovery reads markers, the lease owns admission).

Flag: ``gateway.turn_lease.enabled`` (DEFAULT_CONFIG, default true). Flag-off restores
the pre-lease admission behavior (no structural claim at admission).

Profile scope (multiplex): one process serves many profiles; ownership is per PROFILE —
``TurnLeaseRegistry.for_profile(profile_id)`` — so a busy profile never fences out another
profile's admission (HX002 discipline: no module-global singletons across profiles).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import uuid
from dataclasses import dataclass, field
from typing import Dict, Iterator, Optional

logger = logging.getLogger(__name__)

# Per-process generation: every TurnIdentity minted by this process carries it, so a
# lease from a previous process generation can never validate against this one.
_RUNTIME_GENERATION = str(uuid.uuid4())

# Cap on tracked ownership entries (mirrors SessionTurnLeaseRegistry.DEFAULT_MAX_LEASES):
# live owners are never evicted; idle entries evict oldest-first.
DEFAULT_MAX_OWNERSHIPS = 512


@dataclass(frozen=True)
class TurnIdentity:
    """Value identity of a turn: (runtime_generation, turn_id).

    ``runtime_generation`` is the per-process uuid; ``turn_id`` is monotonic across the
    process. A lease validates ONLY against the identity it was claimed with — a stale
    generation or a later turn_id is refused (donor ``validate_server_turn``).
    """

    runtime_generation: str
    turn_id: int

    _turn_seq = 0
    _seq_lock = threading.Lock()

    @classmethod
    def next(cls) -> TurnIdentity:
        """Mint the next monotonic identity for this process."""
        with cls._seq_lock:
            cls._turn_seq += 1
            return cls(runtime_generation=_RUNTIME_GENERATION, turn_id=cls._turn_seq)

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return f"TurnIdentity(gen={self.runtime_generation[:8]}…, turn={self.turn_id})"


class TurnLease:
    """Non-cloneable execution capability for ONE turn (donor: non-cloneable TurnLease).

    Handed out by :meth:`TurnOwnership.try_claim`; the only ways to give up execution are
    :meth:`release` (idempotent, identity-checked) or leaving the :meth:`TurnOwnership.lease`
    context — release runs in ``finally``, the Python equivalent of Rust ``Drop``.
    """

    __slots__ = ("_identity", "_ownership", "_released")

    def __init__(self, identity: TurnIdentity, ownership: TurnOwnership) -> None:
        self._identity = identity
        self._ownership = ownership
        self._released = False

    # Non-cloneable by construction: a second handle to the same turn is impossible.
    def __copy__(self) -> TurnLease:
        raise TypeError("TurnLease is a non-cloneable execution capability")

    def __deepcopy__(self, memo: dict) -> TurnLease:
        raise TypeError("TurnLease is a non-cloneable execution capability")

    @property
    def identity(self) -> TurnIdentity:
        return self._identity

    @property
    def released(self) -> bool:
        return self._released

    def validate(self, identity: TurnIdentity) -> bool:
        """True when *identity* is exactly this lease's (generation AND turn_id)."""
        return not self._released and identity == self._identity

    def release(self) -> bool:
        """Give up the lease. Idempotent; a stale generation cannot steal a newer owner."""
        if self._released:
            return False
        self._released = True
        return self._ownership._release(self)


@dataclass(eq=False)
class _MutationLease:
    """Lightweight bookkeeping lease (donor: RuntimeMutationLease).

    Claimable WHILE a turn is owned and does not block turn claims — bookkeeping is not
    exclusive. Release is identity-free (no fencing needed: it guards nothing executable).
    ``eq=False`` keeps it hashable for the ownership's mutation set.
    """

    token: int = field(default=0)


class TurnOwnership:
    """The execution capability of ONE scope (profile or session scope).

    ``try_claim`` never blocks: a held ownership refuses with ``None`` (donor:
    ``try_lock_owned`` → 'Already processing a message'). The claim is handed to the
    admission point, which routes the loser into the existing queue-rail.
    """

    def __init__(self, scope: str = "") -> None:
        self.scope = scope
        self._lock = threading.Lock()
        self._current: Optional[TurnLease] = None
        self._mutations: set[_MutationLease] = set()
        self._mutation_seq = 0

    # -- claims ---------------------------------------------------------------

    def try_claim(self, identity: TurnIdentity) -> Optional[TurnLease]:
        """Claim execution. None when a live owner holds this ownership."""
        with self._lock:
            if self._current is not None and not self._current.released:
                return None
            self._current = TurnLease(identity, self)
            return self._current

    @contextlib.contextmanager
    def lease(self) -> Iterator[TurnLease]:
        """Claim-and-hold context: release in ``finally`` (Rust ``Drop`` equivalent).

        Raises :class:`TurnLeaseBusy` when the ownership is held — callers that must
        queue instead use :meth:`try_claim` directly.
        """
        identity = TurnIdentity.next()
        lease = self.try_claim(identity)
        if lease is None:
            raise TurnLeaseBusy(self.scope)
        try:
            yield lease
        finally:
            lease.release()

    def claim_mutation(self) -> _MutationLease:
        """A bookkeeping lease: claimable while a turn is owned, never fences a turn."""
        with self._lock:
            self._mutation_seq += 1
            mutation = _MutationLease(token=self._mutation_seq)
            self._mutations.add(mutation)
            return mutation

    def release_mutation(self, mutation: _MutationLease) -> None:
        with self._lock:
            self._mutations.discard(mutation)

    # -- internals -------------------------------------------------------------

    def _release(self, lease: TurnLease) -> bool:
        with self._lock:
            if self._current is not lease:
                return False  # a newer owner holds it: this lease is stale
            self._current = None
            return True

    def current(self) -> Optional[TurnLease]:
        with self._lock:
            return self._current

    def is_busy(self) -> bool:
        current = self.current()
        return current is not None and not current.released


class TurnLeaseBusy(RuntimeError):
    """The ownership already processes a message (donor refusal text)."""

    def __init__(self, scope: str = "") -> None:
        super().__init__(f"Already processing a message{f' on {scope}' if scope else ''}")
        self.scope = scope


class TurnLeaseRegistry:
    """Process-wide registry of :class:`TurnOwnership` keyed by profile (multiplex scope)
    and, within a profile, by session key.

    Single event loop per profile gateway; the threading lock only guards the claim map
    itself (claim is synchronous — no await sits inside a claim).
    """

    def __init__(self, max_entries: int = DEFAULT_MAX_OWNERSHIPS) -> None:
        self._ownerships: dict[str, TurnOwnership] = {}
        self._max_entries = max(1, int(max_entries))
        self._boot_recovered: set[str] = set()  # sessions whose marker was restored at boot

    # -- identity -------------------------------------------------------------

    @staticmethod
    def runtime_generation() -> str:
        return _RUNTIME_GENERATION

    @staticmethod
    def next_identity() -> TurnIdentity:
        return TurnIdentity.next()

    # -- profile scoping --------------------------------------------------------

    def for_profile(self, profile_id: str) -> TurnOwnership:
        """The profile's ownership — the structural unit of multiplex isolation."""
        return self._ownership_for(f"profile:{profile_id or ''}")

    def for_session(self, profile_id: str, session_key: str) -> TurnOwnership:
        """Per-session ownership inside a profile (same process generation)."""
        return self._ownership_for(f"profile:{profile_id or ''}|session:{session_key}")

    def default(self) -> TurnOwnership:
        return self._ownership_for("default")

    def _ownership_for(self, key: str) -> TurnOwnership:
        ownership = self._ownerships.get(key)
        if ownership is None:
            self._evict_idle()
            ownership = self._ownerships[key] = TurnOwnership(scope=key)
        return ownership

    def _evict_idle(self) -> None:
        """Drop idle entries to fit under the cap; a live owner is never evicted."""
        if len(self._ownerships) - self._max_entries + 1 <= 0:
            return
        idle = [k for k, o in self._ownerships.items() if not o.is_busy()]
        for key in idle[: len(self._ownerships) - self._max_entries + 1]:
            self._ownerships.pop(key, None)

    # -- session-keyed claims (the admission path) -------------------------------

    def claim(self, identity: TurnIdentity, *, session_key: str,
              profile_id: str = "") -> Optional[TurnLease]:
        """Claim the session's ownership for admission. None = queue-rail."""
        ownership = self.for_session(profile_id, session_key) if session_key else self.default()
        return ownership.try_claim(identity)

    def release(self, lease: TurnLease) -> bool:
        return lease.release()

    # -- boot recovery ------------------------------------------------------------

    def mark_active(self, session_key: str, token: str) -> None:
        """Record that a durable 'active' marker exists for *session_key* (boot restore)."""
        self._boot_recovered.add(session_key)

    def clear_recovered(self, session_key: str) -> None:
        """Recovery settled *session_key*'s marker: claims flow again."""
        self._boot_recovered.discard(session_key)

    def is_recovered(self, session_key: str) -> bool:
        return session_key in self._boot_recovered

    def is_active(self, session_key: str, profile_id: str = "") -> bool:
        """True when an in-memory owner still holds the session (marker twin check)."""
        ownership = self._ownerships.get(
            f"profile:{profile_id or ''}|session:{session_key}" if session_key else "default")
        return ownership is not None and ownership.is_busy()


def turn_lease_enabled(config) -> bool:
    """``gateway.turn_lease.enabled`` — default True; flag-off = pre-lease admission.

    Reads the nested ``gateway.turn_lease`` mapping from *config* (a raw config dict,
    ``None`` → DEFAULT_CONFIG). A missing/malformed section keeps the default on.
    """
    if config is None:
        from hermes_cli.config_defaults import DEFAULT_CONFIG
        config = DEFAULT_CONFIG
    if not isinstance(config, dict):
        return True
    gateway = config.get("gateway")
    if not isinstance(gateway, dict):
        return True
    turn_lease = gateway.get("turn_lease")
    if not isinstance(turn_lease, dict):
        return True
    enabled = turn_lease.get("enabled", True)
    return bool(enabled)