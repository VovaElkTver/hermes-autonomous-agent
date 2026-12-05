"""Receiving-side tests for the max_iterations ceiling (w-0053 defect).

delegate_task used to ignore the caller-supplied max_iterations kwarg (the
config value was authoritative), which made per-pipeline stage caps silent
no-ops: the planning researcher ran the full 250-iteration default and burned
the whole plan budget. The config value is now the CEILING — a tighter caller
cap must reach the child builder; a looser one is clamped.
"""
import json
from unittest.mock import MagicMock

import tools.delegate_tool as dt


def _run_capture(monkeypatch, ceiling, caller_max_iter):
    captured = {}

    fake_child = MagicMock()
    fake_child._delegate_role = "leaf"
    fake_child._subagent_id = "s1"

    def fake_build(**kw):
        captured.update(kw)
        return fake_child

    def fake_run(task_index, goal, child=None, parent_agent=None, **kw):
        return {
            "task_index": task_index, "status": "completed", "summary": "done",
            "api_calls": 1, "duration_seconds": 0.0, "model": "m",
            "exit_reason": "completed",
        }

    creds = {
        "model": "m", "provider": None, "base_url": None, "api_key": None,
        "api_mode": None, "command": None, "args": None,
    }

    monkeypatch.setattr(dt, "_load_config", lambda: {"max_iterations": ceiling})
    monkeypatch.setattr(dt, "_build_child_preserving_parent_tools", fake_build)
    monkeypatch.setattr(dt, "_run_single_child", fake_run)
    monkeypatch.setattr(dt, "_resolve_delegation_credentials", lambda *a, **k: creds)

    parent = MagicMock()
    parent._delegate_depth = 0
    parent.session_id = "sess"
    parent._interrupt_requested = False
    parent._active_children = []
    parent._active_children_lock = None

    out = dt.delegate_task(
        goal="g", context="c", max_iterations=caller_max_iter,
        background=True, parent_agent=parent,
    )
    parsed = json.loads(out)
    assert parsed["status"] == "dispatched", parsed
    return captured


def test_tighter_caller_cap_reaches_child(monkeypatch):
    """The planning-stage case: 12 < ceiling 250 must reach the child."""
    captured = _run_capture(monkeypatch, ceiling=250, caller_max_iter=12)
    assert captured["max_iterations"] == 12


def test_looser_caller_cap_clamped_to_ceiling(monkeypatch):
    """Predictability invariant: a caller cannot raise the budget above config."""
    captured = _run_capture(monkeypatch, ceiling=250, caller_max_iter=999)
    assert captured["max_iterations"] == 250


def test_no_caller_cap_uses_ceiling(monkeypatch):
    captured = _run_capture(monkeypatch, ceiling=30, caller_max_iter=None)
    assert captured["max_iterations"] == 30


def test_explicit_config_ceiling_tightens(monkeypatch):
    """Explicit delegation.max_iterations acts as the ceiling too."""
    captured = _run_capture(monkeypatch, ceiling=30, caller_max_iter=12)
    assert captured["max_iterations"] == 12
