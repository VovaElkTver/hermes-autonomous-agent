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

import importlib
import json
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


def store_intent(text: str, kind: str = "fact") -> str:
    """Write an intent into L1 memory via the provider (server-side gates)."""
    plugin = os.path.expanduser("~/.hermes/plugins/sqlite")
    if plugin not in sys.path:
        sys.path.insert(0, os.path.dirname(plugin))
    try:
        import importlib
        import json as _json
        mod = importlib.import_module("sqlite")
        provider = mod.SqliteMemoryProvider()
        if not provider.is_available():
            raise InternalsUnavailable(provider.unavailable_reason())
        provider.initialize("hermes-internals-mcp")
        raw = provider.handle_tool_call(
            "sqlite_memory", {"action": "add", "text": text, "kind": kind})
        parsed = _json.loads(raw)
    except Exception as e:
        if isinstance(e, InternalsUnavailable):
            raise
        raise InternalsUnavailable(f"memory provider unavailable: {e}") from e
    if parsed.get("error"):
        raise InternalsUnavailable(parsed["error"])
    return str(parsed.get("id") or "")


def run_agent(goal: str, workdir: str, validation_cmd: str, owner: str = "agent") -> dict[str, Any]:
    """Delegate an agent-run proposal to the controller's canonical enqueue
    surface (``ctl_enqueue``): lands as DRAFT awaiting human agreement —
    server-side guarantee that an agent enqueue is a proposal, never a
    self-start (Вл-доктрина: жёсткие гарантии в код сервера).
    """
    import importlib
    at = importlib.import_module("plugins.controller.agent_tools")
    raw = at.ctl_enqueue({"goal": goal, "workdir": workdir,
                          "validation_cmd": validation_cmd, "owner": owner})
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else {"raw": parsed}


def plan_create(title: str, body: str, chat_id: str) -> list[str]:
    """Plan intent: append ordered tasks to the agent queue (tasks_kernel)."""
    try:
        import tasks_kernel
    except Exception as e:  # pragma: no cover - env dependent
        raise InternalsUnavailable(f"tasks_kernel import failed: {e}") from e
    return tasks_kernel.create_batch(chat_id, [{"title": title, "body": body}])


def schedule_intent(when_iso: str, wake: str, goal: str) -> dict[str, Any]:
    """Future-intent acceptance: delegates to the controller's canonical wake
    surface (``_ctl_followup`` add) so ALL validation lives in server code —
    the model only states the intent (Вл-доктрина: процедуры в код сервера).
    """
    import importlib
    from datetime import datetime
    at = importlib.import_module("plugins.controller.agent_tools")
    epoch = datetime.fromisoformat(when_iso).timestamp()
    raw = at._ctl_followup({
        "op": "add", "kind": "reminder", "text": goal, "due_at": epoch,
        "max_repeats": 1, "scope_task": "session:hermes-internals-mcp",
        "provenance": {"wake": wake, "via": "hermes-internals-mcp"},
    })
    parsed = json.loads(raw)
    row = parsed.get("row") if isinstance(parsed, dict) else None
    return row if isinstance(row, dict) else parsed


def invalidate_fact(fact_id: str) -> bool:
    """Temporal invalidation of a stored fact (cleanup path for tests)."""
    plugin = os.path.expanduser("~/.hermes/plugins/sqlite")
    if plugin not in sys.path:
        sys.path.insert(0, os.path.dirname(plugin))
    try:
        import importlib
        mod = importlib.import_module("sqlite")
        provider = mod.SqliteMemoryProvider()
        provider.initialize("hermes-internals-mcp")
        return bool(provider._invalidate(fact_id))
    except Exception:
        return False