"""Resume parity of the ephemeral prompt layer (fork task 2).

Live turn N and a resumed turn N+1 with identical inputs must produce
byte-identical ephemeral-layer blocks, except for the explicit allowlist below.
Comparisons are digest-based; block text leaves this test ONLY on failure, the
first 200 chars of both sides (the task-1 harness convention).

Allowlist (block, normalizer, condition):
  ``session_context.session_started`` — value-only change of the ISO stamp is
  allowed across a generation rotation (/new, /branch re-stamp ``created_at``;
  gateway/session.py SessionEntry persistence). The block's STRUCTURE (line
  shape, surrounding text) must stay identical; any other change fails.
  Base-prompt lines: the base prompt is persisted (``sessions.system_prompt``)
  and replayed verbatim (agent/conversation_loop.py); a same-platform resume is
  byte-identical, so NO base-prompt normalization applies here — divergence
  fails. The allowlist conditions that exist in production (source/platform
  change; rebuild on a different day) never occur in these scenarios.

Scenarios:
  1. ordinary resume (same process, pin hit)
  2. resume after process restart (durable pin store + rehydrate)
  3. resume after compaction (history legitimately rewritten; SYSTEM layer
     invariant; api_content rows byte-stable across persistence)
  4. multiplex two profiles (per-profile resume parity + pin isolation)
  5. boot identity SAFE/FULL switch — the prime divergence: the pin change key
     omitted boot identity, so a FULL→SAFE restart with unchanged inputs
     re-served the pinned FULL identity. ``agent.ephemeral_pin_boot_key``
     (default off, INERT) keys the pin on it; on, the resumed layer reflects
     the current boot.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime
from types import SimpleNamespace

import pytest

from agent import safe_mode
from agent.ephemeral_manifest import agent_manifest_entries, build_manifest, record_ephemeral_manifest
from gateway.config import HomeChannel, Platform
from gateway.session import SessionContext, SessionSource
from hermes_state import SessionDB

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_runner(**attrs):
    from gateway.run import GatewayRunner

    runner = object.__new__(GatewayRunner)
    runner._session_model_overrides = {}
    runner.adapters = {}
    runner.session_store = SimpleNamespace()
    for key, value in attrs.items():
        setattr(runner, key, value)
    return runner


def _make_context(
    *,
    platform: Platform = Platform.DISCORD,
    chat_id: str = "111222333",
    chat_name: str = "general",
    chat_type: str = "channel",
    thread_id: str | None = "444555666",
    parent_chat_id: str | None = "111222333",
    chat_topic: str | None = "ops chatter",
    user_name: str | None = "pix",
    user_id: str | None = "9001",
    guild_id: str | None = "777888999",
    message_id: str | None = "1357",
    profile: str | None = None,
    created_at: datetime | None = None,
    connected: list[Platform] | None = None,
    home_channels: dict | None = None,
) -> SessionContext:
    source = SessionSource(
        platform=platform,
        chat_id=chat_id,
        chat_name=chat_name,
        chat_type=chat_type,
        user_id=user_id,
        user_name=user_name,
        thread_id=thread_id,
        chat_topic=chat_topic,
        parent_chat_id=parent_chat_id,
        scope_id=guild_id,
        message_id=message_id,
        profile=profile,
    )
    connected = connected if connected is not None else [Platform.DISCORD, Platform.TELEGRAM]
    if home_channels is None:
        home_channels = {
            Platform.DISCORD: HomeChannel(
                platform=Platform.DISCORD, chat_id="111222333", name="general"
            ),
        }
    return SessionContext(
        source=source,
        connected_platforms=connected,
        home_channels=home_channels,
        created_at=created_at,
    )


class _FakePinStore:
    """Sync stand-in for the routing store's prompt-pin methods
    (gateway/session_prompt_pin.py SessionPromptPinMixin). The runner's real
    ``async_session_store`` facade wraps it via ``asyncio.to_thread``, so pin
    bytes survive runner instances: a second runner = a restart."""

    def __init__(self):
        self.pins: dict[str, dict] = {}

    def get_prompt_pin(self, session_key, *, expected_session_id=None):
        return self.pins.get(session_key)

    def set_prompt_pin(self, session_key, pin, *, expected_session_id=None):
        self.pins[session_key] = dict(pin)
        return True


@pytest.fixture(autouse=True)
def _stable_tool_gates(monkeypatch):
    """Pin the config/env-dependent renderer gates so key<->render parity is
    evaluated on the same footing in every environment."""
    monkeypatch.setattr("gateway.session._discord_tools_loaded", lambda: True)
    monkeypatch.setattr("gateway.session._slack_tools_loaded", lambda: False)


@pytest.fixture(autouse=True)
def _full_boot(monkeypatch):
    """Deterministic boot identity: FULL, with a pre-seeded tag for SAFE boots.
    ``set_safe`` mutates module state and env directly; the finalizer restores."""
    monkeypatch.setenv("HERMES_SAFE_BOOT_TAG", "test-tag")
    safe_mode.set_safe(False)
    yield
    safe_mode.set_safe(False)
    monkeypatch.delenv("HERMES_SAFE_MODE", raising=False)
    monkeypatch.delenv("HERMES_SAFE_BOOT_TAG", raising=False)


_CTX_MARKERS = [
    ("boot_identity", "**Boot identity:**"),
    ("source", "**Source:**"),
    ("session_started", "**Session started:**"),
    ("connected_platforms", "**Connected Platforms:**"),
    ("home_channels", "**Home Channels"),
    ("delivery_options", "**Delivery options"),
]


def _split_session_context(text: str) -> dict[str, str]:
    """Blank-line-separated chunks named by their first marker; unnamed chunks
    (header, platform notes, footer) collapse into ``session_context.other`` —
    the whole-block digest covers their structure."""
    chunks, current = [], []
    for line in text.split("\n"):
        if not line.strip():
            if current:
                chunks.append("\n".join(current))
                current = []
            continue
        current.append(line)
    if current:
        chunks.append("\n".join(current))
    blocks = {"session_context": text}
    others: list[str] = []
    for chunk in chunks:
        name = next((n for n, marker in _CTX_MARKERS if marker in chunk), None)
        if name:
            blocks[f"session_context.{name}"] = chunk
        else:
            others.append(chunk)
    if others:
        blocks["session_context.other"] = "\n\n".join(others)
    return blocks


def _layer(runner, ctx, session_key="sk", *, redact_pii=False) -> dict[str, str]:
    """The session-context layer as the agent receives it: pinned bytes, split
    into marker-named sub-blocks."""
    prompt = runner._pinned_session_context_prompt(ctx, redact_pii, session_key)
    return _split_session_context(prompt)


def _normalize_session_started(text: str) -> str:
    """Value-only allowlist: the ISO stamp may change (generation rotation
    re-stamps created_at); the line's structure may not."""
    return re.sub(r"\*\*Session started:\*\* [^.]+\.", "**Session started:** <TS>.", text)


