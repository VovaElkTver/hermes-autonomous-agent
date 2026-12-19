"""Watchdog tests (task 7): stall detection, backoff, revival, migration, gate.

Injectable clock only — no sleeps (HX013). Staleness is simulated by rewinding
``last_progress_at``/``updated_at`` in the DB, not by waiting.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

import tasks_kernel as tk
from tasks_kernel import watchdog


@pytest.fixture()
def db(tmp_path):
    return str(tmp_path / "state.db")


@pytest.fixture()
def sent(monkeypatch):
    """Capture deliveries instead of spawning hermes send."""
    lines: list[str] = []

    def _fake_deliver(task: dict) -> bool:
        lines.append(f"{task['seq']}:{task['title']}")
        return True

    monkeypatch.setattr(tk, "deliver_fn", _fake_deliver)
    return lines


def _rows(db):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        return {r["task_id"]: dict(r) for r in conn.execute("SELECT * FROM tk_task")}
    finally:
        conn.close()


def _only_tid(db):
    return next(iter(_rows(db)))


def _rewind(db, task_id, age_s):
    """Make a task look idle for age_s (progress clock + updated_at together)."""
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE tk_task SET last_progress_at=?, updated_at=? WHERE task_id=?",
                     (time.time() - age_s, time.time() - age_s, task_id))
        conn.commit()
    finally:
        conn.close()


def _set_state(db, task_id, state):
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE tk_task SET state=? WHERE task_id=?", (state, task_id))
        conn.commit()
    finally:
        conn.close()


def _set_wait_event(db, task_id, event_id):
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE tk_task SET wait_event=? WHERE task_id=?", (event_id, task_id))
        conn.commit()
    finally:
        conn.close()


# ── (a) the loss path itself: reproduced on the unmodified kernel ───────────

def test_hang_repro_delivery_failure_leaves_running_forever(db, monkeypatch):
    """A failed delivery parks the task in running with no signal — the exact
    hang journal/20261106 gate 3 admits. Nothing ever notifies the owner. This
    test passes WITHOUT the watchdog (red baseline for the fix)."""
    monkeypatch.setattr(tk, "deliver_fn", lambda task: False)
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    with pytest.raises(ValueError):
        tk.start("c1", db_path=db)

    tid = _only_tid(db)
    _rewind(db, tid, 7200)  # two hours of idle, wall clock only
    row = _rows(db)[tid]
    assert row["state"] == "running"  # still running — the hang
    idle = time.time() - row["updated_at"]
    assert idle > 7200  # idle time is observable, but nothing consumes it


# ── scan: transitions, thresholds, backoff, caps ────────────────────────────

def test_scan_flags_running_stalled_and_notifies_once(db):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    _set_state(db, tid, "running")
    _rewind(db, tid, 5000)
    now = time.time()
    notices = []

    def notify(task, line):
        notices.append((task["task_id"], line))
        return True

    res = watchdog.scan(now, db_path=db, t_run=1800, notify=notify)
    assert res["stalled"] == [tid]
    assert _rows(db)[tid]["state"] == "stalled"
    assert len(notices) == 1
    line = notices[0][1]
    assert line.startswith("[задача]")
    assert "[svc:task-stalled]" in line
    # watchdog writes never touch the progress clock (self-referential reset)
    assert _rows(db)[tid]["last_progress_at"] < now - 1000


def test_scan_backoff_second_notice_after_expiry(db):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    _set_state(db, tid, "running")
    _rewind(db, tid, 5000)
    now = time.time()
    notices = []

    def notify(task, line):
        notices.append(task["task_id"])
        return True

    watchdog.scan(now, db_path=db, t_run=1800, notify=notify)
    watchdog.scan(now + 10, db_path=db, t_run=1800, notify=notify)  # within backoff
    assert len(notices) == 1
    watchdog.scan(now + 1800, db_path=db, t_run=1800, notify=notify)  # backoff expired
    assert len(notices) == 2


def test_scan_fresh_progress_not_flagged(db):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    _set_state(db, tid, "running")
    res = watchdog.scan(time.time(), db_path=db, t_run=1800)
    assert res["stalled"] == []
    assert _rows(db)[tid]["state"] == "running"


def test_scan_wait_human_uses_wait_threshold(db):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    _set_state(db, tid, "wait_human")
    _rewind(db, tid, 5000)
    now = time.time()
    res = watchdog.scan(now, db_path=db, t_run=1800, t_wait=86400)
    assert res["stalled"] == []  # idle between thresholds: waiting on owner is normal
    _rewind(db, tid, 90000)
    res = watchdog.scan(now, db_path=db, t_run=1800, t_wait=86400)
    assert res["stalled"] == [tid]


def test_scan_never_flags_done_cancelled_ready(db):
    tk.create_batch("c1", [{"title": "a"}, {"title": "b"}, {"title": "c"}], db_path=db)
    tids = list(_rows(db))
    for tid, st in zip(tids, ("done", "cancelled", "ready")):
        _set_state(db, tid, st)
        _rewind(db, tid, 999999)
    res = watchdog.scan(time.time(), db_path=db, t_run=1, t_wait=1)
    assert res["stalled"] == []


def test_scan_held_chat_excluded(db):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    _set_state(db, tid, "running")
    _rewind(db, tid, 5000)
    tk.hold("c1", db_path=db)
    res = watchdog.scan(time.time(), db_path=db, t_run=1800)
    assert res["stalled"] == []  # hold is an explicit park, not a stall


def test_scan_notify_cap_oldest_first(db):
    tk.create_batch("c1", [{"title": f"t{i}"} for i in range(5)], db_path=db)
    tids = list(_rows(db))
    for i, tid in enumerate(tids):
        _set_state(db, tid, "running")
        _rewind(db, tid, 5000 + (len(tids) - 1 - i))  # tids[0] oldest
    notified = []

    def notify(task, line):
        notified.append(task["task_id"])
        return True

    res = watchdog.scan(time.time(), db_path=db, t_run=1800, notify_cap=2, notify=notify)
    assert notified == [tids[0], tids[1]]  # cap honoured, oldest-first
    assert len(res["stalled"]) == 5  # all flagged, only two notified


def test_scan_delivery_failure_delays_retry(db):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    _set_state(db, tid, "running")
    _rewind(db, tid, 5000)
    now = time.time()
    watchdog.scan(now, db_path=db, t_run=1800, retry_s=300,
                  notify=lambda task, line: False)
    meta: dict = json.loads(_rows(db)[tid]["note"])
    assert meta["watchdog"]["next_notify_at"] == now + 300  # retry next scan, not backoff


# ── restart: stale running head survives a fresh connection ─────────────────

def test_restart_stale_running_head_blocks_next_start(db, sent):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    _set_state(db, tid, "running")  # process died mid-delivery
    _rewind(db, tid, 5000)
    again = tk.start("c1", db_path=db)
    assert again is not None and again["task_id"] == tid  # walking check: no second delivery
    assert sent == []
    res = watchdog.scan(time.time(), db_path=db, t_run=1800)
    assert res["stalled"] == [tid]


# ── boot-scan (task 7b): restart reconciliation at bootstrap ────────────────

def test_boot_scan_flags_running_not_waiting_done_ready(db):
    tids = tk.create_batch("c1", [{"title": "a"}, {"title": "b"},
                                  {"title": "c"}, {"title": "d"}], db_path=db)
    _set_state(db, tids[0], "running")   # delivery subprocess died with the process
    _set_state(db, tids[1], "wait_human")
    _set_state(db, tids[2], "done")
    # tids[3] stays ready
    res = watchdog.boot_scan(db_path=db)
    assert res["stalled"] == [tids[0]]
    row = _rows(db)[tids[0]]
    assert row["state"] == "stalled"
    wd = json.loads(row["note"])["watchdog"]
    assert wd["stalled_at"] == res["now"] and wd["notify_count"] == 0
    for tid, state in ((tids[1], "wait_human"), (tids[2], "done"),
                       (tids[3], "ready")):
        assert _rows(db)[tid]["state"] == state
    assert watchdog.boot_scan(db_path=db)["stalled"] == []  # idempotent


def test_boot_scan_excludes_held_chat_and_returns_after_resume(db):
    """Held chats are explicit parks (module invariant): boot-scan leaves them;
    resume puts the rows back into scan — a hold is not a permanent exclusion."""
    tid = tk.create_batch("c1", [{"title": "t"}], db_path=db)[0]
    _set_state(db, tid, "running")
    _rewind(db, tid, 5000)
    assert tk.hold("c1", db_path=db)
    assert watchdog.boot_scan(db_path=db)["stalled"] == []
    assert watchdog.scan(time.time(), db_path=db, t_run=1800)["stalled"] == []
    assert tk.resume("c1", db_path=db)
    assert watchdog.boot_scan(db_path=db)["stalled"] == [tid]


def test_boot_scan_catches_null_progress_row(db):
    """Crash between INSERT and the progress write: last_progress_at NULL.
    scan() compares ``last_progress_at < cut`` — NULL never matches, so without
    boot-scan the row is invisible to the periodic scan forever."""
    tid = tk.create_batch("c1", [{"title": "t"}], db_path=db)[0]
    conn = sqlite3.connect(db)
    conn.execute("UPDATE tk_task SET state='running', last_progress_at=NULL"
                 " WHERE task_id=?", (tid,))
    conn.commit()
    conn.close()
    # the hole: no threshold reaches a NULL row, however far into the future
    assert watchdog.scan(time.time() + 10**9, db_path=db, t_run=1.0)["stalled"] == []
    assert watchdog.boot_scan(db_path=db)["stalled"] == [tid]
    assert _rows(db)[tid]["state"] == "stalled"


def test_boot_scan_handler_inert_when_flag_off(monkeypatch, db):
    from hermes_events import task_watchdog_handlers as twh
    monkeypatch.setenv("HERMES_STATE_DB", db)
    monkeypatch.setattr(twh, "_watchdog_cfg", dict)
    twh.task_boot_scan()
    assert not Path(db).exists()  # never touched the DB


def test_boot_scan_handler_flags_running_rows(monkeypatch, db):
    from hermes_events import task_watchdog_handlers as twh
    monkeypatch.setenv("HERMES_STATE_DB", db)
    monkeypatch.setattr(twh, "_watchdog_cfg", lambda: {"enabled": True})
    tid = tk.create_batch("c1", [{"title": "t"}], db_path=db)[0]
    _set_state(db, tid, "running")
    twh.task_boot_scan()
    assert _rows(db)[tid]["state"] == "stalled"


def test_boot_scan_real_restart_flags_running_at_bootstrap(tmp_path):
    """(d) on the true restart path: persist running rows, then a fresh
    interpreter runs the bootstrap entry (hermes_events.task_watchdog_handlers
    .task_boot_scan — the same call gateway/run_bootstrap.py makes at startup).
    running → stalled at boot, before any periodic scan exists."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.yaml").write_text(
        "tasks_kernel:\n  watchdog:\n    enabled: true\n")
    db = tmp_path / "state.db"
    tid = tk.create_batch("c1", [{"title": "t"}], db_path=str(db))[0]
    _set_state(str(db), tid, "running")
    env = dict(os.environ, HERMES_HOME=str(home), HERMES_STATE_DB=str(db))
    code = ("from hermes_events.task_watchdog_handlers import task_boot_scan;"
            " task_boot_scan()")
    proc = subprocess.run(
        [sys.executable, "-c", code], env=env,
        cwd=str(Path(__file__).resolve().parents[2]),
        capture_output=True, text=True, timeout=180, check=False)
    assert proc.returncode == 0, proc.stderr
    assert _rows(str(db))[tid]["state"] == "stalled"


