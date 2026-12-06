"""Read-only exposure of MemoryActivity: /memory CLI line + gateway status.

The activity state is never mutated here — these tests only read what the
instrumented MemoryManager reports (state, elapsed, pipeline steps).
"""

import json
from types import SimpleNamespace

from agent.memory_activity import MemoryActivity, PipelineState, StepResult


class _FakeManager:
    """Minimal stand-in exposing exactly ``activity_snapshot``."""

    def __init__(self, snapshot):
        self._snapshot = snapshot

    def activity_snapshot(self):
        return self._snapshot


def _snap(**overrides):
    base = {
        "state": "idle",
        "elapsed_ms": 12,
        "pipeline": {
            "started_at": 1000.0,
            "elapsed_ms": 20,
            "steps": {
                name: {"status": "pending", "result": None}
                for name in ("search", "verify", "inject", "maintain")
            },
        },
        "recent_events": [],
    }
    base.update(overrides)
    return base


class TestMemorySlashLine:
    def test_memory_activity_line_reports_state_elapsed_and_steps(self):
        from hermes_cli.memory_setup import _memory_activity_line
        act = MemoryActivity(enabled=True)
        act.pipeline = PipelineState()
        act.step_begin("search")
        act.step_end("search", StepResult(summary="1 found", latency_ms=7))
        snap = _snap(state=act.state, pipeline=act.snapshot()["pipeline"])
        line = _memory_activity_line(_FakeManager(snap))
        assert "idle" in line or "processing" in line
        assert "12ms" in line  # elapsed
        assert "search:done" in line
        assert "verify:pending" in line

    def test_memory_activity_line_empty_without_manager(self):
        from hermes_cli.memory_setup import _memory_activity_line
        assert _memory_activity_line(None) == ""

    def test_memory_activity_line_empty_without_pipeline(self):
        from hermes_cli.memory_setup import _memory_activity_line
        line = _memory_activity_line(_FakeManager(_snap(pipeline=None)))
        assert line == ""


class TestMemoryStatusActivityLine:
    def test_status_line_reflects_flag(self, monkeypatch, capsys):
        from hermes_cli import memory_setup
        monkeypatch.setattr(
            "hermes_cli.config.load_config",
            lambda: {"memory": {"provider": "", "activity": {"enabled": True}}},
        )
        memory_setup.cmd_status(object())
        out = capsys.readouterr().out
        assert "Activity" in out
        assert "on" in out

    def test_status_line_off_by_default(self, monkeypatch, capsys):
        from hermes_cli import memory_setup
        monkeypatch.setattr(
            "hermes_cli.config.load_config",
            lambda: {"memory": {"provider": ""}},
        )
        memory_setup.cmd_status(object())
        out = capsys.readouterr().out
        assert "Activity" in out
        assert "off" in out


class TestGatewayStatusActivity:
    def test_update_memory_activity_persists_snapshot(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        from gateway import status as gw_status
        act = MemoryActivity(enabled=True)
        act.pipeline = PipelineState()
        act.step_begin("search")
        act.step_end("search", StepResult(summary="ok", latency_ms=3))
        snap = _snap(state=act.state, pipeline=act.snapshot()["pipeline"])
        gw_status.write_runtime_status(memory_activity=None)
        gw_status.update_memory_activity(manager=_FakeManager(snap))
        persisted = gw_status.read_runtime_status()
        assert persisted is not None
        assert persisted["memory_activity"] == snap
        assert persisted["memory_activity"]["pipeline"]["steps"]["search"]["status"] == "done"

    def test_update_memory_activity_none_manager_is_noop(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        from gateway import status as gw_status
        gw_status.write_runtime_status(memory_activity=None)
        gw_status.update_memory_activity(manager=None)
        assert gw_status.read_runtime_status()["memory_activity"] is None

    def test_build_record_has_memory_activity_slot(self):
        from gateway.status import _build_runtime_status_record
        rec = _build_runtime_status_record()
        assert "memory_activity" in rec