def _assert_layer_parity(live: dict[str, str], resumed: dict[str, str], *, allowlist=()) -> None:
    """Digest comparison of the two layers; allowlisted blocks normalize before
    comparison. Failure prints the first 200 chars of both sides."""
    allow = dict(allowlist)
    failures = []
    for name in sorted(set(live) | set(resumed)):
        # A whole-block digest yields to its allowlisted sub-blocks: the
        # rotation changes only the "Session started" VALUE, and the sub-block
        # comparison (normalized) is the finer contract.
        if name == "session_context" and any(
            k.startswith("session_context.") for k in allow
        ):
            continue
        a, b = live.get(name), resumed.get(name)
        if a == b:
            continue
        norm = allow.get(name)
        if norm is not None and norm(a or "") == norm(b or ""):
            continue
        failures.append(
            f"{name}:\n  live:    {(a or '')[:200]!r}\n  resumed: {(b or '')[:200]!r}"
        )
    assert not failures, "ephemeral layer diverged across resume:\n" + "\n".join(failures)


def _persist_and_restart(runner, session_key, store, session_id="sid"):
    """Persist this runner's pins and return a restarted runner that rehydrates them."""
    state = runner._session_state(session_key)
    state.conversation.channel_pin = ("chan prompt", "pc1")
    asyncio.run(runner._persist_prompt_pins(session_key, session_id))
    restarted = _make_runner(session_store=store)
    asyncio.run(restarted._rehydrate_prompt_pins(session_key, session_id))
    return restarted


# ---------------------------------------------------------------------------
# 0. The manifest itself: digests only, never block text
# ---------------------------------------------------------------------------

def test_manifest_entries_are_digests_only():
    entries = build_manifest({"system.base": "SECRET-BASE-TEXT", "system.prefill": None})
    assert [e.name for e in entries] == ["system.base", "system.prefill"]
    assert entries[0].sha256 == hashlib.sha256(b"SECRET-BASE-TEXT").hexdigest()
    assert entries[1].sha256 == hashlib.sha256(b"").hexdigest()
    assert "SECRET-BASE-TEXT" not in repr(entries)
    assert all(set(e.__dict__) <= {"name", "source", "sha256"} for e in entries)


