"""omp-review §5.1/§5.2: gate-integration form + epoch seam tests.

§5.1: the barrier gate (flag ON) emits a parseable deny_block whose values come from
real state (scope row, actual why), not a fixture — the acceptance the plan replaced
grep-style checks with.
§5.2: the epoch seam — observe (pre_tool_call) → mismatch on mid-turn revision →
take (transform_tool_result) injects the policy_reloaded marker exactly once, with
consistent keys across both hooks.
"""
import pytest

from controller import deny as deny_mod
from controller import model


@pytest.fixture
def _plugin_env(monkeypatch, tmp_path):
    from plugins import controller as pc
    monkeypatch.setattr(pc, "_enabled", lambda: True)
    monkeypatch.setattr(deny_mod, "deny_contract_enabled", lambda: True)
    pc._EPOCH_GUARD = None  # isolate guard state per test
    dbp = tmp_path / "s.db"
    conn = model.connect(dbp)
    try:
        model.set_permission(conn, "/proj", enabled=True, granted_via="user-command")
    finally:
        conn.close()
    monkeypatch.setattr(pc, "_db", lambda: model.connect(dbp))
    monkeypatch.setattr(pc, "_scope_by_session", {"s1": "/proj"})
    monkeypatch.setattr(pc, "_origin_of", lambda task_id, session_id: "autonomous")
    return pc, dbp


def test_barrier_gate_emits_parseable_deny_with_real_values(_plugin_env, tmp_path):
    pc, dbp = _plugin_env
    # flip the scope off → the barrier must block with the structured contract
    conn = model.connect(dbp)
    try:
        model.set_permission(conn, "/proj", enabled=False, granted_via="user-command")
    finally:
        conn.close()
    out = pc._on_pre_tool_call("terminal", task_id="t1", session_id="s1", turn_id="r1")
    assert out is not None and out["action"] == "block"
    parsed = deny_mod.parse(out["message"])
    assert parsed is not None, out["message"]
    assert parsed["gate"] == "barrier.dispatch"
    assert parsed["scope"] == "/proj"          # real value from state, not a fixture
    assert parsed["denied"]["tool"] == "terminal"
    assert parsed["rule_missing"]              # machine-readable 'what would let it through'
    assert isinstance(parsed["options"], list)


def test_barrier_emits_deny_event(_plugin_env):
    # Q1: the deny→grant trace must be reconstructable — a deny event is recorded
    pc, dbp = _plugin_env
    conn = model.connect(dbp)
    try:
        model.set_permission(conn, "/proj", enabled=False, granted_via="user-command")
    finally:
        conn.close()
    pc._on_pre_tool_call("terminal", task_id="t1", session_id="s1", turn_id="r1")
    conn = model.connect(dbp)
    try:
        row = conn.execute("SELECT 1 FROM ctl_event WHERE kind='deny'").fetchone()
        assert row is not None, "barrier deny must emit a deny audit event"
    finally:
        conn.close()


def test_delegate_gate_deny_form_and_event(_plugin_env):
    # Q1: delegate.spawn deny shape round-trips through parse + emits the trace
    from controller import deny as deny_mod, model
    _pc, dbp = _plugin_env
    conn = model.connect(dbp)
    try:
        deny_mod.emit_deny_event("delegate.spawn",
                                 {"workdir": "/w", "scope": "/w"}, "/w", conn=conn)
        blk = deny_mod.deny_block(
            gate="delegate.spawn", denied={"workdir": "/w", "scope": "/w"},
            scope="/w", rule_missing="enable scope",
            options=["enable_scope", "pass_enabled_workdir", "ctl_enqueue_goal"])
        txt = deny_mod.render(blk)
        assert txt.startswith(deny_mod.DENY_PREFIX)
        parsed = deny_mod.parse(txt)
        assert parsed["gate"] == "delegate.spawn"
        assert parsed["denied"]["workdir"] == "/w"
        assert conn.execute("SELECT 1 FROM ctl_event WHERE kind='deny'").fetchone() \
            is not None, "deny→grant trace anchor must be recorded"
    finally:
        conn.close()


def test_verdict_scope_resolution_omp_32(_plugin_env):
    # omp §3.2 core: the deny 'scope' field must be the REAL permission scope of
    # the cwd (nearest_permission_scope), never a missing key → "" lie.
    from controller import model, scope as scope_mod
    _pc, dbp = _plugin_env
    conn = model.connect(dbp)
    try:
        model.set_permission(conn, "/proj", enabled=True, granted_via="user-command")
        import os as _os
        sc = scope_mod.nearest_permission_scope(conn, "/proj/sub/dir")
        assert sc == "/proj", f"expected real scope, got {sc!r}"
    finally:
        conn.close()


def test_epoch_seam_observe_take_marker_once(_plugin_env):
    pc, dbp = _plugin_env
    # turn r1, first call: stamp, quiet
    pc._on_pre_tool_call("terminal", task_id="t1", session_id="s1", turn_id="r1")
    # human flips the scope mid-turn → epoch bump
    conn = model.connect(dbp)
    try:
        model.set_permission(conn, "/proj", enabled=False, granted_via="user-command")
    finally:
        conn.close()
    # next call in the SAME turn: observe sees the mismatch (arms the marker)
    pc._on_pre_tool_call("terminal", task_id="t1", session_id="s1", turn_id="r1")
    # the first tool result of the turn carries the marker, base result preserved
    out = pc._on_transform_tool_result("terminal", result="tool output",
                                       turn_id="r1", session_id="s1")
    assert out is not None and out.startswith(deny_mod.POLICY_RELOADED_MARKER)
    assert "tool output" in out
    # consume-once: the next result carries no marker
    out2 = pc._on_transform_tool_result("terminal", result="again",
                                        turn_id="r1", session_id="s1")
    assert out2 is None or deny_mod.POLICY_RELOADED_MARKER not in (out2 or "")