"""Async follow-ups on the 1 Hz beat (mini-spec journal/20261103-async-followups-spec.md).

A consequence is a ROW in state.db, never a timer object: the ticker wakes, finds
due ``ctl_followup`` rows and acts on them. Restarts lose nothing; an idle beat
still runs zero SQL (the scan rides its own interval counter in
``Ticker._schedule``, not every beat).

Recipient model (v2, принят Вл 04.11): DEFAULT RECIPIENT IS THE AGENT ITSELF.
Fire = enqueue a real controller task into the scope of ``scope_task``
(inherits owner/workdir/project from it) so the agent executes the consequence
like any other queued work — the human never shovels reminder texts back at the
bot. ``recipient='user'`` is an explicit opt-in that keeps the v1 chat-delivery
semantics (repeat beats, exhaustion notice via live port).

Reminder (agent): fire once → dispatched task recorded in ``dispatch_ref``;
the follow-up closes when that task reaches a terminal state (completed /
cancelled). Review (agent): each ``period_s`` a new task is enqueued unless the
previous one is still open (reviews never pile up).

Delivery/enqueue is at-least-once across crash seams: the state flip commits
after the attempt, so a crash seam duplicates at worst. Duplicates are rarer
than losses.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import sqlite3
import time
import zlib

logger = logging.getLogger("controller.followups")

#: Default retry cadence for reminders (beats over the 1 Hz base beat).
DEFAULT_REPEAT_BEATS = 300
DEFAULT_MAX_REPEATS = 3

KINDS = ("reminder", "review", "reflect")
RECIPIENTS = ("agent", "user")
_STATES = ("pending", "awaiting_ack", "done", "cancelled")

# ---------------------------------------------------------------------------
# TZ rtx5090-reflect-wake-class v1: the third wake class.
#
# reflect = «heartbeat-инициатива»: on the timer the agent wakes, an INBOUND
# SNAPSHOT is injected into the wake payload, and the agent decides what to do
# with it (a quiet tick when there is nothing to answer and nothing stalled).
# Differences from review, by design:
#   - check_cmd empty: the timer always fires — no rc-gate may strangle it;
#   - the wake carries a snapshot of fresh inbound (unanswered since the last
#     reflect), not a bare followup text;
#   - model_class='cheap' — the class is processed by the cheap model;
#   - first-fire jitter = crc32(agent_id) % period_s (stable across restarts;
#     Python hash() is salted and must NOT be used) so wakes of different
#     agents do not phase-lock to each other;
#   - per-node wakes/min budget (ctl_wake_budget) — storm guard for the class,
#     NOT the per-task tool_calls budget;
#   - owner kill-switch: the whole class turns off with a config/env flag the
#     agent surface does not expose.
DEFAULT_REFLECT_PERIOD_S = 1800          # TZ §2: 30 min
REFLECT_MODEL_CLASSES = ("cheap",)
DEFAULT_WAKES_PER_MIN = 6                # per-node cap over a rolling 60 s window


def reflect_enabled() -> bool:
    """Owner-level class switch (env wins, then config [reflect_wake].enabled).

    OFF by default: flipping it ON is an owner action; the agent's tool
    surface never exposes this flag (acceptance criterion 5)."""
    env = os.environ.get("HERMES_REFLECT_WAKE")
    if env is not None:
        return env.strip().lower() in ("1", "true", "yes", "on")
    try:
        from hermes_cli.config import load_config
        cfg = load_config() or {}
        return bool((cfg.get("reflect_wake") or {}).get("enabled"))
    except Exception:
        return False


def wakes_per_min_limit() -> int:
    """Per-node reflect wakes/min ceiling (owner-configurable)."""
    raw = os.environ.get("HERMES_REFLECT_MAX_WPM") or ""
    try:
        val = int(raw)
        if val > 0:
            return val
    except (TypeError, ValueError):
        pass
    try:
        from hermes_cli.config import load_config
        cfg = load_config() or {}
        return int((cfg.get("reflect_wake") or {}).get("max_wakes_per_min")
                   or DEFAULT_WAKES_PER_MIN)
    except Exception:
        return DEFAULT_WAKES_PER_MIN


def node_id() -> str:
    """The budget/jitter identity of this controller instance."""
    nid = os.environ.get("HERMES_AGENT_NODE") or ""
    return nid.strip() or socket.gethostname()


def reflect_phase(agent_id: str, period_s: int) -> int:
    """Stable first-fire phase shift: crc32 % period_s.

    zlib.crc32 is deterministic across processes/restarts (unlike salted
    ``hash()``) — two agents with different ids get different first-wake
    moments instead of phase-locking."""
    return zlib.crc32(str(agent_id).encode()) % max(1, int(period_s))


def _connect_reflect_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ctl_wake_budget (
          node TEXT NOT NULL,
          fired_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_wake_budget_node ON ctl_wake_budget(node, fired_at);
        CREATE TABLE IF NOT EXISTS ctl_reflect_fire (
          fire_id TEXT PRIMARY KEY,
          followup_id TEXT NOT NULL,
          msg_id TEXT,
          fired_at REAL NOT NULL,
          snapshot_json TEXT,
          artifact_count INTEGER NOT NULL DEFAULT 0,
          audited INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_reflect_fire_row ON ctl_reflect_fire(followup_id, fired_at);
        """
    )


def inbound_snapshot(conn: sqlite3.Connection, cutoff_ts: float, limit: int = 10):
    """Fresh unanswered user messages since *cutoff_ts* (the reflect semantics:
    «новые входящие, не отвечавшие с прошлого reflect»). Mechanical rule: a
    user message with no later assistant message in its session, active rows
    only, newest first, content trimmed. Reads the shared ``messages`` table
    of state.db — no external service, no chat delivery."""
    rows = conn.execute(
        """SELECT m.session_id AS session_id, m.timestamp AS ts,
                  substr(m.content,1,200) AS content
           FROM messages m
           WHERE m.role='user' AND m.active=1 AND m.timestamp > ?
             AND m.content IS NOT NULL AND TRIM(m.content) <> ''
             AND NOT EXISTS (
                   SELECT 1 FROM messages r
                    WHERE r.session_id = m.session_id
                      AND r.role = 'assistant' AND r.active=1
                      AND r.timestamp > m.timestamp)
           ORDER BY m.timestamp DESC LIMIT ?""",
        (cutoff_ts, limit)).fetchall()
    return [{"session_id": r["session_id"], "ts": r["ts"], "content": r["content"]}
            for r in rows]


def stall_running(conn: sqlite3.Connection) -> int:
    """Tasks hanging in running right now (TZ §3 seeds one; the presence of
    stall alone justifies a non-quiet reflect tick)."""
    return conn.execute(
        "SELECT COUNT(*) FROM ctl_task WHERE state='running'").fetchone()[0]


