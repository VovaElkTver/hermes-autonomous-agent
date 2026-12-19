"""Env-probe race: the probe line must never land in a cacheable tier (task 4 step 0).

tools/env_probe.py:193-202 — the probe warms off-thread; the FIRST prompt build
fails open ("") when the probe is slow, and a LATER rebuild includes the line.
Placed in the stable tier (system_prompt.py:786, non-workspace) or the context
tier (:782, workspace), that late line rewrites a cacheable tier mid-session and
breaks the longest-prefix cache. With
``agent.environment_probe_volatile_tier: true`` the line rides the volatile tail
instead: a late arrival only rewrites volatile, and the cacheable prefix is
untouched.

Red on base: the flag is inert, the line lands in the cacheable tier and the two
builds diverge. Flag off (default) keeps the legacy placement byte-identical.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from agent.system_prompt import build_system_prompt_parts

_PROBE_LINE = "Python toolchain: slow-host race rig."

# Attribute set shared with test_stable_prefix_determinism.py:69-90 (proven rig).
_AGENT_ATTRS = dict(
    load_soul_identity=True,
    skip_context_files=False,
    valid_tool_names=["skills_list", "skill_view", "skill_manage", "read_file"],
    _task_completion_guidance=True,
    _parallel_tool_call_guidance=True,
    _tool_use_enforcement=True,
    _execution_guidance="auto",
    _environment_probe=True,
    _bot_mode_protocol=False,
    _memory_store=None,
    _memory_manager=None,
    model="anthropic/claude-sonnet-4.5",
    provider="anthropic",
    platform="cli",
    pass_session_id=False,
    session_id="",
    session_start=None,
    _bot_chat_timeless_prompt=False,
    _context_cwd_is_launch_artifact=False,
    _kanban_worker_guidance="",
)


def _make_agent(**overrides):
    attrs = dict(_AGENT_ATTRS)
    attrs.update(overrides)
    agent = SimpleNamespace(**attrs)
    agent._emit_status = lambda *a, **k: None
    agent._emit_diagnostic_status = lambda *a, **k: None
    return agent


def _rig_slow_probe(monkeypatch):
    """Probe slower than the wait threshold => the first build fails open."""
    import tools.env_probe as ep
    monkeypatch.setattr(ep, "_PROBE_WAIT_TIMEOUT", 0.05)

    def _slow():
        # health: allow HX013 -- the slow probe IS the behaviour under test
        time.sleep(0.4)
        return _PROBE_LINE

    monkeypatch.setattr(ep, "_build_probe_line", _slow)
    ep._reset_cache_for_tests()
    return ep


@pytest.fixture
def pinned_home(tmp_path, monkeypatch):
    import hermes_time
    monkeypatch.setattr(hermes_time, "now", lambda: datetime(2026, 6, 15, 12, 0))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    return tmp_path


def _build_pair(ep, monkeypatch, cwd, **agent_overrides):
    monkeypatch.setenv("TERMINAL_CWD", str(cwd))
    agent = _make_agent(**agent_overrides)
    p1 = build_system_prompt_parts(agent)
    assert ep._PROBE_DONE.wait(2.0), "probe worker never finished"
    p2 = build_system_prompt_parts(agent)
    return p1, p2


def test_slow_probe_line_stays_out_of_the_stable_tier(pinned_home, monkeypatch):
    """Non-workspace session: the legacy placement is the stable tier
    (system_prompt.py:786). With the flag on, the late line must touch volatile
    only. Red on base: the line lands in stable and the builds diverge."""
    cwd = pinned_home / "plain"
    cwd.mkdir()
    ep = _rig_slow_probe(monkeypatch)

    p1, p2 = _build_pair(ep, monkeypatch, cwd, _environment_probe_volatile_tier=True)

    assert _PROBE_LINE not in p1["stable"] and _PROBE_LINE not in p1["volatile"]
    assert _PROBE_LINE in p2["volatile"]
    assert p1["stable"] == p2["stable"], "the late probe line rewrote the stable tier"
    assert p1["context"] == p2["context"]


def test_slow_probe_line_stays_out_of_the_context_tier(pinned_home, monkeypatch):
    """Workspace session: the legacy placement is the context tier
    (system_prompt.py:782). Same contract: the late line rides volatile only."""
    repo = pinned_home / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    (repo / "main.py").write_text("print('hi')\n")
    ep = _rig_slow_probe(monkeypatch)

    p1, p2 = _build_pair(ep, monkeypatch, repo, _environment_probe_volatile_tier=True)

    assert _PROBE_LINE not in p1["context"]
    assert _PROBE_LINE in p2["volatile"]
    assert p1["stable"] == p2["stable"]
    assert p1["context"] == p2["context"], "the late probe line rewrote the context tier"


def test_flag_off_keeps_the_legacy_placement(pinned_home, monkeypatch):
    """Default off (INERT): the line stays where it has always been — the
    stable tier for a non-workspace session. Green before AND after the fix."""
    cwd = pinned_home / "plain"
    cwd.mkdir()
    ep = _rig_slow_probe(monkeypatch)

    p1, p2 = _build_pair(ep, monkeypatch, cwd)

    assert _PROBE_LINE in p2["stable"]
    assert _PROBE_LINE not in p2["volatile"]