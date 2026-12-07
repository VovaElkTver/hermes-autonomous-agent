"""Tests for the Matrix room send-ban (Вл directive 07.12; plans w-0058/w-0059).

Covers the three legs of the confirmed spec:
1. Fail-closed outbound gate — while the per-room flag is set NOTHING leaves toward
   that room (text incl. service notices, content events, reactions, typing, read
   receipts), before any network call; unbanned rooms are unaffected.
2. Auto-mute on invite — a room invite landing with >2 joined members joins the bot,
   keeps it listening, and sets the ban automatically; DM invites never auto-mute;
   an unknown member count does not invent a ban.
3. The ``matrix_room_ban`` directive tool — only an allowed user's Matrix DM (with a
   bound actor) may set/lift the flag; ambiguity and unknown rooms fail loudly.
Plus store persistence (bans survive restart; a corrupt file never invents bans).
"""

import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import PlatformConfig
from plugins.platforms.matrix.room_send_ban import RoomSendBanStore, RoomSendBannedError


def _make_adapter(tmp_path):
    """MatrixAdapter with mocked config, same pattern as test_matrix_dm_invite_recording."""
    from plugins.platforms.matrix.adapter import MatrixAdapter

    config = PlatformConfig(
        enabled=True,
        token="syt_test_token",
        extra={
            "homeserver": "https://matrix.example.org",
            "user_id": "@hermes:example.org",
        },
    )
    adapter = MatrixAdapter(config)
    adapter._text_batch_delay_seconds = 0
    adapter.handle_message = AsyncMock()
    adapter._startup_ts = time.time() - 10
    adapter._allowed_user_ids = {"@alice:example.org"}
    adapter._send_bans_store = RoomSendBanStore(tmp_path / "bans.json")
    return adapter


def _mock_client(adapter):
    client = MagicMock()
    client.send_message_event = AsyncMock(return_value="$event1")
    client.set_typing = AsyncMock()
    client.set_fully_read_marker = AsyncMock()
    client.send_receipt = AsyncMock()
    client.set_read_markers = AsyncMock()
    client.crypto = None
    adapter._client = client
    return client


# ---------------------------------------------------------------- store / persistence

def test_store_ban_unban_persist_roundtrip(tmp_path):
    p = tmp_path / "bans.json"
    s1 = RoomSendBanStore(p)
    entry = s1.ban("!r1:ex", source="dm_directive", set_by="@vova:ex", reason="mute test")
    assert p.exists()
    assert entry["source"] == "dm_directive"

    s2 = RoomSendBanStore(p)  # "restart"
    assert s2.is_banned("!r1:ex")
    assert s2.snapshot()["!r1:ex"]["set_by"] == "@vova:ex"

    assert s2.unban("!r1:ex", set_by="@vova:ex") is True
    assert not RoomSendBanStore(p).is_banned("!r1:ex")
    assert s2.unban("!r1:ex") is False  # idempotent lift


def test_store_corrupt_file_yields_empty_not_invented(tmp_path):
    p = tmp_path / "bans.json"
    p.write_text("{corrupt json", encoding="utf-8")
    s = RoomSendBanStore(p)
    assert s.snapshot() == {}
    assert not s.is_banned("!any:ex")


def test_store_missing_file_yields_empty(tmp_path):
    s = RoomSendBanStore(tmp_path / "absent.json")
    assert s.snapshot() == {}


# ---------------------------------------------------------------- fail-closed gate

