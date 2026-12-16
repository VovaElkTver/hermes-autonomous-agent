"""internals_core — exposition layer of hermes-internals-mcp (док-07 §8.3).

Wiring targets the fork's REAL APIs only; where semantics are undecided the
tool stays ``not_wired`` (skeleton contract). Import boundary: the fork repo
root via HERMES_FORK_ROOT (default ~/hermes-autonomous-agent); everything else
is stdlib + sqlite read-only for queue_list.

Hard guarantees stay in server code: queue_list is a read-only SELECT,
queue_emit delegates to tasks_kernel.emit (the same writer path the controller
uses, with its busy-timeout), memory_recall delegates to the L1 provider.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from typing import Any

FORK_ROOT = os.getenv("HERMES_FORK_ROOT", os.path.expanduser("~/hermes-autonomous-agent"))
if FORK_ROOT not in sys.path:
    sys.path.insert(0, FORK_ROOT)


class InternalsUnavailable(Exception):
    """Fork internals not importable in this process (layout/env mismatch)."""


def _queue_db() -> str:
    import tasks_kernel  # fork root on sys.path
    return tasks_kernel._db_path()


def list_queue(limit: int = 20) -> list[dict[str, Any]]:
    """Read-only intent-level view of the agent queue (tk_task)."""
    try:
        import tasks_kernel
    except Exception as e:  # pragma: no cover - env dependent
        raise InternalsUnavailable(f"tasks_kernel import failed: {e}") from e
    path = _queue_db()
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        rows = conn.execute(
            "SELECT title, state, updated_at FROM tk_task "
            "ORDER BY seq DESC LIMIT ?", (int(limit),)).fetchall()
    finally:
        conn.close()
    return [{"title": t, "state": s, "updated_at": u} for t, s, u in rows]


def emit_event(event_id: str) -> int:
    """Fire a named queue event; returns the number of resumed wait_event subscribers."""
    try:
        import tasks_kernel
    except Exception as e:  # pragma: no cover - env dependent
        raise InternalsUnavailable(f"tasks_kernel import failed: {e}") from e
    return tasks_kernel.emit(event_id)


def recall(query: str, top_k: int = 5) -> list[dict[str, Any]]:
    """Intent-level memory recall over the L1 provider (sqlite plugin), never layers."""
    plugin = os.path.expanduser("~/.hermes/plugins/sqlite")
    if plugin not in sys.path:
        sys.path.insert(0, os.path.dirname(plugin))
    try:
        import importlib
        mod = importlib.import_module("sqlite")
        provider = mod.SqliteMemoryProvider()
        if not provider.is_available():
            raise InternalsUnavailable(provider.unavailable_reason())
        provider.initialize("hermes-internals-mcp")
        import json as _json
        raw = provider.handle_tool_call(
            "sqlite_memory", {"action": "search", "text": query, "limit": int(top_k)})
        hits = _json.loads(raw).get("results") or []
    except Exception as e:
        if isinstance(e, InternalsUnavailable):
            raise
        raise InternalsUnavailable(f"memory provider unavailable: {e}") from e
    out = []
    for h in hits:
        if isinstance(h, dict):
            out.append({"text": h.get("text") or h.get("content") or "",
                        "score": h.get("score")})
        else:  # pragma: no cover - provider contract drift
            out.append({"text": str(h), "score": None})
    return out