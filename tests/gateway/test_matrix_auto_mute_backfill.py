"""Вл 19.12: auto-mute backfill — recount-after-join + per-connect sweep.

Legs covered:
1. Member count None right after join schedules ONE delayed recount (no silent skip).
2. Per-connect backfill sweep send-bans every joined room outside room_rooms with
   >2 joined members; DM-classified (room_rooms) and already-banned rooms are left alone.
3. Recount for a room we no longer joined (or that is room_rooms) is a no-op.
"""

import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from gateway.config import PlatformConfig
from plugins.platforms.matrix.room_send_ban import RoomSendBanStore


def _make_adapter(tmp_path):
    from plugins.platforms.matrix.adapter import MatrixAdapter

    config = PlatformConfig(
        enabled=True,
        token="syt_test_token",
        extra={"homeserver": "https://matrix.example.org", "user_id": "@hermes:example.org"},
    )
    adapter = MatrixAdapter(config)
    adapter._text_batch_delay_seconds = 0
    adapter.handle_message = AsyncMock()
    adapter._startup_ts = time.time() - 10
    adapter._allowed_user_ids = {"@alice:example.org"}
    adapter._send_bans_store = RoomSendBanStore(tmp_path / "bans.json")
    return adapter


@pytest.mark.asyncio
async def test_none_count_schedules_recount(tmp_path):
    adapter = _make_adapter(tmp_path)
    room = "!room-a:example.org"
    adapter._joined_rooms.add(room)
    scheduled = []
    adapter._schedule_member_recount = lambda rid, delay=30.0: scheduled.append(rid)
    adapter._get_room_member_count = AsyncMock(return_value=None)
    await adapter._maybe_auto_mute_joined_room(room)
    assert scheduled == [room]
    assert not adapter._bans().is_banned(room)


@pytest.mark.asyncio
async def test_sweep_bans_only_joined_group_rooms(tmp_path):
    adapter = _make_adapter(tmp_path)
    group, dm_like, banned_room = "!group:example.org", "!dm-like:example.org", "!banned:example.org"
    adapter._joined_rooms.update({group, dm_like, banned_room})
    adapter._forced_room_rooms.add(dm_like)
    adapter._bans().ban(banned_room, source="manual", set_by="@alice:example.org", reason="pre")
    counts = {group: 7, dm_like: 2, banned_room: 9}

    async def _count(rid):
        return counts.get(rid)

    adapter._get_room_member_count = _count
    await adapter._backfill_auto_mute_sweep()
    store = adapter._bans()
    assert store.is_banned(group)
    assert not store.is_banned(dm_like)
    assert store.is_banned(banned_room)  # pre-existing ban untouched, not re-stamped


@pytest.mark.asyncio
async def test_recount_noop_for_left_or_forced_room(tmp_path):
    # room not joined → no-op even though count would ban
    adapter = _make_adapter(tmp_path)
    adapter._get_room_member_count = AsyncMock(return_value=9)
    await adapter._recount_then_maybe_ban("!unjoined:example.org")
    assert not adapter._bans().is_banned("!unjoined:example.org")
    # room joined but listed in room_rooms → no-op
    adapter2 = _make_adapter(tmp_path / "b")
    room = "!forced:example.org"
    adapter2._joined_rooms.add(room)
    adapter2._forced_room_rooms.add(room)
    adapter2._get_room_member_count = AsyncMock(return_value=9)
    await adapter2._recount_then_maybe_ban(room)
    assert not adapter2._bans().is_banned(room)