"""controller.ticker — the resident in-thread tick loop of the autonomy loop.

MCU-style scheduler living INSIDE the hermes-gateway process: daemon threads
started by the controller plugin (NOT systemd, NOT a background scheduler, NOT a separate
process — vovak 24.10 06:21: "это внутренний thread самого гермес"). The pump
drain runs via ``loop.run_cycle`` directly in the scheduler thread, which also
keeps the worker pgid registry (adopt open runs from state.db, reap on death);
the deterministic watchdog (pump staleness, machine-park repair) ticks on its
OWN thread with its own DB connection, so a drain wedged inside run_cycle is
still observed. Template alerts deduped in state.db. No LLM composes status
text anywhere in this path.

Interval table (monotonic clock, re-anchored after any late tick):
  pump      5 min — drain every workdir that has ready/running tasks
  watchdog  30 min — pump staleness + machine-park repair (the rules of the
                     deleted human-gate-watchdog ticker, now deterministic code)

Single-flight: the gateway process is the singleton; the pump tick still takes
the shared ``controller.pump_lock`` so a manual ``controller.pump_cli`` run or
the residual legacy-tick backup run (24h parallel soak) cannot pile a second drain
on top of the in-thread one — a contended lock skips, never blocks.
Process ownership of the ticker itself is a plain flock
(``~/.hermes/run/controller-ticker.lock``): the kernel drops it when the
gateway dies, so the next gateway takes it without any stale-holder logic, and
a CLI/worker process that loads the plugin sees a live holder and does not
start a second ticker (its pump attempts are already skipped by the pump lock).

Workers stay tracked children: ``make_worker`` records pid/pgid on the run row
at spawn (controller.workers), so this thread's registry is DB-anchored —
``_adopt_workers`` registers open runs that carry a recorded worker, and
``_reap_workers`` reconciles a dead one (run -> interrupted, step claim
released) without ever needing a live process handle. A gateway restart finds
whatever survives via the same recorded pid/pgid — no orphans by construction.

Shutdown: the thread is a daemon; ``stop()`` joins it on SIGTERM (bounded,
mid-drain included), and an atexit hook makes a normal gateway exit join it
the same way. A hard kill cannot be joined — the restart-safe worker adoption
above is the fallback, by design.

Soak contract (task-ticker01): runs in parallel with the legacy periodic tick
b17bcdf067af for 24h; the heartbeats in ``ctl_ticker_heartbeat`` are the soak
evidence (kind='pump'/'watchdog'/'ticker-start'/'ticker-stop').
"""
from __future__ import annotations

import atexit
import contextlib
import fcntl
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import alerts, decide, loop, model, pump_lock, queue as Q, transitions, wake

logger = logging.getLogger("controller.ticker")

INTERVALS = {"pump": 300.0, "watchdog": 1800.0, "followups": 15.0,
             "autonomy_metrics": 86400.0,
             # S2.6 (ТЗ thinking-enable): the decide scan — cheap indexed SQL,
             # a wake-turn only on non-empty material (empty queue ≠ turn).
             "decide": 300.0,
             # Sensorium-lite: LLM-free supervisory dimensions (momentum,
             # approval pressure, stale approvals, error rate) + breach rule.
             "sensorium": 300.0}
TICK_S = 1.0   # базовый такт: внутренние часы ядра 1 Гц (доктрина Вл 28.10/02.11)

PUMP_STALE_S = 25 * 60   # the watchdog ticker's own freshness rule
MACHINE_PARK_S = 30 * 60  # machine-parked longer than this is an incident
RESUME_GRACE_S = 120.0    # resume-interrupted grace: cover the loop's own
                          # post-pause bookkeeping (the pump parks task+step
                          # moments before it moves on; resuming inside that
                          # window races a live dispatcher over the same step)
INTERRUPT_BASIS = "worker interrupted"  # loop.py park basis prefix — ONLY this
                                        # resume class. 'out-of-band preempt'
                                        # and budget/human pauses are NOT.
HB_BUSY_TIMEOUT_MS = 5_000   # heartbeat waits on a write lock, bounded
HB_RETRIES = 3               # then the row is skipped, the tick stays alive
TICK_ERROR_RE_ALERT_S = 60.0  # base of the growing tick-error re-alert interval
HEARTBEAT_RETENTION_S = 7 * 86400  # watchdog prunes heartbeat rows older than this

# ---- process ownership of the ticker (gateway singleton) ----------------------

_ownership_lock = threading.Lock()
_ownership_fd: int | None = None


def _ownership_path() -> os.PathLike[str]:
    from hermes_constants import get_hermes_home
    return get_hermes_home() / "run" / "controller-ticker.lock"


def _gates_file_path() -> os.PathLike[str]:
    """The gate snapshot file the residual periodic tick and gate tooling read
    (external contract kept fresh by the in-thread ticker during the soak)."""
    from hermes_constants import get_hermes_home
    return get_hermes_home() / "run" / "pump-gates.json"


def _acquire_ownership() -> int | None:
    """Non-blocking exclusive flock: the kernel releases it when this process
    dies, so no stale-holder logic is needed. Returns an open fd we must keep
    for the thread's lifetime, or None when a live process owns the ticker."""
    global _ownership_fd
    with _ownership_lock:
        if _ownership_fd is not None:
            return _ownership_fd
        if os.name == "nt":  # no flock: start anyway — the pump lock still enforces single-flight
            _ownership_fd = -1
            return _ownership_fd
        path = _ownership_path()
        os.makedirs(os.path.dirname(str(path)), exist_ok=True)
        try:
            fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            logger.warning("ticker ownership lock open failed: %s", exc)
            _ownership_fd = -1
            return _ownership_fd
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return None
        _ownership_fd = fd
        return fd


def _release_ownership() -> None:
    global _ownership_fd
    with _ownership_lock:
        if _ownership_fd is None:
            return
        fd, _ownership_fd = _ownership_fd, None
    if fd >= 0:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def _open_scratch_conn():
    """Short-lived connection for error/fatal heartbeats and alerts: the main
    ticker connection is the prime suspect exactly when these are written."""
    try:
        return model.connect()
    except Exception:  # the scratch path may also fail; callers log-fallback
        logger.debug("controller ticker: scratch state.db connect failed", exc_info=True)
        return None


def _owner_payload_str(pid: int, boot_token: str, ts: float) -> str:
    """Canonical owner-row payload: fixed key order makes the string itself
    the CAS token for per-tick refreshes."""
    return json.dumps({"pid": pid, "boot_token": boot_token, "ts": ts})


