"""fork-guardrails v0.6.3 «прямые убийцы процессов в арбитраже» (ToDo §1 остаток).

Регрессии: 23.11 «pkill -f матчит свой шелл» и 21.11 «чужой процесс убит без
арбитража». Механизм: pkill -f PATTERN -> ресурс proc:PATTERN; fuser -k PORT/tcp,
kill $(lsof -ti:PORT), lsof -ti:PORT | xargs kill -> port:PORT. Те же owner+queue,
что у юнитов; плюс два механических блокера: паттерн внутри /proc/self cmdline и
паттерн, пересекающийся с живым чужим unit:/docker: lease.
"""
import importlib.util
import json
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _mk_state_db(path, rows):
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, title_source TEXT)")
    con.executemany("INSERT INTO sessions VALUES (?, ?, ?)", rows)
    con.commit()
    con.close()


def _load_plugin(tmp_path, state_db, self_cmdline=""):
    spec = importlib.util.spec_from_file_location(
        "fg_proc_under_test", REPO / "plugins" / "fork-guardrails" / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    settings = {"enabled": True, "log_only": False, "features": {},
                "audit_log": str(tmp_path / "fg" / "audit.jsonl"),
                "state_db": str(state_db)}

    class _Ctx:
        @staticmethod
        def get_config(key, fallback=None):
            return settings.get(key, fallback)

    mod._ctx = _Ctx()
    mod._REPO_CACHE.clear()
    mod._self_cmdline = lambda: self_cmdline
    return mod


def _term(mod, session_id, command, turn_id="t1"):
    return mod.pre_tool_call(tool_name="terminal", args={"command": command},
                             task_id="k", session_id=session_id, tool_call_id="c",
                             turn_id=turn_id, api_request_id="a", middleware_trace=[])


def _leases(mod, tmp_path):
    d = tmp_path / "fg" / "leases"
    out = []
    if d.exists():
        for f in d.glob("*.json"):
            rec = json.loads(f.read_text())
            rec["_file"] = f.name
            out.append(rec)
    return out


START = "systemctl --user start hermes-gpu-schedule-27b.service"


def _sessions(tmp_path, self_cmdline=""):
    db = tmp_path / "state.db"
    _mk_state_db(db, [("s1", "serving-track", "user"), ("s2", "grpo-smoke", "user")])
    return _load_plugin(tmp_path, db, self_cmdline)


def test_pkill_matching_own_gateway_is_blocked(tmp_path):
    mod = _sessions(tmp_path, self_cmdline="/usr/bin/python3 /home/qwen/hermes-agent/hermes gateway run")
    v = _term(mod, "s1", "pkill -f 'hermes gateway run'")
    assert v and v["action"] == "block" and "own interpreter" in v["message"]


def test_pkill_reaching_foreign_unit_lease_is_blocked_by_name(tmp_path):
    mod = _sessions(tmp_path)
    assert _term(mod, "s1", START) is None  # mint unit lease by serving-track
    v = _term(mod, "s2", "pkill -f gpu-schedule")
    assert v and v["action"] == "block" and "serving-track" in v["message"]


def test_pkill_mints_proc_lease_and_foreign_same_pattern_blocks(tmp_path):
    mod = _sessions(tmp_path)
    assert _term(mod, "s1", "pkill -f trainer-v7") is None
    assert any(l["resource"] == "proc:trainer-v7" for l in _leases(mod, tmp_path))
    assert _term(mod, "s1", "pkill -f trainer-v7") is None  # owner refreshes
    v = _term(mod, "s2", "pkill -f trainer-v7")
    assert v and v["action"] == "block"


def test_fuser_port_lease_owner_queue_semantics(tmp_path):
    mod = _sessions(tmp_path)
    assert _term(mod, "s1", "fuser -k 8006/tcp") is None  # first kill mints port:8006
    ls = [l for l in _leases(mod, tmp_path) if l["resource"] == "port:8006"]
    assert len(ls) == 1 and ls[0]["session_id"] == "s1"
    assert _term(mod, "s1", "fuser -k 8006/tcp") is None  # owner kill releases
    assert not [l for l in _leases(mod, tmp_path) if l["resource"] == "port:8006"]
    assert _term(mod, "s2", "kill $(lsof -ti:8006)") is None  # queue: next arrival wins clean port


def test_foreign_port_holder_blocks_other_session(tmp_path):
    mod = _sessions(tmp_path)
    assert _term(mod, "s1", "lsof -ti:8012 | xargs -r kill -9") is None
    v = _term(mod, "s2", "fuser -k 8012/tcp")
    assert v and v["action"] == "block" and "serving-track" in v["message"]


def test_readonly_inspection_never_mints(tmp_path):
    mod = _sessions(tmp_path)
    assert _term(mod, "s1", "pgrep -f trainer-v7") is None
    assert _term(mod, "s1", "lsof -ti:9000") is None
    assert _leases(mod, tmp_path) == []
