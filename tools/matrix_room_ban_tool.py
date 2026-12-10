#!/usr/bin/env python3
"""Matrix room send-ban control (Вл directive 07.12; plans w-0058/w-0059).

Flips the per-room send-ban flag that the Matrix adapter enforces fail-closed on
every outbound chokepoint (see plugins/platforms/matrix/room_send_ban.py). The
tool itself changes no routing: once the flag is set, NOTHING can be sent to the
room — messages, media, edits, reactions, typing, read receipts and gateway
service forms alike — until an explicit permissive directive lifts it.

Directive rule (Вл 07.12, confirmed 22:12): only an explicit directive from an
ALLOWED USER's Matrix DM may change the flag. Enforced at three levels:

- the gateway ingest gate (MATRIX_ALLOWED_USERS) restricts which users can
  trigger the agent at all;
- the handler refuses any turn that is not platform=matrix with chat_type=dm
  and a bound trusted actor;
- the handler re-checks the actor DIRECTLY against the live adapter's effective
  allowlist (``_allowed_user_ids`` = YAML ``allowed_users`` / MATRIX_ALLOWED_USERS):
  an empty allowlist carries no directive authority (fail closed), and an actor
  outside it is refused even if the ingest gate would have let the turn through.
  (omp review of 9cf8ae8c1bc, finding 1 — authority was only indirect.)

Store and room list come from the SESSION's live matrix adapter — the
profile-aware fail-closed lookup that ``tools/send_message_senders._live_adapter``
uses (multiplex: the ACTIVE profile's adapter, never a bare default-profile hit,
never a process-global singleton). A secondary profile's turn can never act
through another profile's store or room list. (omp finding 2.)

Rooms the bot was invited to with >2 joined members are auto-muted on join by
the adapter (source="auto_invite") — no tool call needed there.
"""

import json

from gateway.config import Platform
from gateway.session_context import get_session_env
from tools.registry import registry, tool_error

MATRIX_ROOM_BAN_SCHEMA = {
    "name": "matrix_room_ban",
    "description": (
        "Set or lift the send-ban (mute) flag on a Matrix room. While banned, the gateway "
        "CANNOT send anything to that room — messages, media, edits, reactions, typing and "
        "service notices are all blocked in code; the agent still listens. Use when the owner "
        "instructs from their Matrix DM: 'mute/не пиши в комнату X' → banned=true; "
        "'разрши писать в X / unmute' → banned=false. Rooms the bot was invited to with >2 "
        "members are auto-muted on join already. `room` accepts a room ID (!...:server) or an "
        "unambiguous name fragment; on ambiguity the tool lists candidates."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "room": {
                "type": "string",
                "description": (
                    "Matrix room ID (!...:server) or an unambiguous name fragment of a joined room."
                ),
            },
            "banned": {
                "type": "boolean",
                "description": "true = mute (ban all sends to the room), false = lift the ban.",
            },
            "reason": {
                "type": "string",
                "description": "Optional: why (quote the owner's directive); stored with the flag.",
            },
        },
        "required": ["room", "banned"],
    },
}


def _directive_context() -> tuple[bool, str, str]:
    """(ok, why, actor) — the turn must be a Matrix DM with a bound trusted actor."""
    platform = str(get_session_env("HERMES_SESSION_PLATFORM", "") or "").lower()
    if "matrix" not in platform:
        return False, f"this turn is not a Matrix session (platform={platform or 'unknown'})", ""
    chat_type = str(get_session_env("HERMES_SESSION_CHAT_TYPE", "") or "").lower()
    if chat_type != "dm":
        return False, f"this turn is not from a Matrix DM (chat_type={chat_type or 'unknown'})", ""
    actor = (
        get_session_env("HERMES_SESSION_ACTOR_ID", "")
        or get_session_env("HERMES_SESSION_USER_ID", "")
        or ""
    ).strip()
    if not actor:
        return False, "no trusted actor bound to this turn", ""
    return True, "", actor


def _resolve_matrix_adapter():
    """(adapter, why) — the SESSION's live matrix adapter, profile-aware.

    Same fail-closed seam as the send_message tools (multiplex: the active
    profile's adapter via ``_authorization_adapter``; a secondary profile with no
    adapter yields None, never the default bot). ``(None, why)`` when no gateway
    runner is active or the lookup fails.
    """
    try:
        from tools.send_message_senders import _live_adapter
        _runner, adapter = _live_adapter(Platform.MATRIX)
    except Exception:
        adapter = None
    if adapter is None:
        return None, ("no live matrix adapter for this session — the gateway runner is not "
                      "active or the matrix platform is unavailable")
    return adapter, ""


def matrix_room_ban(room: str, banned: bool, reason: str = "") -> str:
    """Set/unmute the send-ban flag; JSON result. Refuses outside an allowed-user Matrix DM."""
    ok, why, actor = _directive_context()
    if not ok:
        return tool_error(
            f"matrix_room_ban refused: {why}. The send-ban flag may only be changed by an "
            f"explicit directive from an allowed user's Matrix DM.")
    adapter, why = _resolve_matrix_adapter()
    if adapter is None:
        return tool_error(f"matrix_room_ban refused: {why}.")
    allowed = {str(u) for u in (getattr(adapter, "_allowed_user_ids", None) or ())}
    if not allowed:
        return tool_error(
            "matrix_room_ban refused: the effective allowlist (allowed_users / "
            "MATRIX_ALLOWED_USERS) is empty — no user holds directive authority until an "
            "allowlist is configured.")
    if actor not in allowed:
        return tool_error(
            f"matrix_room_ban refused: actor {actor} is not in the effective allowlist "
            "(allowed_users / MATRIX_ALLOWED_USERS).")
    store = getattr(adapter, "_send_bans_store", None)
    if store is None:
        return tool_error(
            "matrix_room_ban refused: adapter send-ban store not bound — connect() has not run.")
    q = (room or "").strip()
    if not q:
        return tool_error(
            "matrix_room_ban: 'room' is required — a room ID (!...:server) or an unambiguous "
            "name fragment of a joined room.")
    resolver = getattr(adapter, "_resolve_room_query", None)
    matches: list = []
    if callable(resolver):
        result = resolver(q)
        if isinstance(result, list):
            matches = result
    if not matches:
        return tool_error(
            f"matrix_room_ban: room {q!r} not found among joined rooms — pass the exact room "
            f"ID (!...:server).")
    if len(matches) > 1:
        cands = "; ".join(f"{rid} ({name})" for rid, name in matches[:8])
        return tool_error(
            f"matrix_room_ban: ambiguous room {q!r}: {cands} — re-call with the exact room ID.")
    room_id, name = matches[0]
    if banned:
        entry = store.ban(
            room_id, source="dm_directive", set_by=actor,
            reason=reason or "explicit directive from allowed-user Matrix DM")
        return json.dumps(
            {"success": True, "action": "banned", "room_id": room_id, "room_name": name,
             "entry": entry},
            ensure_ascii=False)
    was = store.unban(
        room_id, set_by=actor,
        reason=reason or "explicit permissive directive from allowed-user Matrix DM")
    return json.dumps(
        {"success": True, "action": "unbanned", "room_id": room_id, "room_name": name,
         "was_banned": was},
        ensure_ascii=False)


registry.register(
    name="matrix_room_ban",
    toolset="hermes-matrix",
    schema=MATRIX_ROOM_BAN_SCHEMA,
    handler=lambda args, **kw: matrix_room_ban(
        room=args.get("room", ""),
        banned=bool(args.get("banned", False)),
        reason=args.get("reason", "") or ""),
    emoji="🔇",
)