# ---------------------------------------------------------------------------
# 1. Ordinary resume: same process, pin hit → verbatim bytes
# ---------------------------------------------------------------------------

def test_ordinary_resume_same_process_parity():
    runner = _make_runner()
    live = _layer(runner, _make_context())
    resumed = _layer(runner, _make_context())
    _assert_layer_parity(live, resumed)


# ---------------------------------------------------------------------------
# 2. Resume after process restart: durable pin rehydrated verbatim
# ---------------------------------------------------------------------------

def test_resume_after_restart_parity():
    store = _FakePinStore()
    runner_a = _make_runner(session_store=store)
    ctx = _make_context(created_at=datetime(2026, 12, 19, 10, 0, 0))
    live = _layer(runner_a, ctx)
    assert store.pins == {}  # pins persist only via _persist_prompt_pins
    runner_b = _persist_and_restart(runner_a, "sk", store)
    resumed = _layer(runner_b, _make_context(created_at=datetime(2026, 12, 19, 10, 0, 0)))
    _assert_layer_parity(live, resumed)


# ---------------------------------------------------------------------------
# Allowlist exercise: generation rotation re-stamps "Session started"
# ---------------------------------------------------------------------------

def test_session_started_allowlist_value_only_change():
    live = _layer(_make_runner(), _make_context(created_at=datetime(2026, 12, 19, 10, 0, 0)))
    rotated = _layer(
        _make_runner(), _make_context(created_at=datetime(2026, 12, 19, 11, 30, 0))
    )
    _assert_layer_parity(
        live, rotated, allowlist=(("session_context.session_started", _normalize_session_started),)
    )
    # Without the allowlist the rotation fails — the stamp is value-only change.
    with pytest.raises(AssertionError):
        _assert_layer_parity(live, rotated)


# ---------------------------------------------------------------------------
# 4. Multiplex: two profiles, per-profile resume parity + pin isolation
# ---------------------------------------------------------------------------

def test_multiplex_profiles_isolated_and_parity():
    store = _FakePinStore()
    runner_home = _make_runner(session_store=store)
    runner_work = _make_runner(session_store=store)
    live_home = _layer(runner_home, _make_context(profile="home"), "sk:home")
    live_work = _layer(runner_work, _make_context(profile="work"), "sk:work")
    runner_home2 = _persist_and_restart(runner_home, "sk:home", store, "sid-home")
    runner_work2 = _persist_and_restart(runner_work, "sk:work", store, "sid-work")
    _assert_layer_parity(
        live_home, _layer(runner_home2, _make_context(profile="home"), "sk:home"))
    _assert_layer_parity(
        live_work, _layer(runner_work2, _make_context(profile="work"), "sk:work"))
    # No cross-profile leakage: each lane's pin lives under its own session key.
    assert set(store.pins) == {"sk:home", "sk:work"}
    work_resumed = _layer(runner_work2, _make_context(profile="work"), "sk:work")
    assert work_resumed["session_context"] == live_work["session_context"]


# ---------------------------------------------------------------------------
# 5. Boot identity SAFE/FULL switch — the prime divergence
# ---------------------------------------------------------------------------

def test_boot_switch_flag_off_serves_stale_pin():
    """Default (flag off, INERT): the pin key omits boot identity, so a FULL→SAFE
    restart with unchanged inputs re-serves the pinned FULL identity. This is the
    documented stale behavior the flag fixes."""
    store = _FakePinStore()
    safe_mode.set_safe(False)
    runner_a = _make_runner(session_store=store)
    live = _layer(runner_a, _make_context())
    assert live["session_context.boot_identity"].startswith("**Boot identity:** FULL")
    runner_b = _persist_and_restart(runner_a, "sk", store)
    safe_mode.set_safe(True)
    resumed = _layer(runner_b, _make_context())
    _assert_layer_parity(live, resumed)  # stale FULL bytes served verbatim
    assert resumed["session_context.boot_identity"] == live["session_context.boot_identity"]


