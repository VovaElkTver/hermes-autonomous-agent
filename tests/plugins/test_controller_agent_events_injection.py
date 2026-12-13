"""Brief 2: the AGENT-channel push seam (transform_tool_result).

Pending ctl_agent_event rows must surface in tool results so any turn absorbs
queued machine material in its tool channel — and the injection must be
read-only: event state stays 'pending' until ctl_drain acks it."""
import pytest


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from controller import model
    conn = model.connect(tmp_path / "state.db")
    import plugins.controller as pc
    monkeypatch.setattr(pc, "_enabled", lambda: True)
    monkeypatch.setattr(pc, "_db", lambda: conn)
    yield conn
    conn.close()


def _states(conn):
    return [r["state"] for r in conn.execute(
        "SELECT state FROM ctl_agent_event ORDER BY created_at, msg_id")]


def test_injection_appends_pending_events_without_ack(env):
    conn = env
    from controller import agent_events
    agent_events.ensure_schema(conn)
    agent_events.enqueue(conn, kind="decide-digest", payload={"n": 1}, now=1.0)
    agent_events.enqueue(conn, kind="followup-wake", payload={"task": "t"}, now=2.0)
    assert _states(conn) == ["pending", "pending"]  # SQL state before the hook
    import plugins.controller as pc
    out = pc._on_transform_tool_result(tool_name="terminal", args={},
                                       result='{"output": "x"}')
    assert out is not None
    assert out.startswith('{"output": "x"}')  # original result preserved
    assert "[agent_events] 2 pending: decide-digest" in out
    assert _states(conn) == ["pending", "pending"]  # SQL state after: ack is ctl_drain's


def test_no_pending_is_pass_through(env):
    conn = env
    from controller import agent_events
    agent_events.ensure_schema(conn)
    import plugins.controller as pc
    assert pc._on_transform_tool_result(tool_name="terminal", args={},
                                        result="orig") is None


def test_missing_table_is_read_only_noop(tmp_path, monkeypatch):
    # SCHEMA_SQL always carries ctl_agent_event, so absence only happens on a
    # raw connection — the sqlite_master guard must no-op there without CREATE.
    import sqlite3
    import plugins.controller as pc
    raw = sqlite3.connect(str(tmp_path / "raw.db"))
    raw.row_factory = sqlite3.Row
    monkeypatch.setattr(pc, "_enabled", lambda: True)
    monkeypatch.setattr(pc, "_db", lambda: raw)
    assert pc._on_transform_tool_result(tool_name="terminal", args={},
                                        result="orig") is None
    assert raw.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                       " AND name='ctl_agent_event'").fetchone() is None
    raw.close()


def test_disabled_flag_is_pass_through(env, monkeypatch):
    conn = env
    from controller import agent_events
    agent_events.ensure_schema(conn)
    agent_events.enqueue(conn, kind="pump-replay", payload={"step": 3})
    import plugins.controller as pc
    monkeypatch.setattr(pc, "_enabled", lambda: False)
    assert pc._on_transform_tool_result(tool_name="terminal", args={},
                                        result="orig") is None


def test_gateway_tool_call_result_carries_injection(env, monkeypatch):
    """End-to-end through model_tools.handle_function_call: the string the model
    would receive for a mocked tool dispatch carries the injection."""
    conn = env
    from controller import agent_events
    agent_events.ensure_schema(conn)
    agent_events.enqueue(conn, kind="pump-replay", payload={"step": 3})
    import plugins.controller as pc
    import model_tools
    import hermes_cli.plugins as plugins_mod
    from tools.registry import registry

    monkeypatch.setattr(registry, "dispatch",
                        lambda name, args, **kw: '{"output": "orig"}')
    monkeypatch.setattr(model_tools, "_READ_SEARCH_TOOLS", frozenset())

    def _fake_invoke(hook_name, **kwargs):
        if hook_name == "transform_tool_result":
            return [pc._on_transform_tool_result(**kwargs)]
        return []

    monkeypatch.setattr(plugins_mod, "invoke_hook", _fake_invoke)
    monkeypatch.setattr(plugins_mod, "has_hook", lambda name: True)
    out = model_tools.handle_function_call(
        "terminal", {}, task_id="t1", session_id="s1", tool_call_id="tc1",
        skip_pre_tool_call_hook=True)
    assert "[agent_events] 1 pending: pump-replay" in out
    assert _states(conn) == ["pending"]