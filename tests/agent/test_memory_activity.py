"""MemoryActivity pipeline state — the typed lifecycle layer on MemoryManager (jcode donor: jcode-memory-types MemoryActivity).

The activity object lives on the MemoryManager instance (profile-bound, never module
globals). Instrumentation is a reporting layer only: the MemoryProvider ABC and every
provider call behave exactly as before.
"""

import json
import time

import pytest

from agent.memory_activity import (
    PIPELINE_STEPS,
    MemoryActivity,
    PipelineState,
    StepResult,
    StepStatus,
    memory_activity_enabled,
)
from agent.memory_provider import MemoryProvider


class FakeProvider(MemoryProvider):
    @property
    def name(self) -> str:
        return "fake"

    @property
    def is_available(self) -> bool:
        return True

    def initialize(self, session_id: str, **kwargs) -> None:
        pass

    def system_prompt_block(self) -> str:
        return ""

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        return "fake recall"

    def sync_turn(self, user_content: str, assistant_content: str, **kwargs) -> None:
        pass

    def on_turn_start(self, turn_number: int, message: str, **kwargs) -> None:
        pass

    def get_tool_schemas(self) -> list[dict]:
        return []


def _manager(monkeypatch):
    from agent.memory_manager import MemoryManager
    return MemoryManager()


def test_steps_are_typed_and_ordered():
    assert list(PIPELINE_STEPS) == ["search", "verify", "inject", "maintain"]
    assert [s.value for s in (StepStatus.Pending, StepStatus.Running, StepStatus.Done,
                              StepStatus.Error, StepStatus.Skipped)] == \
        ["pending", "running", "done", "error", "skipped"]


class TestPipelineTransitions:
    def test_pending_running_done_with_latency(self, monkeypatch):
        mgr = _manager(monkeypatch)
        act = mgr._activity
        act.pipeline = PipelineState()
        step = act.pipeline.steps["search"]
        assert step.status is StepStatus.Pending

        act.step_begin("search")
        assert act.pipeline.steps["search"].status is StepStatus.Running
        time.sleep(0.005)
        act.step_end("search", StepResult(summary="ok", latency_ms=7))
        step = act.pipeline.steps["search"]
        assert step.status is StepStatus.Done
        assert step.result is not None
        assert step.result.summary == "ok"
        assert step.result.latency_ms >= 7

    def test_pending_running_error(self, monkeypatch):
        mgr = _manager(monkeypatch)
        act = mgr._activity
        act.pipeline = PipelineState()
        act.step_begin("verify")
        act.step_end("verify", StepResult(summary="boom", latency_ms=3), ok=False)
        step = act.pipeline.steps["verify"]
        assert step.status is StepStatus.Error
        assert step.result is not None
        assert step.result.summary == "boom"
        assert step.result.latency_ms >= 3

    def test_latency_recorded_real_time(self, monkeypatch):
        mgr = _manager(monkeypatch)
        act = mgr._activity
        act.pipeline = PipelineState()
        act.step_begin("inject")
        time.sleep(0.01)
        act.step_end("inject", StepResult(summary="done"))
        step = act.pipeline.steps["inject"]
        assert step.result is not None
        assert step.result.latency_ms > 0

    def test_prefetch_all_transitions_search_pending_running_done(self, monkeypatch, tmp_path):
        """Real lifecycle hook: prefetch_all wraps the search step when the flag is on."""
        from agent.memory_manager import MemoryManager
        from hermes_cli.config import atomic_config_write
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        atomic_config_write(tmp_path / "config.yaml", {"memory": {"activity": {"enabled": True}}})
        mgr = MemoryManager()
        mgr.add_provider(FakeProvider())
        act = mgr._activity
        assert act.pipeline is not None
        assert act.pipeline.steps["search"].status is StepStatus.Pending
        mgr.prefetch_all("hello", session_id="s")
        step = act.pipeline.steps["search"]
        assert step.status is StepStatus.Done
        assert step.result is not None
        assert step.result.summary == "1"
        assert step.result.latency_ms >= 0

    def test_prefetch_all_uninstrumented_when_flag_off(self, tmp_path, monkeypatch):
        """Flag off (default): the hook runs, the activity stays inert."""
        from agent.memory_manager import MemoryManager
        from hermes_cli.config import atomic_config_write
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        atomic_config_write(tmp_path / "config.yaml", {})
        mgr = MemoryManager()
        mgr.add_provider(FakeProvider())
        assert mgr.prefetch_all("hello", session_id="s") == "fake recall"
        assert mgr._activity.pipeline is None


class TestSnapshot:
    def test_snapshot_is_json_serializable_with_all_four_steps(self, monkeypatch):
        mgr = _manager(monkeypatch)
        act = mgr._activity
        act.pipeline = PipelineState()
        act.step_begin("search")
        act.step_end("search", StepResult(summary="ok", latency_ms=5))
        snap = act.snapshot()
        assert set(snap["pipeline"]["steps"]) == {"search", "verify", "inject", "maintain"}
        assert snap["pipeline"]["steps"]["search"]["status"] == "done"
        json.dumps(snap)  # must not raise

    def test_snapshot_without_pipeline(self, monkeypatch):
        act = MemoryActivity()
        snap = act.snapshot()
        assert snap["state"] == "idle"
        assert snap["pipeline"] is None
        json.dumps(snap)


class TestIsProcessing:
    def test_true_when_a_step_is_running(self, monkeypatch):
        act = MemoryActivity()
        act.pipeline = PipelineState()
        act.step_begin("search")
        assert act.is_processing() is True

    def test_false_when_idle(self, monkeypatch):
        act = MemoryActivity()
        assert act.is_processing() is False
        act.pipeline = PipelineState()
        act.step_begin("search")
        act.step_end("search", StepResult(summary="ok"))
        assert act.is_processing() is False

    def test_false_when_all_steps_done(self, monkeypatch):
        act = MemoryActivity()
        act.pipeline = PipelineState()
        for name in PIPELINE_STEPS:
            act.step_begin(name)
            act.step_end(name, StepResult(summary="ok"))
        assert act.is_processing() is False


class TestPipelineState:
    def test_started_at_is_monotonic(self):
        ps = PipelineState()
        assert ps.started_at == pytest.approx(time.monotonic(), abs=2.0)

    def test_state_since_default(self):
        act = MemoryActivity()
        assert act.state_since <= time.monotonic()


class TestActivityFlag:
    def test_enabled_flag_reads_memory_activity_enabled(self, tmp_path, monkeypatch):
        from hermes_cli.config import atomic_config_write
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        atomic_config_write(tmp_path / "config.yaml", {"memory": {"activity": {"enabled": True}}})
        assert memory_activity_enabled() is True
        atomic_config_write(tmp_path / "config.yaml", {"memory": {"activity": {"enabled": False}}})
        assert memory_activity_enabled() is False

    def test_flag_off_by_default(self, tmp_path, monkeypatch):
        from hermes_cli.config import atomic_config_write
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        atomic_config_write(tmp_path / "config.yaml", {})
        assert memory_activity_enabled() is False

    def test_disabled_flag_means_no_instrumentation(self, tmp_path, monkeypatch):
        from agent.memory_manager import MemoryManager
        from hermes_cli.config import atomic_config_write
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        atomic_config_write(tmp_path / "config.yaml", {})
        mgr = MemoryManager()
        assert mgr._activity is not None
        assert mgr._activity.pipeline is None