def _claim_owner(conn, boot_token: str, stale_after_s: float) -> str | None:
    """Data-level exactly-once for the ticker (audit 28.10 §4: flock is kernel
    state; this is the DB witness). The single kind='owner' row (kept single
    by the partial unique index) is read first; starting is allowed only when
    the recorded pid is dead/absent or the row's ts is older than
    ``stale_after_s``. The take is one CAS ``UPDATE ... WHERE ts < ?`` against
    the observed ts; with no row, an INSERT whose UNIQUE violation is the
    race-loser signal. Returns the stored payload string on success, None when
    a live owner keeps this process out of the loop."""
    now = time.time()
    payload = _owner_payload_str(os.getpid(), boot_token, now)
    row = conn.execute("SELECT ts, payload FROM ctl_ticker_heartbeat"
                       " WHERE kind='owner'").fetchone()
    if row is None:
        try:
            conn.execute("INSERT INTO ctl_ticker_heartbeat(ts, kind, payload)"
                         " VALUES (?,?,?)", (now, "owner", payload))
            conn.commit()
            return payload
        except sqlite3.IntegrityError:  # raced: another starter inserted first
            conn.rollback()
            return None
    prev_ts = row["ts"]
    try:
        prev_pid = int(json.loads(row["payload"] or "{}").get("pid"))
    except (TypeError, ValueError):
        prev_pid = None
    if (time.time() - prev_ts <= stale_after_s
            and prev_pid is not None
            and pump_lock._pid_liveness(prev_pid) != "dead"):
        return None
    cur = conn.execute(
        "UPDATE ctl_ticker_heartbeat SET ts=?, payload=?"
        " WHERE kind='owner' AND ts < ?",
        (now, payload, prev_ts + 1e-6))
    conn.commit()
    return payload if cur.rowcount == 1 else None



def read_gates_file(path: str | None = None) -> dict | None:
    """Reader for the pump-gates.json external contract: a broken/absent
    snapshot DEGRADES (logged, returns None) — the residual periodic tick must not
    die on a snapshot the ticker failed to finish writing."""
    path = path or str(_gates_file_path())
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:  # ValueError covers json.JSONDecodeError
        logger.warning("controller ticker: pump-gates.json unreadable: %s", exc)
        return None


# ---- the ticker ----------------------------------------------------------------


