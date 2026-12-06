"""Behavior tests for the per-session PID ownership markers (gateway/session_pids.py).

Complements ``gateway/status.py``'s single gateway-process PID record: a marker
per (session, gateway process) so a reader can ask "which session did THIS
process run" and "is session X running right now, and where". The marker
carries the process start time so a recycled PID is never mistaken for the
original owner (the reuse guard is the same ``_get_process_start_time``
fingerprint ``_live_pid_from_record`` uses).

Covers:
- register/unregister round-trip; dead PID -> marker filtered out by the consumer
- profile isolation: markers of two homes never cross (dir is home-scoped)
- PID reuse: a marker whose recorded start_time differs from the live process
  is ignored even when the PID number is alive
- boot cleanup removes markers of PIDs that no longer exist
- feature flag default and read path
"""

import json
import os

import pytest

import gateway.session_pids as sp
from hermes_constants import set_hermes_home_override, reset_hermes_home_override


@pytest.fixture
def home_a(tmp_path, monkeypatch):
    """Profile A scope: HERMES_HOME env + a fresh override, torn down in order."""
    home = tmp_path / "home-a"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    token = set_hermes_home_override(home)
    try:
        yield home
    finally:
        reset_hermes_home_override(token)


def test_profile_markers_do_not_cross(tmp_path, monkeypatch):
    home_a = tmp_path / "home-a"
    home_a.mkdir()
    home_b = tmp_path / "home-b"
    home_b.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home_a))
    token_a = set_hermes_home_override(home_a)
    try:
        sp.register_session_pid("sess-a", _live_pid())
        # Switch home: the other profile sees nothing of A's marker.
        monkeypatch.setenv("HERMES_HOME", str(home_b))
        token_b = set_hermes_home_override(home_b)
        try:
            assert sp.find_session_by_pid(_live_pid()) is None
            sp.register_session_pid("sess-b", _live_pid())
            assert sp.find_session_by_pid(_live_pid()) == "sess-b"
        finally:
            reset_hermes_home_override(token_b)
        monkeypatch.setenv("HERMES_HOME", str(home_a))
        assert sp.find_session_by_pid(_live_pid()) == "sess-a"
    finally:
        reset_hermes_home_override(token_a)
    sp.unregister_session_pid("sess-a")
    sp.unregister_session_pid("sess-b")


def _live_pid() -> int:
    return os.getpid()


def _live_start(pid: int) -> int:
    start = sp._get_process_start_time(pid)
    assert start is not None
    return start


def test_register_unregister_round_trip(home_a):
    sp.register_session_pid("sess-alpha", _live_pid())
    found = sp.find_session_by_pid(_live_pid())
    assert found == "sess-alpha"
    sp.unregister_session_pid("sess-alpha")
    assert sp.find_session_by_pid(_live_pid()) is None


def test_marker_file_shape(home_a):
    sp.register_session_pid("sess-shape", _live_pid())
    path = home_a / "session_pids" / "sess-shape.json"
    assert path.exists()
    record = json.loads(path.read_text())
    assert record["pid"] == _live_pid()
    assert record["start_time"] == _live_start(_live_pid())


def test_dead_pid_filtered_from_consumer(home_a):
    # A marker recorded by a PID that no longer exists must not be reported as
    # active: the consumer filters it. (Fake the dead PID by recording a
    # far-future PID number; ``_pid_exists`` returns False for it.)
    sp.register_session_pid("sess-dead", _live_pid())
    marker = home_a / "session_pids" / "sess-dead.json"
    record = json.loads(marker.read_text())
    record["pid"] = 999_999_999  # never a live PID
    marker.write_text(json.dumps(record))
    assert sp.find_session_by_pid(999_999_999) is None


def test_pid_reuse_guard_ignores_foreign_start_time(home_a):
    # PID alive, but the marker's recorded start_time belongs to another process:
    # the reuse guard must ignore it.
    sp.register_session_pid("sess-reuse", _live_pid())
    marker = home_a / "session_pids" / "sess-reuse.json"
    record = json.loads(marker.read_text())
    record["start_time"] = record["start_time"] + 12345  # another process's birth
    marker.write_text(json.dumps(record))
    assert sp.find_session_by_pid(_live_pid()) is None


def test_boot_cleanup_removes_dead_markers(home_a):
    sp.register_session_pid("sess-live", _live_pid())
    # A marker of a PID that is gone (faked by a far-future PID).
    dead = home_a / "session_pids" / "sess-gone.json"
    dead.write_text('{"pid": 999999999, "start_time": 1}')
    removed = sp.cleanup_stale_markers()
    assert "sess-gone" in removed
    assert "sess-live" not in removed
    assert not dead.exists()
    assert sp.find_session_by_pid(_live_pid()) == "sess-live"
    sp.unregister_session_pid("sess-live")


def test_config_flag_read_path(home_a):
    assert sp.session_pids_enabled({"gateway": {"session_pids": {"enabled": True}}}) is True
    assert sp.session_pids_enabled({"gateway": {"session_pids": {"enabled": False}}}) is False
    # Default (absent key) is on; the marker is a write-only slice and rollback
    # is one config line.
    assert sp.session_pids_enabled({"gateway": {}}) is True
    assert sp.session_pids_enabled({}) is True