@pytest.mark.asyncio
async def test_send_blocked_in_banned_room(tmp_path):
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)
    adapter._send_bans_store.ban("!ban:ex", source="dm_directive", set_by="@vova:ex")

    res = await adapter.send("!ban:ex", "hello")
    assert res.success is False
    assert "banned" in (res.error or "")
    client.send_message_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_service_notice_blocked_in_banned_room(tmp_path):
    """Вл: 'даже служебное сообщение гейтвея' — m.notice service forms are blocked too."""
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)
    adapter._send_bans_store.ban("!ban:ex", source="auto_invite", set_by="system")

    res = await adapter.send_notice("!ban:ex", "gateway status form")
    assert res.success is False
    client.send_message_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_allowed_in_unbanned_room(tmp_path):
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)

    eid = await adapter._send_room_message("!ok:ex", {"msgtype": "m.text", "body": "hi"})
    assert eid == "$event1"
    client.send_message_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_room_message_guard_raises_before_network(tmp_path):
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)
    adapter._send_bans_store.ban("!ban:ex", source="dm_directive", set_by="@vova:ex")

    with pytest.raises(RoomSendBannedError):
        await adapter._send_room_message("!ban:ex", {"msgtype": "m.text", "body": "hi"})
    client.send_message_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_content_event_blocked_in_banned_room(tmp_path):
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)
    adapter._send_bans_store.ban("!ban:ex", source="dm_directive", set_by="@vova:ex")

    res = await adapter._send_content_event("!ban:ex", {"msgtype": "m.image", "body": "x"})
    assert res.success is False
    assert "BLOCKED" in (res.error or "") or "banned" in (res.error or "").lower()
    client.send_message_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_reaction_blocked_in_banned_room(tmp_path):
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)
    adapter._send_bans_store.ban("!ban:ex", source="dm_directive", set_by="@vova:ex")

    assert await adapter._send_reaction("!ban:ex", "$evt", "👍") is None
    client.send_message_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_read_receipt_blocked_in_banned_room(tmp_path):
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)
    adapter._send_bans_store.ban("!ban:ex", source="dm_directive", set_by="@vova:ex")

    assert await adapter.send_read_receipt("!ban:ex", "$evt") is False
    client.set_fully_read_marker.assert_not_awaited()


@pytest.mark.asyncio
async def test_typing_blocked_in_banned_room(tmp_path):
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)
    adapter._send_bans_store.ban("!ban:ex", source="dm_directive", set_by="@vova:ex")

    await adapter.send_typing("!ban:ex")
    client.set_typing.assert_not_awaited()


# ---------------------------------------------------------------- auto-mute on invite

@pytest.mark.asyncio
async def test_auto_mute_when_invite_room_over_two(tmp_path):
    adapter = _make_adapter(tmp_path)
    _mock_client(adapter)
    adapter._get_room_member_count = AsyncMock(return_value=4)

    await adapter._maybe_auto_mute_joined_room("!room:ex")
    assert adapter._send_bans_store.is_banned("!room:ex")
    snap = adapter._send_bans_store.snapshot()["!room:ex"]
    assert snap["source"] == "auto_invite"
    assert ">2" in snap["reason"]


@pytest.mark.asyncio
async def test_no_auto_mute_when_member_count_unknown(tmp_path):
    adapter = _make_adapter(tmp_path)
    _mock_client(adapter)
    adapter._get_room_member_count = AsyncMock(return_value=None)

    await adapter._maybe_auto_mute_joined_room("!room:ex")
    assert not adapter._send_bans_store.is_banned("!room:ex")


@pytest.mark.asyncio
async def test_no_auto_mute_when_two_members(tmp_path):
    adapter = _make_adapter(tmp_path)
    _mock_client(adapter)
    adapter._get_room_member_count = AsyncMock(return_value=2)

    await adapter._maybe_auto_mute_joined_room("!room:ex")
    assert not adapter._send_bans_store.is_banned("!room:ex")


@pytest.mark.asyncio
async def test_invite_join_wires_auto_mute(tmp_path):
    """Full invite path: _schedule_invite_join → join → >2 members → ban set."""
    adapter = _make_adapter(tmp_path)
    _mock_client(adapter)
    adapter._join_room_by_id = AsyncMock(return_value=True)
    adapter._get_room_member_count = AsyncMock(return_value=5)
    adapter._record_dm_room = AsyncMock()

    adapter._schedule_invite_join("!room:ex", is_direct=False, inviter="@alice:example.org")
    task = adapter._invite_join_tasks["!room:ex"]
    await asyncio.wait_for(task, timeout=5)

    assert adapter._send_bans_store.is_banned("!room:ex")
    adapter._record_dm_room.assert_not_awaited()


