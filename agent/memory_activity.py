"""Typed MemoryActivity pipeline state (jcode donor: jcode-memory-types MemoryActivity).

Instrumentation only: MemoryActivity records what the MemoryManager lifecycle hooks do
(search→verify→inject→maintain) and never changes provider behaviour. The object lives on the
MemoryManager instance (profile-bound), not in module globals.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Optional

PIPELINE_STEPS = ("search", "verify", "inject", "maintain")


class StepStatus(StrEnum):
    Pending = "pending"
    Running = "running"
    Done = "done"
    Error = "error"
    Skipped = "skipped"


@dataclass
class StepResult:
    """One pipeline step's outcome; ``latency_ms`` 0 unless the caller measured it."""

    summary: str
    latency_ms: int = 0


@dataclass
class PipelineStep:
    """One lifecycle step's live state."""

    status: StepStatus = StepStatus.Pending
    started_at: Optional[float] = None
    result: Optional[StepResult] = None


@dataclass
class PipelineState:
    """The four-step lifecycle with a monotonic start stamp."""

    started_at: float = field(default_factory=time.monotonic)
    steps: dict[str, PipelineStep] = field(
        default_factory=lambda: {name: PipelineStep() for name in PIPELINE_STEPS})


class MemoryActivity:
    """Typed lifecycle state for one MemoryManager (never module-global).

    ``step_begin``/``step_end`` are the instrumentation seam: the manager calls them around each
    lifecycle hook. ``enabled=False`` keeps the object inert — no pipeline, no events.
    """

    def __init__(self, *, enabled: bool = False, state: str = "idle",
                 max_recent_events: int = 20) -> None:
        self.enabled = enabled
        self.state: str = state
        self.state_since: float = time.monotonic()
        self.pipeline: Optional[PipelineState] = PipelineState() if enabled else None
        self.recent_events: deque[str] = deque(maxlen=max_recent_events)

    def is_processing(self) -> bool:
        """True while any pipeline step is Running."""
        if self.pipeline is None:
            return False
        return any(step.status is StepStatus.Running for step in self.pipeline.steps.values())

    def step_begin(self, name: str) -> None:
        """Pending→Running for ``name`` (disabled activity or unknown step: no-op)."""
        step = self._step(name)
        if step is None or step.status is StepStatus.Running:
            return
        step.status = StepStatus.Running
        step.started_at = time.monotonic()
        if self.state == "idle":
            self.state = "processing"

    def step_end(self, name: str, result: StepResult, *, ok: bool = True) -> None:
        """Running→Done/Error for ``name``; an unmeasured latency falls back to the elapsed time."""
        step = self._step(name)
        if step is None:
            return
        if step.started_at is not None:
            measured = max(0, int((time.monotonic() - step.started_at) * 1000))
            latency_ms = measured if result.latency_ms <= 0 else result.latency_ms
        else:
            latency_ms = result.latency_ms
        step.result = StepResult(summary=result.summary, latency_ms=latency_ms)
        step.status = StepStatus.Done if ok else StepStatus.Error
        self.recent_events.append(f"{name}: {result.summary} ({latency_ms}ms)")
        if not self.is_processing():
            self.state = "idle"

    def snapshot(self) -> dict[str, Any]:
        """JSON-serializable read-only view (state, elapsed, pipeline steps, events)."""
        pipeline = None
        if self.pipeline is not None:
            pipeline = {
                "started_at": self.pipeline.started_at,
                "elapsed_ms": max(0, int((time.monotonic() - self.pipeline.started_at) * 1000)),
                "steps": {
                    name: {
                        "status": step.status.value,
                        "result": ({"summary": step.result.summary, "latency_ms": step.result.latency_ms}
                                   if step.result is not None else None),
                    }
                    for name, step in self.pipeline.steps.items()
                },
            }
        return {
            "state": self.state,
            "elapsed_ms": max(0, int((time.monotonic() - self.state_since) * 1000)),
            "pipeline": pipeline,
            "recent_events": list(self.recent_events),
        }

    def _step(self, name: str) -> Optional[PipelineStep]:
        if self.pipeline is None:
            return None
        return self.pipeline.steps.get(name)


def memory_activity_enabled() -> bool:
    """``memory.activity: {enabled: true}`` in config.yaml; default off (instrumentation only)."""
    try:
        from hermes_cli.config import load_config
        cfg = load_config() or {}
        activity = cfg.get("memory", {}).get("activity", {})
        if isinstance(activity, dict):
            return bool(activity.get("enabled", False))
        return bool(activity)
    except Exception:
        return False