"""TZ-echo (02.12) req 3: stall-echo sessions are read-only for the catalog.

Case 22:13:46: error/echo sessions born from provider-stall notices minted full
resource leases on the shared checkout and blocked the real worker's ff+push for
the whole TTL. Under test: a session whose every user message is a gateway service
form mints no lease (blocked with a named guide), a normal session mints as before,
and the third party never gets blocked behind an echo lease.
"""
from __future__ import annotations

import importlib.util
import sqlite3
import subprocess
import sys
import types
from pathlib import Path

import pytest

ECHO_TEXT = ("⏳ Too many messages are already waiting in this conversation; "
             "send this again after the current reply.")


def _load_plugin(home: Path):
    plugins_root = home / "plugins"
    plugins_root.mkdir(parents=True, exist_ok=True)
    if "plugins" not in sys.modules:
        pkg = types.ModuleType("plugins")
        pkg.__path__ = [str(plugins_root)]
        sys.modules["plugins"] = pkg
    src = (Path(__file__).resolve().parents[2] / "plugins" / "fork-guardrails" / "__init__.py")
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


def _state_db(path: Path, sid: str, user_texts: list[str]) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, title TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, session_id TEXT, "
                "role TEXT, content TEXT, active INTEGER DEFAULT 1)")
    con.execute("INSERT OR IGNORE INTO sessions VALUES (?,?)", (sid, "Provider unresponsive stall"))
    for i, text in enumerate(user_texts, start=1):
        con.execute("INSERT INTO messages (id, session_id, role, content, active) VALUES (?,?,?,?,1)",
                    (i, sid, "user", text))
    con.commit()
    con.close()


@pytest.fixture()
def plugin(home: Path):
    mod = _load_plugin(home)
    mod.register(_Ctx({"enabled": True, "log_only": False,
                       "audit_log": str(home / "fork-guardrails/audit.jsonl"),
                       "state_db": str(home / "state.db")}))
    return mod


@pytest.fixture()
def home(tmp_path, monkeypatch) -> Path:
    h = tmp_path / "hermes"
    h.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(h))
    monkeypatch.setenv("TMPDIR", str(h / "scratch"))
    (h / "fork-guardrails").mkdir(parents=True, exist_ok=True)
    return h


@pytest.fixture()
def repo(tmp_path_factory) -> Path:
    r = tmp_path_factory.mktemp("echo-repo")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    subprocess.run(["git", "-C", str(r), "config", "user.email", "t@t"], check=True)
    (r / "f.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(r), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(r), "commit", "-qm", "base"], check=True)
    return r


def _decide(mod, tool, args, sid):
    return mod.pre_tool_call(tool_name=tool, args=args, session_id=sid, turn_id="t1")


def test_echo_session_mints_no_lease(plugin, repo, home):
    _state_db(home / "state.db", "sess-echo", [ECHO_TEXT])
    s = plugin._settings()
    out = _decide(plugin, "terminal", {"command": f"git -C {repo} commit -m x"}, "sess-echo")
    assert out is not None and out["action"] == "block"
    assert out["rule_key"] == "fork-guardrails:echo-readonly"
    assert "read-only by default" in out["message"]  # blocking guide with the hint
    assert plugin._read_lease(plugin._lease_file(s, str(repo))) is None  # catalog stays free


def test_third_party_not_blocked_behind_echo(plugin, repo, home):
    _state_db(home / "state.db", "sess-echo2", [ECHO_TEXT])
    s = plugin._settings()
    assert _decide(plugin, "terminal", {"command": f"git -C {repo} add -A"}, "sess-echo2") is not None
    # The real worker takes the resource as if the echo never touched it:
    assert _decide(plugin, "terminal", {"command": f"git -C {repo} add -A"}, "sess-real") is None
    assert plugin._read_lease(plugin._lease_file(s, str(repo)))["session_id"] == "sess-real"


def test_human_message_lifts_the_readonly(plugin, repo, home):
    _state_db(home / "state.db", "sess-echo3", [ECHO_TEXT, "ну всё, я сам починю, коммить"])
    assert _decide(plugin, "terminal", {"command": f"git -C {repo} add -A"}, "sess-echo3") is None


def test_unknown_session_keeps_old_discipline(plugin, repo, home):
    # A sid absent from state.db (no rows) must not be treated as an echo.
    assert _decide(plugin, "terminal", {"command": f"git -C {repo} add -A"}, "sess-ghost") is None
