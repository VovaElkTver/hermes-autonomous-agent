"""Peer-bot echo circuit breaker (task 4; incident 17.12: 4 gateways of this
fork trained each other's room forms 645 msgs/7 min).

Two structural pieces, one config block ``gateway.peer_echo_guard`` (default OFF):

* **Egress marker** — every turn final carries a trailing ``[bot:<identity>]``
  line (identity = the sending profile). Ingress reads it back: a peer turn is
  positive bot evidence, a human quoting it with their own words keeps the
  marker mid-body and stays a turn (the service-guard v4 contract, extended).
* **Breaker** — per room, consecutive bot turns (marker OR the platform
  ``sender_is_bot`` flag) are counted; at ``max_consecutive_bot_turns`` (K,
  default 8 — aligned with relay_budget.MAX_RELAY_HOPS and looser than
  bot_loop_guard.max_hops) the chain trips: further bot turns drop silently
  (no room message — a reply is fuel), one log line + a cause counter only.
  A human message (no bot evidence) resets the chain; a TTL
  (``chain_ttl_seconds``, default 600 — bot_loop_guard cooldown) from the last
  admitted bot turn reopens it, so a stuck chain never silences a room forever.
- **Svc-notes are neutral** (task 7b): a marked ``[svc:<family>]`` inbound is
  dropped by the service guard BEFORE this gate (session_ingress.py
  admit_message:74-82 precedes the :83 ``_peer_echo_drop`` call), so a watchdog
  notice counts as neither a bot turn nor a human reset; a human quoting a
  marked form stays a turn by design.

Fail-open on missing evidence: no marker and no ``sender_is_bot`` flag means
human (fail-closed would silence humans on platforms without a bot flag).
Self-authored messages (marker identity == receiving profile) are not peer
turns and are not counted. Cause metrics (``marker``/``regex``/``breaker``)
are counters only — they never change behavior.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)

__all__ = [
    "PeerEchoGuardSettings", "admit_gate", "cause_counts", "chain_hops",
    "load_settings", "mark_turn_final", "note_human", "peer_marker_identity",
    "profile_identity", "record_cause", "reset_state_for_tests",
    "sanitize_identity", "settings_from_config",
]

# Trailing canonical marker line: [svc:<family>] (service_echo_guard) or
# [bot:<identity>] (this module). A body whose LAST non-empty line matches is
# already marked; decoration ("words after", "> " quotes) breaks the match, so
# a human quote of a marked form stays a turn.
_CANONICAL_TAIL_RE = re.compile(r"^\[(?:svc|bot):[a-z0-9][a-z0-9_-]*\]$")
_MARKER_RE = re.compile(r"^\[bot:([a-z0-9][a-z0-9_-]{0,63})\]$")
_NON_IDENTITY_RE = re.compile(r"[^a-z0-9_-]")


@dataclass(frozen=True)
class PeerEchoGuardSettings:
    enabled: bool = False
    max_consecutive_bot_turns: int = 8
    chain_ttl_seconds: float = 600.0


def _as_bool(raw, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower() if raw is not None else ""
    if text in {"true", "1", "yes", "on"}:
        return True
    if text in {"false", "0", "no", "off"}:
        return False
    return default


def _as_positive(raw, default: float) -> float:
    if isinstance(raw, bool):
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def settings_from_config(cfg) -> PeerEchoGuardSettings:
    """Read ``gateway.peer_echo_guard`` from a loaded config dict. Unusable
    values keep the default (flag OFF unless explicitly enabled)."""
    from hermes_cli.config import cfg_get

    block = cfg_get(cfg, "gateway", "peer_echo_guard", default=None)
    if not isinstance(block, dict):
        return PeerEchoGuardSettings()
    defaults = PeerEchoGuardSettings()
    return PeerEchoGuardSettings(
        enabled=_as_bool(block.get("enabled"), defaults.enabled),
        max_consecutive_bot_turns=int(_as_positive(
            block.get("max_consecutive_bot_turns"), defaults.max_consecutive_bot_turns)),
        chain_ttl_seconds=_as_positive(
            block.get("chain_ttl_seconds"), defaults.chain_ttl_seconds),
    )


def load_settings() -> PeerEchoGuardSettings:
    """Settings from the live config.yaml. Defaults when the config cannot be read."""
    try:
        from hermes_cli.config import load_config_readonly
        return settings_from_config(load_config_readonly())
    except Exception:  # health: allow BLE001 -- unreadable config must not break admission: defaults are the safe state (same boundary as bot_loop_guard.load_settings)
        return PeerEchoGuardSettings()


def sanitize_identity(name) -> str:
    lowered = str(name or "").lower()
    cleaned = _NON_IDENTITY_RE.sub("", lowered)[:64]
    return cleaned or "unknown"


def profile_identity(source=None) -> str:
    """The receiving profile's identity: the routed profile when the event
    carries one, else the ambient active profile (suppress failures)."""
    name = getattr(source, "profile", None)
    if not name:
        try:
            from hermes_cli.profiles import get_active_profile_name
            name = get_active_profile_name()
        except Exception:  # health: allow BLE001 -- ambient profile lookup failure falls back to 'default'; worst case self-exclusion misses, traffic is never dropped
            name = "default"
    return sanitize_identity(name)


def _last_line(text: str) -> str:
    stripped = (text or "").rstrip()
    return stripped.split("\n")[-1].strip() if stripped else ""


def mark_turn_final(text, identity, settings=None) -> str:
    """Append the canonical ``[bot:<identity>]`` tail to a turn final. Disabled
    flag returns the text untouched; already-marked bodies (svc or bot tail)
    and empty bodies are left as they are."""
    if settings is None:
        settings = load_settings()
    if not settings.enabled:
        return text
    if not (text or "").strip():
        return text
    if _CANONICAL_TAIL_RE.match(_last_line(text)):
        return text
    return f"{text.rstrip()}\n[bot:{sanitize_identity(identity)}]"


def peer_marker_identity(text):
    """The marker identity when the LAST non-empty line is a bare ``[bot:...]``
    line; None otherwise (words after the marker = human quote, stays a turn)."""
    match = _MARKER_RE.match(_last_line(text or ""))
    return match.group(1) if match else None


@dataclass
class _Chain:
    hops: int = 0
    tripped: bool = False
    updated: float = 0.0


_CHAINS: dict[str, _Chain] = {}
_CAUSES = {"marker": 0, "regex": 0, "breaker": 0}
_LOCK = threading.Lock()


def admit_gate(event, *, now=None) -> str | None:
    """Ingress gate for the peer-echo breaker. Returns None (admit) or
    ``"breaker"`` (drop — the caller logs, the room stays silent). Internal
    events and room-less events skip accounting; a human message resets the
    chain; tripped chains drop further bot turns without extending the chain
    (the TTL is measured from the last admitted bot turn)."""
    settings = load_settings()
    if not settings.enabled:
        return None
    if getattr(event, "internal", False):
        return None
    room = str(getattr(event, "chat_id", None) or getattr(event, "room_id", None) or "")
    if not room:
        return None  # no shared bucket for transport-level events (relay_budget rule)
    identity = peer_marker_identity(getattr(event, "text", "") or "")
    metadata = getattr(event, "metadata", None) or {}
    sender_is_bot = bool(metadata.get("sender_is_bot"))
    if identity is None and not sender_is_bot:
        note_human(room)  # no positive bot evidence: fail-open as human
        return None
    if identity is not None and identity == profile_identity(getattr(event, "source", None)):
        return None  # self-authored: not a peer turn (TZ-echo domain)
    stamp = time.monotonic() if now is None else now
    with _LOCK:
        chain = _CHAINS.get(room)
        if chain is not None and stamp - chain.updated > settings.chain_ttl_seconds:
            del _CHAINS[room]  # TTL lapse: a stale chain cannot trip fresh traffic
            chain = None
        if chain is not None and chain.tripped:
            _CAUSES["breaker"] += 1
            return "breaker"
        if chain is None:
            chain = _Chain()
            _CHAINS[room] = chain
        chain.hops += 1
        chain.updated = stamp
        if chain.hops >= settings.max_consecutive_bot_turns:
            chain.tripped = True
            logger.info("peer_echo_guard: room %s tripped after %d consecutive bot turns (K=%d ttl=%.0fs)",
                        room, chain.hops, settings.max_consecutive_bot_turns, settings.chain_ttl_seconds)
    return None


def note_human(room: str) -> None:
    """A human message in the room resets its chain."""
    with _LOCK:
        _CHAINS.pop(room, None)


def record_cause(cause: str) -> None:
    """Count a drop cause (service guard: marker/regex). Counter only."""
    with _LOCK:
        _CAUSES[cause] = _CAUSES.get(cause, 0) + 1


def cause_counts() -> dict[str, int]:
    with _LOCK:
        return dict(_CAUSES)


def chain_hops(room: str) -> int:
    """Observability/test accessor: consecutive bot turns counted in the room."""
    with _LOCK:
        chain = _CHAINS.get(room)
        return chain.hops if chain else 0


def reset_state_for_tests() -> None:
    with _LOCK:
        _CHAINS.clear()
        for cause in _CAUSES:
            _CAUSES[cause] = 0