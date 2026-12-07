#!/usr/bin/env python3
"""Matrix room send-ban control (Вл directive 07.12; plans w-0058/w-0059).

Flips the per-room send-ban flag that the Matrix adapter enforces fail-closed on
every outbound chokepoint (see plugins/platforms/matrix/room_send_ban.py). The
tool itself changes no routing: once the flag is set, NOTHING can be sent to the
room — messages, media, edits, reactions, typing, read receipts and gateway
service forms alike — until an explicit permissive directive lifts it.

Directive rule (Вл 07.12, confirmed 22:12): only an explicit directive from an
ALLOWED USER's Matrix DM may change the flag. The gateway ingest gate
(MATRIX_ALLOWED_USERS) already restricts which users can trigger the agent, so a
directive seen by the agent comes from an allowed user; the handler additionally
refuses any turn that is not platform=matrix with chat_type=dm and a bound
trusted actor. Rooms the bot was invited to with >2 joined members are auto-muted
on join by the adapter (source="auto_invite") — no tool call needed there.
"""

import json

from gateway.session_context import get_session_env
from plugins.platforms.matrix.room_send_ban import get_room_send_ban_store, resolve_room_query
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


def matrix_room_ban(room: str, banned: bool, reason: str = "") -> str:
    """Set/unmute the send-ban flag; JSON result. Refuses outside an allowed-user Matrix DM."""
    ok, why, actor = _directive_context()
    if not ok:
        return tool_error(
            f"matrix_room_ban refused: {why}. The send-ban flag may only be changed by an "
            f"explicit directive from an allowed user's Matrix DM.")
    q = (room or "").strip()
    if not q:
        return tool_error(
            "matrix_room_ban: 'room' is required — a room ID (!...:server) or an unambiguous "
            "name fragment of a joined room.")
    matches = resolve_room_query(q)
    if not matches:
        return tool_error(
            f"matrix_room_ban: room {q!r} not found among joined rooms — pass the exact room "
            f"ID (!...:server).")
    if len(matches) > 1:
        cands = "; ".join(f"{rid} ({name})" for rid, name in matches[:8])
        return tool_error(
            f"matrix_room_ban: ambiguous room {q!r}: {cands} — re-call with the exact room ID.")
    room_id, name = matches[0]
    store = get_room_send_ban_store()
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
