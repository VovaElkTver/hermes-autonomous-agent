"""Fork-branch lifecycle regressions (Вл 30.11: no posts after join, no dangling leases).

Three defects, one lifecycle:

1. **join-injection** — the inline tool dispatch called ``session_join``/``session_fork``
   without ``db`` / ``current_session_id`` (the registry path passes neither), so every
   agent-context join answered ``session database unavailable``.
2. **mute-after-join** — join paths without a routing switch (agent tool, headless
   planning conveyors) left the user's routing key pointed at the terminal child, so
   the next line posted into the joined branch. The store now heals the route to the
   topmost live ancestor.
3. **lease-release** — only the /join slash path finalized the child session; tool and
   conveyor joins leaked fork-guardrails checkout/service leases. Terminal joins now
   run ``finalize_session`` (fail-open) on the child.

Real SessionStore/SessionDB in tmp_path, same pattern as test_fork_join_handlers.py —
no mocks on the DB/store layers.
"""

from __future__ import annotations

import json

import pytest

from agent.inline_tool_executors import INLINE_TOOL_EXECUTORS, InlineToolContext
from gateway.config import GatewayConfig, Platform
from gateway.session import SessionSource, SessionStore, build_session_key
from tools.session_fork_tool import finalize_branch_terminal


@pytest.fixture()
def store(tmp_path, monkeypatch):
    import hermes_state

    monkeypatch.setattr(hermes_state, "DEFAULT_DB_PATH", tmp_path / "state.db")
    config = GatewayConfig()
    return SessionStore(sessions_dir=tmp_path, config=config)


def _make_source() -> SessionSource:
    return SessionSource(
        platform=Platform.TELEGRAM,
        user_id="170829464",
        chat_id="170829464",
        chat_type="dm",
        thread_id="544520",
    )


class _AgentStub:
    """Minimal agent surface the inline executors touch: the recall DB accessor
    and the turn's session id — nothing more."""

    def __init__(self, session_db, session_id: str):
        self._session_db = session_db
        self.session_id = session_id
        self._memory_manager = None

    def _get_session_db_for_recall(self):
        return self._session_db


def _fork_scenario(store: SessionStore, source: SessionSource):
    """Parent session + active agent-fork branch + the user's routing key pointed
    at the child (planning-conveyor shape: the child is the session the key owns)."""
    parent_entry = store.get_or_create_session(source)
    db = store._db
    db.append_message(parent_entry.session_id, role="user", content="hello")
    db.append_message(parent_entry.session_id, role="assistant", content="world")
    base_uid = db.get_last_message_uid(parent_entry.session_id)

    child_id = f"{parent_entry.session_id}-fx"
    db.ensure_session(child_id, source="agent-fork",
                      session_key=f"{parent_entry.session_id}:fork",
                      parent_session_id=parent_entry.session_id)
    branch_id = db.new_branch_id()
    db.create_branch_row(branch_id, parent_entry.session_id, child_id, base_uid)

    # the user's chat key now routes to the child — the shape a planning fork or
    # a /forkb chat leaves behind before a join
    store.switch_session(build_session_key(source), child_id)
    return parent_entry, child_id, branch_id


def _join_via_inline_tool(store: SessionStore, parent_sid: str, branch_id: str,
                          strategy: str = "note") -> dict:
    agent = _AgentStub(store._db, parent_sid)
    ctx = InlineToolContext(effective_task_id="")
    out = INLINE_TOOL_EXECUTORS["session_join"](
        agent, {"branch_id": branch_id, "strategy": strategy}, ctx)
    return json.loads(out)


