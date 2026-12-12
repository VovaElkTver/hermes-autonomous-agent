"""Schema-resilient dialogue chain over ``state.db``.

Builds the *canonical* message chain (each record carries a pointer to the
previous record) keyed by ``message_uid``, so that restoring a slice of a
dialogue is an O(slice) walk back along ``prev_message_uid`` instead of an
O(session) re-scan "from the very beginning".

Design constraints (owner directive, 2026-12-12):

* **Update-safe / schema-resilient.** After an agent update ``state.db`` may
  have a different structure. Every column this module relies on is resolved
  defensively (``PRAGMA table_info``); a missing or renamed column degrades to
  a documented fallback, never a crash. The module is therefore able to carry
  out its own *remap* as the schema evolves.
* **Canonical = ``active = 1``.** A ``message_uid`` is *not* unique per row:
  compaction/replay writes many revision rows that share one ``message_uid``
  (observed: 26 rows for a single uid, 13584 of 13618 rows ``active=0`` in one
  session). The chain is therefore built over canonical rows only and
  de-duplicated by ``message_uid`` (greatest ``(active, display_order, id)``
  wins).
* **Key = ``message_uid``.** This is the remap target: graph/vector stores key
  their message nodes by ``message_uid`` so they link back to ``state.db``.

This module is pure stdlib (``sqlite3``) so it is unit-testable without the
heavy ``agent-session`` extras, and it is meant to be *reused* by the existing
migration / graph writers rather than run as a parallel mechanism.
"""

from __future__ import annotations

import hashlib
import sqlite3
from typing import Any, Iterable, Optional

__all__ = [
    "build_prev_map",
    "compute_dialogue_chain",
    "remap_node_key",
    "resolve_columns",
]

