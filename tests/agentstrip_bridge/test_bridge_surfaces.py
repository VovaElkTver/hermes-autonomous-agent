"""agentstrip bridge + surface tests (fork side, 11.29).

Existing gateway suites must stay byte-identical: with the bridge disabled
(no ~/.hermes/agentstrip.json, no env) every hooked function behaves exactly
as before. That invariant is asserted here, not assumed.
"""
import json
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.expanduser("~/hermes-autonomous-agent"))
import agentstrip_bridge as bridge


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(bridge, "CONFIG_PATH", "/nonexistent/agentstrip.json")
    bridge._cache.update(ts=0.0, line=None, cfg=None)
    yield
    bridge._cache.update(ts=0.0, line=None, cfg=None)


@pytest.fixture
def fake_db(tmp_path):
    db = tmp_path / "state.db"
    con = sqlite3.connect(db)
    con.execute("create table sessions(id text, model text, cwd text, git_branch text,"
                "git_repo_root text, input_tokens int, output_tokens int, cache_read_tokens int,"
                "reasoning_tokens int, estimated_cost_usd real, actual_cost_usd real, cost_status text,"
                "last_activity_description text, message_count int, tool_call_count int, last_activity_at real)")
    con.execute("create table messages(token_count int, session_id text, role text)")
    con.execute("create table ctl_task(state text)")
    con.execute("create table ctl_step(status text)")
    con.execute("create table tk_task(state text)")
    con.execute("create table session_turn_leases(conversation_id text, holder text, expires_at real)")
    con.execute("create table ctl_ticker_heartbeat(ts real)")
    con.execute("insert into sessions values('z','m/x','/r','b',null,1,2,3,4,0.5,0.5,'actual','x',1,1,?)",
                (time.time(),))
    con.execute("insert into ctl_task values('running')")
    con.commit()
    con.close()
    return str(db)


def _progress_text():
    from gateway.run_turn_progress import GatewayTurnProgressMixin
    return GatewayTurnProgressMixin._progress_text


def test_disabled_is_silent(monkeypatch):
    monkeypatch.setenv("HERMES_AGENTSTRIP", "0")
    assert bridge.strip_line() is None


def test_no_config_no_strip():
    assert bridge.strip_line() is None  # neither env nor CONFIG_PATH


def _write_cfg(tmp_path, fake_db, enabled=True):
    """Config in tmp: home_io_guard refuses ANY I/O against the real hermes home
    in tests, so every path a probe may touch must live in tmp_path."""
    layout = tmp_path / "absent-layout.json"  # absent -> package default layout
    gpu = tmp_path / "absent-gpu.lease"       # absent -> widget renders 'none'
    cfg_path = tmp_path / "agentstrip.json"
    cfg_path.write_text(__import__("json").dumps({
        "enabled": enabled, "db": fake_db, "config": str(layout),
        "gpu_lease": str(gpu), "ctx_window": 0}))
    return str(cfg_path)


def test_config_renders(monkeypatch, fake_db, tmp_path):
    monkeypatch.setattr(bridge, "CONFIG_PATH", _write_cfg(tmp_path, fake_db))
    line = bridge.strip_line()
    assert line and "ctl" in line  # real widget output from the fake store


def test_broken_db_degrades_not_raises(monkeypatch, fake_db, tmp_path):
    cfg = _write_cfg(tmp_path, fake_db)
    monkeypatch.setattr(bridge, "CONFIG_PATH", cfg)
    data = json.loads(open(cfg).read())
    data["db"] = str(tmp_path / "absent" / "x.db")
    open(cfg, "w").write(json.dumps(data))
    bridge.strip_line()  # must not raise; broken store degrades to miss-lines


def test_config_disabled_is_silent(monkeypatch, fake_db, tmp_path):
    monkeypatch.setattr(bridge, "CONFIG_PATH", _write_cfg(tmp_path, fake_db, enabled=False))
    assert bridge.strip_line() is None


def test_progress_text_neutral_when_disabled(monkeypatch):
    monkeypatch.setenv("HERMES_AGENTSTRIP", "0")
    assert _progress_text()(["a", "b"]) == "a\nb"


def test_progress_text_appends_when_enabled(monkeypatch, fake_db, tmp_path):
    monkeypatch.setattr(bridge, "CONFIG_PATH", _write_cfg(tmp_path, fake_db))
    real = bridge.strip_line
    monkeypatch.setattr("agentstrip_bridge.strip_line", lambda **kw: real())
    fn = _progress_text()
    out = fn(["Working — 1 min"])
    assert out.startswith("Working — 1 min\n") and len(out.splitlines()) == 2
    # idempotence: lines already ending with the strip are not re-appended
    assert fn(out.splitlines()) == out


def test_ticker_snapshot_carries_strip(monkeypatch, fake_db, tmp_path):
    monkeypatch.setattr(bridge, "CONFIG_PATH", _write_cfg(tmp_path, fake_db))
    real = bridge.strip_line
    monkeypatch.setattr("agentstrip_bridge.strip_line", lambda **kw: real())
    from controller.ticker import Ticker
    t = Ticker.__new__(Ticker)
    t.gates_path = str(tmp_path / "pump-gates.json")
    t._now = time.time
    t._write_gates_file({"g": 1})
    doc = json.loads(open(t.gates_path).read())
    assert doc["gates"] == {"g": 1} and "strip" in doc


def test_ticker_snapshot_neutral_when_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_AGENTSTRIP", "0")
    from controller.ticker import Ticker
    t = Ticker.__new__(Ticker)
    t.gates_path = str(tmp_path / "pump-gates.json")
    t._now = time.time
    t._write_gates_file({"g": 1})
    doc = json.loads(open(t.gates_path).read())
    assert "strip" not in doc
