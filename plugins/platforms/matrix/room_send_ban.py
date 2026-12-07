"""Per-room SEND-BAN for the Matrix adapter (Вл directive 07.12; plans w-0058/w-0059).

Semantics (confirmed by Вл 07.12 22:12):

- A per-room flag. While set, NOTHING leaves this gateway toward that room: text,
  edits, media, voice, pickers, reactions, typing indicators and read receipts are
  all refused BEFORE the network call (fail-closed), including gateway service
  forms. The agent keeps LISTENING — inbound processing is untouched; only the
  outbound path is hard-blocked in code, so no model decision or service message
  can reach a banned room.
- Set/unset by an explicit directive from an allowed user's Matrix DM via the
  ``matrix_room_ban`` tool. The gateway ingest gate (MATRIX_ALLOWED_USERS) already
  restricts which users can trigger the agent; the tool additionally refuses any
  turn that is not a Matrix DM with a bound trusted actor.
- Auto-set: when an invite brings the bot into a room with MORE THAN 2 joined
  members it joins, listens to everything, and the ban is applied automatically
  (source="auto_invite"). DM invites (is_direct) are never auto-muted.
- Persistence: JSON under the profile Matrix store dir (next to crypto.db and the
  sync token), so bans survive gateway restarts. A corrupt or missing file yields
  an empty ban set + an ERROR log — the feature never invents a ban and never
  silently loses one.

Extracted per the FILE_LINES doctrine: the adapter keeps one-line hooks.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "ROOM_SEND_BAN_FILE",
    "RoomSendBanStore",
    "RoomSendBannedError",
    "bind_room_resolver",
    "bind_room_send_ban_store",
    "get_room_send_ban_store",
    "resolve_room_query",
]

ROOM_SEND_BAN_FILE = "room_send_bans.json"


class RoomSendBannedError(RuntimeError):
    """Raised by the adapter's fail-closed send gate when a room is send-banned."""

    def __init__(self, room_id: str, operation: str = "send") -> None:
        self.room_id = room_id
        self.operation = operation
        super().__init__(
            f"Matrix: {operation} to room {room_id} is BLOCKED in code — the room send-ban "
            f"flag is set. Nothing (messages, media, reactions, typing, service notices) can "
            f"be sent to this room. Lift only via an explicit permissive directive from an "
            f"allowed user's Matrix DM (matrix_room_ban tool, banned=false)."
        )


class RoomSendBanStore:
    """File-backed set of send-banned rooms. All I/O is fail-soft; bans are loud in logs."""

    def __init__(self, path: Optional[Path] = None) -> None:
        # path=None → in-memory store (test stubs built without __init__); no persistence.
        self._path = Path(path) if path is not None else None
        self._bans: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.load()

    def load(self) -> None:
        """(Re)load from disk. Missing file → empty. Corrupt → empty + ERROR (never invented)."""
        if self._path is None:
            self._bans = {}
            return
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._bans = {}
            return
        except OSError as exc:
            logger.error("Matrix: room send-ban file unreadable (%s): %s", self._path, exc)
            self._bans = {}
            return
        try:
            data = json.loads(raw)
            bans = data.get("bans", {}) if isinstance(data, dict) else {}
            if not isinstance(bans, dict):
                raise ValueError("bans is not a mapping")
            self._bans = {str(k): dict(v) for k, v in bans.items() if isinstance(v, dict)}
        except (json.JSONDecodeError, ValueError) as exc:
            logger.error(
                "Matrix: room send-ban file corrupt (%s): %s — starting with EMPTY ban set",
                self._path, exc)
            self._bans = {}

    def is_banned(self, room_id: str) -> bool:
        with self._lock:
            return str(room_id) in self._bans

    def ban(self, room_id: str, *, source: str, set_by: str, reason: str = "") -> dict[str, Any]:
        """Set the ban (idempotent) and persist. Returns the stored entry."""
        room_id = str(room_id)
        entry: dict[str, Any] = {
            "room_id": room_id,
            "source": source,
            "set_by": set_by,
            "reason": reason,
            "set_at": time.time(),
            "set_at_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
        }
        with self._lock:
            self._bans[room_id] = entry
            self._save_locked()
        logger.info("Matrix: room %s SEND-BANNED (source=%s by=%s reason=%r)",
                    room_id, source, set_by, reason)
        return dict(entry)

    def unban(self, room_id: str, *, set_by: str = "", reason: str = "") -> bool:
        """Lift the ban; True when a ban existed. Persists the removal."""
        room_id = str(room_id)
        with self._lock:
            existed = room_id in self._bans
            if existed:
                self._bans.pop(room_id, None)
                self._save_locked()
        if existed:
            logger.info("Matrix: room %s send-ban LIFTED (by=%s reason=%r)", room_id, set_by, reason)
        return existed

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {rid: dict(entry) for rid, entry in self._bans.items()}

    def _save_locked(self) -> None:
        """Atomic write (tmp+rename). Failure is loud but never fatal to the send path."""
        if self._path is None:
            return  # in-memory store: no persistence
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"version": 1, "bans": self._bans}, ensure_ascii=False, indent=1),
                encoding="utf-8")
            tmp.replace(self._path)
        except OSError as exc:
            logger.error("Matrix: room send-ban persist FAILED (%s): %s — in-memory state only",
                         self._path, exc)


_STORE: Optional[RoomSendBanStore] = None
_RESOLVER: Optional[Callable[[str], list[tuple[str, str]]]] = None


def _default_ban_file() -> Path:
    # Canonical resolution (omp review of 9cf8ae8c1bc, finding 3): context-local override →
    # HERMES_HOME env → platform default via hermes_constants — not a bare env read.
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home()) / "matrix_room_send_bans.json"
    except Exception:
        home = os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
        return Path(home) / "matrix_room_send_bans.json"


def get_room_send_ban_store(path: Optional[Path] = None) -> RoomSendBanStore:
    """Process singleton. ``path`` applies on first creation only; later calls reuse the bound store."""
    global _STORE
    if _STORE is None:
        _STORE = RoomSendBanStore(Path(path) if path is not None else _default_ban_file())
    return _STORE


def bind_room_send_ban_store(store: RoomSendBanStore) -> None:
    """The adapter binds its profile-scoped store so gate and tool share ONE instance."""
    global _STORE
    _STORE = store


def bind_room_resolver(fn: Optional[Callable[[str], list[tuple[str, str]]]]) -> None:
    """Bind the adapter's sync room query (name/ID → [(room_id, display_name)]) for the tool."""
    global _RESOLVER
    _RESOLVER = fn


def resolve_room_query(query: str) -> list[tuple[str, str]]:
    """[(room_id, display_name)] via the adapter-bound resolver; [] when unbound or empty result."""
    fn = _RESOLVER
    if fn is None or not (query or "").strip():
        return []
    try:
        out = fn(query.strip())
        return list(out) if isinstance(out, list) else []
    except Exception:
        logger.debug("Matrix: room resolver failed for %r", query, exc_info=True)
        return []
