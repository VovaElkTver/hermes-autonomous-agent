"""Д13: room_rooms escape hatch for DM auto-classification (30.11 #admin-sos incident).

Any room with <=2 joined members is auto-DM (that part stays: unnamed small rooms are the
client auto-DM shape and m.direct is absent on this homeserver). The incident: a named admin
room with exactly two joined members was DM-classified, which silently bypassed
MATRIX_REQUIRE_MENTION — every human-to-human message became a "user turn", the silence guard
rejected the model's correct NO_REPLY, and a runtime warning landed in the humans' work chat.

Fix: rooms listed in extra.room_rooms / MATRIX_ROOM_ROOMS are never DM-classified.
"""
import pytest

from plugins.platforms.matrix.adapter import MatrixAdapter
from gateway.platforms.base import PlatformConfig


def _make_adapter(room_rooms=None):
    extra = {"homeserver": "https://matrix.example.org", "user_id": "@bot:example.org"}
    if room_rooms:
        extra["room_rooms"] = room_rooms
    return MatrixAdapter(PlatformConfig(enabled=True, token="syt_test_token", extra=extra))


def _stub(adapter, *, name=None, members=2, dm=False, room="!r:example.org"):
    adapter._dm_rooms = {room: True} if dm else {}

    async def state_value(room_id, event_type, key):
        return name if event_type == "m.room.name" else None

    async def member_count(room_id):
        return members

    adapter._get_room_state_value = state_value
    adapter._get_room_member_count = member_count
    return room


@pytest.mark.asyncio
class TestRoomRooms:
    async def test_two_member_room_defaults_to_dm_without_list(self):
        """Baseline behavior preserved when nothing is configured (existing fleet relies on it)."""
        adapter = _make_adapter()
        room = _stub(adapter, name="SOS Admin", members=2)
        identity = await adapter._resolve_room_identity(room)
        assert identity.chat_type == "dm"

    async def test_listed_room_is_never_dm_even_at_two_members(self):
        """The #admin-sos case: an explicitly configured room-room keeps group semantics."""
        adapter = _make_adapter(room_rooms="!admin-sos:example.org,!other:example.org")
        room = _stub(adapter, name="SOS Admin", members=2, room="!admin-sos:example.org")
        identity = await adapter._resolve_room_identity(room)
        assert identity.chat_type == "room"

    async def test_listed_direct_room_also_stays_room(self):
        """room_rooms outranks even m.direct data — the operator named the room's semantics."""
        adapter = _make_adapter(room_rooms="!odd:example.org")
        room = _stub(adapter, name="Odd DM", members=2, dm=True, room="!odd:example.org")
        identity = await adapter._resolve_room_identity(room)
        assert identity.chat_type == "room"

    async def test_unlisted_rooms_unaffected_by_the_feature(self):
        adapter = _make_adapter(room_rooms="!somewhere:example.org")
        room = _stub(adapter, members=2, room="!plain:example.org")
        identity = await adapter._resolve_room_identity(room)
        assert identity.chat_type == "dm"
        big = _stub(adapter, members=5, room="!crowd:example.org")
        identity = await adapter._resolve_room_identity(big)
        assert identity.chat_type == "room"
