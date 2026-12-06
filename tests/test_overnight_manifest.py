"""Contract tests for the overnight run manifest (plan item 5, donor jcode-overnight-core).

One test per agreed semantic: manifest round-trip, crash recovery into the
rescue report, append-only event log with a lossless ``meaningful`` filter,
throttled activity updates, status lifecycle, processor registration and the
``overnight.manifest`` flag.
"""

import json
import os
import subprocess
import sys
from dataclasses import fields
from pathlib import Path

import pytest

from hermes_events.manifest import (
    DEFAULT_ACTIVITY_THROTTLE_S,
    MANIFEST_VERSION,
    OVERNIGHT_DIR_NAME,
    OvernightEvent,
    OvernightManifest,
    OvernightRunStatus,
    OvernightRunTracker,
    default_manifest_dir,
    load_manifest,
    manifest_enabled,
    manifest_path,
    read_events,
    recover_stale_manifests,
)


def _mk_manifest(tmp_path, **overrides):
    base = dict(
        run_id="run-abc",
        parent_session_id="parent-sess",
        started_at=1000.0,
        status=OvernightRunStatus.RUNNING,
        events_path=tmp_path / "events.jsonl",
        review_path=tmp_path / "review.md",
        last_activity_at=1000.0,
        process_pid=os.getpid(),
    )
    base.update(overrides)
    return OvernightManifest(**base)


def _save_manifest(tmp_path, run_id, **overrides):
    """Write a manifest under <tmp_path>/overnight/ — where the boot-scan looks."""
    mdir = tmp_path / OVERNIGHT_DIR_NAME
    mdir.mkdir(parents=True, exist_ok=True)
    manifest = _mk_manifest(tmp_path, run_id=run_id, **overrides)
    manifest.save(mdir / f"{run_id}.json")
    return manifest


def _dead_pid():
    """A PID that is dead now and is never reused by this test process.

    Allocates a fresh one through fork+``_exit`` (so it is not ours to reap)
    and polls until it is gone — a recycled PID would silently flip the
    recovery verdict.
    """
    for _ in range(50):
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return pid
        except PermissionError:  # alive (not ours) — not reusable as a dead pid
            continue
    raise RuntimeError("could not allocate a dead pid")


# ---- (a) manifest round-trip (write → read, all fields) --------------------

def test_manifest_round_trip(tmp_path):
    original = _save_manifest(tmp_path, "run-rt",
                              status=OvernightRunStatus.COMPLETED,
                              completed_at=1500.0, mission="overnight run")
    path = tmp_path / OVERNIGHT_DIR_NAME / "run-rt.json"

    loaded = load_manifest(path)
    assert loaded is not None
    assert loaded == original
    # every dataclass field is persisted — no silent drop on the wire.
    # Optional fields ride only when set (None stays off the wire, and the
    # round-trip above proves they come back as None).
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    for f in fields(OvernightManifest):
        value = getattr(original, f.name)
        if value is None:
            continue
        assert f.name in on_disk, f.name
    assert on_disk["version"] == MANIFEST_VERSION
    assert isinstance(loaded.status, OvernightRunStatus)
    assert loaded.status is OvernightRunStatus.COMPLETED


def test_manifest_defaults_to_current_process_and_running(tmp_path):
    m = OvernightManifest(
        run_id="run-def", parent_session_id="p", started_at=1.0,
        events_path=tmp_path / "e.jsonl", review_path=tmp_path / "r.md",
    )
    assert m.status is OvernightRunStatus.RUNNING
    assert m.process_pid == os.getpid()
    assert m.last_activity_at == 1.0


