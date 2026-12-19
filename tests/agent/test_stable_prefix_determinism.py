"""STABLE-tier prefix determinism (fork task 3).

The stable tier (identity, help-guidance variant, guidance, pinned skills,
coding brief) is the provider's longest-prefix cache key: identical inputs
must produce identical bytes, or every divergent byte forces the provider to
re-index the whole prompt. The compact-after-restart symptom (stable prefix
changes across a restart + compaction cycle) is the failure mode pinned here:

* same process, two fresh agents, identical inputs -> identical digest;
* two subprocesses, different PYTHONHASHSEED / cwd / skill-dir creation
  order -> identical stable digest (iteration-order and FS-order independence);
* restart without compaction: rebuild after a stored prompt replayed through
  SessionDB -> identical digest, and reconstruct_static_prefix accepts it as
  the stored prompt's prefix (the restart acceptance gate);
* compaction (invalidate + rebuild): stable tier byte-identical; the only
  sanctioned volatile change is the rebuild-day line, allowlisted below with
  its condition and justification.

Digests come from agent/ephemeral_manifest.build_manifest (task-2 mechanism:
sha256 only, block text never logged or stored); failures print the failing
tier, both digests and the first 200 chars of both sides.

Known random input deliberately OUT of scope for the parity assertions:
tools/env_probe.py's fail-open race — the first build in a process can answer
"" while the probe worker is still running (env_probe.py:193-202), so a
stuck probe yields a stable tier WITHOUT the toolchain line in that process
and WITH it in the next one. The tests pin the in-process cache invariant and
healthy-probe restart parity instead; the race window itself is a report
finding, not a testable contract without injecting a wedged probe.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.ephemeral_manifest import build_manifest
from agent.system_prompt import (
    build_system_prompt,
    build_system_prompt_parts,
    invalidate_system_prompt,
    reconstruct_static_prefix,
)
from hermes_state import SessionDB

REPO_ROOT = Path(__file__).resolve().parents[2]

_FROZEN_NOW = datetime(2026, 6, 15, 12, 0)
_DAY_SHIFT_NOW = datetime(2026, 6, 16, 12, 0)

_SKILLS = {
    "alpha-skill": "Alpha pinned skill for determinism tests.",
    "beta-skill": "Beta pinned skill for determinism tests.",
}

_SOUL = "You are a test soul for determinism tests.\n"

# Attribute set shared by the in-process agents and the subprocess child
# script (repr'd into the script; callables are attached there, not here).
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


def _digest(text: str) -> str:
    return build_manifest({"stable": text})[0].sha256


def _parity(name: str, left: str, right: str) -> None:
    """Byte-parity with the task-1/2 failure convention: tier name, both
    digests, first 200 chars of both sides."""
    if left == right:
        return
    raise AssertionError(
        f"{name}: stable-tier digests diverge\n"
        f"  left  sha256={_digest(left)}\n    first200={left[:200]!r}\n"
        f"  right sha256={_digest(right)}\n    first200={right[:200]!r}"
    )


def _seed_home(home: Path, *, skills_order=("alpha-skill", "beta-skill")) -> Path:
    """A profile home with config (auto_load), SOUL.md and the two skills,
    created in the given order (FS creation order is a test input)."""
    if home.exists():
        shutil.rmtree(home)
    (home / "skills").mkdir(parents=True)
    (home / "config.yaml").write_text(
        "skills:\n  auto_load:\n    - alpha-skill\n    - beta-skill\n"
    )
    (home / "SOUL.md").write_text(_SOUL)
    for name in skills_order:
        d = home / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {_SKILLS[name]}\n---\n\n# {name}\n\nUse it.\n"
        )
    return home


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    (path / "main.py").write_text("print('hi')\n")
    return path


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    """ HERMES_HOME + TERMINAL_CWD pinned to seeded temp dirs; time frozen."""
    import hermes_time

    monkeypatch.setattr(hermes_time, "now", lambda: _FROZEN_NOW)
    home = _seed_home(tmp_path / "home")
    repo = _init_repo(tmp_path / "repo")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("TERMINAL_CWD", str(repo))
    return SimpleNamespace(home=home, repo=repo, tmp_path=tmp_path)


def test_two_fresh_agents_same_inputs_same_digest(seeded):
    """Same process, two fresh agents, identical inputs -> identical stable
    bytes. Fresh agents re-resolve auto_load and workspace pins independently,
    so this catches per-build state leaks between the two builds."""
    a1 = _make_agent()
    a2 = _make_agent()
    p1 = build_system_prompt_parts(a1)
    p2 = build_system_prompt_parts(a2)
    # The configured pinned skills must actually reach the stable tier —
    # otherwise the parity assertion below would be vacuous.
    for name in ("alpha-skill", "beta-skill"):
        assert name in p1["stable"], f"{name} missing from stable tier"
    _parity("same-process", p1["stable"], p2["stable"])


_CHILD_SCRIPT = """
import json, sys
from types import SimpleNamespace

