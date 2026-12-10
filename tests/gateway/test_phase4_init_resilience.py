"""Phase 4i bootstrap resilience: emotional-layer init failures must never
propagate into gateway startup (GatewayRunner.__init__ calls
``init_phase4_emotional_layer()``)."""

import logging

from gateway import emotional_integration, phase4_integration
from gateway.phase4_bootstrap import init_phase4_emotional_layer


def _boom(*args, **kwargs):
    raise OSError("simulated filesystem/DB failure")


def test_emotional_init_failure_is_logged_and_swallowed(monkeypatch, caplog, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(emotional_integration, "init_emotional_system", _boom)
    monkeypatch.setattr(phase4_integration, "init_phase4_system", _boom)

    caplog.set_level(logging.ERROR, logger="gateway.phase4_bootstrap")
    init_phase4_emotional_layer()  # must not raise

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors, "failure must be logged via logger.error"
    assert "Phase 4i" in errors[0].getMessage()
    assert errors[0].exc_info is not None, "traceback must be attached (exc_info=True)"


def test_both_inits_failing_still_returns_normally(monkeypatch, caplog, tmp_path):
    """Acceptance: both init_emotional_system and init_phase4_system raise
    OSError; the wrapper completes without exception."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(emotional_integration, "init_emotional_system", _boom)
    monkeypatch.setattr(phase4_integration, "init_phase4_system", _boom)

    caplog.set_level(logging.ERROR)
    result = init_phase4_emotional_layer()
    assert result is None

    assert any(
        r.levelno >= logging.ERROR and "Phase 4i" in r.getMessage()
        for r in caplog.records
    )


def test_cache_dir_created_under_hermes_home(monkeypatch, tmp_path):
    """Success path: $HERMES_HOME/cache/emotional_context.db is the DB path."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    seen = {}

    def fake_emotional(db_path):
        seen["db_path"] = db_path

    def fake_phase4(*args, **kwargs):
        seen["phase4_called"] = True

    monkeypatch.setattr(emotional_integration, "init_emotional_system", fake_emotional)
    monkeypatch.setattr(phase4_integration, "init_phase4_system", fake_phase4)

    init_phase4_emotional_layer()

    assert seen["db_path"] == str(tmp_path / "cache" / "emotional_context.db")
    assert seen["phase4_called"] is True
