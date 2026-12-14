"""Plan-v1 PR2 consumer: grant card render/publish + decision apply with the
actor guard (одобряет не инициатор), epoch bump on approve, fail-closed on
unknown requester. Timeout ≠ refusal: a refusal keeps the request pending."""
import json

import pytest

from controller import grants as g
from controller import model


@pytest.fixture(autouse=True)
def _approvers(monkeypatch):
    # omp-review-v2 Q2: decisions require a configured approver (fail-closed)
    monkeypatch.setattr(g, "_configured_approvers", lambda: ["admin-1", "s-init"])


def _seed(conn, desired="/new", requester="s-init", key=None):
    key = key or f"grant:{desired}"
    conn.execute(
        "INSERT OR REPLACE INTO ctl_event (ts, kind, origin, task_id, payload, idempotency_key)"
        " VALUES (datetime('now'), 'grant_request', 'agent', NULL, ?, ?)",
        (json.dumps({"desired": desired, "intent": "test", "requester": requester}), key))
    conn.commit()
    return key


# --- card render -------------------------------------------------------------
def test_render_grant_card_carries_contract_and_protocol():
    payload = {"desired": "/new", "intent": "build", "operations": ["write"],
               "containment": {"verdict": "OUT", "reason": "new scope",
                               "auto_approve_forbidden": False},
               "ttl_policy": g.TTL_POLICY, "requester": "s1"}
    card = g.render_grant_card(payload, "grant:/new")
    assert "grant:/new" in card and "/new" in card
    assert "OUT" in card and "new scope" in card
    assert "auto_approve_forbidden: False" in card
    assert g.TTL_POLICY in card
    assert "одобряет не инициатор" in card          # actor rule on the card
    assert "ctl_grant_decide" in card               # decision protocol
    assert "таймаут ≠ отказ" in card                # timeout ≠ refusal


# --- decision apply ------------------------------------------------------------
def test_decision_actor_guard_blocks_initiator(tmp_path):
    conn = model.connect(tmp_path / "d.db")
    try:
        model.set_permission(conn, "/enabled", enabled=True, granted_via="user-command")
        key = _seed(conn)
        r = g.apply_decision(conn, key, True, "s-init")   # same as requester
        assert not r["ok"] and "инициатор" in r["error"]
        # epoch untouched by the refused self-approval
        assert not model.get_permission(conn, "/new")["enabled"]
    finally:
        conn.close()


def test_decision_fail_closed_without_requester(tmp_path):
    conn = model.connect(tmp_path / "d.db")
    try:
        key = _seed(conn, requester="")
        r = g.apply_decision(conn, key, True, "admin")
        assert not r["ok"] and "fail-closed" in r["error"]
    finally:
        conn.close()


def test_decision_missing_event(tmp_path):
    conn = model.connect(tmp_path / "d.db")
    try:
        r = g.apply_decision(conn, "grant:/nope", True, "admin-1")
        assert not r["ok"] and "no grant_request event" in r["error"]
    finally:
        conn.close()


def test_decision_approve_bumps_epoch(tmp_path):
    conn = model.connect(tmp_path / "d.db")
    try:
        key = _seed(conn)
        e0 = model.get_permission(conn, "/new")["execution_epoch"]
        r = g.apply_decision(conn, key, True, "admin-1")
        assert r["ok"] and r["status"] == "approved" and r["epoch"] > e0
        p = model.get_permission(conn, "/new")
        assert p["enabled"]  # granted_via stays closed-world; actor lives in the decision event
        # already-decided guard: a second decision is refused, not silent
        r2 = g.apply_decision(conn, key, True, "admin-1")
        assert not r2["ok"] and "already decided" in r2["error"]
        n = conn.execute("SELECT COUNT(*) AS c FROM ctl_event WHERE kind='grant_decision'"
                         " AND idempotency_key=?", (f"decide:{key}:admin-1:1",)).fetchone()["c"]
        assert n == 1
    finally:
        conn.close()


def test_decision_refuse_keeps_row_pending(tmp_path):
    conn = model.connect(tmp_path / "d.db")
    try:
        key = _seed(conn)
        r = g.apply_decision(conn, key, False, "admin-1")
        assert r["ok"] and r["status"] == "refused"
        # refusal does not enable the scope; the request row stays (timeout ≠ refusal)
        assert not model.get_permission(conn, "/new")["enabled"]
    finally:
        conn.close()


def test_decision_actor_not_approver_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "_configured_approvers", lambda: ["admin-1"])
    conn = model.connect(tmp_path / "na.db")
    try:
        key = _seed(conn, requester="s-init")
        r = g.apply_decision(conn, key, True, "random-ghost")
        assert not r["ok"] and "configured approver" in r["error"]
        assert not model.get_permission(conn, "/new")["enabled"]
    finally:
        conn.close()


# --- handler wiring -------------------------------------------------------------
def test_decide_handler_disabled_and_ok(monkeypatch, tmp_path):
    from plugins.controller import agent_tools as at
    monkeypatch.setattr(g, "grant_request_enabled", lambda: False)
    out = json.loads(at.ctl_grant_decide({"key": "k", "approve": True, "actor": "a"}))
    assert not out["ok"] and "disabled" in out["error"]
    monkeypatch.setattr(g, "grant_request_enabled", lambda: True)
    conn = model.connect(tmp_path / "h.db")
    try:
        key = _seed(conn, requester="s-init")
    finally:
        conn.close()
    monkeypatch.setattr(at, "_conn", lambda: model.connect(tmp_path / "h.db"))
    out = json.loads(at.ctl_grant_decide({"key": key, "approve": True, "actor": "admin-1"}))
    assert out["ok"] and out["status"] == "approved"


def test_publish_card_no_target_silent(monkeypatch, tmp_path):
    from controller import live_ports as lp
    monkeypatch.setattr(lp, "alert_target_from_cfg", lambda: "")
    conn = model.connect(tmp_path / "p.db")
    try:
        assert g.publish_card(conn, {"desired": "/new"}, "grant:/new") is False
    finally:
        conn.close()


def test_publish_card_queues_outbox_row(monkeypatch, tmp_path):
    from controller import live_ports as lp
    monkeypatch.setattr(lp, "alert_target_from_cfg", lambda: "chat-1")
    conn = model.connect(tmp_path / "p.db")
    assert g.publish_card(conn, {"desired": "/new", "intent": "x"}, "grant:/new") is True
    conn.close()  # publish_card committed AND closed (Q2 fix)
    conn2 = model.connect(tmp_path / "p.db")
    try:
        row = conn2.execute("SELECT 1 FROM ctl_outbox WHERE msg_id='grant-card-grant:/new'").fetchone()
        assert row is not None, "card receipt must be committed to disk"
    finally:
        conn2.close()


def test_pump_consumes_grant_request_row(tmp_path):
    """The grant_request effect row is a work item: the pump consumes it (the
    card was published by the producer; audit lives in ctl_event) — no dead
    weight left in the queue (omp-review §2 consumer)."""
    from controller import live_ports as lp
    from controller.effects import Effects
    conn = model.connect(tmp_path / "c.db")
    try:
        Effects(conn).enqueue("grant_request", "grant:/new", {"desired": "/new"})
        conn.commit()
        done = lp.drain_pending(conn, lambda target: True)
        assert done >= 1
        left = conn.execute("SELECT COUNT(*) AS c FROM ctl_effect WHERE kind='grant_request'").fetchone()["c"]
        assert left == 0
    finally:
        conn.close()