"""controller.model — durable entities for managed autonomy (spec §12–16, 24, 36).

Tables live in state.db under the ctl_* prefix, created by the canonical SCHEMA_SQL
(hermes_state_common). Connection reuses the async_delegation precedent: open_db +
reconcile_state_schema, no second DDL authority.

Task state and Run status are SEPARATE columns on SEPARATE rows — a task may be
cancelled while its run is still interrupt_requested (spec §15).

Every mutation goes through here or through transitions.py; nothing outside writes
these tables. Idempotency: ctl_event.idempotency_key UNIQUE — a duplicate delivery
is absorbed, not replayed (spec §23).
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path


def _connect() -> sqlite3.Connection:
    """Canonical opener: same barriers/authority as async_delegation (state.db)."""
    from hermes_constants import get_hermes_home
    from hermes_cli.sqlite_util import open_db
    from hermes_state_repair import apply_durability_barriers
    from hermes_state_schema import reconcile_state_schema

    path = get_hermes_home() / "state.db"

    def initialize(conn: sqlite3.Connection) -> None:
        apply_durability_barriers(conn)
        reconcile_state_schema(conn)

    return open_db(path, db_label="state.db (controller)", busy_timeout_ms=10_000,
                   wal=False, row_factory=sqlite3.Row, initialize=initialize)


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    """Tests pass an explicit temp path (raw SCHEMA_SQL from hermes_state_common)."""
    if db_path is not None:
        from hermes_state_common import SCHEMA_SQL
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(SCHEMA_SQL)
        return conn
    return _connect()


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


# ---- tasks ----------------------------------------------------------------

def create_task(conn, *, owner: str, workdir: str, goal: str, project_id: str = "",
                kanban_ref: str | None = None, position: str = "tail") -> str:
    """position='head' jumps the queue (priority = max+1 among ready/running in this
    workdir), 'tail' (default) queues FIFO at the back. Priority lives in the contract,
    equal priorities keep strict FIFO (queue.py sorts by -priority, updated_at)."""
    if position not in ("head", "tail"):
        raise ValueError(f"unknown queue position: {position}")
    tid = new_id("task")
    now = time.time()
    conn.execute("INSERT INTO ctl_task VALUES (?,?,?,?,?,?,?,?,?,?)",
                 (tid, owner, project_id, str(Path(workdir).resolve()), goal, "draft", 1,
                  kanban_ref, now, now))
    conn.execute(
        "INSERT INTO ctl_contract_revision (task_id,version,change_class,fields,supersedes,agreed_at)"
        " VALUES (?,?,?,?,?,?)",
        (tid, 1, "MATERIAL",
         json.dumps(_empty_contract(goal, priority=_position_priority(conn, workdir, position)),
                    ensure_ascii=False), None, None))
    conn.commit()
    return tid


def _position_priority(conn, workdir: str, position: str) -> float:
    """head = one above every live task in the scope; tail = one below (keeps FIFO at 0
    for the common case since default priority is 0)."""
    row = conn.execute(
        "SELECT MIN(CAST(json_extract(fields,'$.priority') AS REAL)) lo,"
        " MAX(CAST(json_extract(fields,'$.priority') AS REAL)) hi"
        " FROM ctl_task t JOIN ctl_contract_revision c"
        "   ON c.task_id=t.task_id AND c.version=t.contract_version"
        " WHERE t.workdir=? AND t.state IN ('ready','running')",
        (str(Path(workdir).resolve()),)).fetchone()
    if position == "head":
        return (row["hi"] or 0) + 1
    lo = row["lo"]
    return (lo - 1) if lo is not None and lo < 0 else 0.0


def _empty_contract(goal: str, priority: float = 0.0) -> dict:
    return {"goal": goal, "priority": priority, "acceptance": [], "decisions": [], "allowed_actions": [],
            "approval_required": [], "restrictions": [], "facts": [], "hypotheses": [],
            "proposals": [], "open_questions": [], "input_artifacts": [], "dependencies": [],
            "start_conditions": [], "budgets": {}, "stop_conditions": [],
            "reclassification_rules": [], "notify_channel": "",
            "validation_cmd": ""}


def set_priority(conn, task_id: str, *, head: bool) -> None:
    """Move a task in its scope's queue via contract priority (editorial revision —
    no re-agreement). head=above all live tasks, tail=min-1 (keeps FIFO below)."""
    row = conn.execute("SELECT t.workdir, t.state FROM ctl_task t WHERE t.task_id=?",
                       (task_id,)).fetchone()
    if row is None:
        raise LookupError(f"no such task: {task_id}")
    if row["state"] not in ("draft", "ready"):
        raise ValueError(f"cannot requeue a {row['state']} task")
    p = _position_priority(conn, row["workdir"], "head" if head else "tail")
    cur = conn.execute("SELECT fields FROM ctl_contract_revision WHERE task_id=? AND version=("
                       "SELECT MAX(version) FROM ctl_contract_revision WHERE task_id=?)",
                       (task_id, task_id)).fetchone()
    fields = json.loads(cur["fields"] or "{}")
    fields["priority"] = p
    revise_contract(conn, task_id, fields, "EDITORIAL")


def get_task(conn, task_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM ctl_task WHERE task_id=?", (task_id,)).fetchone()


def set_task_state(conn, task_id: str, state: str) -> None:
    conn.execute("UPDATE ctl_task SET state=?, updated_at=? WHERE task_id=?",
                 (state, time.time(), task_id))
    conn.commit()


# ---- contracts --------------------------------------------------------------

def revise_contract(conn, task_id: str, fields: dict, change_class: str) -> int:
    """MATERIAL needs agreement before it authorises work; editorial/detail chain silently."""
    cur = conn.execute("SELECT MAX(version) v FROM ctl_contract_revision WHERE task_id=?",
                       (task_id,)).fetchone()
    nxt = (cur["v"] or 0) + 1
    conn.execute(
        "INSERT INTO ctl_contract_revision (task_id,version,change_class,fields,supersedes,agreed_at)"
        " VALUES (?,?,?,?,?,?)",
        (task_id, nxt, change_class, json.dumps(fields, ensure_ascii=False),
         cur["v"], time.time() if change_class != "MATERIAL" else None))
    conn.execute("UPDATE ctl_task SET contract_version=?, updated_at=? WHERE task_id=?",
                 (nxt, time.time(), task_id))
    if cur["v"]:
        # V-O9: the supersede chain mirrors to a causal edge in the same transaction.
        from .causal import link as _causal_link
        _causal_link(conn, frm=f"rev:{task_id}@{cur['v']}", to=f"rev:{task_id}@{nxt}",
                     kind="supersedes", commit=False, strict=False)
    conn.commit()
    return nxt


def current_contract(conn, task_id: str) -> dict:
    row = conn.execute(
        "SELECT * FROM ctl_contract_revision WHERE task_id=? ORDER BY version DESC LIMIT 1",
        (task_id,)).fetchone()
    return json.loads(row["fields"]) if row else {}


_CONTRACT_ANCHOR_MAX_CHARS = 1200


def render_contract_anchor(conn, task_id: str) -> str:
    """Standing acceptance block for compaction summaries (mechanism concept from
    the donor's renderTaskAnchor): acceptance criteria + machine validation_cmd +
    restrictions, so a post-compaction worker keeps the criteria without a DB
    re-read. '' when the task has no contract (or nothing worth anchoring)."""
    c = current_contract(conn, task_id)
    if not c:
        return ""
    lines: list[str] = []
    acc = c.get("acceptance")
    acc = [str(a) for a in acc if isinstance(a, str)] if isinstance(acc, list) else []
    if acc:
        lines.append("Acceptance criteria:")
        lines.extend(f"- {a}" for a in acc)
    vcmd = str(c.get("validation_cmd") or "")
    if vcmd:
        lines.append(f"Validation command (machine predicate): {vcmd}")
    rest = c.get("restrictions")
    rest = [str(r) for r in rest if isinstance(r, str)] if isinstance(rest, list) else []
    if rest:
        lines.append("Restrictions:")
        lines.extend(f"- {r}" for r in rest)
    if not lines:
        return ""
    return "\n".join(lines)[:_CONTRACT_ANCHOR_MAX_CHARS]


def material_agreed(conn, task_id: str) -> bool:
    row = conn.execute(
        "SELECT agreed_at FROM ctl_contract_revision WHERE task_id=? ORDER BY version DESC LIMIT 1",
        (task_id,)).fetchone()
    return bool(row and row["agreed_at"])


def agree_contract(conn, task_id: str) -> None:
    conn.execute("UPDATE ctl_contract_revision SET agreed_at=? WHERE task_id=? AND version=("
                 "SELECT MAX(version) FROM ctl_contract_revision WHERE task_id=?)",
                 (time.time(), task_id, task_id))
    conn.commit()


# ---- autonomy permission (spec §7, §36) ------------------------------------

def get_permission(conn, scope: str) -> dict:
    row = conn.execute("SELECT * FROM ctl_autonomy_permission WHERE scope=?", (scope,)).fetchone()
    if not row:
        return {"scope": scope, "enabled": 0, "execution_epoch": 0, "granted_via": None}
    return dict(row)


def set_permission(conn, scope: str, *, enabled: bool, granted_via: str) -> dict:
    """Enable/resume bumps the epoch: grants issued under an older epoch are dead (§36).
    Grant source is closed-world: doc text ('doc') can never appear here (§45)."""
    if granted_via not in {"user-command", "recovered-autonomous", "reconcile"}:
        raise ValueError(f"illegal autonomy grant source: {granted_via}")
    cur = get_permission(conn, scope)
    epoch = cur["execution_epoch"] + 1
    conn.execute(
        "INSERT INTO ctl_autonomy_permission VALUES (?,?,?,?,?)"
        " ON CONFLICT(scope) DO UPDATE SET enabled=excluded.enabled,"
        " execution_epoch=excluded.execution_epoch, granted_via=excluded.granted_via,"
        " updated_at=excluded.updated_at",
        (scope, 1 if enabled else 0, epoch, granted_via, time.time()))
    conn.commit()
    return get_permission(conn, scope)


# ---- events -----------------------------------------------------------------

def emit(conn, *, kind: str, origin: str, task_id: str | None = None,
         payload: dict | None = None, idempotency_key: str | None = None) -> str | None:
    """Returns event_id, or None when a duplicate (same idempotency_key) was absorbed."""
    eid = new_id("evt")
    try:
        conn.execute("INSERT INTO ctl_event VALUES (?,?,?,?,?,?,?)",
                     (eid, time.time(), kind, task_id, origin,
                      json.dumps(payload or {}, ensure_ascii=False), idempotency_key))
        if task_id:
            # S2.4 (ТЗ thinking-enable): every task-bound event is `about` its
            # task in the causal graph — the worker brief reader (workers.
            # _consequences) walks exactly these edges. Direction is
            # subject→event: the writer contract orders edges predecessor→
            # consequence and the task always predates the event about it.
            # strict=False: a rejected bookkeeping edge never sinks the event.
            from .causal import link as _causal_link
            _causal_link(conn, frm=f"task:{task_id}", to=f"ctl:{eid}",
                         kind="about", commit=False, strict=False)
        conn.commit()
        return eid
    except sqlite3.IntegrityError:
        return None  # duplicate delivery — side effect must not repeat


# ---- runs -------------------------------------------------------------------

def start_run(conn, *, task_id: str, step_id: str, contract_version: int,
              execution_epoch: int, worker_id: str = "",
              input_artifacts: list | None = None, authority: list | None = None,
              attempt: int = 1) -> str:
    rid = new_id("run")
    conn.execute(
        "INSERT INTO ctl_run (run_id,task_id,step_id,attempt,worker_id,contract_version,"
        "execution_epoch,input_artifacts,authority,run_status,started_at,ended_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL)",
        (rid, task_id, step_id, attempt, worker_id, contract_version,
         execution_epoch, json.dumps(input_artifacts or []),
         json.dumps(authority or []), "starting", time.time()))
    conn.commit()
    return rid


RUN_STATUSES = {"starting", "running", "interrupt_requested", "interrupted",
                "finished", "failed", "unknown"}


def set_run_status(conn, run_id: str, status: str) -> None:
    assert status in RUN_STATUSES, status
    ended = time.time() if status in {"finished", "failed", "interrupted", "unknown"} else None
    conn.execute("UPDATE ctl_run SET run_status=?, ended_at=COALESCE(?, ended_at) WHERE run_id=?",
                 (status, ended, run_id))
    conn.commit()


def record_run_process(conn, run_id: str, pid: int, pgid: int | None) -> None:
    """Stamp the spawned worker's pid/pgid on the run row (DB-anchored: the
    ticker's adopt/reap and pump_lock takeover read it after a restart)."""
    conn.execute("UPDATE ctl_run SET worker_pid=?, worker_pgid=? WHERE run_id=?",
                 (pid, pgid, run_id))
    conn.commit()


# ---- budgets (spec §41) ------------------------------------------------------

def add_budget(conn, task_id: str, metric: str, amount: float = 1) -> dict:
    conn.execute("INSERT INTO ctl_budget_counter(task_id, metric, used) VALUES (?,?,?)"
                 " ON CONFLICT(task_id, metric) DO UPDATE SET used = used + excluded.used",
                 (task_id, metric, amount))
    conn.commit()
    return dict(conn.execute("SELECT * FROM ctl_budget_counter WHERE task_id=? AND metric=?",
                             (task_id, metric)).fetchone())


def set_budget(conn, task_id: str, metric: str, limit_value: float) -> dict:
    """Set/replace the limit only (go Вл 09.11): before this no code path ever
    WROTE limit_value — the guard read it, found NULL, and budget_exhausted was
    vacuously False. Upsert keeps consumption (used) intact."""
    conn.execute("INSERT INTO ctl_budget_counter(task_id, metric, used, limit_value)"
                 " VALUES(?,?,0,?)"
                 " ON CONFLICT(task_id, metric) DO UPDATE SET limit_value=excluded.limit_value",
                 (task_id, metric, float(limit_value)))
    conn.commit()
    return dict(conn.execute("SELECT * FROM ctl_budget_counter WHERE task_id=? AND metric=?",
                             (task_id, metric)).fetchone())


def apply_contract_budgets(conn, task_id: str, contract_version: int) -> None:
    """Make the contract's agreed ``budgets`` real when the task enters running
    (go Вл 09.11). Idempotent: re-entry re-writes the same agreed limit, never
    rewinds ``used``. Non-numeric limits are skipped, not fatal."""
    row = conn.execute("SELECT fields FROM ctl_contract_revision WHERE task_id=? AND version=?",
                       (task_id, contract_version)).fetchone()
    if row is None:
        return
    import json
    budgets = json.loads(row["fields"] or "{}").get("budgets") or {}
    for metric, lim in budgets.items():
        try:
            set_budget(conn, task_id, str(metric), float(lim))
        except (TypeError, ValueError):
            continue


def budget_exhausted(conn, task_id: str, metric: str) -> bool:
    row = conn.execute("SELECT used, limit_value FROM ctl_budget_counter WHERE task_id=? AND metric=?",
                       (task_id, metric)).fetchone()
    return bool(row and row["limit_value"] is not None and row["used"] >= row["limit_value"])


def block_on_budget_exhausted(conn, task_id: str, metric: str,
                              origin: str = "controller") -> bool:
    """S1.4 (TЗ thinking-enable): a spent limit is a VISIBLE stop, not a silent
    stall. running -> blocked (the deterministic transition) + one ctl_event
    row (the alert, idempotent per limit value). No-op when the task is not
    running — the barrier keeps refusing calls regardless, and re-blocking is
    not legal on a parked task. Returns True when the stop happened here."""
    from . import transitions
    t = get_task(conn, task_id)
    if t is None or t["state"] != "running":
        return False
    row = conn.execute("SELECT used, limit_value FROM ctl_budget_counter"
                       " WHERE task_id=? AND metric=?", (task_id, metric)).fetchone()
    used, limit = (row["used"], row["limit_value"]) if row else (None, None)
    transitions.transition(conn, task_id, "blocked",
                           basis=f"budget {metric} exhausted ({used}/{limit})")
    emit(conn, kind="budget-blocked", origin=origin, task_id=task_id,
         payload={"metric": metric, "used": used, "limit": limit},
         idempotency_key=f"budget-blocked:{task_id}:{metric}:{limit}")
    return True


# ---- steps / artifacts / reviews --------------------------------------------

def add_step(conn, task_id: str, kind: str, title: str, *, checkpoint: bool = True,
             depends_on: list | None = None, accept: dict | None = None,
             check_cmd: str | None = None) -> str:
    sid = new_id("step")
    # Named columns: the positional INSERT broke the day ctl_step gained `brief`
    # (S2.3) — a schema reconcile must not depend on column ORDER of the VALUES.
    # M1 (TZ-memdoor-5090): `accept` is a validated target spec or NULL; the
    # column stays NULL-and-unread for every legacy caller (flag-off identity).
    # TZ controller-wake-syscalls v1 (B): `check_cmd` is the detector command of
    # a check step (NULL for legacy steps) — the pump's pre-LLM pre-gate runs it.
    conn.execute("INSERT INTO ctl_step (step_id, task_id, kind, title, status,"
                 " checkpoint, depends_on, accept, check_cmd)"
                 " VALUES (?,?,?,?,?,?,?,?,?)",
                 (sid, task_id, kind, title, "pending", 1 if checkpoint else 0,
                  json.dumps(depends_on or []),
                  json.dumps(accept) if accept else None,
                  check_cmd))
    conn.commit()
    return sid


def finish_step(conn, step_id: str, status: str = "done") -> dict | None:
    """Close a step. Returns None for the plain transition (every legacy call
    site — byte-identical behavior). With M1 ON and the step carrying an
    accept target, a done-close routes through the target guard: the step only
    sticks as done when its own check passes; a failing target reopens it as
    pending and returns {"ok": False, ...evidence}."""
    if status == "done":
        from controller.target_accept import target_accept_enabled
        if target_accept_enabled():
            row = conn.execute(
                "SELECT s.accept, s.task_id, t.workdir FROM ctl_step s"
                " JOIN ctl_task t ON t.task_id = s.task_id"
                " WHERE s.step_id=?", (step_id,)).fetchone()
            if row is not None and row["accept"]:
                from controller import target_accept
                verdict = target_accept.try_close(
                    conn, step_id=step_id, task_id=row["task_id"],
                    workdir=row["workdir"] or ".", accept_raw=row["accept"],
                    origin="finish_step")
                if not verdict["ok"]:
                    conn.execute("UPDATE ctl_step SET status='pending'"
                                 " WHERE step_id=?", (step_id,))
                    conn.commit()
                    verdict["stored"] = "pending"
                    return verdict
                conn.execute("UPDATE ctl_step SET status=? WHERE step_id=?",
                             (status, step_id))
                conn.commit()
                return verdict
    conn.execute("UPDATE ctl_step SET status=? WHERE step_id=?", (status, step_id))
    conn.commit()
    return None


def set_step_brief(conn, step_id: str, brief: str) -> None:
    """S2.3 (TЗ thinking-enable): persist an analyzer-revised brief for the step.
    workers._brief() prefers it over the title on the next dispatch — the
    'corrected text' the strategy promises finally lands somewhere durable."""
    conn.execute("UPDATE ctl_step SET brief=? WHERE step_id=?", (brief, step_id))
    conn.commit()


# ---- step preemption (PR-A: paused/resume for ctl steps) --------------------
#
# A running worker marks its step 'in_progress'; an out-of-band preempt (scheduler via
# control socket) flips in_progress -> paused WITHOUT letting the turn finish, storing the
# handoff note ("чем занимался, на какой тулзе встал") in a step_paused event so the next
# dispatch resumes cheaply instead of re-narrating. resume_step puts it back to pending —
# queue.next_step picks only 'pending', so paused steps are invisible to dispatch until
# resumed. Each flip is a compare-and-set under BEGIN IMMEDIATE with a post-write
# read-back: the preempt never trusts the worker's exit status for what the step's real
# state became underneath it.

STEP_STATUSES = frozenset({"pending", "in_progress", "paused", "done", "blocked", "failed"})


def get_step(conn, step_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM ctl_step WHERE step_id=?", (step_id,)).fetchone()


def _set_step_status_cas(conn, step_id: str, *, expect: str, new: str,
                         task_id: str | None = None, note: str = "",
                         event_kind: str | None = None) -> dict:
    assert new in STEP_STATUSES, new
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT status, task_id FROM ctl_step WHERE step_id=?",
                           (step_id,)).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            return {"ok": False, "step_id": step_id, "stored": None,
                    "error": f"unknown step {step_id!r}"}
        stored = row["status"]
        if stored != expect:
            conn.execute("ROLLBACK")
            return {"ok": False, "step_id": step_id, "stored": stored, "expected": expect}
        conn.execute("UPDATE ctl_step SET status=? WHERE step_id=?", (new, step_id))
        if note and event_kind:
            conn.execute(
                "INSERT INTO ctl_event VALUES (?,?,?,?,?,?,?)",
                (new_id("evt"), time.time(), event_kind,
                 task_id or row["task_id"], "controller",
                 json.dumps({"step_id": step_id, "handoff": note}, ensure_ascii=False),
                 None))
        actual = conn.execute("SELECT status FROM ctl_step WHERE step_id=?",
                              (step_id,)).fetchone()
        if actual is None or actual["status"] != new:
            conn.execute("ROLLBACK")
            return {"ok": False, "step_id": step_id,
                    "stored": actual["status"] if actual else None,
                    "error": "read-back mismatch after CAS"}
        conn.commit()
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    return {"ok": True, "step_id": step_id, "stored": new, "previous": stored,
            "task_id": row["task_id"]}


def mark_step_in_progress(conn, step_id: str) -> dict:
    """Worker-side dispatch claim: pending -> in_progress (CAS)."""
    return _set_step_status_cas(conn, step_id, expect="pending", new="in_progress")


def pause_step(conn, step_id: str, *, note: str = "", task_id: str | None = None) -> dict:
    """Out-of-band preempt: in_progress -> paused + handoff note (CAS). A step already
    paused externally (or finished) reports ok:false with the stored status — the
    scheduler acts on the READ-BACK state, never on the worker's exit status."""
    return _set_step_status_cas(conn, step_id, expect="in_progress", new="paused",
                                task_id=task_id, note=note, event_kind="step_paused")


def resume_step(conn, step_id: str) -> dict:
    """Return a paused step to dispatch: paused -> pending (CAS). Re-anchoring (fresh
    contract text + the stored handoff note) happens at the next dispatch, see
    loop.run_cycle / paused_handoff_note."""
    return _set_step_status_cas(conn, step_id, expect="paused", new="pending")


def unstick_step(conn, step_id: str) -> dict:
    """Worker ended normally (fail/revise path) — release an in_progress claim back to
    pending so the step stays dispatchable (CAS)."""
    return _set_step_status_cas(conn, step_id, expect="in_progress", new="pending")


def reopen_step(conn, step_id: str) -> dict:
    """Verification revalidation (TЗ thinking-enable S1.3): the contract's machine
    predicate failed on the task's output — the finished checkpoint step goes back
    to pending so the loop re-runs it (revise semantics at task level; the step
    budget bounds the attempts)."""
    return _set_step_status_cas(conn, step_id, expect="done", new="pending")


def paused_handoff_note(conn, step_id: str) -> str:
    """The newest step_paused handoff for a step ('' when none) — the cheap-resume text
    the re-anchored worker receives instead of re-narrating its interrupted turn."""
    row = conn.execute(
        "SELECT payload FROM ctl_event WHERE kind='step_paused'"
        " AND json_extract(payload,'$.step_id')=? ORDER BY ts DESC LIMIT 1",
        (step_id,)).fetchone()
    if row is None:
        return ""
    try:
        return str(json.loads(row["payload"]).get("handoff") or "")
    except (ValueError, TypeError):
        return ""


def add_artifact(conn, task_id: str, run_id: str, kind: str, payload: dict) -> str:
    aid = new_id("art")
    conn.execute("INSERT INTO ctl_artifact_revision VALUES (?,?,?,?,?,?)",
                 (aid, task_id, run_id, kind, json.dumps(payload, ensure_ascii=False),
                  time.time()))
    conn.commit()
    return aid


def add_review(conn, step_id: str, run_id: str, artifact_hash: str, verdict: str,
               reviewer: str, detail: str = "",
               criteria_covered: list | None = None,
               diff_fingerprint: str | None = None) -> str:
    # Named columns (S2.3 lesson): schema growth must not break positional writes.
    # criteria_covered (S2.5, ТЗ thinking-enable): the acceptance-criterion
    # indices the judge claims to have verified — coverage, not confidence.
    # diff_fingerprint (T1-1): the workspace state this pass graded; a pass is
    # stale once the workspace moves and no new evidence re-verifies it.
    rid = new_id("rev")
    conn.execute("INSERT INTO ctl_review (review_id, step_id, run_id, artifact_hash,"
                 " verdict, reviewer, detail, created_at, criteria_covered,"
                 " diff_fingerprint)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?)",
                 (rid, step_id, run_id, artifact_hash, verdict, reviewer, detail,
                  time.time(),
                  json.dumps(criteria_covered) if criteria_covered is not None else None,
                  diff_fingerprint))
    conn.commit()
    return rid


def last_pass_fingerprint(conn, task_id: str) -> str | None:
    """The fingerprint bound to the task's newest stored judge pass ('' when no
    pass exists or the newest one predates fingerprint binding)."""
    row = conn.execute(
        "SELECT r.diff_fingerprint FROM ctl_review r"
        " JOIN ctl_step s ON s.step_id = r.step_id"
        " WHERE s.task_id = ? AND r.verdict = 'pass'"
        " ORDER BY r.created_at DESC LIMIT 1", (task_id,)).fetchone()
    return (row["diff_fingerprint"] if row else None)


def grant_approval(conn, task_id: str, action_class: str, contract_version: int,
                   execution_epoch: int, granted_by: str) -> str:
    aid = new_id("apr")
    conn.execute("INSERT INTO ctl_approval VALUES (?,?,?,?,?,?,?,?)",
                 (aid, task_id, contract_version, action_class, execution_epoch,
                  granted_by, time.time(), None))
    conn.commit()
    return aid


# ---- restart marker (Q5: durable cause-of-restart) ---------------------------

def mark_restart_intent(conn, reason: str = "operator") -> None:
    conn.execute("INSERT INTO ctl_kv VALUES ('restart_intent', ?)"
                 " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (reason,))
    conn.commit()


def consume_restart_intent(conn) -> str | None:
    row = conn.execute("SELECT value FROM ctl_kv WHERE key='restart_intent'").fetchone()
    if row:
        conn.execute("DELETE FROM ctl_kv WHERE key='restart_intent'")
        conn.commit()
        return row["value"]
    return None


# ---- to-do layer (intent-notes; NOT queue entries) ---------------------------
#
# ctl_todo rows are lightweight reminders. They carry no contract, no steps,
# no acceptance criteria. The pump NEVER selects from ctl_todo — only a
# human-triggered `todo_materialize` promotes one into a real ctl_task with
# a full contract. Privacy: `text` is withheld from manager/status views;
# only owner/status/deadline_hint are surfaced.

TODO_STATUSES = frozenset({"open", "materialized", "dropped"})


def todo_add(conn, *, owner: str, text: str, origin_ref: str | None = None,
            deadline_hint: str | None = None) -> str:
    """Create a to-do intent-note. Returns the new todo_id."""
    tid = new_id("todo")
    conn.execute(
        "INSERT INTO ctl_todo (todo_id, owner, text, origin_ref, deadline_hint,"
        " status, created_at, materialized_task_id)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (tid, owner, text, origin_ref, deadline_hint, "open", time.time(), None),
    )
    conn.commit()
    return tid


def todo_list(conn, owner: str | None = None, status: str | None = None,
             include_text: bool = False) -> list[dict]:
    """Return to-do entries. By default `text` is omitted (privacy: manager
    sees owner/status/deadline only). Pass include_text=True for the owner's
    own full view."""
    cols = "todo_id, owner, status, deadline_hint, created_at, materialized_task_id"
    if include_text:
        cols += ", text, origin_ref"
    where = " WHERE 1=1"
    params: list = []
    if owner:
        where += " AND owner=?"
        params.append(owner)
    if status:
        where += " AND status=?"
        params.append(status)
    rows = conn.execute(
        f"SELECT {cols} FROM ctl_todo{where} ORDER BY created_at DESC",
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def todo_get(conn, todo_id: str) -> dict | None:
    """Fetch a single to-do by id (full record including text)."""
    row = conn.execute("SELECT * FROM ctl_todo WHERE todo_id=?", (todo_id,)).fetchone()
    return dict(row) if row else None


def todo_materialize(conn, todo_id: str, workdir: str, *,
                     owner: str | None = None, position: str = "tail") -> str:
    """Promote a to-do into a real controller task (draft state) in ONE
    transaction. Creates the ctl_task + contract row and back-links the
    todo. Returns the new task_id.

    Idempotent: if the todo is already materialized, returns the existing
    materialized_task_id.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT * FROM ctl_todo WHERE todo_id=?", (todo_id,)
        ).fetchone()
        if row is None:
            conn.execute("ROLLBACK")
            raise LookupError(f"no such todo: {todo_id}")
        if row["status"] == "materialized" and row["materialized_task_id"]:
            conn.execute("ROLLBACK")
            return row["materialized_task_id"]  # idempotent
        if row["status"] != "open":
            conn.execute("ROLLBACK")
            raise ValueError(f"cannot materialize todo in status {row['status']!r}")

        task_owner = owner or row["owner"]
        tid = _create_task_inline(
            conn,
            owner=task_owner,
            workdir=workdir,
            goal=f"[from todo {todo_id}] {row['text']}",
            position=position,
        )
        conn.execute(
            "UPDATE ctl_todo SET status='materialized', materialized_task_id=?"
            " WHERE todo_id=?",
            (tid, todo_id),
        )
        # V-O9: the todo (decision to do X) causes the task born from it.
        from .causal import link as _causal_link
        _causal_link(conn, frm=f"todo:{todo_id}", to=f"task:{tid}",
                     kind="causes", commit=False, strict=False)
        conn.commit()
        return tid
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def _create_task_inline(conn, *, owner: str, workdir: str, goal: str,
                       position: str = "tail") -> str:
    """Inline task creation (avoids create_task, which commits mid-transaction).
    Used by todo_materialize so task+contract+todo-backlink land in one commit."""
    if position not in ("head", "tail"):
        raise ValueError(f"unknown queue position: {position}")
    tid = new_id("task")
    now = time.time()
    conn.execute(
        "INSERT INTO ctl_task VALUES (?,?,?,?,?,?,?,?,?,?)",
        (tid, owner, "", str(Path(workdir).resolve()), goal, "draft", 1, None, now, now),
    )
    conn.execute(
        "INSERT INTO ctl_contract_revision (task_id,version,change_class,fields,supersedes,agreed_at)"
        " VALUES (?,?,?,?,?,?)",
        (tid, 1, "MATERIAL",
         json.dumps(_empty_contract(goal, priority=0.0), ensure_ascii=False),
         None, None),
    )
    return tid


def todo_drop(conn, todo_id: str) -> None:
    """Mark a to-do as dropped (soft delete; the row is kept for audit)."""
    row = conn.execute("SELECT status FROM ctl_todo WHERE todo_id=?", (todo_id,)).fetchone()
    if row is None:
        raise LookupError(f"no such todo: {todo_id}")
    if row["status"] == "materialized":
        raise ValueError("cannot drop a materialized todo; cancel the task instead")
    conn.execute("UPDATE ctl_todo SET status='dropped' WHERE todo_id=?", (todo_id,))
    conn.commit()
