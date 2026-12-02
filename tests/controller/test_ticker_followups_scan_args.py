"""Regression: ticker.run_followups must call followups.scan with the S2
contract (deliver positional, agent_deliver keyword).

Incident 02.12: the committed ticker.py@77e20ce called
`scan(conn, _agent_deliver, deliver=deliver, ...)` — after the wake-syscalls S2
signature change the positional landed on `deliver` AND the keyword hit the
same parameter → TypeError: got multiple values for argument 'deliver'. The
followups tick died on ARGUMENT BINDING (empty DB included), so rtx5000's
ticker alerted "TICKER: ошибка тика followups: builtins.TypeError" every beat
for hours. The fix existed only as uncommitted drift in the prod tree — same
class as the fa-port lesson: committed pairs must be exercised by a test.
"""
import sqlite3

import pytest

from controller import followups, ticker


@pytest.fixture()
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "state.db")
    c.row_factory = sqlite3.Row
    followups.ensure_schema(c)
    yield c
    c.close()


def test_run_followups_scan_call_contract(conn, monkeypatch):
    calls = []

    def spy(c, deliver, *, now=None, beat_s=1.0, agent_deliver=None):
        calls.append({"deliver": deliver, "agent_deliver": agent_deliver})
        return []

    monkeypatch.setattr(followups, "scan", spy)
    t = ticker.Ticker(alert_target="matrix:test")
    t.run_followups(conn)  # committed-broken version raises TypeError here
    assert calls, "scan was never called"
    one = calls[0]
    assert callable(one["deliver"])
    assert one["agent_deliver"] is not None, (
        "agent-channel deliverer lost — followups wake would go silent")


def test_run_followups_smoke_empty_scan(conn):
    t = ticker.Ticker(alert_target="matrix:test")
    t.run_followups(conn)  # real scan, fresh schema: must not raise
    assert followups.list_open(conn) == []