def reflect_artifact_count(conn: sqlite3.Connection, ref: str) -> dict:
    """Attributable artifacts of one reflect fire (SQL read-back): new task
    rows / followup rows / event payloads / outbound messages whose text or
    provenance carries the fire reference ``ref`` (the wake itself stamps that
    hint into every payload it carries)."""
    like = f"%{ref}%"
    def one(sql: str) -> int:
        return conn.execute(sql, (like,)).fetchone()[0]
    return {
        "tasks": one("SELECT COUNT(*) FROM ctl_task WHERE goal LIKE ?"),
        "followups": one("SELECT COUNT(*) FROM ctl_followup WHERE provenance_json LIKE ?"),
        "events": one("SELECT COUNT(*) FROM ctl_event WHERE payload LIKE ?"),
        "outbound": one("SELECT COUNT(*) FROM ctl_outbox WHERE text LIKE ?"),
    }


def reflect_audit_degenerate(conn: sqlite3.Connection, *, now: float | None = None,
                             grace_s: float = 60.0) -> list[str]:
    """Emit ``reflect_degenerate`` once per fire that woke with a non-empty
    inbound but produced zero attributable artifacts within grace. This is the
    mechanical proof demanded by the TZ: reflect does not merely tick — and if
    it degenerates into ticking, the failure is NAMED in ctl_event."""
    now = now if now is not None else time.time()
    bad: list[str] = []
    from . import model
    fires = conn.execute(
        "SELECT fire_id, followup_id, msg_id, snapshot_json FROM ctl_reflect_fire"
        " WHERE audited=0 AND artifact_count=0 AND fired_at <= ?",
        (now - grace_s,)).fetchall()
    for f in fires:
        try:
            snap = json.loads(f["snapshot_json"] or "[]")
        except (TypeError, ValueError):
            snap = []
        counts = reflect_artifact_count(conn, f["fire_id"])
        total = sum(counts.values())
        if total == 0 and snap:
            model.emit(conn, kind="reflect_degenerate",
                       origin="controller.followups",
                       payload={"fire_id": f["fire_id"], "followup_id": f["followup_id"],
                                "msg_id": f["msg_id"],
                                "snapshot_len": len(snap), **counts})
            logger.warning("reflect fire %s degraded: inbound present, zero artifacts",
                           f["fire_id"])
            bad.append(f["fire_id"])
        with conn:
            conn.execute("UPDATE ctl_reflect_fire SET artifact_count=?, audited=1"
                         " WHERE fire_id=?", (total, f["fire_id"]))
    return bad

#: Task states that mean «the dispatched work is still somebody's problem».
_OPEN_TASK_STATES = ("draft", "ready", "running", "blocked", "paused",
                     "needs_human", "verifying", "failed")
_TERMINAL_TASK_STATES = ("completed", "cancelled")

# ---------------------------------------------------------------------------
# S3 (TZ-memdoor-5090-v2): HEARTBEAT_OK dedup of periodic review answers.
#
# Donor: gateway/server_jobs.go:585-600 (isHeartbeatOK) + ADR-0022 — «a check with
# nothing to report wakes nobody; it answers HEARTBEAT_OK, and an answer identical
# to the last run's wakes nobody either.» We borrow the *mechanics*, not the Go runtime.
#
# A periodic review whose body is the bare token (or repeats its last delivered body)
# is skipped_quiet: no dispatch, no chat wake, the window advances so it is not
# re-tried every beat. A longer body ("HEARTBEAT_OK — but note that…") is NOT the
# bare token and therefore still wakes. OFF by default (byte-for-byte pre-S3);
# agents may use the token deliberately once the flag is on.
HEARTBEAT_OK_TOKEN = "HEARTBEAT_OK"

_heartbeat_dedup_override: bool | None = None   # явный сет-аппер перекрывает конфиг (тесты/код)
_heartbeat_dedup_cache: bool | None = None      # отложенное чтение env/config — один раз за процесс
_last_body: dict[str, str] = {}    # followup_id -> last actually-delivered body (process-local)


def heartbeat_dedup_configured() -> bool:
    """S3 flag, resolved lazily: explicit override → env → config [heartbeat_dedup].enabled.
    Default OFF = byte-for-byte pre-S3 behavior."""
    global _heartbeat_dedup_cache
    if _heartbeat_dedup_override is not None:
        return _heartbeat_dedup_override
    if _heartbeat_dedup_cache is not None:
        return _heartbeat_dedup_cache
    import os as _os
    env = _os.environ.get("HERMES_HEARTBEAT_DEDUP")
    if env is not None:
        _heartbeat_dedup_cache = env.strip().lower() in ("1", "true", "yes", "on")
        return _heartbeat_dedup_cache
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        _heartbeat_dedup_cache = bool((cfg.get("heartbeat_dedup") or {}).get("enabled"))
    except Exception:
        _heartbeat_dedup_cache = False
    return _heartbeat_dedup_cache


def set_heartbeat_dedup_enabled(flag: bool) -> None:
    """Enable S3 HEARTBEAT_OK dedup programmatically (beats env/config)."""
    global _heartbeat_dedup_override, _heartbeat_dedup_cache
    _heartbeat_dedup_override = bool(flag)
    _heartbeat_dedup_cache = None


def is_heartbeat_dedup_enabled() -> bool:
    """Whether S3 dedup is active (OFF = byte-for-byte pre-S3 behavior)."""
    return heartbeat_dedup_configured()


def _heartbeat_quiet(row: dict) -> bool:
    """S3: True when a review row's body should be skipped_quiet (flag-gated).

    Quiet when the body is the bare HEARTBEAT_OK token, or identical to the
    last delivered. OFF -> always False."""
    if not heartbeat_dedup_configured():
        return False
    body = str(row.get("text") or "")
    if body.strip() == HEARTBEAT_OK_TOKEN:
        return True
    prev = _last_body.get(row.get("followup_id") or "")
    return bool(body) and prev is not None and body == prev


def _remember_body(rid: str, body: str) -> None:
    """Record the body actually delivered for a followup (drives identical-body dedup)."""
    _last_body[rid] = str(body or "")


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create ctl_followup when absent (additive, canonical SCHEMA_SQL keeps the
    copy too — this guards fresh test connections built from older schemas).
    ``rrule`` (B4, TZ-2026-11-16-dsh-B): the RFC 5545 series a follow-up
    repeats on; nullable, the fixed ``period_s`` stays its own case.
    ``steps_json`` (TZ controller-wake-syscalls v1, S1): the shadow-task step
    spec [{kind,title,check_cmd?,accept?}] — a shadow task is created ONLY when
    this is non-empty; wake-only rows carry no task at all."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ctl_followup (
          followup_id TEXT PRIMARY KEY,
          kind TEXT NOT NULL CHECK (kind IN ('reminder','review','reflect')),
          scope_task TEXT NOT NULL,
          scope_project TEXT,
          text TEXT NOT NULL,
          due_at REAL,
          period_s INTEGER,
          rrule TEXT,
          state TEXT NOT NULL DEFAULT 'pending'
               CHECK (state IN ('pending','awaiting_ack','done','cancelled')),
          recipient TEXT NOT NULL DEFAULT 'agent'
               CHECK (recipient IN ('agent','user')),
          dispatch_ref TEXT,
          last_fired_at REAL,
          retries INTEGER NOT NULL DEFAULT 0,
          repeat_beats INTEGER NOT NULL DEFAULT 300,
          max_repeats INTEGER NOT NULL DEFAULT 3,
          created_by TEXT NOT NULL,
          created_at REAL NOT NULL,
          provenance_json TEXT,
          steps_json TEXT,
          model_class TEXT NOT NULL DEFAULT 'standard'
        );
        CREATE INDEX IF NOT EXISTS idx_followup_open ON ctl_followup(state, due_at);
        CREATE INDEX IF NOT EXISTS idx_followup_review ON ctl_followup(state, last_fired_at);
        """
    )
    _ensure_steps_column(conn)
    _ensure_reflect_columns(conn)
    _connect_reflect_tables(conn)


def _ensure_steps_column(conn: sqlite3.Connection) -> None:
    """ALTER path for DBs created before steps_json existed (the canonical
    SCHEMA_SQL reconcile adds it on fresh opens; this covers the in-process
    connection that predates the schema bump)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ctl_followup)")}
    if "steps_json" not in cols:
        conn.execute("ALTER TABLE ctl_followup ADD COLUMN steps_json TEXT")