# Record keys produced by compute_dialogue_chain; extra_columns clashing
# with these are skipped so records stay unambiguous.
_CORE_RECORD_KEYS = frozenset({
    "message_uid", "prev_message_uid", "session_id", "display_order",
    "role", "timestamp", "content",
})


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Return the set of column names for *table* (empty if absent)."""
    try:
        cur = conn.execute(f"PRAGMA table_info({table})")
        return {row[1] for row in cur.fetchall()}
    except sqlite3.Error:
        return set()


def _pick(cols: set[str], *candidates: str) -> Optional[str]:
    """First candidate column that actually exists; ``None`` otherwise."""
    for name in candidates:
        if name in cols:
            return name
    return None


def resolve_columns(conn: sqlite3.Connection) -> dict[str, Optional[str]]:
    """Resolve the columns ``compute_dialogue_chain`` needs, with fallbacks.

    Exposed separately so callers (and tests) can see exactly which physical
    columns a given ``state.db`` schema provides.
    """
    cols = _table_columns(conn, "messages")
    if not cols:
        raise RuntimeError("state.db: 'messages' table not found")
    return {
        "uid": _pick(cols, "message_uid"),
        "id": _pick(cols, "id", "rowid"),
        "session": _pick(cols, "session_id"),
        "active": _pick(cols, "active"),
        "order": _pick(cols, "display_order"),
        "timestamp": _pick(cols, "timestamp"),
        "role": _pick(cols, "role"),
        "content": _pick(cols, "content"),
    }


def _derived_uid(id_value: Any) -> str:
    """Stable fallback key when a schema has no ``message_uid`` column."""
    digest = hashlib.sha1(f"msg:{id_value}".encode()).hexdigest()
    return f"derived_{digest[:24]}"


def compute_dialogue_chain(
    conn: sqlite3.Connection,
    session_id: Optional[str] = None,
    *,
    active_only: bool = True,
    include_content: bool = False,
    content_limit: int = 500,
    limit_per_session: Optional[int] = None,
    extra_columns: Optional[Iterable[str]] = None,
    require_content: bool = False,
) -> list[dict[str, Any]]:
    """Return the canonical dialogue chain, newest schema-drift tolerant.

    One dict per canonical message::

        {
          "message_uid": str,           # canonical key (remap target)
          "prev_message_uid": str|None, # previous in chain; None == head
          "session_id": str|None,
          "display_order": int|float|None,
          "role": str|None,
          "timestamp": float|None,
          "content": str|None,          # present only if include_content
        }

    Parameters
    ----------
    conn:
        Open ``sqlite3`` connection to ``state.db`` (read-only is fine).
    session_id:
        Restrict to one session; ``None`` walks every session.
    active_only:
        Keep only ``active = 1`` rows when an ``active`` column exists. Ignored
        (degrades gracefully) when the schema has no such column.
    include_content / content_limit:
        Optionally carry message content (truncated) for graph builders.
    limit_per_session:
        Optional cap of canonical messages per session (most recent first is
        *not* implied; the cap is applied after ordering, from the head).
    extra_columns:
        Additional ``messages`` columns to carry on each record under their
        own name (e.g. ``["tool_name"]``). Columns missing from the schema
        degrade to ``None``; names clashing with core record keys are
        skipped.
    require_content:
        Skip rows whose content is NULL/'' (when a content column exists) so
        the chain links only meaningful messages; ``prev_message_uid`` then
        points at the previous *kept* message.
    """
    resolved = resolve_columns(conn)
    uid_col = resolved["uid"]
    id_col = resolved["id"]
    sess_col = resolved["session"]
    active_col = resolved["active"]
    order_col = resolved["order"]
    ts_col = resolved["timestamp"]
    role_col = resolved["role"]
    content_col = resolved["content"]

    raw_cols = _table_columns(conn, "messages")
    requested_extras = [
        name for name in (extra_columns or ())
        if name not in _CORE_RECORD_KEYS
    ]
    extra_cols = [name for name in requested_extras if name in raw_cols]
    extra_set = set(extra_cols)

    # Build a defensive SELECT over only the columns that exist.
    select_parts: list[str] = []
    if sess_col:
        select_parts.append(f"{sess_col} AS session_id")
    if uid_col:
        select_parts.append(f"{uid_col} AS uid_raw")
    if id_col:
        select_parts.append(f"{id_col} AS id_raw")
    if active_col:
        select_parts.append(f"{active_col} AS active_raw")
    if order_col:
        select_parts.append(f"{order_col} AS order_raw")
    if ts_col:
        select_parts.append(f"{ts_col} AS ts_raw")
    if role_col:
        select_parts.append(f"{role_col} AS role_raw")
    if include_content and content_col:
        select_parts.append(f"substr({content_col}, 1, ?) AS content_raw")
    for name in extra_cols:
        select_parts.append(f"{name} AS extra_{name}")

    if not select_parts:
        raise RuntimeError("state.db: no readable columns on 'messages'")

    sql = f"SELECT {', '.join(select_parts)} FROM messages"
    # Bind order follows SQL text order: SELECT-list placeholders first,
    # then WHERE placeholders.
    params: list[Any] = []
    if include_content and content_col:
        params.append(content_limit)
    where: list[str] = []
    if session_id is not None and sess_col:
        where.append(f"{sess_col} = ?")
        params.append(session_id)
    if require_content and content_col:
        where.append(f"{content_col} IS NOT NULL AND {content_col} != ''")
    if where:
        sql += " WHERE " + " AND ".join(where)
    # Stable physical order as a deterministic base; we re-sort explicitly.
    if id_col:
        sql += f" ORDER BY {id_col}"

    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []

    # Positional index map, computed to stay correct under column drift.
    pos = 0
    idx: dict[str, int] = {}
    if sess_col:
        idx["session_id"] = pos; pos += 1
    if uid_col:
        idx["uid_raw"] = pos; pos += 1
    if id_col:
        idx["id_raw"] = pos; pos += 1
    if active_col:
        idx["active_raw"] = pos; pos += 1
    if order_col:
        idx["order_raw"] = pos; pos += 1
    if ts_col:
        idx["ts_raw"] = pos; pos += 1
    if role_col:
        idx["role_raw"] = pos; pos += 1
    if include_content and content_col:
        idx["content_raw"] = pos; pos += 1
    for name in extra_cols:
        idx[f"extra_{name}"] = pos; pos += 1

    def get(row: tuple, key: str) -> Any:
        i = idx.get(key)
        return row[i] if i is not None and i < len(row) else None

    # De-duplicate versions: greatest (active, order/ts, id) wins per uid.
    best: dict[Any, tuple] = {}
    for row in rows:
        uid = get(row, "uid_raw")
        if uid in (None, ""):
            id_raw = get(row, "id_raw")
            uid = _derived_uid(id_raw) if id_raw is not None else None
        if uid is None:
            continue
        if active_only and active_col is not None:
            active_val = get(row, "active_raw")
            try:
                if int(active_val) != 1:
                    continue
            except (TypeError, ValueError):
                # Unparseable active flag: treat as not-canonical only if the
                # column otherwise parses as int elsewhere; keep it to be safe.
                pass
        rank = (
            1 if (active_col is not None and _as_int(get(row, "active_raw")) == 1) else 0,
            _as_num(get(row, "order_raw")),
            _as_num(get(row, "id_raw")),
        )
        cur = best.get(uid)
        if cur is None or rank >= cur[0]:
            best[uid] = (rank, row)

    # Order canonical messages per session, then link prev pointers.
    records: list[dict[str, Any]] = []
    by_session: dict[Any, list[tuple]] = {}
    for uid, (_rank, row) in best.items():
        sid = get(row, "session_id")
        by_session.setdefault(sid, []).append((uid, row))

    for sid, items in by_session.items():
        items.sort(
            key=lambda t: (
                _as_num(get(t[1], "order_raw")),
                _as_num(get(t[1], "ts_raw")),
                _as_num(get(t[1], "id_raw")),
            )
        )
        if limit_per_session is not None:
            items = items[:limit_per_session]
        prev_uid: Optional[str] = None
        for uid, row in items:
            rec: dict[str, Any] = {
                "message_uid": uid,
                "prev_message_uid": prev_uid,
                "session_id": sid,
                "display_order": get(row, "order_raw"),
                "role": get(row, "role_raw"),
                "timestamp": get(row, "ts_raw"),
            }
            if include_content:
                rec["content"] = get(row, "content_raw")
            for name in requested_extras:
                rec[name] = get(row, f"extra_{name}") if name in extra_set else None
            records.append(rec)
            prev_uid = uid

    return records


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def build_prev_map(records: Iterable[dict[str, Any]]) -> dict[str, Optional[str]]:
    """``{message_uid: prev_message_uid}`` — the remap/lookup table."""
    return {r["message_uid"]: r.get("prev_message_uid") for r in records}


def remap_node_key(node_id: str, uid_by_any: dict[str, str]) -> str:
    """Map a legacy graph node key (``msg_<uuid>`` / ``msg_<id>``) to its
    canonical ``message_uid`` when a correspondence is known, else return the
    original key unchanged (never silently drop a node)."""
    for legacy, uid in uid_by_any.items():
        if node_id == legacy or node_id == f"msg_{legacy}":
            return uid
    return node_id