def test_boot_switch_flag_on_reflects_current_boot(monkeypatch):
    monkeypatch.setattr(
        "agent.ephemeral_manifest.ephemeral_pin_boot_key_enabled", lambda: True)
    store = _FakePinStore()
    safe_mode.set_safe(False)
    runner_a = _make_runner(session_store=store)
    live = _layer(runner_a, _make_context())
    runner_b = _persist_and_restart(runner_a, "sk", store)
    monkeypatch.setenv("HERMES_SAFE_BOOT_TAG", "test-tag")  # set_safe(False) popped it
    safe_mode.set_safe(True)
    resumed = _layer(runner_b, _make_context())
    assert resumed["session_context.boot_identity"].startswith(
        "**Boot identity:** SAFE — sterile boot tag test-tag")
    # Everything EXCEPT boot identity stays byte-identical across the switch.
    _assert_layer_parity(
        live, resumed,
        allowlist=(("session_context.boot_identity", lambda _t: ""),),
    )


def test_boot_switch_key_invariant():
    """The key<->render invariant, applied to boot identity: with the flag on a
    boot switch changes the pin key (forcing one re-render); with it off the key
    is inert."""
    runner = _make_runner()
    ctx = _make_context()
    safe_mode.set_safe(False)
    key_full = runner._ephemeral_change_key(ctx, False)
    safe_mode.set_safe(True)
    assert runner._ephemeral_change_key(ctx, False) == key_full  # flag off: INERT


def test_boot_switch_key_invariant_with_flag(monkeypatch):
    monkeypatch.setattr(
        "agent.ephemeral_manifest.ephemeral_pin_boot_key_enabled", lambda: True)
    runner = _make_runner()
    ctx = _make_context()
    safe_mode.set_safe(False)
    key_full = runner._ephemeral_change_key(ctx, False)
    safe_mode.set_safe(True)
    assert runner._ephemeral_change_key(ctx, False) != key_full


# ---------------------------------------------------------------------------
# 3. Resume after compaction: SYSTEM layer invariant, history byte-stable
# ---------------------------------------------------------------------------

def test_compaction_resume_system_layer_parity(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    try:
        sid = db.create_session("s1", "discord")
        db.append_message(sid, "user", "q1", api_content="q1\x1fSIDE")
        db.append_message(sid, "assistant", "a1")
        rows = db.get_messages_as_conversation(sid)
        assert [r.get("api_content") for r in rows] == ["q1\x1fSIDE", None]
        agent = SimpleNamespace(
            _cached_system_prompt="BASE", ephemeral_system_prompt="EPH",
            prefill_messages=None, session_id=sid, _session_db=db,
        )
        live = {e.name: e.sha256 for e in agent_manifest_entries(agent)}
        # Compaction rewrites history (summary replaces the prefix); the SYSTEM
        # layer is built from the persisted base + pinned ephemeral and must not
        # move.
        db.append_message(sid, "user", "q2", api_content="q2\x1fSIDE")
        resumed = {e.name: e.sha256 for e in agent_manifest_entries(agent)}
        assert live == resumed
        # Step-4 record: digest-only payload, readable back.
        db.log_ephemeral_manifest(sid, json.dumps(live, sort_keys=True))
        read_back = db.recent_ephemeral_manifests(sid, 1)
        assert len(read_back) == 1
        assert json.loads(read_back[0]) == live
        assert all(re.fullmatch(r"[0-9a-f]{64}", v) for v in json.loads(read_back[0]).values())
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Step-4 hook: flag-gated, digest-only state_meta record
# ---------------------------------------------------------------------------

def test_manifest_record_flag_gated_and_digest_only(tmp_path, monkeypatch):
    db = SessionDB(db_path=tmp_path / "state.db")
    try:
        sid = db.create_session("s2", "discord")
        agent = SimpleNamespace(
            _cached_system_prompt="BASE", ephemeral_system_prompt="EPH",
            prefill_messages=None, session_id=sid, _session_db=db,
        )
        monkeypatch.setattr(
            "agent.ephemeral_manifest.ephemeral_manifest_log_enabled", lambda: False)
        record_ephemeral_manifest(agent)
        assert db.recent_ephemeral_manifests(sid) == []  # INERT by default
        monkeypatch.setattr(
            "agent.ephemeral_manifest.ephemeral_manifest_log_enabled", lambda: True)
        record_ephemeral_manifest(agent, base_system="BASE", effective_system="BASE\n\nEPH")
        row = json.loads(db.recent_ephemeral_manifests(sid, 1)[0])
        assert set(row) == {"system.base", "system.ephemeral", "system.effective"}
        assert all(re.fullmatch(r"[0-9a-f]{64}", v) for v in row.values())
    finally:
        db.close()