class TestJoinInjection:
    def test_session_join_inline_returns_ok(self, store):
        """Regression 1: the inline executor injects db + current_session_id, so a
        live-session session_join returns ok:true — not 'session database unavailable'."""
        source = _make_source()
        parent_entry, child_id, branch_id = _fork_scenario(store, source)

        payload = _join_via_inline_tool(store, parent_entry.session_id, branch_id)
        assert payload["ok"] is True, payload
        assert payload.get("error") != "session database unavailable"
        # the join actually transitioned the branch row
        row = store._db.get_branch(branch_id)
        assert row is not None and row["status"] == "joined"
        # double-join is now visible (set_branch_status is active-only): no silent re-ok
        again = _join_via_inline_tool(store, parent_entry.session_id, branch_id)
        assert again["ok"] is False

    def test_session_fork_inline_returns_ok(self, store):
        """session_fork rides the same injection: live db + session id, ok:true."""
        source = _make_source()
        parent_entry, child_id, branch_id = _fork_scenario(store, source)
        agent = _AgentStub(store._db, parent_entry.session_id)
        ctx = InlineToolContext(effective_task_id="")
        out = INLINE_TOOL_EXECUTORS["session_fork"](
            agent, {"name": "probe"}, ctx)
        payload = json.loads(out)
        assert payload["ok"] is True, payload
        assert "session database unavailable" not in json.dumps(payload)


class TestMuteAfterJoin:
    def test_routing_repoints_to_parent_after_join(self, store):
        """Regression 2 (Вл 30.11 'нет постов после join'): after an agent-context
        join (a path without a routing switch), the user's routing key must be
        re-pointed at the live parent — the next line lands in the parent
        transcript, not the terminal child's."""
        source = _make_source()
        parent_entry, child_id, branch_id = _fork_scenario(store, source)
        db = store._db

        payload = _join_via_inline_tool(store, parent_entry.session_id, branch_id)
        assert payload["ok"] is True, payload

        entry_after = store.get_or_create_session(source)
        assert entry_after.session_id == parent_entry.session_id

        db.append_message(entry_after.session_id, role="user", content="after-join line")
        child_rows = [str(m["content"]) for m in db.get_messages_as_conversation(child_id)]
        assert not any("after-join line" in c for c in child_rows)
        parent_rows = [str(m["content"]) for m
                       in db.get_messages_as_conversation(parent_entry.session_id)]
        assert any("after-join line" in c for c in parent_rows)

    def test_active_branch_routing_is_not_touched(self, store):
        """Counterpart: a LIVE branch child keeps routing on the branch — the heal
        only fires for terminal (joined/abandoned) branches."""
        source = _make_source()
        parent_entry, child_id, branch_id = _fork_scenario(store, source)

        entry = store.get_or_create_session(source)
        assert entry.session_id == child_id  # still on the live branch


class TestLeaseRelease:
    def test_join_releases_terminal_branch_lease(self, store, monkeypatch):
        """Regression 3: a terminal join finalizes the child session so the
        fork-guardrails plugin can release its leases in on_session_finalize."""
        import hermes_cli.lifecycle as lifecycle

        calls: list[dict] = []

        def _spy(**kwargs):
            calls.append(kwargs)

        monkeypatch.setattr(lifecycle, "finalize_session", _spy, raising=False)

        source = _make_source()
        parent_entry, child_id, branch_id = _fork_scenario(store, source)
        payload = _join_via_inline_tool(store, parent_entry.session_id, branch_id)
        assert payload["ok"] is True, payload
        assert any(c.get("session_id") == child_id for c in calls), calls

    def test_finalize_branch_terminal_passes_session_key_and_noop(self, store, monkeypatch):
        """The shared helper (gateway join_branch, planning conveyors): session_key
        passes through; a branch without a child id is a no-op."""
        import hermes_cli.lifecycle as lifecycle

        calls: list[dict] = []
        monkeypatch.setattr(lifecycle, "finalize_session",
                           lambda **kw: calls.append(kw), raising=False)

        finalize_branch_terminal(
            None, {"branch_id": "b1", "child_session_id": "c-x"},
            reason="join:note", session_key="k-x")
        assert calls and calls[-1].get("session_id") == "c-x" \
            and calls[-1].get("session_key") == "k-x"

        n_before = len(calls)
        finalize_branch_terminal(None, {"branch_id": "b1"}, reason="join:note")
        assert len(calls) == n_before