sys.path.insert(0, {repo!r})

from agent.ephemeral_manifest import build_manifest
from agent.system_prompt import build_system_prompt_parts

agent = SimpleNamespace(**{attrs!r})
agent._emit_status = lambda *a, **k: None
agent._emit_diagnostic_status = lambda *a, **k: None

parts = build_system_prompt_parts(agent)
print(json.dumps({{tier: build_manifest({{tier: parts[tier]}})[0].sha256
                   for tier in ("stable", "context", "volatile")}}))
"""


def _run_child(script: Path, home: Path, repo: Path, hashseed: str) -> dict:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "HERMES_HOME": str(home),
        "TERMINAL_CWD": str(repo),
        "PYTHONHASHSEED": hashseed,
        "TZ": "UTC",
        "LANG": "C.UTF-8",
        "PYTHONUTF8": "1",
    }
    proc = subprocess.run(
        [sys.executable, str(script)], env=env, cwd=str(home),
        capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        raise AssertionError(f"child build failed:\n{proc.stderr[-2000:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_stable_tier_identical_across_subprocesses(tmp_path, seeded):
    """Two subprocesses: different PYTHONHASHSEED (0 vs 987654321), different
    cwd (two identical repos), skills dir files created in REVERSED order,
    same home path reseeded between runs. Identical inputs -> identical
    stable digest; iteration/FS order must not leak into the tier."""
    repo_a = seeded.repo
    repo_b = _init_repo(tmp_path / "repo_b")
    home = seeded.home
    script = tmp_path / "build_stable.py"
    script.write_text(_CHILD_SCRIPT.format(repo=str(REPO_ROOT), attrs=_AGENT_ATTRS))

    d1 = _run_child(script, home, repo_a, "0")
    _seed_home(home, skills_order=("beta-skill", "alpha-skill"))  # reversed creation order
    d2 = _run_child(script, home, repo_b, "987654321")

    if d1["stable"] != d2["stable"]:
        raise AssertionError(
            f"subprocess parity: stable digests diverge\n"
            f"  seed=0 hash:     {d1['stable']}\n  seed=987654321 hash: {d2['stable']}"
        )
    # Sanity: the child actually rendered the stable tier (not an empty string).
    assert d1["stable"]


def test_restart_without_compaction_keeps_stable_tier(seeded):
    """Restart with unchanged inputs: persist the prompt, replay it through a
    fresh agent backed by the session DB (the _seed_workspace_pin path), and
    require (a) the rebuilt stable tier to be byte-identical and (b)
    reconstruct_static_prefix to accept it as the stored prompt's prefix —
    the restart acceptance gate. Divergence here is exactly the
    compact-after-restart cache re-index."""
    # Production topology: the session DB lives INSIDE the profile home —
    # _agent_home falls back to the db-path parent, so a db outside the home
    # would make the resumed agent resolve a different home (and identity).
    db = SessionDB(db_path=seeded.home / "state.db")
    try:
        agent1 = _make_agent()
        full1 = build_system_prompt(agent1)
        stable1 = build_system_prompt_parts(agent1)["stable"]

        sid = "20260615_120000_restart"
        db.create_session(sid, source="cli", model="anthropic/claude-sonnet-4.5")
        db.update_system_prompt(sid, full1)

        agent2 = _make_agent(_session_db=db, session_id=sid)
        stable2 = build_system_prompt_parts(agent2)["stable"]
        _parity("restart", stable1, stable2)

        agent2._use_prompt_caching = True
        agent2._cached_system_prompt = full1
        reconstruct_static_prefix(agent2)
        assert agent2._cached_system_prompt_static == stable1, (
            "reconstruct_static_prefix rejected the rebuilt stable tier as the "
            "stored prompt's prefix — restart would fall back to the "
            "single-breakpoint layout and re-index the provider cache"
        )
    finally:
        db.close()


_AS_OF_PREFIX = "Today's date (as of the last context rebuild):"


def _strip_as_of_line(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.startswith(_AS_OF_PREFIX))


# Allowlist of sanctioned volatile changes at rebuild boundaries, each entry
# (normalizer, condition + justification). The stable and context tiers are
# NEVER allowlisted: they must be pure functions of their inputs.
ALLOWLIST = {
    "volatile.timestamp": (
        _strip_as_of_line,
        "Condition: a rebuild landing on a different calendar day than the one "
        "printed on the 'as of the last context rebuild' line. Justification: "
        "the line exists to tell a forever-chat when the context was last "
        "rebuilt, so it must track the real rebuild day; at that boundary the "
        "cache prefix is invalidated by the rebuild itself, so the byte change "
        "costs nothing.",
    ),
}


def test_compaction_rebuild_keeps_stable_tier(seeded):
    """Compaction boundary (invalidate + rebuild) with unchanged inputs:
    stable tier byte-identical; same-day volatile tier byte-identical; the
    day-shifted rebuild differs ONLY by the allowlisted rebuild-day line."""
    agent = _make_agent(session_id="20200110_090000_old")
    p1 = build_system_prompt_parts(agent)
    invalidate_system_prompt(agent)
    p2 = build_system_prompt_parts(agent)
    _parity("compaction-stable", p1["stable"], p2["stable"])
    _parity("compaction-volatile-same-day", p1["volatile"], p2["volatile"])

    with patch("hermes_time.now", return_value=_DAY_SHIFT_NOW):
        p3 = build_system_prompt_parts(agent)
    _parity("compaction-stable-dayshift", p1["stable"], p3["stable"])
    normalizer, _justification = ALLOWLIST["volatile.timestamp"]
    assert p3["volatile"] != p1["volatile"], "day-shift should change the volatile tier"
    assert normalizer(p3["volatile"]) == normalizer(p1["volatile"]), (
        "day-shifted volatile tier diverges beyond the allowlisted rebuild-day line"
    )


def test_probe_line_parity_without_workspace_block(seeded, monkeypatch):
    """No workspace block (docs-only cwd) => the env-probe line and the
    platform hint land in the STABLE tier (system_prompt.py:783-786). Pin the
    in-process cache invariant: two builds answer the same probe line. The
    cross-process stuck-probe race (env_probe.py:193-202) is a documented
    report finding, not a contract assertable without wedging the probe."""
    plain = seeded.tmp_path / "plain"
    plain.mkdir()
    (plain / "README.txt").write_text("docs only\n")
    monkeypatch.setenv("TERMINAL_CWD", str(plain))

    a1 = _make_agent()
    a2 = _make_agent()
    p1 = build_system_prompt_parts(a1)
    p2 = build_system_prompt_parts(a2)
    _parity("probe-no-workspace", p1["stable"], p2["stable"])