def test_load_manifest_missing_or_corrupt_is_none(tmp_path):
    assert load_manifest(tmp_path / "nope.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert load_manifest(bad) is None


# ---- (b) crash-симуляция: Running + мёртвый pid → Failed + отчёт ----------

def test_stale_running_manifest_recovers_to_failed_and_report_has_run_id(tmp_path):
    dead = _dead_pid()
    path = _save_manifest(tmp_path, "run-crash", process_pid=dead)
    path = tmp_path / OVERNIGHT_DIR_NAME / "run-crash.json"

    reaped = recover_stale_manifests(home=tmp_path)
    assert [m.run_id for m in reaped] == ["run-crash"]

    after = load_manifest(path)
    assert after.status is OvernightRunStatus.FAILED
    assert after.process_pid == dead  # the fact of the crash stays recorded

    # the event log survives recovery and carries the failed marker
    events = read_events(path=after.events_path)
    assert [e.kind for e in events][-1] == "failed"
    assert events[-1].summary == "reaped: owner pid dead"

    # ...and the report contains the run_id
    from hermes_events.manifest import report_text

    report = report_text(reaped)
    assert "run-crash" in report
    assert OvernightRunStatus.FAILED.value in report
    # idempotent: a second pass finds nothing left to reap
    assert recover_stale_manifests(home=tmp_path) == []


def test_live_owner_manifest_is_left_running(tmp_path):
    _save_manifest(tmp_path, "run-live", process_pid=os.getpid())
    path = tmp_path / OVERNIGHT_DIR_NAME / "run-live.json"

    assert recover_stale_manifests(home=tmp_path) == []
    assert load_manifest(path).status is OvernightRunStatus.RUNNING


def test_cancel_requested_with_dead_pid_is_reaped(tmp_path):
    dead = _dead_pid()
    _save_manifest(tmp_path, "run-cancel", status=OvernightRunStatus.CANCEL_REQUESTED,
                   process_pid=dead)
    path = tmp_path / OVERNIGHT_DIR_NAME / "run-cancel.json"

    assert [m.run_id for m in recover_stale_manifests(home=tmp_path)] == ["run-cancel"]
    assert load_manifest(path).status is OvernightRunStatus.FAILED


def test_terminal_manifests_are_not_reaped(tmp_path):
    dead = _dead_pid()
    for status, name in ((OvernightRunStatus.COMPLETED, "run-done"),
                         (OvernightRunStatus.FAILED, "run-failed-done")):
        _save_manifest(tmp_path, name, status=status, process_pid=dead)

    assert recover_stale_manifests(home=tmp_path) == []
    done = tmp_path / OVERNIGHT_DIR_NAME / "run-done.json"
    assert load_manifest(done).status is OvernightRunStatus.COMPLETED


def test_rescue_dossier_probes_overnight_manifests(tmp_path):
    """The boot dossier of ``hermes_rescue run-once`` carries the manifests."""
    dead = _dead_pid()
    home = tmp_path / "rescue-home"
    home.mkdir()
    mdir = home / OVERNIGHT_DIR_NAME
    mdir.mkdir(parents=True)
    _mk_manifest(tmp_path, run_id="run-dossier", process_pid=dead).save(mdir / "run-dossier.json")
    # the event log the recovery pass must find for the reaped run
    (mdir / "run-dossier-events.jsonl").write_text(
        json.dumps({"timestamp": 1000.0, "run_id": "run-dossier", "kind": "started",
                    "summary": "registered", "meaningful": True}) + "\n",
        encoding="utf-8")

    from hermes_rescue.config import RescueConfig
    from hermes_rescue.inspect import probe_overnight_manifests

    dossier = probe_overnight_manifests(RescueConfig(
        homeserver="", access_token="", home_room="", allowed_user="",
        hermes_home=home, rescue_home=tmp_path / "rescue",
    ))
    assert dossier["dir"] == str(mdir)
    assert dossier["stale_failed"] == ["run-dossier"]
    assert dossier["manifests"]["run-dossier"]["status"] == "failed"
    # and the real boot entry point includes the probe
    import hermes_rescue.inspect as inspect_mod
    import inspect as inspect_stdlib
    src = inspect_stdlib.getsource(inspect_mod.inspect_main)
    assert "probe_overnight_manifests" in src


# ---- (c) event log: append-only, meaningful-фильтр не теряет события ------

def test_event_log_is_append_only_and_meaningful_filter_loses_nothing(tmp_path):
    mdir = tmp_path / "ev"
    mdir.mkdir()
    path = mdir / "run-ev.json"
    m = _mk_manifest(tmp_path, events_path=mdir / "run-ev-events.jsonl", run_id="run-ev")
    m.save(path)
    tracker = OvernightRunTracker(path)

    kinds = ["started", "progress", "progress", "completed"]
    for kind in kinds:
        tracker.event(kind, f"summary-{kind}", meaningful=(kind != "progress"))
    tracker.event("tick", "noise", meaningful=False)

    events = read_events(path=tracker.manifest().events_path)
    assert [e.kind for e in events] == kinds + ["tick"]  # nothing dropped, order kept
    assert events[0].run_id == "run-ev"
    assert [e.meaningful for e in events] == [True, False, False, True, False]

    # meaningful=True survives the filter; meaningful=False only when asked
    assert [e.kind for e in read_events(path=tracker.manifest().events_path,
                                        meaningful_only=True)] == \
        ["started", "completed"]

    # append-only: a second manifest over the same event log keeps the first lines
    second = _mk_manifest(tmp_path, run_id="run-ev2",
                          events_path=mdir / "run-ev-events.jsonl")
    second.save(path)
    tracker2 = OvernightRunTracker(path)
    tracker2.event("started", "second run", meaningful=True)
    events2 = read_events(path=tracker2.manifest().events_path)
    assert len(events2) == len(events) + 1
    assert [e.run_id for e in events2][:4] == ["run-ev"] * 4
    assert events2[-1].run_id == "run-ev2"


def test_event_records_carry_the_donor_shape():
    ev = OvernightEvent(timestamp=1000.0, run_id="r", kind="k", summary="s",
                        meaningful=True, details={"a": 1}, session_id="sess")
    line = json.loads(ev.to_json())
    assert line == {"timestamp": 1000.0, "run_id": "r", "session_id": "sess",
                    "kind": "k", "summary": "s", "details": {"a": 1},
                    "meaningful": True}


def test_activity_update_is_throttled_but_status_is_not(tmp_path):
    mdir = tmp_path / "th"
    mdir.mkdir()
    path = mdir / "run-th.json"

    class FakeClock:
        def __init__(self):
            self.t = 1000.0

        def now(self):
            return self.t

    clock = FakeClock()
    _mk_manifest(tmp_path, events_path=mdir / "run-th-events.jsonl",
                 started_at=1000.0).save(path)
    tracker = OvernightRunTracker(path, now_fn=clock.now)

    tracker.event("e1", "first", meaningful=True)   # first event stamps activity
    first = load_manifest(path).last_activity_at
    clock.t += 1.0
    tracker.event("e2", "second", meaningful=True)  # inside the throttle window
    assert load_manifest(path).last_activity_at == first  # no write amplification
    tracker.mark_activity(at=first + DEFAULT_ACTIVITY_THROTTLE_S + 1)
    assert load_manifest(path).last_activity_at > first
    # a status change is always stamped, never throttled
    clock.t += 1.0
    tracker.set_status(OvernightRunStatus.COMPLETED)
    assert load_manifest(path).status is OvernightRunStatus.COMPLETED
    assert load_manifest(path).last_activity_at > first


# ---- lifecycle: registration at start, completion/cancel transitions ------

def test_tracker_lifecycle_register_run_complete_fail_cancel(tmp_path):
    mdir = tmp_path / "life"
    mdir.mkdir()
    path = mdir / "run-life.json"

    t = OvernightRunTracker(path, parent_session_id="parent-x", now_fn=lambda: 500.0)
    m = t.register("parent-x", events_path=tmp_path / "e.jsonl",
                   review_path=tmp_path / "r.md")
    assert m.run_id and len(m.run_id) == 36  # uuid4
    assert m.status is OvernightRunStatus.RUNNING
    assert m.started_at == 500.0
    assert read_events(path=t.manifest().events_path)[0].kind == "started"

    t.event("progress", "halfway", meaningful=False)
    t.request_cancel()
    assert load_manifest(t.path).status is OvernightRunStatus.CANCEL_REQUESTED
    t.complete()
    assert load_manifest(t.path).status is OvernightRunStatus.COMPLETED
    # the honest end state after a cancel that completed anyway
    assert read_events(path=t.manifest().events_path)[-1].kind == "completed"

    t2 = OvernightRunTracker(mdir / "run-fail.json", parent_session_id="p")
    t2.register("p")
    t2.fail("boom")
    assert load_manifest(t2.path).status is OvernightRunStatus.FAILED
    assert read_events(path=t2.manifest().events_path)[-1].summary == "boom"


def test_set_status_is_idempotent_per_status(tmp_path):
    mdir = tmp_path / "idem"
    mdir.mkdir()
    path = mdir / "run-idem.json"
    _mk_manifest(tmp_path, events_path=mdir / "run-idem-events.jsonl").save(path)
    tracker = OvernightRunTracker(path)
    tracker.set_status(OvernightRunStatus.RUNNING)
    tracker.set_status(OvernightRunStatus.RUNNING)
    kinds = [e.kind for e in read_events(path=tracker.manifest().events_path)]
    assert kinds.count("running") == 0  # no churn event for the current status


# ---- processor integration: opt-in tracker seams ---------------------------

def test_processor_registers_manifests_around_handler_runs(tmp_path):
    from hermes_events.clock import Clock
    from hermes_events.manifest import OvernightRunTracker
    from hermes_events.processor import EventProcessor
    from hermes_events.registry import EventKind, Registry

    class FakeClock:
        def __init__(self, t=1000.0):
            self.t = t

        def now(self):
            return self.t

        def advance(self, dt):
            self.t += dt

    clock = FakeClock()
    reg = Registry(clock)
    tracker = OvernightRunTracker(tmp_path / "run-proc.json", parent_session_id="proc-sess",
                                  now_fn=clock.now)
    p = EventProcessor(registry=reg, clock=clock, journal_path=tmp_path / "journal.jsonl",
                       manifest_tracker=tracker)

    def work(ts):
        # the manifest is Running while the handler runs
        assert load_manifest(tracker.path).status is OvernightRunStatus.RUNNING
        tracker.event("progress", "inside handler", meaningful=True)

    reg.register(id="o", kind=EventKind.ONCE, when=1001.0, handler=work)
    clock.advance(5)
    assert p.tick() == 1
    p._run_one("o")
    assert load_manifest(tracker.path).status is OvernightRunStatus.COMPLETED


def test_processor_handler_exception_marks_manifest_failed(tmp_path):
    from hermes_events.clock import Clock
    from hermes_events.manifest import OvernightRunTracker
    from hermes_events.processor import EventProcessor
    from hermes_events.registry import EventKind, Registry

    class Boom(Exception):
        pass

    clock = FakeClockSimple()
    reg = Registry(clock)
    tracker = OvernightRunTracker(tmp_path / "run-proc-fail.json", now_fn=clock.now)
    p = EventProcessor(registry=reg, clock=clock, journal_path=tmp_path / "j.jsonl",
                       manifest_tracker=tracker)
    reg.register(id="x", kind=EventKind.ONCE, when=1001.0,
                 handler=lambda ts: (_ for _ in ()).throw(Boom()))
    clock.advance(5)
    p.tick()
    p._run_one("x")
    m = load_manifest(tracker.path)
    assert m.status is OvernightRunStatus.FAILED
    assert read_events(path=m.events_path)[-1].summary.startswith("Boom")


class FakeClockSimple:
    def __init__(self, t=1000.0):
        self.t = t

    def now(self):
        return self.t

    def advance(self, dt):
        self.t += dt


# ---- flag: overnight.manifest ----------------------------------------------

def test_manifest_enabled_reads_flag_with_default_on(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home-on"))
    assert manifest_enabled() is True  # enabled: true is the shipped default

    home = tmp_path / "home-off"
    home.mkdir()
    (home / "config.yaml").write_text(
        "overnight:\n  manifest:\n    enabled: false\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert manifest_enabled() is False

    # a config that cannot even be parsed cannot flip the shipped default
    broken = tmp_path / "home-broken"
    broken.mkdir()
    (broken / "config.yaml").write_text(": not: a mapping\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(broken))
    assert manifest_enabled() is True


def test_default_manifest_dir_is_profile_scoped(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "profile-home"))
    assert default_manifest_dir() == tmp_path / "profile-home" / OVERNIGHT_DIR_NAME


# ---- the module is import-safe (stdlib-only at module level) ---------------

def test_module_imports_without_heavy_deps():
    code = (
        "import sys, types\n"
        "for name in ('hermes_cli', 'hermes_cli.config', 'utils', 'hermes_constants',\n"
        "             'gateway', 'gateway.status', 'psutil'):\n"
        "    sys.modules[name] = None  # any access raises TypeError\n"
        "import hermes_events.manifest as m\n"
        "assert m.OVERNIGHT_DIR_NAME == 'overnight'\n"
        "print('OK')\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       cwd=str(Path(__file__).resolve().parent.parent), timeout=60,
                       check=False)
    assert r.returncode == 0, r.stderr
    assert "OK" in r.stdout