# ── revival: owner events only ───────────────────────────────────────────────

def test_skip_revives_stalled(db, sent):
    tk.create_batch("c1", [{"title": "a", "body": "b"}, {"title": "c"}], db_path=db)
    tids = list(_rows(db))
    _set_state(db, tids[0], "running")
    _rewind(db, tids[0], 5000)
    watchdog.scan(time.time(), db_path=db, t_run=1800)
    assert tk.skip("c1", db_path=db) is not None
    assert _rows(db)[tids[0]]["state"] == "ready"  # requeued; the other head walks


def test_emit_revives_stalled(db, sent):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    _set_state(db, tid, "wait_human")
    _set_wait_event(db, tid, "ev1")
    _rewind(db, tid, 90000)
    watchdog.scan(time.time(), db_path=db, t_wait=86400, notify=lambda task, line: True)
    assert _rows(db)[tid]["state"] == "stalled"
    resumed = tk.emit("ev1", db_path=db)
    assert resumed == 1
    assert _rows(db)[tid]["state"] == "wait_human"  # redelivered, event match
    assert len(sent) == 1


def test_cancel_revives_stalled(db):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    _set_state(db, tid, "running")
    _rewind(db, tid, 5000)
    watchdog.scan(time.time(), db_path=db, t_run=1800)
    assert tk.cancel(tid, db_path=db) is True
    assert _rows(db)[tid]["state"] == "cancelled"


