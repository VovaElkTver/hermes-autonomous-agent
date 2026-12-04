"""Fork-guardrails v0.6.2 source-reclaim (VL 02.12: «не первая блокировка форком»).

Shape of every incident since 25.11 (65 block events in the message base):
session A holds a resource lease; a short-lived machine session B (plan fork,
subagent, headless run) takes the lease over (took_over_from=A); B then goes
quiet — joined, finished, or parked — and A, the ORIGINAL owner, sits behind a
full 30-min TTL doing nothing (02.12: a ticker fix cost ~25 min of sleeps).

Rule under test: the recorded source (took_over_from) reclaims the resource
once the borrower has been silent for LEASE_SOURCE_RECLAIM_GRACE_S. Reclaim
still passes the stale-steal gates (dirty git tree is NOT reclaimed), and a
foreign lease (no took_over_from link) never grants the right.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest


def _load_plugin(home: Path):
    plugins_root = home / "plugins"
    plugins_root.mkdir(parents=True, exist_ok=True)
    if "plugins" not in sys.modules:
        pkg = types.ModuleType("plugins")
        pkg.__path__ = [str(plugins_root)]
        sys.modules["plugins"] = pkg
    src = Path(__file__).resolve().parents[2] / "plugins" / "fork-guardrails" / "__init__.py"
    for name in [k for k in sys.modules if k.startswith("plugins.fork_guardrails_test_")]:
        del sys.modules[name]
    modname = f"plugins.fork_guardrails_test_{abs(hash(str(home))) % 10**8}"
    spec = importlib.util.spec_from_file_location(modname, src)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


class _Ctx:
    def __init__(self, settings):
        self.settings = settings
        self.registered = {}

    def register_hook(self, name, cb):
        self.registered.setdefault(name, []).append(cb)

    def get_config(self, key, default=None):
        return self.settings.get(key, default)


@pytest.fixture()
def home(tmp_path, monkeypatch) -> Path:
    h = tmp_path / "hermes"
    h.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(h))
    monkeypatch.setenv("TMPDIR", str(h / "scratch"))
    (h / "fork-guardrails").mkdir(parents=True, exist_ok=True)
    return h


@pytest.fixture()
def plugin(home: Path):
    mod = _load_plugin(home)
    mod.register(_Ctx({"enabled": True, "log_only": False,
                       "audit_log": str(home / "fork-guardrails/audit.jsonl")}))
    return mod


@pytest.fixture()
def repo(tmp_path_factory) -> Path:
    r = tmp_path_factory.mktemp("reclaim-repo")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    subprocess.run(["git", "-C", str(r), "config", "user.email", "t@t"], check=True)
    (r / "f.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(r), "commit", "-qm", "base"], check=True)
    return r


def _decide(mod, tool, args, sid):
    return mod.pre_tool_call(tool_name=tool, args=args, session_id=sid, turn_id="t1")


def _lease(mod, s, repo):
    return mod._read_lease(mod._lease_file(s, str(repo)))


def _set_lease_age(mod, s, repo, age_s: float) -> None:
    lf = mod._lease_file(s, str(repo))
    rec = mod._read_lease(lf)
    rec["ts"] = time.time() - age_s
    with open(lf, "w", encoding="utf-8") as fh:
        json.dump(rec, fh)


def _hand_over(plugin, s, repo) -> None:
    """A acquires; A's lease ages; B legitimately steals (stale+clean) — B's
    record carries took_over_from=A. Then B goes silent: ts back to now."""
    assert _decide(plugin, "terminal", {"command": f"git -C {repo} add -A"}, "sess-A") is None
    _set_lease_age(plugin, s, repo, plugin.CHECKOUT_TTL_S + 10)
    assert _decide(plugin, "terminal", {"command": f"git -C {repo} add -A"}, "sess-B") is None
    assert _lease(plugin, s, repo)["took_over_from"] == "sess-A"
    _set_lease_age(plugin, s, repo, plugin.LEASE_SOURCE_RECLAIM_GRACE_S + 10)


def test_source_reclaims_after_grace(plugin, repo, home):
    s = plugin._settings()
    _hand_over(plugin, s, repo)
    out = _decide(plugin, "terminal", {"command": f"git -C {repo} commit -m a2"}, "sess-A")
    assert out is None, f"source must reclaim: {out}"
    assert _lease(plugin, s, repo)["session_id"] == "sess-A"
    audit = (home / "fork-guardrails/audit.jsonl").read_text(encoding="utf-8")
    assert "lease_reclaim" in audit


def test_reclaim_respects_grace_window(plugin, repo):
    s = plugin._settings()
    _hand_over(plugin, s, repo)
    _set_lease_age(plugin, s, repo, 60.0)  # borrower actively renewing
    out = _decide(plugin, "terminal", {"command": f"git -C {repo} commit -m a2"}, "sess-A")
    assert out["action"] == "block"
    assert "reclaims after" in out["message"]  # self-aware block message


def test_foreign_holder_without_link_never_reclaimed(plugin, repo):
    s = plugin._settings()
    assert _decide(plugin, "terminal", {"command": f"git -C {repo} add -A"}, "sess-B") is None
    _set_lease_age(plugin, s, repo, plugin.LEASE_SOURCE_RECLAIM_GRACE_S + 10)
    out = _decide(plugin, "terminal", {"command": f"git -C {repo} commit -m a"}, "sess-A")
    assert out["action"] == "block"  # A never owned this lease — no link, no right


def test_reclaim_refused_on_dirty_tree(plugin, repo):
    s = plugin._settings()
    _hand_over(plugin, s, repo)
    (repo / "f.txt").write_text("dirty by borrower\n", encoding="utf-8")
    out = _decide(plugin, "terminal", {"command": f"git -C {repo} commit -m a2"}, "sess-A")
    assert out["action"] == "block"
    assert out["rule_key"] == "fork-guardrails:lease-dirty"
