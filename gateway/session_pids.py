"""Per-session PID ownership markers — a second, per-session liveness slice.

``gateway/status.py``'s single PID record (``_live_pid_from_record``) stays the
AUTHORITY for gateway-process liveness; this module adds a per-session
ownership dimension beside it: one marker per owning gateway process of a
session, ``{pid, start_time}``, under the profile-scoped
``<hermes_home>/session_pids/`` directory (never a hardcoded ``~/.hermes`` —
HX001). The ``start_time`` is the same process-birth fingerprint
(``_get_process_start_time``) the authoritative record uses, so a recycled PID
is never mistaken for the original owner.

Donor reference: jcode ``active_pids.rs`` writes a bare pid file and leaves
liveness to the consumer; the start-time reuse guard here is stronger.

Markers are FS state and can outlive their owner (crash, SIGKILL): consumers
needing live sessions must check PID liveness themselves (``find_session_by_pid``
does), and boot sweeps dead markers (``cleanup_stale_markers``). Recovery uses
``inflight_sessions_for_pid`` to tell "which sessions had in-flight turns when
this process died" without touching the authoritative gateway record.
"""

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from hermes_constants import get_hermes_home
from gateway.status import (
    _get_process_start_time,
    _pid_exists,
    _start_times_conflict,
)
from utils import atomic_json_write

logger = logging.getLogger("gateway.run")

MARKERS_DIRNAME = "session_pids"


def _markers_dir() -> Path:
    """Profile-scoped marker directory. ``get_hermes_home()`` honours the active
    home (HERMES_HOME env / profile override), so a multiplexed process writes
    each profile's markers under that profile's own directory."""
    return get_hermes_home() / MARKERS_DIRNAME


def _marker_path(session_id: str) -> Path:
    return _markers_dir() / f"{session_id}.json"


def _write_marker(session_id: str, payload: dict[str, Any]) -> None:
    path = _marker_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json_write(path, payload, indent=None, separators=(",", ":"))


def register_session_pid(session_id: str, pid: Optional[int] = None) -> bool:
    """Record that ``pid`` (default: this process) owns ``session_id`` right now.

    Called at turn start (after the per-session TurnLease is acquired). Best-effort:
    a marker write must never break the turn it reports on."""
    pid = os.getpid() if pid is None else int(pid)
    start_time = _get_process_start_time(pid)
    _write_marker(session_id, {"pid": pid, "start_time": start_time})
    return True


def unregister_session_pid(session_id: str) -> bool:
    """Remove this session's marker (turn finished). Missing marker is not an error."""
    path = _marker_path(session_id)
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except OSError:
        logger.debug("Failed to remove session pid marker for %s", session_id, exc_info=True)
        return False
    return True


def _read_marker(session_id: str) -> Optional[dict[str, Any]]:
    try:
        raw = _marker_path(session_id).read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _marker_is_live(record: Optional[dict[str, Any]]) -> bool:
    """PID alive AND start-time PID-reuse guard passes (same rule as the
    authoritative gateway record)."""
    pid = record.get("pid") if record else None
    if pid is None:
        return False
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if not _pid_exists(pid):
        return False
    if _start_times_conflict(record.get("start_time"), _get_process_start_time(pid)):
        return False
    return True


def find_session_by_pid(pid: Optional[int] = None) -> Optional[str]:
    """Reverse lookup: the session this process owns, or None. Consumers of a
    marker must use this (not raw file reads) so dead-PID markers are filtered."""
    pid = os.getpid() if pid is None else int(pid)
    for session_id, record in _iter_markers():
        if record.get("pid") == pid and _marker_is_live(record):
            return session_id
    return None


def list_active_sessions() -> list[str]:
    """Sessions whose owning PID is live and passes the reuse guard."""
    return [session_id for session_id, record in _iter_markers() if _marker_is_live(record)]


def inflight_sessions_for_pid(pid: int) -> list[str]:
    """Sessions this PID owned that its own death left behind — the recovery
    view used by the boot scan to feed the reanimation report."""
    return [session_id for session_id, record in _iter_markers() if record.get("pid") == pid]


def cleanup_stale_markers() -> list[str]:
    """Boot sweep: remove markers whose PID is dead or whose start_time conflicts
    (the owner was recycled). Returns the removed session ids."""
    removed: list[str] = []
    for session_id, record in _iter_markers():
        if not _marker_is_live(record):
            try:
                _marker_path(session_id).unlink()
            except OSError:
                continue
            removed.append(session_id)
    return removed


def session_pids_enabled(config: Optional[dict[str, Any]] = None) -> bool:
    """Read the ``gateway.session_pids`` config gate (default ON — the marker
    is a write-only slice; rollback is one config line, same shape as the other
    gateway flags). Accepts the documented dict form
    ``gateway.session_pids: {enabled: true}`` and a bare bool."""
    try:
        if config is None:
            from hermes_cli.config import load_config
            config = load_config()
        value = (config.get("gateway") or {}).get("session_pids", True)
        if isinstance(value, dict):
            return bool(value.get("enabled", True))
        return bool(value)
    except Exception:
        return True


def _iter_markers() -> list[tuple[str, dict[str, Any]]]:
    try:
        entries = sorted(_markers_dir().glob("*.json"))
    except OSError:
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    for path in entries:
        try:
            raw = path.read_text(encoding="utf-8-sig").strip()
            payload = json.loads(raw) if raw else None
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict) and "pid" in payload:
            out.append((path.stem, payload))
    return out