def test_owner_ack_does_not_close_stalled(db, sent):
    """Ack closes DELIVERED work (wait_human). A stalled head was never
    delivered — closing it as done would silently lose the task."""
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    _set_state(db, tid, "wait_human")
    _rewind(db, tid, 90000)
    watchdog.scan(time.time(), db_path=db, t_wait=86400)
    assert _rows(db)[tid]["state"] == "stalled"
    res = tk.on_owner_message("c1", db_path=db)
    assert res is None or res.get("task_id") != tid  # not ack-closed
    assert _rows(db)[tid]["state"] == "stalled"


# ── migration: additive column + reversible drop ────────────────────────────

def test_migration_adds_progress_column_with_backfill(db):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    conn = sqlite3.connect(db)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tk_task)")}
        assert "last_progress_at" in cols
        nulls = conn.execute(
            "SELECT COUNT(*) FROM tk_task WHERE last_progress_at IS NULL").fetchone()[0]
        assert nulls == 0  # backfill from updated_at
    finally:
        conn.close()


def test_downgrade_drops_column_and_preserves_rows(db):
    tk.create_batch("c1", [{"title": "t", "body": "b"}], db_path=db)
    tid = _only_tid(db)
    assert watchdog.downgrade_last_progress_column(db) is True
    conn = sqlite3.connect(db)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tk_task)")}
        assert "last_progress_at" not in cols
        title = conn.execute("SELECT title FROM tk_task WHERE task_id=?",
                             (tid,)).fetchone()[0]
        assert title == "t"  # rows survived the rebuild
    finally:
        conn.close()
    assert watchdog.downgrade_last_progress_column(db) is False  # idempotent


