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
import sqlite3
import time

logger = logging.getLogger("controller.followups")

#: Default retry cadence for reminders (beats over the 1 Hz base beat).
DEFAULT_REPEAT_BEATS = 300
DEFAULT_MAX_REPEATS = 3

KINDS = ("reminder", "review")
RECIPIENTS = ("agent", "user")
_STATES = ("pending", "awaiting_ack", "done", "cancelled")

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

_heartbeat_dedup_enabled = False   # ВЫКЛЮЧЕНО по умолчанию: при OFF поведение побайтово как до S3.
_last_body: dict[str, str] = {}    # followup_id -> last actually-delivered body (process-local)


def set_heartbeat_dedup_enabled(flag: bool) -> None:
    """Enable S3 HEARTBEAT_OK dedup (bare-token / identical-body review answers are skipped_quiet)."""
    global _heartbeat_dedup_enabled
    _heartbeat_dedup_enabled = bool(flag)


def is_heartbeat_dedup_enabled() -> bool:
    """Whether S3 dedup is active (OFF = byte-for-byte pre-S3 behavior)."""
    return _heartbeat_dedup_enabled


def _heartbeat_quiet(row: dict) -> bool:
    """S3: True when a review row's body should be skipped_quiet (flag-gated).

    Quiet when the body is the bare HEARTBEAT_OK token, or identical to the body
    last delivered for this followup. OFF -> always False."""
    if not _heartbeat_dedup_enabled:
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
          kind TEXT NOT NULL CHECK (kind IN ('reminder','review')),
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
          steps_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_followup_open ON ctl_followup(state, due_at);
        CREATE INDEX IF NOT EXISTS idx_followup_review ON ctl_followup(state, last_fired_at);
        """
    )
    _ensure_steps_column(conn)


def _ensure_steps_column(conn: sqlite3.Connection) -> None:
    """ALTER path for DBs created before steps_json existed (the canonical
    SCHEMA_SQL reconcile adds it on fresh opens; this covers the in-process
    connection that predates the schema bump)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ctl_followup)")}
    if "steps_json" not in cols:
        conn.execute("ALTER TABLE ctl_followup ADD COLUMN steps_json TEXT")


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
        created_by: str = "agent-proposal",
        provenance: dict | None = None, now: float | None = None,
        full: bool = False):
    """Register one follow-up. Reminder needs ``due_at``; review needs
    ``period_s`` or an ``rrule`` (B4). Rings the ticker wake seam (go Вл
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
    ensure_schema(conn)
    fid = _new_id(conn, "fup")
    with conn:
        conn.execute(
            """INSERT INTO ctl_followup
               (followup_id, kind, scope_task, scope_project, text, due_at,
                period_s, rrule, state, recipient, repeat_beats, max_repeats,
                created_by, created_at, provenance_json, steps_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (fid, kind, scope_task, scope_project, text, due_at, period_s, rrule,
             "pending", recipient, repeat_beats, max_repeats, created_by, now,
             json.dumps(provenance, ensure_ascii=False) if provenance else None,
             steps_json))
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
        out["reason"] = "in flight: dispatched task open (task_state=%s)" % task_state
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

    def sink(receipt: dict) -> bool:
        ok, text = receipt.get("ok"), str(receipt.get("text") or "")
        if ok is False:
            return False
        text = text.strip()
        if not text:
            return False
        agent_events.ensure_schema(conn)
        agent_events.enqueue(conn, kind=agent_events.FOLLOWUP_WAKE_KIND,
                             payload={"text": text})
        return True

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


def _deliver_one(receipt: dict, deliver) -> bool:
    """One send attempt with a ``{"text": ...}`` receipt (live_ports contract:
    default_deliver unwraps the receipt itself; gateway deliver_fn gets text).
    True = transport accepted; False/exception = retryable."""
    try:
        return bool(deliver(receipt))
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


def _fire_session_row(conn: sqlite3.Connection, row: dict, deliver, now: float) -> str | None:
    """Session-scope agent follow-up (wake-note class): a headless ctl_task
    has no owner lane to inherit from a session id. Defect class closed
    24.11: before this branch every auto-scoped ('session:<id>') row died in
    the LookupError->done closure having never fired (since 21.11 all
    tool-registered wakes silently died exactly this way).

    TZ controller-wake-syscalls v1 (S2): ``deliver`` is the AGENT channel —
    the sink wired by the caller, or the durable agent-event ledger when no
    sink exists. The wake text is machine text: it never enters the user's
    chat body.

    Reminder: fires once, closes on an accepted send (the wake text is
    self-contained; there is no dispatched task to await an ack from).
    Review: each accepted send advances the period window; the row closes at
    ``max_repeats`` cycles. A refused send still restarts the window (a broken
    transport must not be hammered every scan) but keeps the row pending.
    """
    rid = row["followup_id"]
    text = f"[controller] {row['kind']} {rid}: {row['text']}"
    ok = _deliver_one({"text": text}, deliver)
    cycles = row["retries"] + (1 if ok and row["kind"] == "review" else 0)
    exhausted = (row["kind"] == "review"
                 and cycles >= (row["max_repeats"] or DEFAULT_MAX_REPEATS))
    with conn:
        if ok and (row["kind"] == "reminder" or exhausted):
            conn.execute(
                "UPDATE ctl_followup SET state='done', last_fired_at=?, retries=?,"
                " dispatch_ref='agent-channel' WHERE followup_id=?", (now, cycles, rid))
        else:
            conn.execute(
                "UPDATE ctl_followup SET last_fired_at=?, retries=?"
                " WHERE followup_id=?", (now, cycles, rid))
    return rid if ok else None


def _fire_agent_row(conn: sqlite3.Connection, row: dict, deliver, agent_deliver,
                    now: float) -> str | None:
    """Agent-recipient fire (TZ controller-wake-syscalls v1). Returns rid if fired.

    Delivery-level filter (S2/E): agent-directed wakes go through
    ``agent_deliver`` — NEVER the user's chat. When no sink is wired the
    fallback is the durable agent-event ledger (``ctl_agent_event``): the
    consequence is queued, not lost, and never leaks into the user's message
    body. Chat keeps the user-recipient alert class only."""
    rid = row["followup_id"]
    if str(row["scope_task"] or "").startswith("session:"):
        return _fire_session_row(conn, row, agent_deliver, now)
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
    fired: list[str] = []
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
                    or (row["kind"] == "reminder" and row["state"] == "awaiting_ack")
                    or (row["kind"] == "review" and now >= base + (row["period_s"] or 0))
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
    return fired
