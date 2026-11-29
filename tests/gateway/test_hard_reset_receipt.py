"""Д12.2: /reset and /reset-safe receipt in-flight turns BEFORE quitting force.

Incident 29.11 (Win): ``/reset`` during a busy turn killed two already-admitted messages
with no trace — boot recovery could not tell the kill from a crash, the FIFO paused and
every later message bounced. The fix stamps the update-interrupt receipt (the same
mechanism the graceful restart path uses) before ``_hard_reboot``; boot then settles the
``unknown`` rows as a KNOWN interruption with a person-facing notice.
"""
import asyncio

import pytest

from gateway.run_busy import GatewayBusySessionMixin


class _Stub(GatewayBusySessionMixin):
    def __init__(self):
        self.rebooted = []

    def _hard_reboot(self, mode):
        self.rebooted.append(mode)


@pytest.fixture()
def env(monkeypatch, tmp_path):
    calls = {"receipted": None, "home": None}

    import agent.safe_mode as sm
    import gateway.update_interrupt_receipt as uir
    import hermes_constants

    monkeypatch.setattr(sm, "home_dir", lambda: tmp_path)
    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setattr(uir, "active_turn_sessions", lambda db: ["conv-a", "conv-b"])

    def fake_write(home, session_ids, *, now=None):
        calls["receipted"] = list(session_ids)
        calls["home"] = home
        return {"sessions": {s: {"written_at": now or 0.0} for s in session_ids}}

    monkeypatch.setattr(uir, "write_receipt", fake_write)
    return calls


def _stub():
    stub = _Stub()
    stub.session_authority = type("A", (), {"db": object()})()
    return stub


def test_full_reset_receipts_before_reboot(env):
    stub = _stub()
    text = asyncio.run(stub._handle_hard_reset_full_command(None))
    assert env["receipted"] == ["conv-a", "conv-b"]
    assert stub.rebooted == ["full"]
    assert "in-flight 2" in text


def test_safe_reset_receipts_before_reboot(env):
    stub = _stub()
    text = asyncio.run(stub._handle_reset_safe_command(None))
    assert env["receipted"] == ["conv-a", "conv-b"]
    assert stub.rebooted == ["safe"]
    assert "in-flight 2" in text


def test_receipt_failure_never_blocks_the_reset(monkeypatch, tmp_path):
    import agent.safe_mode as sm
    import gateway.update_interrupt_receipt as uir
    import hermes_constants

    monkeypatch.setattr(sm, "home_dir", lambda: tmp_path)
    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setattr(uir, "active_turn_sessions", lambda db: (_ for _ in ()).throw(RuntimeError("db gone")))
    stub = _stub()
    text = asyncio.run(stub._handle_hard_reset_full_command(None))
    assert stub.rebooted == ["full"]  # the reset still happens
    assert "in-flight" not in text


def test_no_in_flight_sessions_writes_no_receipt(env):
    import gateway.update_interrupt_receipt as uir
    monkeypatch_result = []
    def empty(db):
        monkeypatch_result.append(True)
        return []
    uir.active_turn_sessions = empty
    try:
        stub = _stub()
        text = asyncio.run(stub._handle_hard_reset_full_command(None))
    finally:
        pass
    assert env["receipted"] is None
    assert stub.rebooted == ["full"]
    assert "in-flight" not in text