def _ensure_reflect_columns(conn: sqlite3.Connection) -> None:
    """ALTER path for DBs created before the reflect class existed (same seam
    as ``_ensure_steps_column``): existing ctl_followup tables gain model_class."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ctl_followup)")}
    if "model_class" not in cols:
        conn.execute("ALTER TABLE ctl_followup ADD COLUMN model_class TEXT"
                     " NOT NULL DEFAULT 'standard'")
    _migrate_kind_check(conn)


def _migrate_kind_check(conn: sqlite3.Connection) -> None:
    """Living databases keep their original CREATE TABLE — SQLite cannot ALTER
    a CHECK, so pre-reflect tables still carry CHECK(kind IN ('reminder',
    'review')) and any reflect INSERT dies on it. Rebuild the table in place
    when (and only when) the stored DDL lacks the reflect arm; rows, indexes
    and columns are preserved."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='ctl_followup'"
    ).fetchone()
    if row is None or row["sql"] is None or "reflect" in row["sql"]:
        return
    cols = [r[1] for r in conn.execute("PRAGMA table_info(ctl_followup)")]
    with conn:
        conn.execute("CREATE TABLE ctl_followup_migrate (\n"
                     "  followup_id TEXT PRIMARY KEY,\n"
                     "  kind TEXT NOT NULL CHECK (kind IN\n"
                     "       ('reminder','review','reflect')),\n"
                     "  scope_task TEXT NOT NULL,\n"
                     "  scope_project TEXT,\n"
                     "  text TEXT NOT NULL,\n"
                     "  due_at REAL,\n"
                     "  period_s INTEGER,\n"
                     "  rrule TEXT,\n"
                     "  state TEXT NOT NULL DEFAULT 'pending'\n"
                     "       CHECK (state IN ('pending','awaiting_ack','done','cancelled')),\n"
                     "  recipient TEXT NOT NULL DEFAULT 'agent'\n"
                     "       CHECK (recipient IN ('agent','user')),\n"
                     "  dispatch_ref TEXT,\n"
                     "  last_fired_at REAL,\n"
                     "  retries INTEGER NOT NULL DEFAULT 0,\n"
                     "  repeat_beats INTEGER NOT NULL DEFAULT 300,\n"
                     "  max_repeats INTEGER NOT NULL DEFAULT 3,\n"
                     "  created_by TEXT NOT NULL,\n"
                     "  created_at REAL NOT NULL,\n"
                     "  provenance_json TEXT,\n"
                     "  steps_json TEXT,\n"
                     "  model_class TEXT NOT NULL DEFAULT 'standard'\n"
                     ")")
        missing = {"model_class", "steps_json"} - set(cols)
        for name in sorted(missing):
            conn.execute(f"ALTER TABLE ctl_followup ADD COLUMN {name} TEXT")
        cols = [r[1] for r in conn.execute("PRAGMA table_info(ctl_followup)")]
        vals = []
        for c in cols:
            base = "model_class" if c == "model_class" else f"\"{c}\""
            vals.append(base)
        select = ",".join(vals)
        conn.execute(f"INSERT INTO ctl_followup_migrate ({select})"
                     f" SELECT {select} FROM ctl_followup")
        conn.execute("DROP TABLE ctl_followup")
        conn.execute("ALTER TABLE ctl_followup_migrate RENAME TO ctl_followup")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_followup_open"
                     " ON ctl_followup(state, due_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_followup_review"
                     " ON ctl_followup(state, last_fired_at)")
    logger.info("ctl_followup kind-CHECK migrated to include 'reflect'")


def _new_id(conn: sqlite3.Connection, prefix: str) -> str:
    from . import model
    for _ in range(5):
        fid = model.new_id(prefix)
        dup = conn.execute("SELECT 1 FROM ctl_followup WHERE followup_id = ?", (fid,)).fetchone()
        if not dup:
            return fid
    raise RuntimeError("followup id exhaustion")


