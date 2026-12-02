#!/usr/bin/env python3
"""Fork/Join conversation branches: agent-facing tools over the session DB.

Mirrors the /fork and /join slash commands (gateway/slash_commands_fork.py) as
inline tools so the model can branch a discussion on its own when a chat
diverges, and merge it back (work-note by default) when the threads converge.
"""

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

FORK_SCHEMA: dict[str, Any] = {
    "name": "session_fork",
    "description": (
        "Fork this conversation into an independent branch. The new branch shares the parent history "
        "(lazy overlay — no copy). Use when the discussion splits into a side-topic that "
        "deserves its own context window; announce the branch id in your reply."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Optional short title for the branch."},
            "probe_id": {"type": "string", "description": (
                "Optional investigation probe this branch will run (prb…). Structural "
                "binding only — results still need investigation(op='assess').")},
        },
        "required": [],
    },
}


def session_fork(name: str = "", probe_id: str = "", db=None, current_session_id: str = "") -> str:
    """Create a lazy fork branch of ``current_session_id``; returns JSON status."""
    import json as _json

    if db is None or not current_session_id:
        return _json.dumps({"ok": False, "error": "session database unavailable"})
    base_uid = db.get_last_message_uid(current_session_id)
    if not base_uid:
        return _json.dumps({"ok": False, "error": "parent has no messages yet"})
    child_id = f"{current_session_id}-f{db.new_branch_id()}"
    db.ensure_session(child_id, source="agent-fork", session_key=f"{current_session_id}:fork",
                      parent_session_id=current_session_id)
    branch_id = db.new_branch_id()
    db.create_branch_row(branch_id, current_session_id, child_id, base_uid,
                         title=(str(name)[:80] if name else None))
    if name:
        try:
            db.set_session_title(child_id, str(name)[:80])
        except Exception:
            pass
    # INVESTIGATION-HOOK: fork-side probe stamp (spec §3 H3, fork half) — the model
    # declared which probe this branch answers; bind structurally, record nothing
    # when the declaration does not resolve. The read stays plain lazy fork.
    from agent import investigation_hooks
    stamp = investigation_hooks.stamp_fork_probe(db, current_session_id, branch_id,
                                                 probe_id, name)
    logger.info("session_fork: %s forked from %s as %s", child_id, current_session_id, branch_id)
    return _json.dumps({"ok": True, "branch_id": branch_id, "name": name or branch_id,
                        "child_session_id": child_id,
                        "base_message_uid": base_uid,
                        **({"investigation": stamp} if stamp else {})})


JOIN_SCHEMA: dict[str, Any] = {
    "name": "session_join",
    "description": (
        "Join a previously forked branch back into its parent conversation. Default strategy "
        "'note' appends one compressed work-note to the parent; 'append' moves raw branch rows; "
        "'discard' closes the branch without merging."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "branch_id": {"type": "string", "description": "Branch name (from session_fork 'name') or id ('b…'). Omit to list active branches."},
            "strategy": {"type": "string", "enum": ["note", "append", "discard"], "description": "Default note."},
        },
        "required": [],
    },
}


def finalize_branch_terminal(db, branch: dict[str, Any], *, reason: str = "",
                            session_key: Optional[str] = None) -> None:
    """Fail-open session finalize for a branch that just became terminal (joined/abandoned).

    The fork-guardrails plugin releases its checkout/service leases in the
    ``on_session_finalize`` hook; without this call a join through the agent
    tool path (or the headless planning conveyors) leaks the child branch's
    leases. A hook failure must never fail the join itself. Callers holding
    the child's routing key pass it as ``session_key`` (sync DBs may also be
    given as ``db`` and the key is looked up lazily).
    """
    child_sid = str(branch.get("child_session_id") or "")
    if not child_sid:
        return
    try:
        from hermes_cli.lifecycle import finalize_session

        if not session_key and db is not None:
            try:
                session_key = db.get_session_key(child_sid)
            except Exception:
                session_key = None
        kwargs: dict[str, Any] = {"session_id": child_sid}
        if session_key:
            kwargs["session_key"] = session_key
        label = f"branch {branch.get('branch_id', '')} terminal"
        if reason:
            label += f" ({reason})"
        kwargs["reason"] = label
        finalize_session(**kwargs)
    except Exception:
        logger.debug("branch terminal finalize failed for %s", child_sid, exc_info=True)


def session_join(branch_id: str = "", strategy: str = "note", db=None,
                 current_session_id: str = "") -> str:
    import json as _json

    if db is None or not current_session_id:
        return _json.dumps({"ok": False, "error": "session database unavailable"})
    if not branch_id:
        active = db.list_active_branches(current_session_id)
        return _json.dumps({"ok": True, "branches": active})
    branch = db.get_branch(branch_id)
    if branch is None or branch.get("parent_session_id") != current_session_id:
        # Names, not hex (Вл 30.10): resolve against this session's active
        # branches by immutable branch title.
        arg = str(branch_id).lower()
        branch = next((b for b in db.list_active_branches(current_session_id)
                       if str(_json.loads(b.get("meta_json") or "{}").get("title")
                             or "").lower() == arg), None)
        if branch is None:
            return _json.dumps({"ok": False, "error": f"no such active branch {branch_id!r}"})
    if branch["parent_session_id"] != current_session_id:
        return _json.dumps({"ok": False,
                            "error": "branch does not belong to this session"})
    if branch["status"] != "active":
        return _json.dumps({"ok": False, "error": f"branch already {branch['status']}"})
    branch_id = branch["branch_id"]
    if strategy == "append":
        moved = db._move_branch_rows_to_parent_sync(branch)
        if not moved:
            return _json.dumps({"ok": False,
                                "error": "parent tail was compacted after the fork; use strategy 'note'"})
    elif strategy == "discard":
        pass
    else:
        # 'note' requires the compressor; handled by the gateway join path — here we fall back
        # to moving nothing and recording the join so /join note can be used from the parent.
        pass
    updated = db.set_branch_status(branch_id, "joined", join_strategy=strategy)
    if not updated:
        return _json.dumps({"ok": False, "error": "branch transition failed"})
    # Terminality: the branch is done — release its session state (fork-guardrails
    # leases) so nothing dangles off the joined child.
    finalize_branch_terminal(db, branch, reason=f"join:{strategy}")
    return _json.dumps({"ok": True, "branch_id": branch_id, "strategy": strategy,
                        "note": "use /join for compressor-quality summary" if strategy == "note" else ""})


from tools.registry import registry

registry.register(
    name="session_fork",
    toolset="sessions",
    schema=FORK_SCHEMA,
    handler=lambda args, **kw: session_fork(
        name=args.get("name") or "", probe_id=args.get("probe_id") or "",
        db=kw.get("db"),
        current_session_id=kw.get("current_session_id") or ""),
    emoji="⑂")

registry.register(
    name="session_join",
    toolset="sessions",
    schema=JOIN_SCHEMA,
    handler=lambda args, **kw: session_join(
        branch_id=args.get("branch_id") or "", strategy=args.get("strategy") or "note",
        db=kw.get("db"), current_session_id=kw.get("current_session_id") or ""),
    emoji="⇥")