@pytest.mark.asyncio
async def test_dm_invite_never_auto_mutes(tmp_path):
    adapter = _make_adapter(tmp_path)
    _mock_client(adapter)
    adapter._join_room_by_id = AsyncMock(return_value=True)
    adapter._get_room_member_count = AsyncMock(return_value=5)  # even a >2 count stays silent…
    adapter._record_dm_room = AsyncMock()

    adapter._schedule_invite_join("!dm:ex", is_direct=True, inviter="@alice:example.org")
    task = adapter._invite_join_tasks["!dm:ex"]
    await asyncio.wait_for(task, timeout=5)

    adapter._record_dm_room.assert_awaited_once_with("!dm:ex", "@alice:example.org")
    assert not adapter._send_bans_store.is_banned("!dm:ex")


# ---------------------------------------------------------------- directive tool

class _FakeMatrixAdapter:
    """Stand-in for the session's live matrix adapter (omp-review fix: the tool resolves the
    profile-aware adapter instance, not process-global singletons)."""

    def __init__(self, store, allowed, rooms):
        self._send_bans_store = store
        self._allowed_user_ids = set(allowed)
        self._rooms = rooms

    def _resolve_room_query(self, query):
        q = (query or "").strip()
        if not q:
            return []
        out = []
        for rid in sorted(self._rooms):
            name = self._rooms[rid]
            if rid == q:
                return [(rid, name or rid)]
            if name and q.lower() in name.lower():
                out.append((rid, name))
                if len(out) >= 8:
                    break
        return out


def _set_tool_env(monkeypatch, platform="matrix", chat_type="dm", actor="@vova:mx.elk.mobi"):
    from tools import matrix_room_ban_tool as t

    table = {
        "HERMES_SESSION_PLATFORM": platform,
        "HERMES_SESSION_CHAT_TYPE": chat_type,
        "HERMES_SESSION_ACTOR_ID": actor,
        "HERMES_SESSION_USER_ID": actor,
    }
    monkeypatch.setattr(t, "get_session_env", lambda k, d="": table.get(k, d))
    return t


@pytest.fixture
def tool_env(tmp_path, monkeypatch):
    from tools import matrix_room_ban_tool as t

    store = RoomSendBanStore(tmp_path / "tool_bans.json")
    adapter = _FakeMatrixAdapter(
        store,
        allowed={"@vova:mx.elk.mobi"},
        rooms={"!r1:ex": "Room One", "!a:ex": "Two Alpha", "!b:ex": "Two Beta"},
    )
    monkeypatch.setattr(t, "_resolve_matrix_adapter", lambda: (adapter, ""))
    return store


def test_tool_refuses_non_matrix_platform(tool_env, monkeypatch):
    t = _set_tool_env(monkeypatch, platform="telegram")
    out = json.loads(t.matrix_room_ban("!r1:ex", True))
    assert "error" in out and "refused" in out["error"]
    assert not tool_env.is_banned("!r1:ex")


def test_tool_refuses_group_chat(tool_env, monkeypatch):
    t = _set_tool_env(monkeypatch, chat_type="group")
    out = json.loads(t.matrix_room_ban("!r1:ex", True))
    assert "error" in out and "DM" in out["error"]
    assert not tool_env.is_banned("!r1:ex")


def test_tool_refuses_without_actor(tool_env, monkeypatch):
    t = _set_tool_env(monkeypatch, actor="")
    out = json.loads(t.matrix_room_ban("!r1:ex", True))
    assert "error" in out and "actor" in out["error"]
    assert not tool_env.is_banned("!r1:ex")


def test_tool_refuses_without_live_adapter(tool_env, monkeypatch):
    from tools import matrix_room_ban_tool as t

    t_env = _set_tool_env(monkeypatch)
    monkeypatch.setattr(t, "_resolve_matrix_adapter",
                        lambda: (None, "no live matrix adapter for this session"))
    out = json.loads(t_env.matrix_room_ban("!r1:ex", True))
    assert "error" in out and "adapter" in out["error"]
    assert not tool_env.is_banned("!r1:ex")


def test_tool_refuses_empty_allowlist(tmp_path, monkeypatch):
    from tools import matrix_room_ban_tool as t

    store = RoomSendBanStore(tmp_path / "empty.json")
    adapter = _FakeMatrixAdapter(store, allowed=set(), rooms={"!r1:ex": "Room One"})
    monkeypatch.setattr(t, "_resolve_matrix_adapter", lambda: (adapter, ""))
    t_env = _set_tool_env(monkeypatch)
    out = json.loads(t_env.matrix_room_ban("!r1:ex", True))
    assert "error" in out and "allowlist" in out["error"]
    assert not store.is_banned("!r1:ex")