# ── scale: 1000 tasks, index-backed scan ────────────────────────────────────

def test_scan_1000_tasks_uses_stall_index(db):
    tk.create_batch("c1", [{"title": f"t{i}", "body": "b"} for i in range(1000)],
                    db_path=db)
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE tk_task SET state='running', last_progress_at=?, updated_at=?",
                     (time.time() - 5000, time.time() - 5000))
        conn.commit()
    finally:
        conn.close()
    now = time.time()
    t0 = time.monotonic()
    res = watchdog.scan(now, db_path=db, t_run=1800, notify=lambda task, line: True)
    elapsed = time.monotonic() - t0
    assert len(res["stalled"]) == 1000
    assert elapsed < 5.0  # generous bound; flake policy
    conn = sqlite3.connect(db)
    try:
        plan = "\n".join(str(r) for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM tk_task"
            " WHERE state=? AND last_progress_at<?", ("running", now)))
        assert "tk_task_stall" in plan
    finally:
        conn.close()


# ── echo guard: the notice family is recognized ─────────────────────────────

def test_notice_family_round_trip():
    from gateway.service_echo_guard import mark_service_notice, service_notice_marker_family
    marked = mark_service_notice("x", "task-stalled")
    assert service_notice_marker_family(marked) == "task-stalled"


# ── config: default OFF with the documented block ───────────────────────────

def test_config_defaults_watchdog_block():
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    wd = DEFAULT_CONFIG["tasks_kernel"]["watchdog"]
    assert wd["enabled"] is False
    assert wd["stall_threshold_s"] == 1800.0
    assert wd["wait_threshold_s"] > wd["stall_threshold_s"]  # waiting is normal for days


# ── handler: gate inert, registration idempotent ────────────────────────────

def test_handler_inert_when_flag_off(monkeypatch, db):
    from hermes_events import task_watchdog_handlers as twh
    monkeypatch.setenv("HERMES_STATE_DB", db)
    monkeypatch.setattr(twh, "_watchdog_cfg", dict)
    twh.task_watchdog_scan(0.0)
    assert not Path(db).exists()  # never touched the DB


def test_handler_registration_idempotent():
    from hermes_events import task_watchdog_handlers as twh
    from hermes_events.registry import EventKind

    class MockRegistry:
        def __init__(self):
            self.events = {}

        def get(self, event_id):
            return self.events.get(event_id)

        def register(self, **kw):
            self.events[kw["id"]] = kw

    reg = MockRegistry()
    twh.register_task_watchdog_handlers(reg)
    twh.register_task_watchdog_handlers(reg)
    assert len(reg.events) == 1
    ev = reg.events["task_watchdog"]
    assert ev["kind"] == EventKind.PERIODIC
    assert ev["period_s"] == 300.0