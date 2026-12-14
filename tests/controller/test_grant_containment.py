"""TZ deny→grant mechanism B (plan-v1 PR2): grant-request containment matrix.

Acceptance from plan-v1: 9-unit containment matrix (subset/superset/wildcard/
credential/reject-reason/expiry/inconclusive/flagged-при-auto-true/non-flagged) +
flagged fail-closed (auto impossible even when verdict is otherwise clean).
"""
import json

import pytest

from controller import grants as g


# --- 1-2: subset / superset -------------------------------------------------
def test_in_subset():
    c = g.classify("/proj/a/b", ["/proj"])
    assert c["verdict"] == g.IN and not c["auto_approve_forbidden"]


def test_out_widening():
    c = g.classify("/proj", ["/proj/a"])
    assert c["verdict"] == g.OUT and "widening" in c["reason"]


# --- 3: wildcard --------------------------------------------------------------
def test_wildcard_inconclusive_flagged():
    c = g.classify("/proj/*", ["/proj"])
    assert c["verdict"] == g.INCONCLUSIVE and c["auto_approve_forbidden"]


# --- 4: credential class ------------------------------------------------------
def test_credential_prefix_flagged():
    c = g.classify("/home/x/.ssh/id_ed25519", ["/home/x"])
    assert c["auto_approve_forbidden"] is True


# --- 5: every verdict carries a machine-readable reason ----------------------
def test_reject_reason_always_present():
    for desired, scopes in [("", []), ("/proj", ["/proj/a"]), ("/rel", []),
                            ("/proj/*", []), ("/new", ["/other"])]:
        c = g.classify(desired, scopes)
        assert c["reason"], f"missing reason for {desired!r}"


# --- 6: expiry is an explicit decision ---------------------------------------
def test_ttl_policy_explicit():
    assert g.TTL_POLICY == "eternal-until-decision"  # timeout ≠ refusal (Вл доктрина)


# --- 7: inconclusive (relative / partial overlap) ----------------------------
def test_relative_inconclusive():
    assert g.classify("rel/path", ["/proj"])["verdict"] == g.INCONCLUSIVE


def test_partial_overlap_inconclusive():
    c = g.classify("/proj/ab", ["/proj/a"])
    assert c["verdict"] == g.INCONCLUSIVE and c["auto_approve_forbidden"] is False


# --- 8: flagged never auto-approves even when otherwise clean ----------------
def test_flagged_clean_still_forbidden():
    c = g.classify("/home/x/.hermes/projects/p1", ["/home/x"])
    assert c["verdict"] == g.IN          # otherwise clean (inside enabled scope)
    assert c["auto_approve_forbidden"] is True  # …but the credential class forbids auto


# --- 9: non-flagged normal path ----------------------------------------------
def test_unflagged_new_scope():
    c = g.classify("/srv/data", ["/other"])
    assert c["verdict"] == g.OUT and c["auto_approve_forbidden"] is False


# --- handler wiring -----------------------------------------------------------
def test_handler_disabled_by_default(monkeypatch):
    from plugins.controller import agent_tools as at
    monkeypatch.setattr(g, "grant_request_enabled", lambda: False, raising=True)
    out = json.loads(at.ctl_request_grant({"desired": "/new"}))
    assert out["ok"] is False and "disabled" in out["error"]


def test_handler_requested_and_row_durable(monkeypatch, tmp_path):
    from controller import model
    from plugins.controller import agent_tools as at
    monkeypatch.setattr(g, "grant_request_enabled", lambda: True, raising=True)
    conn = model.connect(tmp_path / "g.db")
    try:
        model.set_permission(conn, "/enabled", enabled=True, granted_via="user-command")
    finally:
        conn.close()
    monkeypatch.setattr(at, "_conn", lambda: model.connect(tmp_path / "g.db"))
    out = json.loads(at.ctl_request_grant({"desired": "/new", "intent": "test"}))
    assert out["ok"] and out["status"] == "requested"
    assert out["effect_key"] == "grant:/new"
    c2 = model.connect(tmp_path / "g.db")
    try:
        row = c2.execute("SELECT value FROM ctl_effect WHERE kind='grant_request' "
                         "AND key='grant:/new'").fetchone()
        assert row is not None
        payload = json.loads(row["value"])
        assert payload["desired"] == "/new"
        assert payload["ttl_policy"] == g.TTL_POLICY
        assert payload["containment"]["verdict"] == g.OUT
    finally:
        c2.close()


def test_handler_already_enabled_no_row(monkeypatch, tmp_path):
    from controller import model
    from plugins.controller import agent_tools as at
    monkeypatch.setattr(g, "grant_request_enabled", lambda: True, raising=True)
    conn = model.connect(tmp_path / "g.db")
    try:
        model.set_permission(conn, "/proj", enabled=True, granted_via="user-command")
    finally:
        conn.close()
    monkeypatch.setattr(at, "_conn", lambda: model.connect(tmp_path / "g.db"))
    out = json.loads(at.ctl_request_grant({"desired": "/proj/sub"}))
    assert out["ok"] and out["status"] == "already-enabled"
    c2 = model.connect(tmp_path / "g.db")
    try:
        assert c2.execute("SELECT 1 FROM ctl_effect WHERE kind='grant_request'").fetchone() is None
    finally:
        c2.close()


def test_tool_catalog_gated_by_flag(monkeypatch):
    from plugins.controller import agent_tools as at
    monkeypatch.setattr(g, "grant_request_enabled", lambda: False, raising=True)
    names_off = {d[0] for d in at.tool_defs()}
    assert "ctl_request_grant" not in names_off  # default OFF → byte-identical catalog
    monkeypatch.setattr(g, "grant_request_enabled", lambda: True, raising=True)
    names_on = {d[0] for d in at.tool_defs()}
    assert "ctl_request_grant" in names_on