def test_tool_refuses_actor_outside_allowlist(tmp_path, monkeypatch):
    from tools import matrix_room_ban_tool as t

    store = RoomSendBanStore(tmp_path / "stranger.json")
    adapter = _FakeMatrixAdapter(store, allowed={"@other:ex"}, rooms={"!r1:ex": "Room One"})
    monkeypatch.setattr(t, "_resolve_matrix_adapter", lambda: (adapter, ""))
    t_env = _set_tool_env(monkeypatch)  # actor=@vova:mx.elk.mobi — вне allowlist
    out = json.loads(t_env.matrix_room_ban("!r1:ex", True))
    assert "error" in out and "allowlist" in out["error"]
    assert not store.is_banned("!r1:ex")


def test_tool_bans_room_from_dm(tool_env, monkeypatch):
    t = _set_tool_env(monkeypatch)
    out = json.loads(t.matrix_room_ban("!r1:ex", True, reason="не пиши в Room One"))
    assert out["success"] is True and out["action"] == "banned"
    assert out["room_id"] == "!r1:ex"
    assert tool_env.is_banned("!r1:ex")
    snap = tool_env.snapshot()["!r1:ex"]
    assert snap["source"] == "dm_directive"
    assert snap["set_by"] == "@vova:mx.elk.mobi"
    assert "Room One" in snap["reason"]


def test_tool_lifts_ban_from_dm(tool_env, monkeypatch):
    t = _set_tool_env(monkeypatch)
    tool_env.ban("!r1:ex", source="auto_invite", set_by="system")
    out = json.loads(t.matrix_room_ban("!r1:ex", False))
    assert out["success"] is True and out["action"] == "unbanned"
    assert out["was_banned"] is True
    assert not tool_env.is_banned("!r1:ex")


def test_tool_lift_when_not_banned(tool_env, monkeypatch):
    t = _set_tool_env(monkeypatch)
    out = json.loads(t.matrix_room_ban("!r1:ex", False))
    assert out["success"] is True and out["was_banned"] is False


def test_tool_ambiguous_room_lists_candidates(tool_env, monkeypatch):
    t = _set_tool_env(monkeypatch)
    out = json.loads(t.matrix_room_ban("two", True))
    assert "error" in out and "ambiguous" in out["error"]
    assert "!a:ex" in out["error"] and "!b:ex" in out["error"]
    assert not tool_env.is_banned("!a:ex")


def test_tool_unknown_room_fails_loudly(tool_env, monkeypatch):
    t = _set_tool_env(monkeypatch)
    out = json.loads(t.matrix_room_ban("!nope:ex", True))
    assert "error" in out and "not found" in out["error"]


@pytest.mark.asyncio
async def test_media_upload_blocked_in_banned_room(tmp_path):
    """omp review finding 1: the gate must fire BEFORE upload_media — no bytes reach the
    homeserver for a banned room."""
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)
    client.upload_media = AsyncMock(return_value="mxc://example.org/abc")
    adapter._send_bans_store.ban("!ban:ex", source="dm_directive", set_by="@vova:ex")

    res = await adapter._upload_and_send("!ban:ex", b"data", "f.txt", "text/plain", "m.file")
    assert res.success is False
    assert "banned" in (res.error or "")
    client.upload_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_redact_blocked_in_banned_room(tmp_path):
    """A redaction is itself a room event — silence means no deletions either."""
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)
    client.redact = AsyncMock()
    adapter._send_bans_store.ban("!ban:ex", source="dm_directive", set_by="@vova:ex")

    assert await adapter.redact_message("!ban:ex", "$evt") is False
    client.redact.assert_not_awaited()


@pytest.mark.asyncio
async def test_redact_allowed_in_unbanned_room(tmp_path):
    adapter = _make_adapter(tmp_path)
    client = _mock_client(adapter)
    client.redact = AsyncMock()

    assert await adapter.redact_message("!ok:ex", "$evt") is True
    client.redact.assert_awaited_once()
