"""Host-portability of curator LLM endpoint: no host-specific defaults in code.

Regression for 1a3cbefdb6, which hardcoded 127.0.0.1:8002 — loopback is host-local,
so on any other machine the curator silently pointed at a dead address.
"""
import importlib
import os

import pytest


@pytest.fixture
def curator(monkeypatch):
    import gateway.curator_llm_pass as m
    monkeypatch.delenv("HERMES_CURATOR_ENDPOINT", raising=False)
    monkeypatch.delenv("HERMES_CURATOR_MODEL", raising=False)
    importlib.reload(m)
    yield m
    importlib.reload(m)


def test_no_host_specific_defaults(curator):
    assert "127.0.0.1" not in curator.LLM_ENDPOINT
    assert "192.168." not in curator.LLM_ENDPOINT


def test_empty_env_means_disabled(curator):
    assert curator.LLM_ENDPOINT == "" and curator.LLM_MODEL == ""
    assert not curator._llm_configured()


def test_env_override_configures(curator, monkeypatch):
    monkeypatch.setenv("HERMES_CURATOR_ENDPOINT", "http://example.test:9999/v1/chat/completions")
    monkeypatch.setenv("HERMES_CURATOR_MODEL", "m")
    importlib.reload(curator)
    assert curator._llm_configured()
    assert "example.test" in curator.LLM_ENDPOINT


def test_run_curator_pass_fails_soft_when_unconfigured(curator, tmp_path):
    import sqlite3
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE ctl_agent_event (msg_id TEXT PRIMARY KEY, state TEXT, kind TEXT, payload TEXT, created_at TEXT)")
    conn.execute("INSERT INTO ctl_agent_event VALUES ('m1','pending','followup-wake','{}','2026-01-01')")
    conn.commit(); conn.close()
    # must not raise, must not consume events when LLM unconfigured
    n = curator.run_curator_pass(str(db), str(tmp_path / "sel.db"))
    conn = sqlite3.connect(db)
    state = conn.execute("SELECT state FROM ctl_agent_event WHERE msg_id='m1'").fetchone()[0]
    conn.close()
    assert n == 0 and state == "pending"
