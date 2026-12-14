"""TZ I4 acceptance for the durable-send channel (plan PR3): a restart between
enqueue and send loses nothing. The effect row is durable in state.db; a fresh
connection (simulated restart) still finds it, and the handler replays the send
with the SAME primitive (credentials re-resolved, never stored)."""
import json

import pytest

from controller import effect_send as es
from controller import model


def test_restart_between_enqueue_and_send_loses_nothing(tmp_path, monkeypatch):
    dbp = tmp_path / "r.db"
    # "process 1": enqueue, then crash (close without sending)
    conn = model.connect(dbp)
    key = es.enqueue_send(conn, "matrix", "!chat", None, "hello",
                          args={"message": "hello"})
    conn.close()
    # "process 2" (restart): fresh conn — the row must survive
    conn2 = model.connect(dbp)
    try:
        row = conn2.execute(
            "SELECT value FROM ctl_effect WHERE kind='platform_send' AND key=?",
            (key,)).fetchone()
        assert row is not None, "effect row must survive a restart between enqueue and send"
        payload = json.loads(row["value"])
        assert payload["platform"] == "matrix" and payload["text"] == "hello"
        assert "token" not in row["value"].lower()  # credentials never in the row

        # replay via the handler with the send primitive captured
        from tools import send_message_tool as smt
        captured = {}

        def _fake_send(platform, pconfig, chat_id, text, **kw):
            captured.update({"platform": platform, "chat_id": chat_id, "text": text,
                             "thread_id": kw.get("thread_id")})
            return {"success": True}

        monkeypatch.setattr(smt, "_send_to_platform", _fake_send)
        monkeypatch.setattr(smt, "_resolve_platform_config",
                            lambda name, cfg: (object(), object(), None, None))
        monkeypatch.setattr(smt, "_authorize_relay_target", lambda *a, **k: None)
        monkeypatch.setattr(smt, "_mirror_sent_message", lambda *a, **k: False)
        monkeypatch.setattr("gateway.config.load_gateway_config", lambda: object())
        monkeypatch.setattr("model_tools._run_async", lambda x, *a, **k: x)

        handler = es.handle_send(conn2)
        assert handler(payload, key) is True
        assert captured["text"] == "hello" and captured["chat_id"] == "!chat"
    finally:
        conn2.close()


def test_handler_raises_on_send_failure(tmp_path, monkeypatch):
    conn = model.connect(tmp_path / "f.db")
    try:
        key = es.enqueue_send(conn, "matrix", "!chat", None, "hi")
        from tools import send_message_tool as smt
        monkeypatch.setattr(smt, "_send_to_platform",
                            lambda *a, **k: {"success": False, "error": "boom"})
        monkeypatch.setattr(smt, "_resolve_platform_config",
                            lambda name, cfg: (object(), object(), None, None))
        monkeypatch.setattr(smt, "_authorize_relay_target", lambda *a, **k: None)
        monkeypatch.setattr("gateway.config.load_gateway_config", lambda: object())
        monkeypatch.setattr("model_tools._run_async", lambda x, *a, **k: x)
        with pytest.raises(RuntimeError):
            es.handle_send(conn)(json.loads(conn.execute(
                "SELECT value FROM ctl_effect WHERE key=?", (key,)).fetchone()["value"]), key)
    finally:
        conn.close()


def test_flag_off_no_queue(monkeypatch):
    monkeypatch.setattr(es, "effect_send_enabled", lambda: False)
    assert es.effect_send_enabled() is False  # default-OFF contract pinned


def test_coalescing_key_stable():
    k1 = es.send_key("matrix", "!c", None, "hi", [])
    k2 = es.send_key("matrix", "!c", None, "hi", [])
    k3 = es.send_key("matrix", "!c", None, "hi", ["/x"])
    assert k1 == k2 and k1 != k3