def add(conn: sqlite3.Connection, *, kind: str, scope_task: str, text: str,
        due_at: float | None = None, period_s: int | None = None,
        rrule: str | None = None,
        scope_project: str | None = None, recipient: str = "agent",
        repeat_beats: int = DEFAULT_REPEAT_BEATS,
        max_repeats: int = DEFAULT_MAX_REPEATS,
        steps: list[dict] | None = None,
        check_cmd: str | None = None,
        model_class: str | None = None,
        agent_id: str | None = None,
        created_by: str = "agent-proposal",
        provenance: dict | None = None, now: float | None = None,
        full: bool = False):
    """Register one follow-up. Reminder needs ``due_at``; review needs
    ``period_s`` or an ``rrule`` (B4); reflect needs neither — its clock is
    ``period_s`` (default 1800) phase-shifted on the first fire by the stable
    crc32 jitter over ``agent_id`` (TZ rtx5090-reflect-wake-class v1).
    Rings the ticker wake seam (go Вл
    09.11): a reminder set for the next beat is counted off on the next
    beat, not at the next followups deadline.

    TZ controller-wake-syscalls v1:
    - ``steps`` / ``check_cmd``: the shadow-task spec. A shadow task is
      created ONLY when a spec is present — it is parked in the ``sleeping``
      state (invisible to pump and DECIDE), not in ``blocked: empty plan``.
      Wake-only rows create no task at all.
    - ``max_repeats``: the behavior-changing cap is persisted as given —
      the tool surface (agent_tools) requires it explicitly and echoes the
      persisted row back, so echo/row divergence is caught by the caller.
    - ``full=True``: return the persisted row (all columns) instead of the
      bare id — S3 read-back on the tool surface.
    """
    if kind not in KINDS:
        raise ValueError(f"invalid followup kind {kind!r}")
    if recipient not in RECIPIENTS:
        raise ValueError(f"invalid recipient {recipient!r}")
    if kind == "reminder" and due_at is None:
        raise ValueError("reminder requires due_at")
    if kind == "review" and not (period_s or rrule):
        raise ValueError("review requires period_s or rrule")
    if kind == "review" and rrule and due_at is None:
        raise ValueError("a review with rrule needs due_at (its first occurrence)")
    if kind == "reflect":
        # TZ rtx5090-reflect-wake-class v1: class semantics — no rc-gate
        # (check_cmd/steps empty by design), agent-channel only, cheap model.
        if due_at is not None or rrule is not None:
            raise ValueError("reflect takes no due_at/rrule — its clock is "
                             "period_s from creation")
        if recipient != "agent":
            raise ValueError("reflect is an agent-channel class; "
                             "recipient must be 'agent'")
        if steps or check_cmd:
            raise ValueError("reflect carries an inbound snapshot, not "
                             "steps/check_cmd (both empty by design)")
        model_class = model_class or "cheap"
        if model_class not in REFLECT_MODEL_CLASSES:
            raise ValueError(f"reflect model_class must be one of "
                             f"{REFLECT_MODEL_CLASSES} — the agent edits its "
                             f"model inside its own class, never across it")
    if model_class is None:
        model_class = "standard"          # reminder/review rows: pre-reflect parity
    if rrule is not None:
        from . import rrule as rrule_mod
        rrule_mod.parse_rrule(rrule)  # fail early: a typo'd series never reaches the row
    # Deferred text executes unattended: the periodic-era tripwire guards this
    # carrier too (scan at INSERT only — ticker re-arms review rows by UPDATE, so a
    # row accepted before this rule never faces a retroactive block).
    from tools.scheduled_prompt_scan import scan_scheduled_text
    err = scan_scheduled_text(text)
    if err:
        raise ValueError(err)
    steps_json = json.dumps(_normalize_steps(steps, check_cmd), ensure_ascii=False)
    now = now if now is not None else time.time()
    if kind == "reflect":
        period_s = int(period_s) if period_s else DEFAULT_REFLECT_PERIOD_S
        phase = reflect_phase(agent_id if agent_id is not None else node_id(),
                              period_s)
        due_at = now + phase        # first fire phase-shifted; scan re-plates by period_s
    ensure_schema(conn)
    fid = _new_id(conn, "fup")
    with conn:
        conn.execute(
            """INSERT INTO ctl_followup
               (followup_id, kind, scope_task, scope_project, text, due_at,
                period_s, rrule, state, recipient, repeat_beats, max_repeats,
                created_by, created_at, provenance_json, steps_json, model_class)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (fid, kind, scope_task, scope_project, text, due_at, period_s, rrule,
             "pending", recipient, repeat_beats, max_repeats, created_by, now,
             json.dumps(provenance, ensure_ascii=False) if provenance else None,
             steps_json, model_class))
        # S1: the shadow task is created at ADD time (parked in sleeping), not
        # at fire time — the fire only wakes it. The task graph shows the
        # consequence from the moment it is registered, in a parked,
        # invisible state, never in `blocked: empty plan`.
        row = dict(conn.execute("SELECT * FROM ctl_followup WHERE followup_id=?",
                                (fid,)).fetchone())
        if json.loads(row["steps_json"] or "[]"):
            tid = _create_shadow(conn, row, wake_now=False)
            conn.execute("UPDATE ctl_followup SET dispatch_ref=? WHERE followup_id=?",
                         (tid, fid))
    from . import wake
    wake.notify()
    if full:
        row = dict(conn.execute("SELECT * FROM ctl_followup WHERE followup_id=?",
                                (fid,)).fetchone())
        row["steps"] = json.loads(row.get("steps_json") or "[]")
        row["next_due"] = _row_next_due(row, now)
        return row
    return fid


def _normalize_steps(steps: list[dict] | None, check_cmd: str | None) -> list[dict]:
    """Canonical step spec: a list of {kind, title, check_cmd?, accept?}.
    A bare ``check_cmd`` with no steps list becomes a single check step.
    Types are validated here — the bridge must not silently drop or
    mis-type the spec (S3: echo/row divergence was born exactly that way)."""
    out: list[dict] = []
    if check_cmd and not steps:
        steps = [{"kind": "check", "title": check_cmd, "check_cmd": check_cmd}]
    for s in (steps or []):
        if not isinstance(s, dict) or "title" not in s:
            raise ValueError(f"step spec needs a dict with 'title': {s!r}")
        entry = {"kind": str(s.get("kind") or "step"), "title": str(s["title"])}
        if s.get("check_cmd") is not None:
            if not isinstance(s["check_cmd"], str) or not s["check_cmd"].strip():
                raise ValueError("step check_cmd must be a non-empty string")
            entry["check_cmd"] = s["check_cmd"]
        if s.get("accept") is not None:
            entry["accept"] = s["accept"]
        out.append(entry)
    return out


def cancel(conn: sqlite3.Connection, followup_id: str, reason: str = "") -> bool:
    """Cancel the follow-up. S4 (TZ controller-wake-syscalls v1): the cascade
    closes the shadow task in the SAME transactional step — a cancelled
    reminder with a live task is a dangling reference, which is exactly how
    the S4 defect class (dangling refs on cancel) was born."""
    ensure_schema(conn)
    with conn:
        row = conn.execute("SELECT dispatch_ref, state FROM ctl_followup"
                           " WHERE followup_id=?", (followup_id,)).fetchone()
        if row is None:
            return False
        if row["state"] in ("done", "cancelled"):
            return True                       # already closed: nothing left to cancel
        conn.execute(
            "UPDATE ctl_followup SET state='cancelled' WHERE followup_id=?",
            (followup_id,))
        prev = row["dispatch_ref"]
        if prev and prev not in ("chat", "agent-channel"):
            st = _task_status(conn, prev)
            if st in _OPEN_TASK_STATES or st == "sleeping":
                from . import transitions
                try:
                    transitions.transition(conn, prev, "cancelled",
                                            basis=f"followup {followup_id} cancelled"
                                                   + (f": {reason}" if reason else ""))
                except (ValueError, LookupError) as exc:
                    logger.debug("followup %s shadow cascade skipped: %s",
                                 followup_id, exc)
    return True


def fire_state(conn: sqlite3.Connection, followup_id: str) -> dict | None:
    """Diagnostics read (TZ controller-wake-syscalls v1, P1): WHY a follow-up
    is (or is not) firing — the row, its shadow's task state, and a
    machine-checkable reason. Read-only: no state flips."""
    ensure_schema(conn)
    row = conn.execute("SELECT * FROM ctl_followup WHERE followup_id=?",
                       (followup_id,)).fetchone()
    if row is None:
        return None
    now = time.time()
    out = dict(row)
    out["steps"] = json.loads(row.get("steps_json") or "[]")
    prev = row["dispatch_ref"]
    task_state = None
    if prev and prev not in ("chat", "agent-channel"):
        task_state = _task_status(conn, prev)
    out["task_state"] = task_state
    out["next_due"] = _row_next_due(row, now) if row["state"] in ("pending", "awaiting_ack") else None
    if row["state"] == "done":
        out["reason"] = (f"fired {row['retries']} time(s), exhausted"
                         if row["kind"] == "review" else "fired and closed")
    elif row["state"] == "cancelled":
        out["reason"] = "cancelled"
    elif row["state"] == "awaiting_ack":
        out["reason"] = f"in flight: dispatched task open (task_state={task_state})"
    else:
        if row["retries"] > 0:
            out["reason"] = f"delivery refused {row['retries']} time(s); window restarted"
        elif out["next_due"] is not None and now < out["next_due"]:
            out["reason"] = f"not due until ts={out['next_due']}"
        else:
            out["reason"] = "due: awaiting the next scan"
    return out


def _agent_ledger_sink(conn: sqlite3.Connection):
    """The default agent channel when no operator sink is wired: enqueue into
    the durable ``ctl_agent_event`` ledger and count it delivered (the ledger
    IS the delivery — the consequence is queued, not lost; an operator sink
    drains the ledger into a real wake)."""
    from . import agent_events

    def sink(receipt: dict) -> "bool | str":
        ok, text = receipt.get("ok"), str(receipt.get("text") or "")
        if ok is False:
            return False
        text = text.strip()
        if not text:
            return False
        agent_events.ensure_schema(conn)
        # Return the msg_id (truthy string): the caller records it in
        # dispatch_ref so the row can track CONSUMPTION, not transport
        # acceptance. A plain-True operator sink keeps its legacy meaning.
        return agent_events.enqueue(conn, kind=agent_events.FOLLOWUP_WAKE_KIND,
                                    payload={"text": text})

    return sink


def _row_next_due(row: dict, now: float) -> float | None:
    """What ``ctl_followup list`` prints as the next fire of a row: the rrule
    series' next occurrence (B4), the period review's next slot, or a
    reminder's due_at."""
    if row["rrule"]:
        return _next_due(row, now)
    if row["kind"] == "review":
        base = row["created_at"] if row["last_fired_at"] is None else row["last_fired_at"]
        return base + (row["period_s"] or 0)
    return row["due_at"]


def list_open(conn: sqlite3.Connection, scope_task: str | None = None,
              now: float | None = None, state: str | None = None) -> list[dict]:
    """One-shot machine-readable snapshot (TZ controller-wake-syscalls v1, §2.A):
    what is lit, next due, repeats consumed. ``state`` filters by row state
    (default: the open set pending + awaiting_ack)."""
    sql = ("SELECT * FROM ctl_followup WHERE state IN ('pending','awaiting_ack')")
    params: tuple = ()
    if scope_task:
        sql += " AND scope_task=?"
        params = (scope_task,)
    if state:
        sql += " AND state=?"
        params = params + (state,)
    now = now if now is not None else time.time()
    rows = [dict(r) for r in conn.execute(sql + " ORDER BY due_at", params)]
    for r in rows:
        r["next_due"] = _row_next_due(r, now)
    return rows


def _deliver_one(receipt: dict, deliver):
    """One send attempt with a ``{"text": ...}`` receipt (live_ports contract:
    default_deliver unwraps the receipt itself; gateway deliver_fn gets text).
    Returns the sink's verdict verbatim when truthy: ``True`` (plain accept)
    or a non-empty event id string (consumption-tracked send); False/None on
    refusal."""
    try:
        res = deliver(receipt)
        if isinstance(res, bool) or res is None:
            return bool(res)
        return res if res else False
    except Exception as exc:
        logger.debug("followup delivery refused: %s", exc)
        return False


def _task_status(conn: sqlite3.Connection, task_id: str) -> str | None:
    row = conn.execute("SELECT state FROM ctl_task WHERE task_id=?", (task_id,)).fetchone()
    return row["state"] if row else None


def _next_due(row: dict, now: float) -> float:
    """The B4 re-plate target: the row's series next occurrence, strictly
    after *now*. The series is periodic, so anchoring on the row's current
    ``due_at`` (itself a series occurrence after the first re-plate) does
    not drift it."""
    from . import rrule as rrule_mod
    anchor = row["due_at"] if row["due_at"] is not None else row["created_at"]
    return rrule_mod.next_due_at(row["rrule"], now, anchor_ts=anchor)


def _dispatch_task(conn: sqlite3.Connection, row: dict) -> str:
    """Enqueue the consequence as a real controller task in its scope's lane.
    Legacy fire-time creation (rows without steps_json): kept for rows
    registered before the S1 shadow model."""
    from . import model, transitions
    scope = conn.execute(
        "SELECT owner, project_id, workdir FROM ctl_task WHERE task_id=?",
        (row["scope_task"],)).fetchone()
    if scope is None:
        raise LookupError(f"scope task vanished: {row['scope_task']}")
    goal = (f"[followup {row['followup_id']}] {row['text']}"
            + (f" (периодический обзор по серии {row['rrule']})" if row.get("rrule") else
               (f" (периодический обзор раз в {row['period_s']}с)" if row["kind"] == "review" else "")))
    tid = model.create_task(conn, owner=scope["owner"], workdir=scope["workdir"],
                            goal=goal, project_id=scope["project_id"] or "")
    # S2 strict draft gate (decision А, Вл 26.11): the machine meaning of this
    # task is "the follow-up actually fired" - check exactly that, no prose.
    fields = model.current_contract(conn, tid)
    fields["validation_cmd"] = (
        'sqlite3 "$HOME/.hermes/state.db" "SELECT 1 FROM ctl_followup WHERE '
        f"followup_id='{row['followup_id']}' AND last_fired_at IS NOT NULL"
        '" | grep -q 1')
    model.revise_contract(conn, tid, fields, "MATERIAL")
    # The consequence IS its own mandate source (created_by carries the authorizer);
    # contract v1 is self-agreed, otherwise every reminder would dead-lock on review.
    model.agree_contract(conn, tid)
    transitions.transition(conn, tid, "ready", basis=f"followup:{row['followup_id']}")
    return tid


def _create_shadow(conn: sqlite3.Connection, row: dict, wake_now: bool) -> str:
    """S1 shadow task: created from the row's step spec (steps_json) in the
    scope task's lane. ``wake_now=False`` parks it in ``sleeping`` (created
    at add time — invisible to pump and DECIDE); ``wake_now=True`` puts it
    straight into ``ready`` (created at a fire). The step spec's detector
    commands become the contract's machine predicate (strict draft gate А):
    the last check_cmd when present, else the fired-probe — the machine
    meaning of the task is «the follow-up actually fired»."""
    from . import model, transitions
    scope = conn.execute(
        "SELECT owner, project_id, workdir FROM ctl_task WHERE task_id=?",
        (row["scope_task"],)).fetchone()
    if scope is None:
        raise LookupError(f"scope task vanished: {row['scope_task']}")
    steps = json.loads(row.get("steps_json") or "[]")
    goal = (f"[followup {row['followup_id']}] {row['text']}"
            + (f" (периодический обзор по серии {row['rrule']})" if row.get("rrule") else
               (f" (периодический обзор раз в {row['period_s']}с)" if row["kind"] == "review" else "")))
    tid = model.create_task(conn, owner=scope["owner"], workdir=scope["workdir"],
                            goal=goal, project_id=scope["project_id"] or "")
    for s in steps:
        model.add_step(conn, tid, s["kind"], s["title"],
                       check_cmd=s.get("check_cmd"),
                       accept=s.get("accept"))
    fields = model.current_contract(conn, tid)
    checks = [s["check_cmd"] for s in steps if s.get("check_cmd")]
    if checks:
        fields["validation_cmd"] = checks[-1]
    else:
        # No detector in the spec: fall back to the fired-probe — the task's
        # completion still means «the follow-up actually fired», not prose.
        fields["validation_cmd"] = (
            'sqlite3 "$HOME/.hermes/state.db" "SELECT 1 FROM ctl_followup WHERE '
            f"followup_id='{row['followup_id']}' AND last_fired_at IS NOT NULL"
            '" | grep -q 1')
    model.revise_contract(conn, tid, fields, "MATERIAL")
    model.agree_contract(conn, tid)
    to = "ready" if wake_now else "sleeping"
    basis = (f"followup:{row['followup_id']} fired" if wake_now
             else f"followup:{row['followup_id']} shadow parked")
    transitions.transition(conn, tid, to, basis=basis)
    return tid


def _fire_reflect_row(conn: sqlite3.Connection, row: dict, now: float):
    """TZ rtx5090-reflect-wake-class v1: the timer always advances its window.
    A tick is QUIET (nothing on any channel) when there is no fresh unanswered
    inbound and nothing stalled; otherwise the INBOUND SNAPSHOT is enqueued as
    a structured agent event (durable ctl_agent_event, model_class=cheap) —
    never chat — through the per-node wakes/min budget (excess = silent skip)."""
    rid = row["followup_id"]
    period = int(row["period_s"] or DEFAULT_REFLECT_PERIOD_S)
    cutoff = row["last_fired_at"] or row["created_at"]
    snap = inbound_snapshot(conn, cutoff_ts=float(cutoff or 0.0))
    stalled = stall_running(conn)

    def _advance():
        with conn:
            conn.execute(
                "UPDATE ctl_followup SET last_fired_at=?, due_at=?"
                " WHERE followup_id=?", (now, now + period, rid))

    if not reflect_enabled():
        _advance()                      # owner kill-switch: window lives, channel silent
        return None
    _advance()
    if not snap and not stalled:
        return None                     # quiet tick: nothing to look at
    node = node_id()
    with conn:
        conn.execute("DELETE FROM ctl_wake_budget WHERE fired_at < ?", (now - 60.0,))
        recent = conn.execute(
            "SELECT COUNT(*) FROM ctl_wake_budget WHERE node=? AND fired_at > ?",
            (node, now - 60.0)).fetchone()[0]
        if recent >= wakes_per_min_limit():
            return None                 # storm guard: excess never hits the channel
        conn.execute("INSERT INTO ctl_wake_budget(node, fired_at) VALUES (?,?)",
                     (node, now))
    from . import agent_events
    from . import model
    fire_id = model.new_id("refl")
    msg_id = f"fuprefl-{rid}-{int(now)}"
    ref = f"reflect:{fire_id}"
    text = (f"[controller] reflect {rid}: инбаунд={len(snap)} stalled={stalled}"
            f" — реши, что отвечать. Действия с проверяемым артефактом "
            f"маркируй provenance/goal «{ref}».")
    payload = {"text": text, "kind": "reflect", "followup_id": rid,
               "fire_id": fire_id, "model_class": row.get("model_class") or "cheap",
               "inbound": snap, "stalled_running": stalled,
               "provenance_hint": ref, "period_s": period}
    fire_id2 = agent_events.enqueue(conn, kind=agent_events.REFLECT_EVENT_KIND,
                                    payload=payload, msg_id=msg_id, now=now)
    with conn:
        conn.execute(
            "INSERT INTO ctl_reflect_fire(fire_id, followup_id, msg_id, fired_at,"
            " snapshot_json) VALUES (?,?,?,?,?)",
            (fire_id, rid, msg_id, now, json.dumps(snap, ensure_ascii=False)))
    logger.info("reflect %s fired (%s): inbound=%d stalled=%d", rid, fire_id2,
                len(snap), stalled)
    return rid


def _fire_session_row(conn: sqlite3.Connection, row: dict, deliver,
                      agent_deliver, now: float) -> str | None:
    """Session-scope agent follow-up (wake-note class): a headless ctl_task
    has no owner lane to inherit from a session id. Defect class closed
    24.11: before this branch every auto-scoped ('session:<id>') row died in
    the LookupError->done closure having never fired (since 21.11 all
    tool-registered wakes silently died exactly this way).

    TZ controller-wake-syscalls v1 (S2): ``agent_deliver`` is the AGENT channel —
    the sink wired by the caller, or the durable agent-event ledger when no
    sink exists. The wake text is machine text: it never enters the user's
    chat body. ``deliver`` (owner chat) is reserved for the exhaustion
    escalation below.

    Reminder: closes when the wake event is CONSUMED by an agent turn (acked in
    the ledger) — transport acceptance only parks the row in 'awaiting_ack'.
    Unconsumed wakes re-fire each repeat_beats window up to ``max_repeats``
    attempts, then escalate once to the owner chat: silent death is the defect
    this replaces (26.12: fup fired+done while no turn ever happened).
    Review: each accepted send advances the period window; the row closes at
    ``max_repeats`` cycles. A refused send still restarts the window (a broken
    transport must not be hammered every scan) but keeps the row pending.
    """
    rid = row["followup_id"]
    text = f"[controller] {row['kind']} {rid}: {row['text']}"
    sent = _deliver_one({"text": text}, agent_deliver)
    msg_id = sent if isinstance(sent, str) and sent else None
    cycles = row["retries"] + 1 if sent else row["retries"]
    max_repeats = row["max_repeats"] or DEFAULT_MAX_REPEATS

    # Legacy contract: an operator sink without a msg_id acknowledged real-time
    # delivery into a live consumer — done-on-accept stays correct there.
    legacy_ok = bool(sent) and msg_id is None
    review_exhausted = (row["kind"] == "review"
                        and cycles >= max_repeats)
    with conn:
        if legacy_ok and (row["kind"] == "reminder" or review_exhausted):
            conn.execute(
                "UPDATE ctl_followup SET state='done', last_fired_at=?, retries=?,"
                " dispatch_ref='agent-channel' WHERE followup_id=?", (now, cycles, rid))
        elif sent and row["kind"] == "reminder":
            # Park until an agent turn consumes (acks) the ledger event.
            conn.execute(
                "UPDATE ctl_followup SET state='awaiting_ack', last_fired_at=?,"
                " retries=?, dispatch_ref=? WHERE followup_id=?",
                (now, cycles, msg_id, rid))
        elif sent and row["kind"] == "review" and cycles >= max_repeats:
            conn.execute(
                "UPDATE ctl_followup SET state='done', last_fired_at=?, retries=?,"
                " dispatch_ref='agent-channel' WHERE followup_id=?", (now, cycles, rid))
        else:
            conn.execute(
                "UPDATE ctl_followup SET last_fired_at=?, retries=?"
                " WHERE followup_id=?", (now, cycles, rid))

    # Every repeat window exhausted with zero consumption: say it out loud ONCE
    # on the owner channel, then rest. This is the anti-"exit(0)=success" gate.
    if sent and row["kind"] == "reminder" and msg_id is not None \
            and cycles >= max_repeats:
        note = (f"[controller] wake {rid} не потреблён агентом после "
                f"{cycles} доставок — событие {msg_id} лежит в ledger без ack. "
                f"Текст: {row['text'][:100]}")
        _deliver_one({"text": note}, deliver)
        with conn:
            conn.execute(
                "UPDATE ctl_followup SET state='done', last_fired_at=?,"
                " dispatch_ref='escalated-chat' WHERE followup_id=?", (now, rid))
    return rid if sent else None


def _fire_agent_row(conn: sqlite3.Connection, row: dict, deliver, agent_deliver,
                    now: float) -> str | None:
    """Agent-recipient fire (TZ controller-wake-syscalls v1). Returns rid if fired.

    Delivery-level filter (S2/E): agent-directed wakes go through
    ``agent_deliver`` — NEVER the user's chat. When no sink is wired the
    fallback is the durable agent-event ledger (``ctl_agent_event``): the
    consequence is queued, not lost, and never leaks into the user's message
    body. Chat keeps the user-recipient alert class only."""
    rid = row["followup_id"]
    if row["kind"] == "reflect":
        return _fire_reflect_row(conn, row, now)
    if str(row["scope_task"] or "").startswith("session:"):
        return _fire_session_row(conn, row, deliver, agent_deliver, now)
    steps = json.loads(row.get("steps_json") or "[]")
    prev = row["dispatch_ref"]
    status = _task_status(conn, prev) if prev else None

    # S3: a review whose answer is quiet (bare HEARTBEAT_OK, or identical to the last
    # delivery) must not dispatch a task. Advance the window so it is not re-tried
    # every beat, keep the row in place for the next real answer. OFF -> no-op.
    if row["kind"] == "review" and _heartbeat_quiet(row):
        logger.info("followup %s skipped_quiet (S3 heartbeat dedup)", rid)
        with conn:
            conn.execute("UPDATE ctl_followup SET last_fired_at=? WHERE followup_id=?",
                         (now, rid))
        if row.get("rrule"):
            with conn:
                conn.execute("UPDATE ctl_followup SET due_at=? WHERE followup_id=?",
                             (_next_due(row, now), rid))
        return None

    # S1: a shadow parked between fires wakes in place — no second task.
    if prev and status == "sleeping":
        from . import transitions
        transitions.transition(conn, prev, "ready",
                                basis=f"followup:{rid} fired")
        return _record_fired(conn, row, prev, now)

    # Open task (in flight or parked on a human): never pile up.
    if prev and status in _OPEN_TASK_STATES:
        return None

    # Terminal / vanished shadow (or first fire of a steps row): next cycle.
    if steps:
        try:
            tid = _create_shadow(conn, row, wake_now=True)
        except LookupError as exc:
            # Scope gone and nobody left to own this: say it out loud once, then rest.
            note = (f"[controller] следствие {rid} не исполнить — исходная задача "
                    f"{row['scope_task']} недоступна: {row['text'][:100]}")
            logger.warning("followup %s dispatch impossible: %s", rid, exc)
            _deliver_one({"text": note}, agent_deliver)
            with conn:
                conn.execute("UPDATE ctl_followup SET state='done' WHERE followup_id=?", (rid,))
            return None
        except Exception as exc:                  # transient queue trouble → retry window
            logger.debug("followup %s dispatch deferred: %s", rid, exc)
            with conn:
                conn.execute("UPDATE ctl_followup SET last_fired_at=?, retries=retries+1 WHERE followup_id=?",
                             (now, rid))
            return None
        return _record_fired(conn, row, tid, now)

    # Wake-only row: no task carrier exists (S1) — the wake text itself is the
    # consequence, delivered on the agent channel.
    text = f"[controller] {row['kind']} {rid}: {row['text']}"
    ok = _deliver_one({"text": text}, agent_deliver)
    return _record_wake_only(conn, row, ok, now)


def _record_fired(conn: sqlite3.Connection, row: dict, tid: str, now: float) -> str:
    """A shadow task now carries the consequence: the row tracks it."""
    rid = row["followup_id"]
    next_state = "awaiting_ack" if row["kind"] == "reminder" else row["state"]
    with conn:
        conn.execute(
            "UPDATE ctl_followup SET state=?, dispatch_ref=?, last_fired_at=?, retries=retries+1"
            " WHERE followup_id=?", (next_state, tid, now, rid))
    if row["kind"] == "review":
        _remember_body(rid, row.get("text") or "")   # S3: drives identical-body dedup
    if row.get("rrule"):
        # B4: re-plate the SAME row to the series' next occurrence (id stable;
        # the dispatch ref above is kept — the series never piles up tasks).
        with conn:
            conn.execute("UPDATE ctl_followup SET due_at=? WHERE followup_id=?",
                         (_next_due(row, now), rid))
    return rid


def _record_wake_only(conn: sqlite3.Connection, row: dict, ok: bool,
                      now: float) -> str | None:
    """Wake-only rows have no dispatched task to await (S1): reminder closes
    on the accepted delivery; review cycles at max_repeats; a refused send
    restarts the window (a broken transport must not be hammered every scan).
    B4: an rrule row re-plates instead of closing — the series continues."""
    rid = row["followup_id"]
    rseries = bool(row.get("rrule"))
    cycles = row["retries"] + (1 if ok and row["kind"] == "review" else 0)
    exhausted = (row["kind"] == "review"
                 and cycles >= (row["max_repeats"] or DEFAULT_MAX_REPEATS))
    with conn:
        if ok and rseries:
            # B4: the series continues — re-plate the SAME row (id stable,
            # no delete+insert) for its next occurrence, don't close it. The
            # window restarts with the new occurrence: retries resets.
            conn.execute(
                "UPDATE ctl_followup SET state='pending', due_at=?, retries=0,"
                " dispatch_ref=NULL, last_fired_at=? WHERE followup_id=?",
                (_next_due(row, now), now, rid))
        elif ok and (row["kind"] == "reminder" or exhausted):
            conn.execute(
                "UPDATE ctl_followup SET state='done', last_fired_at=?, retries=?,"
                " dispatch_ref='agent-channel' WHERE followup_id=?", (now, cycles, rid))
        else:
            conn.execute(
                "UPDATE ctl_followup SET last_fired_at=?, retries=? WHERE followup_id=?",
                (now, cycles, rid))
    if ok and row["kind"] == "review":
        _remember_body(rid, row.get("text") or "")
    return rid if ok else None


def _close_consumed(conn: sqlite3.Connection, now: float) -> list[str]:
    """Rows parked in 'awaiting_ack' whose ledger event an agent turn CONSUMED
    (acked) — or that no longer exists (pruned after consumption) — are done.
    This is the delivery half of the wake contract: transport acceptance never
    closes a row by itself."""
    try:
        rows = conn.execute(
            "SELECT followup_id, dispatch_ref FROM ctl_followup"
            " WHERE state='awaiting_ack' AND dispatch_ref IS NOT NULL").fetchall()
    except sqlite3.Error:
        return []
    closed = []
    for rid, ref in rows:
        try:
            hit = conn.execute(
                "SELECT state FROM ctl_agent_event WHERE msg_id=?", (ref,)).fetchone()
        except sqlite3.Error:
            return closed
        if hit is None or hit[0] == "acked":
            with conn:
                conn.execute(
                    "UPDATE ctl_followup SET state='done', last_fired_at=?"
                    " WHERE followup_id=? AND state='awaiting_ack'", (now, rid))
            closed.append(rid)
    return closed


def scan(conn: sqlite3.Connection, deliver, *, now: float | None = None,
         beat_s: float = 1.0, agent_deliver=None) -> list[str]:
    """Find due follow-ups, act on them, advance state. Returns fired ids.

    Call on its own interval counter (NOT every beat — doctrine: idle beats run
    zero SQL). agent rows → shadow dispatch / agent-channel wake; user rows →
    chat delivery with the v1 repeat/exhaustion cadence (the only chat alert
    class, TZ controller-wake-syscalls v1 §E).

    ``agent_deliver``: the agent-channel sink (``{"text": ...}`` receipt →
    bool). When None, agent-directed wakes fall back to the durable
    ``ctl_agent_event`` ledger: the consequence is queued for the operator's
    sink, never delivered to the user's chat, never lost."""
    now = now if now is not None else time.time()
    agent_deliver = agent_deliver or _agent_ledger_sink(conn)
    fired: list[str] = _close_consumed(conn, now)
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM ctl_followup WHERE state IN ('pending','awaiting_ack') "
        "ORDER BY COALESCE(due_at, last_fired_at, created_at)")]
    for row in rows:
        rid = row["followup_id"]
        last = row["last_fired_at"]
        base = row["created_at"] if last is None else last   # review period counts from creation
        rseries = bool(row["rrule"])

        if row["recipient"] == "agent":
            if rseries:
                # B4: the rrule row is due on its re-plated due_at, not on the
                # period arithmetic (due_at is advanced to the next occurrence
                # by _fire_agent_row on every fire; the first one came from
                # add()).
                due_now = (
                    row["due_at"] is not None and now >= row["due_at"]
                    and (row["state"] == "pending"
                         or (row["kind"] == "reminder" and row["state"] == "awaiting_ack"))
                )
            else:
                due_now = (
                    (row["kind"] == "reminder" and row["state"] == "pending"
                     and row["due_at"] is not None and now >= row["due_at"])
                    or (row["kind"] == "reminder" and row["state"] == "awaiting_ack"
                        and (now - (row["last_fired_at"] or 0))
                        >= row["repeat_beats"] * beat_s)
                    or (row["kind"] == "review" and now >= base + (row["period_s"] or 0))
                    or (row["kind"] == "reflect" and row["state"] == "pending"
                        and row["due_at"] is not None and now >= row["due_at"])
                )
            if due_now:
                # Cheap per-scan work: _fire_agent_row wakes the parked shadow
                # (or creates the cycle's shadow when the previous one is
                # terminal), holds while the task is open, closes the row when
                # it turns terminal (or re-plates it when it carries an rrule,
                # B4).
                if _fire_agent_row(conn, row, deliver, agent_deliver, now) == rid:
                    fired.append(rid)
            continue

        # ---- explicit user-recipient path: v1 chat delivery -------------------
        window_ok = last is None or (now - last) >= row["repeat_beats"] * beat_s
        deadline_reached = (
            row["kind"] == "reminder" and row["state"] == "pending"
            and row["due_at"] is not None and now >= row["due_at"]
            and window_ok                                    # backoff after refused send
        ) or (
            row["kind"] == "reminder" and row["state"] == "awaiting_ack"
            and (now - (last or 0)) >= row["repeat_beats"] * beat_s
        ) or (
            row["kind"] == "review" and row["state"] == "pending"
            and now >= base + (row["period_s"] or 0)
        )
        if rseries and row["kind"] == "review" and row["state"] == "pending":
            # B4: the rrule review is due on its re-plated due_at, not on the
            # period arithmetic.
            deadline_reached = deadline_reached or (row["due_at"] is not None and now >= row["due_at"])
        if not deadline_reached:
            continue
        exhausted = row["kind"] == "reminder" and row["retries"] >= row["max_repeats"]
        if exhausted:
            if rseries:
                # B4: the series continues — re-plate the same row (id stable)
                # for its next occurrence, don't let it rest.
                with conn:
                    conn.execute(
                        "UPDATE ctl_followup SET state='pending', due_at=?,"
                        " dispatch_ref=NULL, retries=0 WHERE followup_id=?",
                        (_next_due(row, now), rid))
                continue
            # Donor parity (evals REQUEUES→unavailable): say it out loud once, then rest.
            note = (f"[controller] напоминание {rid} не дозвонилось за "
                    f"{row['max_repeats']} попыток: {row['text'][:120]}")
            _deliver_one({"text": note}, deliver)
            with conn:
                conn.execute("UPDATE ctl_followup SET state='done' WHERE followup_id=?", (rid,))
            continue
        # S3: a review whose body is quiet (bare HEARTBEAT_OK, or identical to the last
        # delivery) must not wake the feed. Advance the window, don't deliver. OFF -> no-op.
        if row["kind"] == "review" and _heartbeat_quiet(row):
            logger.info("followup %s skipped_quiet (S3 heartbeat dedup, user path)", rid)
            with conn:
                conn.execute("UPDATE ctl_followup SET last_fired_at=? WHERE followup_id=?",
                             (now, rid))
            if rseries:
                with conn:
                    conn.execute("UPDATE ctl_followup SET due_at=? WHERE followup_id=?",
                                 (_next_due(row, now), rid))
            continue
        ok = _deliver_one({"text": row["text"]}, deliver)
        # Success: pending→awaiting_ack (reminder) or stays pending (review).
        # Refused send: row keeps its state, but the window restarts — a broken
        # transport must not be hammered every scan, nor lose the row.
        next_state = "awaiting_ack" if (row["kind"] == "reminder" and ok) else row["state"]
        with conn:
            conn.execute(
                "UPDATE ctl_followup SET state=?, last_fired_at=?, retries=retries+1 WHERE followup_id=?",
                (next_state, now, rid))
        if ok and row["kind"] == "review":
            _remember_body(rid, row["text"] or "")   # S3: drives identical-body dedup
        if ok and rseries and row["kind"] == "review":
            # B4: re-plate the same row to the series' next occurrence (id stable).
            with conn:
                conn.execute("UPDATE ctl_followup SET due_at=? WHERE followup_id=?",
                             (_next_due(row, now), rid))
        if ok:
            fired.append(rid)
    reflect_audit_degenerate(conn, now=now)
    return fired
