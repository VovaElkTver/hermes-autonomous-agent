"""tasks_kernel stalled-task watchdog (task 7): deterministic stall detector.

The queue continues only on events (owner ack, emit). Lost events — a delivery
failure that leaves a task in running, a wait_event that never fires, a
process restart mid-flight, an exception in a fail-open handler — park a task
forever with no signal (journal/20261106-task-kernel-v0.md gate 3 admits the
first path; skip() never matched a RUNNING head). This module is the detector:
a pure function of (clock, db) that flags heads without progress as
``stalled`` and notifies the owner once per threshold with a doubling backoff.

Invariants:
- No LLM, no task work: state transitions + owner notification only.
- Default OFF: the only entry point is the hermes_events handler gated by
  ``tasks_kernel.watchdog.enabled`` (default false); the flag-off path never
  reaches this module.
- Boot-scan (task 7b): at process start every RUNNING row becomes STALLED —
  the process that ran it is gone, so the row can never progress again;
  NULL-progress rows are included (``scan()``'s ``last_progress_at < cut``
  never matches NULL: a crash between INSERT and the progress write would
  otherwise stay invisible forever).
- Watchdog writes never touch ``last_progress_at`` (a self-referential reset
  would hide the very stall it reports).
- Held chats (tk_hold) are explicit parks: never flagged.
- ready is never flagged: a queued task is not stalled by itself — the head
  blocks it, and the head is what gets flagged.
- Revival is owner-driven only: skip (requeue), emit (event match), cancel.
  Owner ack does NOT close a stalled head — ack closes delivered work
  (wait_human); a stalled head was never delivered.

TODO(phase 2, after acceptance): auto-retry of idempotent tasks — the natural
place is the hermes_events handler between scan() and notification:
redeliver tasks whose meta marks them idempotent. Until then no auto-retry
exists by design.
Per-task-type stall threshold overrides (builds, training, long delegates
exceed the flat 1800 s by design — table in
journal/20261219-task7b-bootscan-notes.md) are phase-2 too.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from typing import Callable

log = logging.getLogger(__name__)

# Thresholds (hermes_cli.config_defaults carries the same defaults): running is
# a delivery subprocess (<=60s timeout) + park — 30min is a 30x margin for a
# slow transport; longer means a lost event or a dead process. wait_human waits
# on owner/event and is normal for days; beyond 24h it is worth surfacing.
DEFAULT_T_RUN = 1800.0
DEFAULT_T_WAIT = 86400.0
DEFAULT_NOTIFY_CAP = 10
DEFAULT_RETRY_S = 300.0          # storm guard / delivery failure: retry next scan
_MAX_BACKOFF_S = 2_592_000.0     # 30d: escalation converges, never runs away


def _connect(db_path: str | None) -> sqlite3.Connection:
    from tasks_kernel import _db_path, init_schema  # late import: facade seam
    conn = sqlite3.connect(db_path or _db_path(), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    init_schema(conn)
    return conn


def _note_meta(note: str | None) -> dict:
    try:
        m = json.loads(note) if note else {}
    except ValueError:
        return {}
    return m if isinstance(m, dict) else {}


def _human_age(seconds: float) -> str:
    s = max(0.0, float(seconds))
    if s < 3600:
        return f"{s / 60:.0f} мин"
    if s < 86400:
        return f"{s / 3600:.1f} ч"
    return f"{s / 86400:.1f} д"


def stalled_line(task: dict, age_s: float) -> str:
    """Owner-facing notice: [задача] marker (reply-ack uniformity) + service
    tail (admission drops its own echo — no storm through the bridge)."""
    from gateway.service_echo_guard import mark_service_notice
    from gateway.task_bridge import LINE_MARKER
    age = _human_age(age_s)
    line = (f"{LINE_MARKER} [stalled {age}] {task['title']}: нет прогресса "
            f"(состояние до стопора: {task.get('_prev_state', '?')}). "
            f"Реактивация — событие владельца: skip / emit / cancel")
    return mark_service_notice(line, "task-stalled")


def _default_notify(task: dict, line: str) -> bool:
    from tasks_kernel import deliver_fn  # late import: seam re-read per call
    task["_line"] = line  # deliver_default reads the line off the task dict
    return bool(deliver_fn(task))


def scan(now: float, *, db_path: str | None = None,
         t_run: float = DEFAULT_T_RUN, t_wait: float = DEFAULT_T_WAIT,
         notify_cap: int = DEFAULT_NOTIFY_CAP, retry_s: float = DEFAULT_RETRY_S,
         notify: Callable[[dict, str], bool] | None = None) -> dict:
    """One deterministic watchdog pass; returns metrics {stalled, notified, ...}.

    ``now`` is injectable (event-fire ts; tests use a fake clock — no sleep, no
    internal wall-clock read). ``notify(task, line) -> bool`` is the owner
    notification seam (default: the kernel deliver_fn with the task-stalled
    service marker). Never touches last_progress_at.
    """
    from tasks_kernel import RUNNING, STALLED, WAIT_HUMAN

    notify = notify or _default_notify
    conn = _connect(db_path)
    stalled: list[str] = []
    notified: list[str] = []
    try:
        cands: list[sqlite3.Row] = []
        # stalled rows are re-notify candidates (backoff), never re-transitioned
        for state, cut in ((RUNNING, now - t_run), (WAIT_HUMAN, now - t_wait),
                           (STALLED, float("inf"))):
            cands.extend(conn.execute(
                "SELECT * FROM tk_task WHERE state=? AND last_progress_at<?"
                " AND chat_id NOT IN (SELECT chat_id FROM tk_hold) ORDER BY seq",
                (state, cut)).fetchall())
        cands.sort(key=lambda r: r["last_progress_at"])  # oldest first: the cap notifies the most stalled
        oldest = 0.0
        for row in cands:
            task = dict(row)
            task["_prev_state"] = row["state"]
            idle = now - row["last_progress_at"]
            oldest = max(oldest, idle)
            meta = _note_meta(row["note"])
            wd = dict(meta.get("watchdog") or {})
            if row["state"] != STALLED:
                threshold = t_run if row["state"] == RUNNING else t_wait
                wd = {"stalled_at": now, "threshold": threshold,
                      "notify_count": 0, "next_notify_at": now}
                meta["watchdog"] = wd
                conn.execute("UPDATE tk_task SET state=?, updated_at=?, note=? WHERE task_id=?",
                             (STALLED, now, json.dumps(meta, ensure_ascii=False), row["task_id"]))
                stalled.append(row["task_id"])
                log.info("watchdog: task #%s %r stalled (idle %s, was %s)",
                         row["seq"], row["title"], _human_age(idle), row["state"])
            if now >= wd.get("next_notify_at", float("inf")):
                if len(notified) >= notify_cap:
                    wd["next_notify_at"] = now + retry_s  # storm guard: next scan
                else:
                    ok = notify(task, stalled_line(task, idle))
                    n = int(wd.get("notify_count", 0)) + 1
                    wd["notify_count"] = n
                    wd["next_notify_at"] = (
                        now + min(wd.get("threshold", t_run) * 2 ** min(n - 1, 20),
                                  _MAX_BACKOFF_S) if ok else now + retry_s)
                    if ok:
                        notified.append(row["task_id"])
                        log.info("watchdog: owner notified about task #%s (notice #%d)",
                                 row["seq"], n)
                meta["watchdog"] = wd
                conn.execute("UPDATE tk_task SET updated_at=?, note=? WHERE task_id=?",
                             (now, json.dumps(meta, ensure_ascii=False), row["task_id"]))
        conn.commit()
    finally:
        conn.close()
    return {"stalled": stalled, "notified": notified, "scanned": len(cands),
            "oldest_idle_s": oldest, "now": now}


def boot_scan(now: float | None = None, *, db_path: str | None = None) -> dict:
    """Restart reconciliation (task 7b): flag every RUNNING row STALLED at
    startup, before the ticker's first periodic scan. Returns metrics
    {stalled, now}. Same invariants as scan(): held chats are explicit parks
    (excluded), ``last_progress_at`` never touched, no notification here —
    ``next_notify_at = now`` lets the first periodic scan notify the owner."""
    from tasks_kernel import RUNNING, STALLED

    now = time.time() if now is None else now
    conn = _connect(db_path)
    stalled: list[str] = []
    try:
        rows = conn.execute(
            "SELECT * FROM tk_task WHERE state=?"
            " AND chat_id NOT IN (SELECT chat_id FROM tk_hold) ORDER BY seq",
            (RUNNING,)).fetchall()
        for row in rows:
            meta = _note_meta(row["note"])
            meta["watchdog"] = {"stalled_at": now, "threshold": DEFAULT_T_RUN,
                                "notify_count": 0, "next_notify_at": now}
            conn.execute("UPDATE tk_task SET state=?, updated_at=?, note=? WHERE task_id=?",
                         (STALLED, now, json.dumps(meta, ensure_ascii=False), row["task_id"]))
            stalled.append(row["task_id"])
            log.info("boot-scan: task #%s %r stalled on restart (was running)",
                     row["seq"], row["title"])
        conn.commit()
    finally:
        conn.close()
    return {"stalled": stalled, "now": now}


def report(db_path: str | None = None, now: float | None = None) -> list[dict]:
    """Read-only observability: every open task with idle age and last event.

    Used by scripts/task_stalled.py; never transitions anything.
    """
    from tasks_kernel import _OPEN_STATES  # late import: facade seam
    now = time.time() if now is None else now
    conn = _connect(db_path)
    try:
        held = {r["chat_id"] for r in conn.execute("SELECT chat_id FROM tk_hold")}
        rows = conn.execute(
            "SELECT task_id, chat_id, seq, title, state, wait_event,"
            " last_progress_at, updated_at FROM tk_task"
            f" WHERE state IN ({','.join('?' * len(_OPEN_STATES))})"
            " ORDER BY last_progress_at", _OPEN_STATES).fetchall()
        return [{"task_id": r["task_id"], "chat_id": r["chat_id"], "seq": r["seq"],
                 "title": r["title"], "state": r["state"], "wait_event": r["wait_event"],
                 "idle_s": round(now - (r["last_progress_at"] or r["updated_at"]), 1),
                 "last_event": r["updated_at"], "held": r["chat_id"] in held}
                for r in rows]
    finally:
        conn.close()


def downgrade_last_progress_column(db_path: str | None = None) -> bool:
    """Reversibility (task 7): rebuild tk_task without last_progress_at, rows
    preserved. SQLite < 3.35 has no ALTER TABLE DROP COLUMN (host: 3.31) — the
    12-step rebuild is the portable path. True when the column was dropped."""
    from tasks_kernel import _db_path  # late import: facade seam
    # NO init_schema: re-applying the schema would recreate the dropped column
    conn = sqlite3.connect(db_path or _db_path(), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None  # explicit transaction control for DDL rebuild
    try:
        info = conn.execute("PRAGMA table_info(tk_task)").fetchall()
        if not any(r["name"] == "last_progress_at" for r in info):
            return False
        keep = [r for r in info if r["name"] != "last_progress_at"]
        defs = []
        for r in keep:
            d = f"{r['name']} {r['type']}".strip()
            if r["notnull"]:
                d += " NOT NULL"
            if r["dflt_value"] is not None:
                d += f" DEFAULT {r['dflt_value']}"
            if r["pk"]:
                d += " PRIMARY KEY"
            defs.append(d)
        names = [r["name"] for r in keep]
        conn.execute("BEGIN")
        conn.execute(f"CREATE TABLE tk_task__wd ({', '.join(defs)})")
        conn.execute(f"INSERT INTO tk_task__wd ({', '.join(names)})"
                     f" SELECT {', '.join(names)} FROM tk_task")
        conn.execute("DROP TABLE tk_task")
        conn.execute("ALTER TABLE tk_task__wd RENAME TO tk_task")
        conn.execute("CREATE INDEX IF NOT EXISTS tk_task_chat ON tk_task(chat_id, seq)")
        conn.execute("COMMIT")
        return True
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()