class Ticker:
    """Pump drain in this thread, watchdog on its OWN daemon thread with its own
    DB connection — a pump wedged inside ``loop.run_cycle`` never regains the
    thread, so a watchdog sharing it could not see the silence (audit 28.10)."""

    def __init__(self, *, intervals: dict | None = None, alert_target: str = "",
                 deliver_fn=None, now_fn=time.time, worker_model: str | None = None,
                 worker_provider: str | None = None, max_steps: int = 50,
                 gates_path: str | None = None, boot_token: str | None = None,
                 mono_fn=time.monotonic, tick_s: float | None = None):
        self.boot_token = boot_token or model.new_id("boot")
        self._owner_payload: str | None = None  # owner row content after claim
        self.intervals = {**INTERVALS, **(intervals or {})}
        self.tick_s = TICK_S if tick_s is None else tick_s
        self.alert_target = alert_target
        self.deliver_fn = deliver_fn
        self._now = now_fn      # wall clock: DB ts fields and ages vs stored ts
        self._mono = mono_fn    # cadence only: immune to NTP steps (audit 28.10)
        self.worker_model = worker_model
        self.worker_provider = worker_provider
        self.max_steps = max_steps
        self.gates_path = gates_path
        self._registry: dict[str, dict] = {}   # run_id -> {pid, pgid, task_id, adopted}
        self._prev_gates: dict | None = None
        self._epochs: dict[str, tuple] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._watchdog_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        # S2 (TZ controller-wake-syscalls v1): the operator-sink injection for
        # the AGENT channel — a callable that pushes a machine line into the
        # live agent's context (the gateway's internal-notification seam).
        # None in headless: the ctl_agent_event ledger stays authoritative
        # and drains on the next sink pass.
        self.agent_event_sink = None
        # Human-facing chat channel (alerts/gates only, per the doctrine
        # «тишина в чате, шум к человеку»): machine followup/DECIDE digests
        # no longer ride it.
        self._operator_sink = None

    def set_agent_event_sink(self, sink) -> None:
        """Inject the operator-sink callable (gateway side, S2). Must be
        thread-safe against beat execution: a reference swap is enough."""
        self.agent_event_sink = sink

    # -- lifecycle -----------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="controller-ticker",
                                            daemon=True)
            self._thread.start()

    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self, timeout_s: float = 10.0) -> None:
        """Idempotent; runs under the same lock as start() so a concurrent
        start/stop can never observe a half-stopped ticker (audit 28.10).
        Safe to join under the lock: `_run`'s finally never takes it."""
        with self._lock:
            self._stop.set()
            me = threading.current_thread()
            for attr in ("_thread", "_watchdog_thread"):
                th = getattr(self, attr)
                if th is not None and th is not me:
                    th.join(timeout_s)
                    if not th.is_alive():
                        setattr(self, attr, None)

    def _run(self) -> None:
        """Whole body under one guard: a failure at connect/heartbeat/boot —
        exactly where the flock is already taken but the loop has not started
        — must report (heartbeat + log) and put the ownership fd down (audit
        28.10: the dead thread kept the flock, the loop never respawned)."""
        conn = None
        try:
            owned = _acquire_ownership()
            if owned is None:
                logger.info("controller ticker: another live process owns the ticker; "
                            "this process stays out of the loop (pump lock stays the guard)")
                return
            conn = model.connect()
            self._heartbeat(conn, "ticker-start",
                            {"pid": os.getpid(), "intervals": self.intervals,
                             "beat_s": self.tick_s})
            self._start_watchdog()
            self._adopt_workers(conn)
            self._schedule(conn)
        except Exception as exc:  # the loop MUST survive, the thread MAY die — loudly
            logger.exception("controller ticker: fatal: %s", exc)
            self._isolated_heartbeat("ticker-fatal", {"error": str(exc)[:200]})
        finally:
            self._stop.set()
            wd = self._watchdog_thread
            if wd is not None:
                wd.join(5.0)
            if conn is not None:
                self._heartbeat(conn, "ticker-stop", {"pid": os.getpid()})
                with contextlib.suppress(Exception):
                    conn.close()
            with contextlib.suppress(Exception):
                _release_ownership()

    def _start_watchdog(self) -> None:
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_run, name="controller-ticker-watchdog",
            daemon=True)
        self._watchdog_thread.start()

    def _watchdog_run(self) -> None:
        """Watchdog cadence on its own thread + connection: the pump tick can
        wedge in run_cycle and never return; this thread still ticks, still
        sees the aging 'pump' heartbeat and alerts. Cadence is monotonic.
        The thread wakes on the 1 Hz base beat (bounded slices), counting off
        the watchdog interval — one clock for the whole core, not a long
        silent sleep (doctrine 02.11)."""
        try:  # a connect failure must be LOUD: silent watchdog death is 24.10 in miniature
            conn = model.connect()
        except Exception as exc:
            self._isolated_heartbeat("watchdog-fatal", {"error": str(exc)[:200]})
            logger.error("controller ticker: watchdog thread cannot connect: %s", exc)
            return
        try:
            next_tick = self._mono() + self.intervals["watchdog"]
            while not self._stop.is_set():
                now = self._mono()
                if now >= next_tick:
                    self._guard("watchdog", conn, self.run_watchdog)
                    next_tick = max(next_tick, self._mono()) + self.intervals["watchdog"]
                # sleep to the NEXT BASE BEAT (1 Hz), never past the deadline
                self._stop.wait(min(self.tick_s, max(0.0, next_tick - self._mono())))
        finally:
            conn.close()

    def _schedule(self, conn) -> None:
        """The pump tick, on the MONOTONIC clock (audit 28.10: an NTP step
        must never skip or boost a tick; wall-clock time lives only in the DB
        ts columns). First drain half an interval after boot (an instant full
        drain storms workers into the gateway warm-up), then the interval
        table, re-anchored after any late tick (a slow drain never collapses
        the cadence into a busy loop).

        Base beat is 1 Hz (TICK_S, doctrine 02.11): the thread wakes every
        beat and counts off the interval deadlines — pump/watchdog are tick
        counters over the same clock, not independent long sleeps. An idle
        beat does zero SQL; only a due counter touches the DB."""
        next_pump = self._mono() + self.intervals["pump"] / 2
        next_followups = self._mono() + self.intervals["followups"]
        next_autonomy = self._mono() + self.intervals["autonomy_metrics"]
        # S2.6 (ТЗ thinking-enable): the decide scan. Wake-pulled like pump —
        # transitions ring the seam, so a decision moment lands on the NEXT
        # beat; the 300 s floor only bounds the scan, it never manufactures
        # a turn (empty queue + no material = zero lines = zero wake).
        next_decide = self._mono() + self.intervals["decide"]
        next_sensorium = self._mono() + self.intervals["sensorium"]
        wake_seen = wake.read_seq()
        while not self._stop.is_set():
            # Wake seam (go Вл 09.11): an external mutation (transition, new
            # follow-up, answered approval) rang the seq file — pull every due
            # counter to THIS beat. The 300 s is a policy, not latency. A tiny
            # file read, so the idle beat stays zero-SQL (doctrine 28.10).
            # The daily autonomy-metrics counter is NOT wake-pulled: a report
            # cadence is a cadence, not a due date.
            seq = wake.read_seq()
            if seq != wake_seen:
                wake_seen = seq
                now = self._mono()
                next_pump = min(next_pump, now)
                next_followups = min(next_followups, now)
                next_decide = min(next_decide, now)
            if self._mono() >= next_pump:
                self._owner_refresh(conn)
                self._guard("pump", conn, self.run_pump)
                next_pump = max(next_pump, self._mono()) + self.intervals["pump"]
            if self._mono() >= next_followups:
                self._guard("followups", conn, self.run_followups)
                next_followups = max(next_followups, self._mono()) + self.intervals["followups"]
            if self._mono() >= next_autonomy:
                # S0 (TЗ thinking-enable): the daily autonomy report is an EVENT
                # OF THIS EXISTING TICK — no new thread, no new timer.
                self._guard("autonomy-metrics", conn, self.run_autonomy_metrics)
                next_autonomy = (max(next_autonomy, self._mono())
                                 + self.intervals["autonomy_metrics"])
            if self._mono() >= next_decide:
                self._guard("decide", conn, self.run_decide)
                next_decide = (max(next_decide, self._mono())
                               + self.intervals["decide"])
            if self._mono() >= next_sensorium:
                self._guard("sensorium", conn, self.run_sensorium)
                next_sensorium = (max(next_sensorium, self._mono())
                                  + self.intervals["sensorium"])
            # sleep to the NEXT BASE BEAT (1 Hz), never past the deadline
            self._stop.wait(min(self.tick_s, max(0.0, min(next_pump, next_followups, next_autonomy, next_decide, next_sensorium) - self._mono())))

    def _guard(self, kind: str, conn, fn) -> None:
        """One tick: any exception becomes a heartbeat + a deduped tick-error
        alert, never a dead thread (a dead thread is the 24.10 silent-emitter
        incident, in-thread edition). A healthy tick clears the error ledger —
        recurrence after recovery is news again."""
        try:
            fn(conn)
        except Exception as exc:  # the loop MUST survive any tick
            self._tick_error(conn, kind, exc)
        else:
            try:
                alerts.clear_alert(conn, f"tick-error:{kind}")
            except sqlite3.Error:
                pass

    def _tick_error(self, conn, kind: str, exc: Exception) -> None:
        """Reporting NEVER raises: a second sqlite failure thrown out of this
        except-block is what actually killed the loop last time (audit 28.10).
        The main conn is rolled back first (the half-executed cycle is not a
        committed fact); the error heartbeat/alert go on a short-lived scratch
        connection, because the main writer is the suspect."""
        logger.warning("controller ticker: %s tick failed: %s", kind, exc)
        try:
            with contextlib.suppress(sqlite3.Error):
                conn.rollback()
            econn = _open_scratch_conn()
            if econn is None:
                return
            try:
                self._heartbeat(econn, f"tick-error:{kind}",
                                {"error": str(exc)[:200]})
                # The digest sees only the exception IDENTITY (module.class):
                # the same error with a different traceback tail must not be
                # a new alert, and repeats back off 1,2,4.. capped daily.
                err_id = f"{type(exc).__module__}.{type(exc).__name__}"
                line = alerts.maybe_alert(econn, f"tick-error:{kind}",
                                          "tick-error",
                                          backoff_s=TICK_ERROR_RE_ALERT_S,
                                          kind=kind, error=err_id)
                if line:
                    self._journal_and_deliver(econn, line)
            finally:
                with contextlib.suppress(Exception):
                    econn.close()
        except Exception:  # the fallback is the log line, not an exception
            logger.exception("controller ticker: %s tick-error reporting failed "
                             "(original failure above)", kind)

    def _isolated_heartbeat(self, kind: str, payload: dict) -> None:
        """Best-effort liveness row on a scratch conn (the main one may be the
        very thing that failed)."""
        conn = _open_scratch_conn()
        if conn is None:
            return
        try:
            self._heartbeat(conn, kind, payload)
        finally:
            with contextlib.suppress(Exception):
                conn.close()

    # -- pump tick -------------------------------------------------------------

    def run_pump(self, conn) -> None:
        self._reap_workers(conn)
        self._adopt_workers(conn)
        self._check_epochs(conn)
        lock_path = str(pump_lock.default_lock_path())
        lock = pump_lock.acquire(lock_path, conn=conn)
        if lock["status"] == "held":
            self._heartbeat(conn, "pump",
                            {"skipped": "lock held", "holder_pid": lock["holder_pid"]})
            return
        out: dict[str, list] = {}
        try:
            # Вечный хвостовой дежурный (Вл 27.12): инвариант «минимум одна
            # отложенная на ночь задача есть всегда» поддерживается кодом.
            from . import night_sentinel as _ns
            _ns.ensure_for_scopes(conn)
            for scope in self._open_scopes(conn):
                perm = model.get_permission(conn, scope)
                if not perm["enabled"]:
                    out[scope] = [{"stop": "permission off"}]
                    pump_lock.heartbeat(lock_path)
                    continue
                out[scope] = loop.run_cycle(
                    conn, scope=scope, max_steps=self.max_steps,
                    worker_fn=self._worker_fn(conn),
                    review_fn=self._review_fn(conn))
                pump_lock.heartbeat(lock_path)
            # donor ports live: durable effects/outbox dispatch (outbox_reply and
            # any future kinds) under the same pump lock — single-flight across
            # processes, bounded passes so a chatty deliverer can't wedge the tick.
            self._drain_live_ports(conn)
            self._heartbeat(conn, "pump",
                            {"scopes": {s: len(v) for s, v in out.items()}})
        finally:
            pump_lock.release(lock["handle"])
        # gate digest: human-facing lines only on gate SET change (state.db dedup)
        snap = alerts.render_gates_snapshot(conn)
        lines = alerts.gate_change_lines(conn, snap, self._prev_gates)
        self._prev_gates = snap
        self._write_gates_file(snap)
        for line in lines:
            self._journal_and_deliver(conn, line)

    def run_followups(self, conn) -> None:
        """Async follow-ups scan (plan item 3). S2 (TZ controller-wake-syscalls
        v1): due agent/session rows ride the AGENT channel — ctl_agent_event
        is the durable ledger, the operator-sink injection (gateway) turns it
        into a live internal notification; headless, rows stay pending.
        Legacy review/task rows (and the human-facing chat channel, when a
        deliver_fn is injected) keep the chat path — «тишина в чате, шум к
        человеку»: followups are machine noise, not human gates."""
        from . import agent_events, followups, live_ports
        agent_events.ensure_schema(conn)

        def _agent_deliver(msg: str) -> bool:
            ok = agent_events.enqueue(conn, kind=agent_events.FOLLOWUP_WAKE_KIND,
                                      payload={"text": msg})
            sink = self.agent_event_sink
            if sink is not None:
                try:
                    sink(msg)
                except Exception:
                    logger.warning("controller ticker: agent-event sink failed "
                                   "(the ledger is authoritative)")
            return ok
        deliver = live_ports.default_deliver(self.alert_target,
                                             deliver_fn=self.deliver_fn)
        fired = followups.scan(conn, deliver, now=self._now(), beat_s=self.tick_s,
                               agent_deliver=_agent_deliver)
        if fired:
            self._heartbeat(conn, "followups", {"fired": fired})

    def run_autonomy_metrics(self, conn) -> None:
        """S0 event (TЗ thinking-enable): the daily autonomy report, as an event
        of this existing tick (no new thread, no new timer).

        The script is the throat (scripts/autonomy_metrics.py): read-only SQL,
        zero writes; its --deliver flag delivers through the stock outbox port
        (idempotent by msg_id, durable receipt) and drains in-process. Without
        a configured controller.alert_target the delivery degrades to
        stdout/journal — honest, not silent. A subprocess failure raises and
        _guard turns it into the usual deduped tick-error alert: the meter must
        not die quietly (cautionary §5: 'есть, но не работает' must be visible)."""
        script = Path(__file__).resolve().parents[1] / "scripts" / "autonomy_metrics.py"
        if not script.is_file():
            raise OSError(f"autonomy-metrics script missing: {script}")
        from hermes_constants import get_hermes_home
        db = get_hermes_home() / "state.db"
        repo_root = str(Path(__file__).resolve().parents[1])
        env = dict(os.environ)
        env["PYTHONPATH"] = repo_root + (os.pathsep + env["PYTHONPATH"]
                                         if env.get("PYTHONPATH") else "")
        proc = subprocess.run(
            [sys.executable, str(script), "--db", str(db), "--markdown", "--deliver"],
            capture_output=True, text=True, timeout=120, check=False, env=env,
            cwd=repo_root)
        if proc.returncode != 0:
            raise RuntimeError(
                f"autonomy-metrics exit {proc.returncode}: "
                f"{(proc.stderr or proc.stdout or '').strip()[-200:]}")
        self._heartbeat(conn, "autonomy-metrics", {})

    def _drain_live_ports(self, conn) -> int:
        """Donor ports live (stage tail): dispatch durable effects/outbox rows.

        Delivery rides the ticker's own chat channel — ``deliver_fn`` when the
        gateway injected one, else the shared alerts.deliver path to
        ``alert_target``. Never raises into run_pump: a broken chat transport
        must leave effects queued with backoff, not kill the tick."""
        try:
            from . import live_ports
            deliver = live_ports.default_deliver(self.alert_target,
                                                 deliver_fn=self.deliver_fn)
            return live_ports.drain_pending(conn, deliver)
        except Exception:
            logger.exception("controller ticker: live-ports drain failed "
                             "(effects stay queued for the next tick)")
            return 0

    def _open_scopes(self, conn) -> list[str]:
        return [r["workdir"] for r in conn.execute(
            "SELECT DISTINCT workdir FROM ctl_task"
            " WHERE state IN ('ready','running')").fetchall()]

    def run_sensorium(self, conn) -> None:
        """Sensorium-lite tick: LLM-free dimensions + breach rule; the breach
        list is the consumer (heartbeat carries the numbers, a warning names
        the breached dimension). No alert template: breach is observability,
        not a wake-turn."""
        from controller import sensorium
        metrics = sensorium.compute(conn)
        self._heartbeat(conn, "sensorium", metrics)
        if metrics["breach"]:
            logger.warning("sensorium breach: %s (metrics=%s)",
                           metrics["breach"], metrics)

    def run_decide(self, conn) -> None:
        """S2.6 (ТЗ thinking-enable) → S2 (TZ controller-wake-syscalls v1):
        the digest rides the AGENT channel — ``ctl_agent_event`` is the
        durable ledger; the operator-sink injection (gateway), when
        present, turns it into a live internal notification; headless,
        the row stays pending and drains on the next sink pass. Never
        the user's chat: DECIDE is machine material — «тишина в чате,
        шум к человеку» is reserved for human-gates and run failures."""
        from . import agent_events
        agent_events.ensure_schema(conn)

        def _agent_deliver(msg: str) -> bool:
            ok = agent_events.enqueue(conn, kind=agent_events.DECIDE_EVENT_KIND,
                                      payload={"text": msg})
            sink = self.agent_event_sink
            if sink is not None:
                try:
                    sink(msg)
                except Exception:
                    logger.warning("controller ticker: agent-event sink failed "
                                   "(the ledger is authoritative)")
            return ok
        decide.decide_tick(conn, agent_deliver=_agent_deliver, now=self._now())

    def _worker_cfg(self) -> tuple:
        """Fresh config read per drain (the periodic tick did the same); a failed
        load degrades to default routing, never a crash."""
        try:
            from hermes_cli.config import load_config_readonly
            cfg = load_config_readonly() or {}
        except (ImportError, OSError):
            cfg = {}
        ctl = cfg.get("controller", {}) or {}
        return (ctl.get("worker_model") or self.worker_model,
                ctl.get("worker_provider") or self.worker_provider,
                self._worker_budget_s(ctl))

    def _worker_budget_s(self, ctl: dict) -> float | None:
        """S1.4 (TЗ thinking-enable): the autonomous period is bounded — a default
        wall budget for autonomous worker steps (no contract today limits it).
        Unset key -> built-in default 3600s; an explicit 0/None -> legacy
        unbounded (opt-out)."""
        v = ctl.get("worker_budget_default_s")
        if v is None:
            return 3600.0
        try:
            v = float(v)
        except (TypeError, ValueError):
            return 3600.0
        return None if v <= 0 else v

    def _worker_fn(self, conn):
        from controller.workers import make_worker
        lock_path = str(pump_lock.default_lock_path())
        model_id, provider, budget_s = self._worker_cfg()
        return make_worker(
            conn,
            timeout_s=budget_s,
            model_id=model_id, provider=provider,
            on_poll=lambda: pump_lock.heartbeat(lock_path))

    def _review_fn(self, conn):
        from controller.workers import make_review
        judge_cfg = None
        try:
            from hermes_cli.config import load_config_readonly
            cfg = load_config_readonly() or {}
            judge_cfg = (cfg.get("plugins", {}).get("entries", {})
                         .get("supervisor", {}).get("settings", {}).get("judge"))
        except (ImportError, OSError):
            pass
        return make_review(conn, judge_cfg=judge_cfg)

    def _write_gates_file(self, snap: dict) -> None:
        """Keep ~/.hermes/run/pump-gates.json fresh — the external contract the
        residual periodic tick and gate tooling read during the parallel soak.
        Written to a tmp file and os.replace-d: a kill mid-write must never
        hand the reader half a JSON document (audit 28.10)."""
        if not self.gates_path:
            return
        payload = {"digest": alerts._digest(
            json.dumps(snap, sort_keys=True, ensure_ascii=False)),
            "ts": self._now(), "gates": snap}
        try:  # agentstrip overlay (11.29): machine status line into the fleet
            from agentstrip_bridge import strip_line  # contract, never a crash
            if (line := strip_line()):
                payload["strip"] = line
                if self._now() - getattr(self, "_strip_log_ts", 0.0) > 300:
                    logger.info("agentstrip | %s", line)
                    self._strip_log_ts = self._now()
        except Exception:
            pass
        data = json.dumps(payload, ensure_ascii=False)
        tmp = self.gates_path + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.gates_path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.gates_path)
        except OSError as exc:
            logger.debug("controller ticker: gates snapshot write failed: %s", exc)
            with contextlib.suppress(OSError):
                os.unlink(tmp)


    # -- epoch re-check (per tick) ----------------------------------------------

    def _check_epochs(self, conn) -> None:
        """Re-read the autonomy permission for every scope each tick (a fresh
        epoch must cut the drain, and a grant/epoch change is a state change
        worth a journal line — not a chat line: the operator made it)."""
        cur: dict[str, tuple] = {}
        for r in conn.execute("SELECT scope, enabled, execution_epoch"
                              " FROM ctl_autonomy_permission").fetchall():
            cur[r["scope"]] = (bool(r["enabled"]), r["execution_epoch"])
        for scope, val in cur.items():
            if self._epochs.get(scope) != val:
                model.emit(conn, kind="ticker-permission-change",
                           origin="controller.ticker",
                           payload={"scope": scope, "now": val,
                                    "prev": self._epochs.get(scope)})
                self._epochs[scope] = val
        for scope in list(self._epochs):
            if scope not in cur:
                del self._epochs[scope]

    # -- watchdog (the deleted ticker's rules, deterministic) ----------------------

    def run_watchdog(self, conn) -> None:
        # 0) retention (audit 28.10: an insert-only heartbeat table is a leak):
        #    drop rows older than a week; the owner row is the CAS token, it
        #    never gets pruned.
        conn.execute("DELETE FROM ctl_ticker_heartbeat WHERE ts < ?"
                     " AND kind != 'owner'", (time.time() - HEARTBEAT_RETENTION_S,))
        conn.commit()
        # 1) pump staleness (watchdog rule 2): no 'pump' heartbeat within the
        #    freshness window => the tick went quiet. The watchdog runs on its
        #    own thread, so a drain wedged inside run_cycle (which never reaches
        #    _schedule again) is still caught here by heartbeat age.
        last = conn.execute("SELECT MAX(ts) m FROM ctl_ticker_heartbeat"
                            " WHERE kind='pump'").fetchone()["m"]
        if last is not None:
            age = self._now() - last
            if age > PUMP_STALE_S:
                line = alerts.maybe_alert(conn, "pump-stale", "pump-stale",
                                          age_min=int(age // 60))
                if line:
                    self._journal_and_deliver(conn, line)
        # 2) machine-park repair (watchdog rules 3+4b): a needs_human task
        #    parked on a 'verify:' basis that is NOT a revise question is
        #    machine-owned; all steps done + passing reviews => requeue.
        cands = self._machine_park_candidates(conn)
        live_keys = set()
        for c in cands:
            live_keys.add(f"machine-park:{c['task_id']}")
            if c["parked_for"] <= MACHINE_PARK_S:
                continue
            if not self._repair_eligible(conn, c["task_id"]):
                continue
            repaired = self._attempt_requeue(conn, c)
            if repaired:
                continue
            line = alerts.maybe_alert(conn, f"machine-park:{c['task_id']}",
                                      "machine-park", task_id=c["task_id"],
                                      basis=(c["basis"] or "")[:80])
            if line:
                self._journal_and_deliver(conn, line)
        # a cleared condition forgets its digest so the next park re-alerts
        for key in list(self._known_alert_keys(conn, "machine-park:")):
            if key not in live_keys:
                alerts.clear_alert(conn, key)
        # 3) resume-interrupted repair (go Вл 13.11): a task parked by
        #    'worker interrupted (resume pending)' has NO auto-resume anywhere
        #    else — paused->ready is legal in the graph but unowned. The worker
        #    cannot die silently (reap/adoption above), so a paused task past
        #    the grace with no open run is exactly 'activated but never
        #    reported': re-arm its step and requeue. (ready with no
        #    dispatchable step would be the 22.10 false gate — the step re-arm
        #    runs FIRST and a task without one is left alone + alerted.)
        repaired_ids, stuck_ids = [], []
        for c in self._interrupted_resume_candidates(conn):
            key = f"resume-interrupted:{c['task_id']}"
            if self._attempt_resume(conn, c):
                repaired_ids.append(c["task_id"])
                alerts.clear_alert(conn, key)  # recurrence after recovery is news again
                continue
            stuck_ids.append(c["task_id"])
            line = alerts.maybe_alert(conn, key, "resume-interrupted",
                                      task_id=c["task_id"],
                                      parked_min=int(c["parked_for"] // 60))
            if line:
                self._journal_and_deliver(conn, line)
        self._heartbeat(conn, "watchdog",
                        {"machine_park": [c["task_id"] for c in cands],
                         "resume_repaired": repaired_ids,
                         "resume_stuck": stuck_ids})

    def _machine_park_candidates(self, conn) -> list[dict]:
        out = []
        for t in conn.execute("SELECT task_id, workdir FROM ctl_task"
                              " WHERE state='needs_human'").fetchall():
            row = conn.execute(
                "SELECT basis, ts FROM ctl_state_transition"
                " WHERE task_id=? AND to_state='needs_human'"
                " ORDER BY ts DESC LIMIT 1", (t["task_id"],)).fetchone()
            if row is None:
                continue
            basis = row["basis"] or ""
            if not basis.startswith("verify:"):
                continue  # human gate (b): a question, not a stuck mechanism
            if basis.startswith("verify: review verdict revise"):
                continue  # human gate (c): a real question to the gate owner
            out.append({"task_id": t["task_id"], "workdir": t["workdir"],
                        "basis": basis, "parked_for": self._now() - row["ts"]})
        return out

    @staticmethod
    def _repair_eligible(conn, task_id: str) -> bool:
        """Watchdog rule 4b's criteria, verbatim: all steps done AND the latest
        review on every reviewed step is pass."""
        undone = conn.execute(
            "SELECT COUNT(*) c FROM ctl_step WHERE task_id=? AND status!='done'",
            (task_id,)).fetchone()["c"]
        if undone:
            return False
        rows = conn.execute(
            "SELECT r.verdict FROM ctl_review r"
            " WHERE r.step_id IN (SELECT step_id FROM ctl_step WHERE task_id=?) "
            "AND r.created_at=(SELECT MAX(r2.created_at) FROM ctl_review r2"
            "                  WHERE r2.step_id=r.step_id)", (task_id,)).fetchall()
        return bool(rows) and all(r["verdict"] == "pass" for r in rows)

    def _interrupted_resume_candidates(self, conn) -> list[dict]:
        """Paused tasks whose LAST pause was the worker-interruption park.
        'out-of-band preempt', budget and human pauses stay paused: only
        loop.py's 'worker interrupted (resume pending)' class is mechanically
        resumable. An open run means somebody may still be alive on it —
        liveness (not age) is the guard; the reap pass converts dead tracked
        workers to interrupted, reconcile covers restarts."""
        out = []
        for t in conn.execute("SELECT task_id, workdir FROM ctl_task"
                              " WHERE state='paused'").fetchall():
            row = conn.execute(
                "SELECT basis, ts FROM ctl_state_transition"
                " WHERE task_id=? AND to_state='paused'"
                " ORDER BY ts DESC LIMIT 1", (t["task_id"],)).fetchone()
            if row is None:
                continue
            if not (row["basis"] or "").startswith(INTERRUPT_BASIS):
                continue
            if Q.has_open_run(conn, t["task_id"]):
                continue
            parked_for = self._now() - row["ts"]
            if parked_for < RESUME_GRACE_S:
                continue
            out.append({"task_id": t["task_id"], "workdir": t["workdir"],
                        "parked_for": parked_for})
        return out

    def _attempt_resume(self, conn, cand: dict) -> bool:
        """Re-arm the parked step(s) FIRST, then requeue — the 22.10 false-gate
        lesson: a ready task without a dispatchable step pumps into a bogus
        needs_human gate. A mandate change (stale_reason) parks the task on its
        merits: resume must not silently continue an old mandate under a new
        policy (same revalidation the needs_human/failed->ready guards apply)."""
        tid = cand["task_id"]
        from . import mandate
        reason = mandate.stale_reason(conn, tid)
        if reason:
            model.emit(conn, kind="ticker-resume-skipped",
                       origin="controller.ticker", task_id=tid,
                       payload={"reason": f"mandate: {reason}"[:300]})
            return False
        parked = conn.execute("SELECT step_id FROM ctl_step WHERE task_id=?"
                              " AND status='paused'", (tid,)).fetchall()
        for s in parked:
            model.resume_step(conn, s["step_id"])  # paused -> pending (CAS)
        if Q.next_step(conn, tid) is None:
            # nothing dispatchable even after re-arm: not ours to invent work
            return False
        try:
            perm = model.get_permission(conn, cand["workdir"])
            transitions.transition(
                conn, tid, "ready",
                basis="ticker-resume: worker interrupted, step re-armed, no open run",
                expected_epoch=perm["execution_epoch"])
            model.emit(conn, kind="ticker-resume", origin="controller.ticker",
                       task_id=tid, payload={"parked_for": cand["parked_for"]})
            logger.info("controller ticker: resumed %s (worker interrupted)", tid)
            return True
        except (ValueError, LookupError) as exc:
            model.emit(conn, kind="ticker-resume-failed",
                       origin="controller.ticker", task_id=tid,
                       payload={"error": str(exc)})
            return False

    def _attempt_requeue(self, conn, cand: dict) -> bool:
        try:
            perm = model.get_permission(conn, cand["workdir"])
            transitions.transition(
                conn, cand["task_id"], "ready",
                basis="ticker-repair: machine park, criteria met",
                expected_epoch=perm["execution_epoch"])
            model.emit(conn, kind="ticker-repair", origin="controller.ticker",
                       task_id=cand["task_id"],
                       payload={"basis": cand["basis"]})
            logger.info("controller ticker: requeued %s (machine park)",
                        cand["task_id"])
            return True
        except (ValueError, LookupError) as exc:
            model.emit(conn, kind="ticker-repair-failed",
                       origin="controller.ticker", task_id=cand["task_id"],
                       payload={"error": str(exc)})
            return False

    @staticmethod
    def _known_alert_keys(conn, prefix: str) -> list[str]:
        rows = conn.execute("SELECT alert_key FROM ctl_alert_state").fetchall()
        return [r["alert_key"] for r in rows if r["alert_key"].startswith(prefix)]

    # -- worker pgid registry ------------------------------------------------------

    def _adopt_workers(self, conn) -> None:
        """Register open runs that carry a recorded worker (spawn-time
        record_run_process) — including survivors of a gateway restart, which
        is the adoption path: the new thread learns of them from state.db and
        reconciles them on death."""
        rows = conn.execute(
            "SELECT run_id, worker_pid, worker_pgid, task_id, run_status"
            " FROM ctl_run WHERE worker_pid IS NOT NULL"
            " AND run_status IN ('starting','running','interrupt_requested','unknown')"
        ).fetchall()
        for r in rows:
            if r["run_id"] in self._registry:
                continue
            self._registry[r["run_id"]] = {
                "pid": r["worker_pid"], "pgid": r["worker_pgid"],
                "task_id": r["task_id"], "adopted": True}
            model.emit(conn, kind="worker-adopted", origin="controller.ticker",
                       task_id=r["task_id"],
                       payload={"run_id": r["run_id"], "pid": r["worker_pid"]},
                       idempotency_key=f"adopt:{r['run_id']}:{r['worker_pid']}")

    def _reap_workers(self, conn) -> None:
        """Dead tracked worker -> run 'interrupted', step claim released,
        registry entry dropped. A live worker stays registered; the in-thread
        drain reaps its own children through worker_fn (communicate), this
        path covers adopted survivors only."""
        for run_id in list(self._registry):
            info = self._registry[run_id]
            if pump_lock._pid_liveness(info["pid"]) != "dead":
                continue
            row = conn.execute("SELECT run_status, step_id, task_id FROM ctl_run"
                               " WHERE run_id=?", (run_id,)).fetchone()
            if row is not None and row["run_status"] in Q.OPEN_RUN_STATUSES:
                model.set_run_status(conn, run_id, "interrupted")
                if row["step_id"]:
                    step = model.get_step(conn, row["step_id"])
                    if step is not None and step["status"] == "in_progress":
                        model.unstick_step(conn, row["step_id"])
                model.emit(conn, kind="worker-reaped", origin="controller.ticker",
                           task_id=row["task_id"],
                           payload={"run_id": run_id, "pid": info["pid"]})
            del self._registry[run_id]

    def registry(self) -> dict:
        """Thread-state view (acceptance: pgid registry in thread state)."""
        return {k: dict(v) for k, v in self._registry.items()}

    # -- delivery / journaling ------------------------------------------------------

    def _journal_and_deliver(self, conn, line: str) -> None:
        model.emit(conn, kind="alert", origin="controller.ticker",
                   payload={"line": line})
        if self.deliver_fn is not None:
            ok = self.deliver_fn(line)
        else:
            ok = alerts.deliver(line, self.alert_target)
        if not ok:
            logger.info("controller ticker: alert recorded in state.db, "
                        "chat delivery absent (no target or hermes send failed)")

    def _heartbeat(self, conn, kind: str, payload: dict) -> None:
        """Liveness row against the WAL write-lock: a bounded busy window, a
        bounded retry count — then the write is SKIPPED (the tick is alive,
        the row is courtesy), never raised (audit 28.10: 'locked' inside the
        error path was the second exception that killed the loop)."""
        row = (time.time(), kind, json.dumps(payload, ensure_ascii=False))
        last_exc: sqlite3.Error | None = None
        for attempt in range(HB_RETRIES):
            try:
                conn.execute(
                    f"PRAGMA busy_timeout={HB_BUSY_TIMEOUT_MS * (attempt + 1)}")
                conn.execute(
                    "INSERT INTO ctl_ticker_heartbeat(ts, kind, payload)"
                    " VALUES (?,?,?)", row)
                conn.commit()
                return
            except sqlite3.Error as exc:
                with contextlib.suppress(sqlite3.Error):
                    conn.rollback()
                last_exc = exc
        logger.debug("controller ticker: heartbeat %s skipped (write lock): %s",
                     kind, last_exc)

    def _owner_refresh(self, conn) -> None:
        """Ownership tick-proof: advance the owner row every pump tick — a
        ticker that stops advancing it becomes claimable by the next
        start_default (2× interval later, or immediately if its pid is gone)."""
        if self._owner_payload is None:
            return
        ts = time.time()
        payload = _owner_payload_str(os.getpid(), self.boot_token, ts)
        try:
            cur = conn.execute(
                "UPDATE ctl_ticker_heartbeat SET ts=?, payload=?"
                " WHERE kind='owner' AND payload=?",
                (ts, payload, self._owner_payload))
            conn.commit()
            if cur.rowcount == 1:
                self._owner_payload = payload
            else:
                logger.warning("controller ticker: owner row is no longer ours"
                               " (taken over?) — pump-lock still guards")
        except sqlite3.Error as exc:
            with contextlib.suppress(sqlite3.Error):
                conn.rollback()
            logger.debug("controller ticker: owner refresh skipped: %s", exc)


# ---- process-wide singleton -----------------------------------------------------

_default: Ticker | None = None
_default_lock = threading.Lock()
_atexit_registered = False

RECLAIM_WATCHDOG_S = 60.0   # self-heal cadence (claims-v1 П3б): a dead/stale
                            # owner-row holder is taken over within a minute,
                            # not "until the next gateway restart"
_RECLAIM_STOP = threading.Event()
# Every watch thread ever spawned by THIS module generation (an importlib.reload
# resets the list; older generations' watches are joined by their own teardowns).
_reclaim_threads: list[threading.Thread] = []


def _load_controller_cfg() -> dict:
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
    except (ImportError, OSError):
        cfg = {}
    return cfg.get("controller", {}) or {}


def _claim_and_start() -> Ticker | None:
    """Shared take-over path (called with ``_default_lock`` held, no live
    ``_default``): flock + DB owner-row claim + thread spawn. Returns None
    when a live process owns the loop or state.db is unreadable."""
    global _default, _atexit_registered
    ctl = _load_controller_cfg()
    t = Ticker(
        alert_target=str(ctl.get("alert_target") or ""),
        worker_model=ctl.get("worker_model"),
        worker_provider=ctl.get("worker_provider"),
        gates_path=str(_gates_file_path()),
    )
    if _acquire_ownership() is None:
        logger.info("controller ticker: another live gateway owns the loop; "
                    "not starting a second one")
        return None
    conn = _open_scratch_conn()
    if conn is None:
        logger.warning("controller ticker: state.db unreadable; not starting")
        _release_ownership()
        return None
    try:
        payload = _claim_owner(conn, t.boot_token, 2 * t.intervals["pump"])
    finally:
        conn.close()
    if payload is None:
        logger.info("controller ticker: the owner row is alive; "
                    "not starting a second loop")
        _release_ownership()
        return None
    t._owner_payload = payload
    _default = t
    if not _atexit_registered:
        atexit.register(stop_default)
        _atexit_registered = True
    t.start()
    return t


def start_default() -> Ticker | None:
    """Start the gateway-internal ticker (called from the plugin's register()).
    Returns the running Ticker, or None when this process must not run it.
    Two gates: the process flock (kernel singleton) AND the DB owner row —
    the latter survives module reload/fork/Windows, where flock does not
    (audit 28.10 §4); start proceeds only when the owner is dead or its ts
    is older than 2x the pump interval, via one CAS take-over.

    Either outcome (owned or not) arms the reclaim watchdog: from now on a
    dead/stale holder loses the row to this process within RECLAIM_WATCHDOG_S,
    without waiting for a gateway restart (controller-claims-v1 П3б)."""
    global _default
    with _default_lock:
        if _default is not None and _default.alive():
            return _default
        _default = None  # dead husk: drop it so reclaim owns the state machine
        t = _claim_and_start()
    _ensure_reclaim_watchdog()
    return t


def stop_default(timeout_s: float = 10.0) -> None:
    with _default_lock:
        if _default is not None:
            _default.stop(timeout_s)


# -- reclaim watch (П3б): runtime ownership self-heal ----------------------------

def _ensure_reclaim_watchdog() -> None:
    """One daemon per process, started lazily on the first start_default call
    (successful or not): it survives ticker-thread death inside this process,
    which is exactly the incident shape — the loop went quiet while the
    gateway stayed up."""
    with _default_lock:
        if any(t.is_alive() for t in _reclaim_threads):
            return
        _RECLAIM_STOP.clear()
        th = threading.Thread(
            target=_reclaim_run, name="controller-ticker-reclaim", daemon=True)
        _reclaim_threads.append(th)
        th.start()


def _stop_reclaim_watchdog() -> None:
    """Test/teardown hook; production keeps the watch for the process lifetime.
    Joins tracked watches so a stopped generation cannot leak into the next
    test as a half-dead 60-s waiter."""
    _RECLAIM_STOP.set()
    for t in _reclaim_threads:
        t.join(2.0)
    _reclaim_threads.clear()


def _reclaim_once() -> bool:
    """One self-heal attempt under the module lock: no live local ticker AND a
    claimable ownership state (flock free + owner row dead/stale) => spawn.
    True when THIS call spawned the new ticker."""
    global _default
    took = False
    with _default_lock:
        cur = _default
        if cur is not None:
            if cur.alive():
                return False
            cur.stop(1.0)
            _default = None
        if _claim_and_start() is not None:
            took = True
    if took:
        logger.warning("controller ticker: reclaimed ticker ownership "
                       "(previous holder died or its row went stale)")
        _announce_reclaim()
    return took


def _announce_reclaim() -> None:
    """Durable journal event + deduped chat line; failure here never propagates."""
    try:
        econn = _open_scratch_conn()
        if econn is None:
            return
        try:
            model.emit(econn, kind="ticker-reclaimed",
                       origin="controller.ticker",
                       payload={"pid": os.getpid()})
            line = alerts.maybe_alert(econn, f"ticker-reclaim:{os.getpid()}",
                                      "ticker-reclaim", pid=os.getpid())
            if line:
                target = str(_load_controller_cfg().get("alert_target") or "")
                alerts.deliver(line, target)
        finally:
            with contextlib.suppress(Exception):
                econn.close()
    except Exception:
        logger.debug("controller ticker: reclaim announce failed", exc_info=True)


def _reclaim_run() -> None:
    while not _RECLAIM_STOP.wait(RECLAIM_WATCHDOG_S):
        try:
            _reclaim_once()
        except Exception:  # the watch MUST survive any single attempt
            logger.exception("controller ticker: reclaim watch iteration failed")
