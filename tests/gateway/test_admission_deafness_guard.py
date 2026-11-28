"""Admission-deafness contour (incident 28.11: Д4/Д7 shipped a red admission contract;
the gateway refused every matrix text for 36 min while the stale-sync guard stayed blind,
and an adjacent agent had to notice). Regression for: refusals must accumulate in the
_refuse choke-point ledger and deafness_scan must turn a sustained pattern into exactly
one owner alert per persisting condition, delivered into the deaf chat, cleared on recovery."""
import time

import pytest


def _event(platform="matrix", chat="!room:mx.elk.mobi", mid="m1"):
    from types import SimpleNamespace
    return SimpleNamespace(source=SimpleNamespace(
        platform=SimpleNamespace(value=platform), chat_id=chat), message_id=mid)


def test_refuse_records_into_ledger_and_raises():
    from gateway import session_envelope as se
    from hermes_state_runtime import RuntimeStoreError
    se.reset_refusal_ledger()
    with pytest.raises(RuntimeStoreError):
        se._refuse(_event(), "invalid_params (metadata)", "metadata")
    rows = se.recent_refusals(60.0)
    assert rows and rows[-1][1:3] == ("matrix", "!room:mx.elk.mobi") and rows[-1][3] == "metadata"
    se.reset_refusal_ledger()


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """Isolated alert state + captured deliveries for deafness_scan."""
    from controller import alerts, model
    from gateway import run_watchers
    real = model.connect
    # Production shape: every scan pass opens and closes its own handle on the db FILE;
    # the test keeps a separate read handle for assertions.
    monkeypatch.setattr(model, "connect", lambda db_path=None: real(tmp_path / "state.db"))
    conn = real(tmp_path / "state.db")
    sent = []
    monkeypatch.setattr(alerts, "deliver", lambda line, target, **kw: sent.append((line, target)) or True)
    yield conn, sent, run_watchers, monkeypatch
    conn.close()


def _rows(n, platform="matrix", chat="!room:mx.elk.mobi", clause="metadata", age=1.0):
    ts = time.time() - age
    return [(ts + i * 0.001, platform, chat, clause) for i in range(n)]


def test_below_threshold_fires_nothing(store):
    _conn, sent, rw, monkeypatch = store
    from gateway import session_envelope as se
    monkeypatch.setattr(se, "recent_refusals", lambda window_s=300.0, now=None: _rows(2))
    assert rw.deafness_scan() == []
    assert sent == []


def test_sustained_refusals_alert_once_into_the_deaf_chat(store):
    conn, sent, rw, monkeypatch = store
    from gateway import session_envelope as se
    monkeypatch.setattr(se, "recent_refusals", lambda window_s=300.0, now=None: _rows(3))
    fired = rw.deafness_scan()
    assert len(fired) == 1 and "Приём глухой" in fired[0]
    assert sent[0][1] == "matrix:!room:mx.elk.mobi"
    # Persisting identical condition on the next pass: deduped (backoff ladder), no spam.
    monkeypatch.setattr(se, "recent_refusals", lambda window_s=300.0, now=None: _rows(3))
    assert rw.deafness_scan() == []
    # Recovery: ledger quiets -> alert state is cleared, so a recurrence is news again.
    monkeypatch.setattr(se, "recent_refusals", lambda window_s=300.0, now=None: [])
    assert rw.deafness_scan() == []
    assert conn.execute("SELECT count(*) c FROM ctl_alert_state"
                        " WHERE alert_key LIKE 'admission-deafness:%'").fetchone()["c"] == 0


def test_watchers_registered_and_knob_defaulted(store):
    from gateway import run_startup, run_watchers
    assert "_admission_deafness_guard" in run_startup.GatewayStartupMixin._POST_RECONNECT_WATCHERS
    assert callable(run_watchers.GatewaySessionWatchersMixin._admission_deafness_guard)
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    assert DEFAULT_CONFIG["gateway"]["admission_deafness_watchdog"] is True
