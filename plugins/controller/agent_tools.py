"""Agent-facing tool surface of the controller (spec: docs/controller.md).

The passive layer (hook gates + skill) stops agents from doing the wrong thing;
these tools let a healthy agent DO controller work itself: see the queue,
propose tasks (which park in draft until a human "иди" agrees the contract),
close its own steps with read-back, and report a block through the authoritative
transition path instead of raw SQL.

All handlers go through controller.model / controller.transitions — the same
functions the pump and the operator commands use. No handler writes ctl_* SQL
directly except read-back SELECTs. Registration is gated by controller.enabled
(check_fn), so the tools are invisible to non-enabled profiles.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("controller.tools")

_lock = threading.RLock()


def _out(**payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _err(msg: str) -> str:
    return _out(ok=False, error=msg)


def _conn():
    from controller import model
    return model.connect()


def _check_dep_cycle(deps: list[str]) -> list[str] | None:
    """Check whether the proposed dependency list contains a circular chain.

    Uses the planning graph's BLOCKED_BY edges to detect cycles among the
    given task_ids.  Returns the cycle path (e.g. ["A", "B", "A"]) if found,
    or None if acyclic (or graph unavailable).

    A cycle among deps means: dep_i can reach dep_j through existing edges,
    AND dep_j can reach dep_i (mutual reachability = cycle).

    Phase A / A4: graceful degradation — if Ladybug is not available or the
    graph is empty, returns None (no false blocks on missing infrastructure).
    """
    if len(deps) < 2:
        return None  # Single dep or no deps can't form a cycle among themselves

    try:
        import os
        hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
        ladybug_path = os.path.join(hermes_home, "planning_graph.lbug")
        if not os.path.exists(ladybug_path):
            return None  # No graph yet — cannot check, don't block

        from gateway.planning_graph import PlanningGraph
        graph = PlanningGraph(ladybug_path)
        try:
            def _can_reach(start: str, target: str) -> bool:
                """BFS from start following BLOCKED_BY; return True if target reached."""
                visited: set[str] = set()
                queue: list[str] = [start]
                while queue:
                    current = queue.pop(0)
                    if current == target:
                        return True
                    if current in visited:
                        continue
                    visited.add(current)
                    try:
                        child_deps = graph.get_task_dependencies(current)
                    except Exception:
                        continue
                    for child in child_deps:
                        if child not in visited:
                            queue.append(child)
                return False

            # Check mutual reachability among deps
            for i, dep_a in enumerate(deps):
                for dep_b in deps[i + 1:]:
                    # Cycle exists if dep_a reaches dep_b AND dep_b reaches dep_a
                    if _can_reach(dep_a, dep_b) and _can_reach(dep_b, dep_a):
                        return [dep_a, dep_b, dep_a]

            return None  # No cycle found
        finally:
            graph.close()
    except Exception as e:
        # Graceful degradation: if the graph is unavailable, don't block enqueue
        logger.debug(f"_check_dep_cycle: graph unavailable, skipping: {e}")
        return None


def _task_row(conn, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT task_id, owner, project_id, workdir, goal, state, contract_version,"
        " updated_at FROM ctl_task WHERE task_id=?", (task_id,)).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------- handlers ----

def _fleet_subsystems() -> list[dict]:
    """FULL subsystem catalog for agents (core + bundles + optional layers).
    Read-only best-effort: hermes_cli/config layers are always importable in
    the gateway, but ctl_status must stay honest if they ever fail."""
    try:
        from hermes_cli.feature_bundles import subsystem_catalog
        return subsystem_catalog()
    except Exception as exc:                       # pragma: no cover
        logger.debug("subsystem catalog unavailable: %s", exc)
        return []


def ctl_status(args: dict, **_: Any) -> str:
    """Queue snapshot: tasks (+steps when a task_id is given) and the epoch."""
    task_id = str(args.get("task_id") or "").strip()
    scope = str(args.get("workdir") or "").strip()
    with _lock, _conn() as conn:
        from controller import model
        # One deferred read transaction: every row below comes from a single
        # consistent snapshot; as_of stamps the moment that snapshot opened.
        conn.execute("BEGIN")
        as_of = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if task_id:
            task = _task_row(conn, task_id)
            if task is None:
                return _err(f"unknown task_id {task_id!r}")
            steps = conn.execute(
                "SELECT step_id, kind, title, status FROM ctl_step"
                " WHERE task_id=? ORDER BY rowid", (task_id,)).fetchall()
            events = conn.execute(
                "SELECT ts, kind, origin, payload FROM ctl_event WHERE task_id=?"
                " ORDER BY ts DESC LIMIT 8", (task_id,)).fetchall()
            return _out(ok=True, as_of=as_of,
                        permission=model.get_permission(conn, task["workdir"]),
                        task=task,
                        contract=model.current_contract(conn, task_id),
                        steps=[dict(s) for s in steps],
                        recent_events=[dict(e) for e in events],
                        events_note=("recent_events is the newest 8 rows; an empty list "
                                     "means no events exist OR they failed to load — "
                                     "treat as absence of evidence, not evidence of absence"))
        perms = [dict(r) for r in conn.execute(
            "SELECT scope, enabled, execution_epoch FROM ctl_autonomy_permission")]
        sql = ("SELECT task_id, owner, workdir, goal, state, contract_version,"
               " updated_at FROM ctl_task")
        params: list = []
        if scope:
            sql += " WHERE workdir=?"
            params.append(str(Path(scope).resolve()))
        # Fixed head of the queue (newest 50) plus one probe row for has_more:
        # an instructional tool gets an honest truncation flag, not page cursors.
        sql += " ORDER BY updated_at DESC LIMIT 51"
        rows = conn.execute(sql, params).fetchall()
        has_more = len(rows) > 50
        # Read seam for the AGENT channel (agent_events docstring): pending
        # machine material is surfaced here so any turn sees it in its tool
        # channel. Gated on the table existing — ctl_status is declared
        # read-only, so it must not CREATE anything inside the snapshot.
        agent_events_pending: list[dict] = []
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                        " AND name='ctl_agent_event'").fetchone():
            agent_events_pending = [
                dict(r) for r in conn.execute(
                    "SELECT msg_id, kind, payload, created_at FROM ctl_agent_event"
                    " WHERE state='pending' ORDER BY created_at LIMIT 20")]
        return _out(ok=True, as_of=as_of, permissions=perms,
                    tasks=[dict(r) for r in rows[:50]], has_more=has_more,
                    agent_events_pending=agent_events_pending,
                    subsystems=_fleet_subsystems(),
                    subsystems_note=("subsystems — FULL catalog of fork systems "
                                     "(category core|bundle|optional-layer): what each "
                                     "does and whether it is live. Agents reason about "
                                     "these; keys are implementation detail (owner flips "
                                     "bundles via `hermes config features <name> on|off`)."),
                    agent_events_note=("agent_events_pending is the oldest 20 pending rows; "
                                       "an empty list means no events are pending OR the "
                                       "channel table does not exist yet — treat as absence "
                                       "of evidence, not evidence of absence"))


def ctl_drain(args: dict, **_: Any) -> str:
    """Drain pending agent events (ack after visibility). Without dry_run: marks
    all pending as acked. dry_run only lists what a drain would ack."""
    dry_run = bool(args.get("dry_run", False))
    with _lock, _conn() as conn:
        from controller import agent_events
        agent_events.ensure_schema(conn)
        pending = agent_events.pending(conn)
        if dry_run:
            return _out(ok=True, dry_run=True, count=len(pending),
                        events=[dict(e) for e in pending])
        ids = [e["msg_id"] for e in pending]
        acked = agent_events.ack(conn, ids)
        return _out(ok=True, drained=acked, msg_ids=ids)


def ctl_enqueue(args: dict, **_: Any) -> str:
    """Propose a task. Lands as draft with an unagreed MATERIAL contract: the
    pump will NOT dispatch it until a human "иди" agrees — agent enqueue is a
    proposal, never a self-start."""
    goal = str(args.get("goal") or "").strip()
    workdir = str(args.get("workdir") or "").strip()
    if not goal or not workdir:
        return _err("'goal' and 'workdir' are required")
    if not Path(workdir).expanduser().exists():
        return _err(f"workdir does not exist: {workdir}")
    owner = str(args.get("owner") or "agent").strip()
    position = "head" if str(args.get("priority") or "").lower() == "head" else "tail"
    acceptance = args.get("acceptance") or []
    dependencies = args.get("dependencies") or []
    vcmd = str(args.get("validation_cmd") or "").strip()
    if not vcmd:
        return _err("validation_cmd is required (S2 decision А, Вл 26.11): a machine "
                    "command run in workdir at verifying - exit 0 is what 'done' means. "
                    "Write the acceptance criterion as code, not prose.")
    steps = args.get("steps") or []
    if not isinstance(acceptance, list) or not isinstance(steps, list):
        return _err("'acceptance' and 'steps' must be arrays")
    with _lock, _conn() as conn:
        from controller import model
        deps = [str(d) for d in dependencies]
        unknown = [d for d in deps
                   if conn.execute("SELECT 1 FROM ctl_task WHERE task_id=?",
                                   (d,)).fetchone() is None]
        if unknown:
            return _err(f"unknown dependency task_id(s): {unknown}")

        # Phase A / A4: cycle detection on the planning graph.
        # Check whether the proposed dependencies form a circular chain among
        # themselves (A→B→…→A) using the existing BLOCKED_BY edges in the
        # planning graph.  If Ladybug is unavailable or the graph is empty,
        # we fall through silently — a missing graph must not block enqueue.
        if deps:
            cycle_path = _check_dep_cycle(deps)
            if cycle_path is not None:
                return _err(
                    f"circular dependency detected among proposed deps: "
                    f"{' → '.join(cycle_path)}. "
                    f"Remove one of the dependencies to break the cycle.")

        tid = model.create_task(conn, owner=owner, workdir=workdir, goal=goal,
                                position=position)
        if acceptance or deps or vcmd:
            fields = model.current_contract(conn, tid)
            if acceptance:
                fields["acceptance"] = [str(a) for a in acceptance]
            if vcmd:
                fields["validation_cmd"] = vcmd
            if deps:
                fields["dependencies"] = deps
            model.revise_contract(conn, tid, fields, "MATERIAL")
        step_ids = []
        for s in steps:
            if not isinstance(s, dict) or not s.get("title"):
                return _err(f"each step needs a 'title' (got {s!r})")
            try:
                # M1 (TZ-memdoor-5090): optional machine target {command|file}.
                from controller.target_accept import parse_accept
                spec = parse_accept(s.get("accept"))
            except ValueError as exc:
                return _err(f"step {s['title']!r}: {exc}")
            step_ids.append(model.add_step(conn, tid, str(s.get("kind") or "generic"),
                                           str(s["title"]), accept=spec))
        return _out(ok=True, task_id=tid, state="draft", steps=step_ids,
                    note="queued as draft; dispatch waits for human agreement ('иди')")


def ctl_step_done(args: dict, **kw: Any) -> str:
    """Finish one of the caller's steps, then READ BACK the stored status —
    a step is done only when the row says so. expected_status guards against a
    concurrent session having already moved the step.

    Closing as done also files a PROPOSED verdict in the verdicts register
    (gateway/verdict_ledger): the agent's own success grade is recorded as a
    revocable row — issuer pinned to 'agent', confirmable only from outside,
    overturnable from any state — and re-injected into the session from then on."""
    # thL7 (TZ-tinyhumansai, tinyflows completion-fence): tracked work closes
    # in the parent that owns it; a delegated child returns findings instead.
    from agent.delegation_context import is_delegated_child_context
    if is_delegated_child_context():
        return _err("delegated children cannot close steps (ctl_step_done is parent-only); "
                    "return your findings and let the parent decide the transition")
    step_id = str(args.get("step_id") or "").strip()
    status = str(args.get("status") or "done").strip()
    reason = str(args.get("reason") or "").strip()
    expected = str(args.get("expected_status") or "pending").strip()
    if not step_id:
        return _err("'step_id' is required")
    if status not in ("done", "blocked", "noop"):
        return _err("status must be 'done', 'blocked' or 'noop'")
    if status == "noop" and not reason:
        # S2.2/decision-2 (Вл 21.11): noop is a judgment, not a log — the reason
        # is mandatory and lands in the ledger with a same-reason counter
        # (parametric state; escalation policy reads the counter, no graph arc).
        return _err("noop requires a reason ('осмотрелся и осознанно ничего "
                    "не сделал, потому что...')")
    if expected not in ("pending", "done", "blocked", "failed", "in_progress"):
        return _err("expected_status must be one of: pending, done, blocked, "
                    "failed, in_progress")
    with _lock, _conn() as conn:
        from controller import model
        # Write transaction opened BEFORE the check: the SELECT-then-update pair
        # is atomic across processes (sessions are separate connections), which
        # a threading lock alone cannot promise.
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT step_id, task_id, status FROM ctl_step WHERE step_id=?",
                           (step_id,)).fetchone()
        if row is None:
            return _err(f"unknown step_id {step_id!r}")
        if row["status"] != expected:
            return _out(ok=False, step_id=step_id, stored=row["status"], expected=expected,
                        error=f"precondition failed: stored={row['status']!r} != "
                              f"expected={expected!r} — re-read with ctl_status; pass "
                              f"expected_status={row['status']!r} only if re-closing is intended")
        close = model.finish_step(conn, step_id, status)
        if isinstance(close, dict) and not close["ok"]:
            # M1 target guard: the step's own machine check vetoed the close —
            # reopened as pending, evidence of what the checker said comes back.
            return _out(ok=False, step_id=step_id, status="pending",
                        task_id=row["task_id"], rc=close.get("rc"),
                        error=close.get("error", "target not held"),
                        evidence=close.get("evidence", ""),
                        tampered=close.get("tampered") or [])
        after = conn.execute("SELECT status FROM ctl_step WHERE step_id=?",
                             (step_id,)).fetchone()
        actual = after["status"] if after else "?"
        if actual != status:
            return _out(ok=False, step_id=step_id, requested=status, stored=actual,
                        error="finish_step did not stick — read-back mismatch")
        if status == "noop":
            like = reason.replace("%", r"\%").replace("_", r"\_")
            prior = conn.execute(
                "SELECT COUNT(*) FROM ctl_event WHERE task_id=? AND kind='step_noop'"
                " AND payload LIKE ?", (row["task_id"], f"%{like}%")).fetchone()[0]
            model.emit(conn, kind="step_noop", origin="agent", task_id=row["task_id"],
                       payload={"reason": reason, "step_id": step_id,
                                "same_reason_count": prior + 1})
            return _out(ok=True, step_id=step_id, status=actual,
                        task_id=row["task_id"], same_reason_count=prior + 1,
                        note="noop is a closed step (success class). Repeating the "
                             "same reason is visible in the ledger: at 3+ identical "
                             "noops the honest move is a needs_human question or a "
                             "changed basis, not another sitting.")
        # The noop branch returned above; reaching here means status == "done".
        return _out(ok=True, step_id=step_id, status=actual, task_id=row["task_id"],
                    verdict_id=_file_step_verdict(conn, kw, row, step_id, reason))


def _file_step_verdict(conn, kw: dict, row: dict, step_id: str, reason: str) -> int:
    """Best-effort: an agent success claim must exist as a row, not only as prose.
    Never fails the step close; 0 = register unavailable."""
    try:
        from gateway.verdict_ledger import propose_c
        return propose_c(
            conn, str(kw.get("session_id") or row["task_id"]), f"step {step_id}",
            reason or "closed as done",
            basis=json.dumps({"task_id": row["task_id"], "step_id": step_id, "status": "done"}))
    except Exception:
        logger.debug("ctl_step_done: verdict register unavailable", exc_info=True)
        return 0


def ctl_step_add(args: dict, **_: Any) -> str:
    """Add a step to an existing task (TZ controller-wake-syscalls v1, §2.B).
    ``check_cmd`` turns the step into a machine check: the pump's pre-gate
    runs the detector BEFORE any LLM turn — rc=0 closes the step silently,
    rc!=0 wakes the agent with the report. Returns the persisted row
    (S3 read-back: the stored step, not ``ok:true``)."""
    task_id = str(args.get("task_id") or "").strip()
    title = str(args.get("title") or "").strip()
    if not task_id or not title:
        return _err("'task_id' and 'title' are required")
    kind = str(args.get("kind") or "generic").strip()
    check_cmd = str(args.get("check_cmd") or "").strip() or None
    checkpoint = args.get("checkpoint")
    checkpoint = True if checkpoint is None else bool(checkpoint)
    with _lock, _conn() as conn:
        from controller import model
        if _task_row(conn, task_id) is None:
            return _err(f"unknown task_id {task_id!r}")
        sid = model.add_step(conn, task_id, kind, title,
                             checkpoint=checkpoint, check_cmd=check_cmd)
        row = conn.execute("SELECT * FROM ctl_step WHERE step_id=?",
                           (sid,)).fetchone()
        return _out(ok=True, row=dict(row))


def ctl_block(args: dict, **_: Any) -> str:
    """Report that a running task is stuck: transitions to 'blocked' through the
    authoritative guard path (audited in ctl_state_transition), with the reason
    in the event log. Use this instead of silently stopping."""
    task_id = str(args.get("task_id") or "").strip()
    reason = str(args.get("reason") or "").strip()
    if not task_id or not reason:
        return _err("'task_id' and 'reason' are required")
    with _lock, _conn() as conn:
        from controller import model, transitions
        task = _task_row(conn, task_id)
        if task is None:
            return _err(f"unknown task_id {task_id!r}")
        try:
            res = transitions.transition(conn, task_id, "blocked", basis=reason)
        except ValueError as exc:
            return _err(str(exc))
        model.emit(conn, kind="agent_block", origin="agent", task_id=task_id,
                   payload={"reason": reason})
        return _out(ok=True, **res)


def ctl_forecast(args: dict, **_: Any) -> str:
    """Phase B Task B5: Predict approval likelihood for a task's proposed action.

    Calls compute_approval_forecast() from controller.forecast to score the
    likelihood that this task's proposed action will be approved by a human,
    based on historical rates, contract quality, reversibility, and side effects.

    Returns:
        {
            "ok": bool,
            "score": float,        # 0.0-1.0, higher = more likely approved
            "confidence": float,   # 0.0-1.0, how certain we are
            "basis": [str],        # human-readable factors
            "reversible": bool     # can the action be undone?
        }
    """
    task_id = str(args.get("task_id") or "").strip()
    if not task_id:
        return _err("'task_id' is required")
    with _lock, _conn() as conn:
        from controller.forecast import compute_approval_forecast
        try:
            forecast = compute_approval_forecast(conn, task_id)
        except LookupError as exc:
            return _err(str(exc))
        except Exception as exc:
            logger.error("ctl_forecast failed: %s", exc, exc_info=True)
            return _err(f"forecast computation failed: {exc}")
        return _out(ok=True, **forecast)


def _ctl_todo(args: dict, **kw: Any) -> str:
    """Intent notes on the ledger (S2.2): add/list/drop. Never pump-selected —
    only a human materializes a todo into a real contract."""
    op = str(args.get("op") or "").strip()
    with _lock, _conn() as conn:
        from controller import model
        if op == "add":
            text = str(args.get("text") or "").strip()
            if not text:
                return _err("add requires text")
            owner = str(args.get("owner") or kw.get("session_id") or "agent")
            tid = model.todo_add(conn, owner=owner, text=text,
                                 origin_ref=args.get("origin_ref"),
                                 deadline_hint=args.get("deadline_hint"))
            return _out(ok=True, todo_id=tid, status="open")
        if op == "list":
            rows = model.todo_list(conn, owner=args.get("owner") or None,
                                   status=args.get("status") or None,
                                   include_text=True)
            return _out(ok=True, todos=rows, count=len(rows),
                        note="the pump never selects from ctl_todo; only a human "
                             "materializes a todo into a contracted task")
        if op == "drop":
            todo_id = str(args.get("todo_id") or "").strip()
            if not todo_id:
                return _err("drop requires todo_id")
            try:
                model.todo_drop(conn, todo_id)
            except LookupError as exc:
                return _err(str(exc))
            except ValueError as exc:
                return _err(str(exc))
            return _out(ok=True, todo_id=todo_id, status="dropped")
        return _err(f"unknown op {op!r} (use add/list/drop)")


def _ctl_decision(args: dict, **kw: Any) -> str:
    """S2.6 wake-turn outcome (ТЗ thinking-enable): the closed answer menu.
    draft lives in ctl_enqueue; here only reprioritize and noop are asserted,
    both land in the event ledger — a decision that leaves no trace is not a
    decision."""
    kind = str(args.get("kind") or "").strip().lower()
    reason = str(args.get("reason") or "").strip()
    with _lock, _conn() as conn:
        from controller import model
        if kind == "noop":
            if not reason:
                return _err("decision noop is an asserted success — reason "
                            "required (что рассмотрено и почему без действий)")
            # TZ controller-wake-syscalls v1 (§2.B): a noop said AGAINST a
            # wake-shadow task releases it to sleeping — the shadow leaves the
            # blocked list and the decide scan until its next fire. A shadow
            # that is not blocked or draft has nothing to release.
            shadow = str(args.get("task_id") or "").strip()
            if shadow:
                task = _task_row(conn, shadow)
                if task is None:
                    return _err(f"unknown task_id {shadow!r}")
                if not str(task.get("goal") or "").startswith("[followup"):
                    return _err("noop shadow-release applies to followup shadow "
                                "tasks only (goal '[followup …')")
                if task["state"] in ("sleeping", "cancelled", "completed"):
                    return _out(ok=True, kind="noop", task_id=shadow,
                                task_state=task["state"],
                                note="shadow already closed/parked; nothing to release")
                from controller import transitions
                try:
                    transitions.transition(conn, shadow, "sleeping",
                                           basis=f"decision noop: {reason[:80]}")
                except ValueError as exc:
                    return _err(f"shadow release failed: {exc}")
                after = _task_row(conn, shadow)
                if after is None:
                    return _err("shadow task vanished after release (concurrent "
                                "writer); re-read with ctl_status")
                return _out(ok=True, kind="noop", task_id=shadow,
                            task_state=after["state"],
                            note="shadow parked in sleeping: it is invisible to "
                                 "the pump and the decide scan until the next "
                                 "followup fire")
            like = reason.replace("%", r"\%").replace("_", r"\_")
            prior = conn.execute(
                "SELECT COUNT(*) FROM ctl_event WHERE kind='decision_noop'"
                " AND payload LIKE ?", (f"%{like}%",)).fetchone()[0]
            model.emit(conn, kind="decision_noop", origin="agent",
                       payload={"reason": reason, "same_reason_count": prior + 1})
            return _out(ok=True, kind="noop", same_reason_count=prior + 1,
                        note="the decide scan reads this counter with the same "
                             "threshold as step noops — sittings are surveilled, "
                             "not punished")
        if kind == "reprioritize":
            task_id = str(args.get("task_id") or "").strip()
            if not task_id:
                return _err("reprioritize requires task_id")
            head = args.get("head")
            head = True if head is None else bool(head)
            try:
                model.set_priority(conn, task_id, head=head)
            except LookupError as exc:
                return _err(str(exc))
            except ValueError as exc:
                return _err(str(exc))
            conn.commit()
            model.emit(conn, kind="decision_reprioritize", origin="agent",
                       task_id=task_id,
                       payload={"head": head, "reason": reason or "(none)"})
            from controller import wake as _wake
            _wake.notify()  # queue order changed: the pump may pick differently now
            return _out(ok=True, kind="reprioritize", task_id=task_id, head=head)
        if kind == "draft":
            return _err("draft is said with ctl_enqueue (a contract, not a "
                        "sentence); ctl_decision takes noop|reprioritize")
        return _err("unknown kind (noop|reprioritize; draft -> ctl_enqueue)")


def _periodic_kwargs(conn, args: dict, kind: str, scope_task: str,
                     text: str) -> dict:
    """L2 (TZ-memdoor-5090-v2): translate validated per-task bounds into
    followups.add kwargs. Flag-off: new args refused, created_by unchanged."""
    from controller.periodic_bounds import agent_periodic_bounds_enabled
    base = {"created_by": "agent-tool"}
    has_new = args.get("times") is not None or args.get("expiry_h") is not None
    if not agent_periodic_bounds_enabled():
        if has_new:
            raise ValueError("times/expiry_h require agent_periodic_bounds.enabled")
        return base
    import time as _time
    from controller.periodic_bounds import validate_add
    verdict = validate_add(conn, kind=kind, scope_task=scope_task, text=text,
                           due_at=args.get("due_at"),
                           period_s=args.get("period_s"),
                           rrule=args.get("rrule"), now=_time.time(),
                           times=args.get("times"), expiry_h=args.get("expiry_h"))
    if verdict.get("error"):
        raise ValueError(verdict["error"])
    if verdict.get("max_repeats") is not None:
        base["max_repeats"] = verdict["max_repeats"]
    return base


def _ctl_followup(args: dict, **kw: Any) -> str:
    """Due-date wake notes (S2.2): the ticker delivers them as events — an agent
    cannot wake itself with model text, only register a due row here.

    TZ controller-wake-syscalls v1 (§2.A, §1):
    - ``add`` returns the PERSISTED ROW (all columns), not ``ok:true`` — echo/
      row divergence is the S3 defect class; the caller sees the stored types.
    - behavior-changing fields are passed EXPLICITLY, never re-encoded:
      ``steps`` (nested list) and ``max_repeats`` reach the row as given.
      ``max_repeats`` is REQUIRED on the agent surface: an absent cap is a
      validation error, not an implicit default (§1).
    - a shadow task is created ONLY when ``steps`` are present (S1);
      wake-only rows have no queue task at all.
    - ``fire_state`` diagnoses WHY a row is (or is not) firing — no SQL to
      state.db by hand."""
    import os
    op = str(args.get("op") or "").strip()
    with _lock, _conn() as conn:
        from controller import followups
        if op == "add":
            text = str(args.get("text") or "").strip()
            kind = str(args.get("kind") or "").strip()
            if not (text and kind):
                return _err("add requires kind and text")
            # S3 (§1): no implicit defaults for behavior-changing fields —
            # the cap that changes behavior must be SAID: explicitly as
            # max_repeats, or via the L2 form (times/expiry_h). Neither given
            # = validation error, not a silent DEFAULT_MAX_REPEATS.
            explicit_mr = args.get("max_repeats")
            l2_form = args.get("times") is not None or args.get("expiry_h") is not None
            # TZ rtx5090-reflect-wake-class v1: a reflect row never exhausts
            # (the timer re-plates forever until cancelled or owner-disabled),
            # so the explicit-cap mandate is reminder/review-only.
            if explicit_mr is None and not l2_form and kind != "reflect":
                return _err("add requires an explicit repeat cap: max_repeats, or "
                            "the L2 form times/expiry_h (no implicit default, §1)")
            max_repeats: int | None = None
            if explicit_mr is not None:
                try:
                    max_repeats = int(explicit_mr)
                except (TypeError, ValueError):
                    return _err("max_repeats must be an integer")
                if max_repeats < 1:
                    return _err("max_repeats must be >= 1")
            scope_task = str(args.get("scope_task") or "").strip() \
                or os.environ.get("HERMES_CONTROLLER_TASK_ID", "") \
                or "session:" + str(kw.get("session_id") or "unknown")
            steps = args.get("steps")
            if steps is not None and not isinstance(steps, list):
                return _err("'steps' must be an array of {kind,title[,check_cmd]}")
            try:
                periodic = _periodic_kwargs(conn, args, kind, scope_task, text)
            except ValueError as exc:
                return _err(str(exc))
            if kind == "reflect":
                # TZ rtx5090-reflect-wake-class v1: the timer re-plates forever
                # until cancelled or owner-disabled — no repeat-cap semantics on
                # reflect rows; store the column default to satisfy NOT NULL.
                max_repeats = followups.DEFAULT_MAX_REPEATS
            else:
                if max_repeats is None:
                    # L2 form: the derived cap is the explicit statement
                    max_repeats = periodic.get("max_repeats")
                    if max_repeats is None:
                        return _err("L2 form stated without a cap: give times or "
                                    "max_repeats (an expiry horizon alone does not "
                                    "say how many repeats)")
                elif "max_repeats" in periodic:
                    return _err("'max_repeats' is stated explicitly AND derived from "
                                "times/expiry_h (L2) — say one, not both")
                # The cap is stated exactly once: it now rides the explicit
                # keyword; strip the L2-derived copy so the call carries one value.
                periodic.pop("max_repeats", None)
            try:
                row = followups.add(conn, kind=kind, scope_task=scope_task,
                                    text=text,
                                    due_at=args.get("due_at"),
                                    period_s=args.get("period_s"),
                                    rrule=args.get("rrule"),
                                    recipient=str(args.get("recipient") or "agent"),
                                    steps=steps,
                                    check_cmd=args.get("check_cmd"),
                                    model_class=args.get("model_class"),
                                    max_repeats=max_repeats,
                                    full=True,
                                    **periodic)
            except ValueError as exc:
                return _err(str(exc))
            # S3 read-back: the persisted row, all columns — the source of
            # truth a caller can diff against what it sent.
            return _out(ok=True, row=row,
                        note="persisted row returned; a shadow task exists ONLY "
                             "when steps were given (S1)")
        if op == "list":
            rows = followups.list_open(conn, scope_task=args.get("scope_task") or None,
                                       state=args.get("state") or None)
            return _out(ok=True, followups=rows, count=len(rows))
        if op == "fire_state":
            fid = str(args.get("followup_id") or "").strip()
            if not fid:
                return _err("fire_state requires followup_id")
            out = followups.fire_state(conn, fid)
            if out is None:
                return _err(f"unknown followup_id {fid!r}")
            return _out(ok=True, **out)
        if op == "cancel":
            fid = str(args.get("followup_id") or "").strip()
            if not fid:
                return _err("cancel requires followup_id")
            done = followups.cancel(conn, fid, str(args.get("reason") or ""))
            return _out(ok=done, followup_id=fid, cancelled=done)
        return _err(f"unknown op {op!r} (use add/list/fire_state/cancel)")


# ------------------------------------------------------------------ schema ----

def _str(desc: str) -> dict:
    return {"type": "string", "description": desc}


def ctl_request_grant(args: dict, **kw: Any) -> str:
    """Request a narrow scope grant through the effect queue (TZ deny→grant, I2).

    desired = scope-row (absolute path), never a glob, never an opaque alias.
    Containment-lite decides IN / OUT / INCONCLUSIVE; inconclusive or a
    credential/wildcard-flagged path is fail-closed to a human, never auto-approved.
    The request is an effect row (durable, coalescing), NOT a new ctl object; the
    approval card goes through the existing approval plumbing and a timeout is NOT
    a refusal (the row stays pending). approve → set_permission → epoch bump, so
    grants of an older epoch are dead by construction (§36 fusion)."""
    try:
        from controller import grants as _g
    except Exception as exc:
        return _err(f"grants module unavailable: {exc}")
    if not _g.grant_request_enabled():
        return _err("grant-request is disabled (controller.grant_request.enabled)")
    desired = (args.get("desired") or "").strip()
    intent = (args.get("intent") or "").strip()
    ops = args.get("operations") or []
    if isinstance(ops, str):
        try:
            ops = json.loads(ops)
        except Exception:
            ops = [ops]
    if not isinstance(ops, list):
        ops = [ops]  # non-iterable/odd shape → single item, never TypeError (omp §3.7)
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT scope FROM ctl_autonomy_permission WHERE enabled=1").fetchall()
        enabled = [r["scope"] for r in rows]
    finally:
        conn.close()
    c = _g.classify(desired, enabled)
    if c["verdict"] == _g.IN:
        return _out(ok=True, status="already-enabled", containment=c,
                    note="desired is inside an enabled scope — no grant needed")
    key = f"grant:{desired}"
    requester = str(kw.get("session_id") or kw.get("task_id") or "")
    payload = {"desired": desired, "intent": intent, "operations": list(ops),
               "containment": c, "ttl_policy": _g.TTL_POLICY, "requester": requester}
    try:
        from controller.effects import Effects
        conn2 = _conn()
        try:
            Effects(conn2).enqueue("grant_request", key, payload)
            # Audit trail deny→grant→effect, cheap from the start (plan «сквозное»,
            # omp §2): idempotent on the request key, single commit with the row.
            try:
                from controller import model as _model
                _model.emit(conn2, kind="grant_request", origin="agent",
                            payload=payload, idempotency_key=key)
            except Exception:
                pass  # audit must never break the receipt
            conn2.commit()  # Effects.enqueue is write-only; the caller commits
        finally:
            conn2.close()
        # Consumer side: the card rides the existing delivery channel (outbox →
        # default_deliver). No target configured → silence; the audit event holds
        # the truth (live_ports.notify_task_failed pattern).
        try:
            _g.publish_card(_conn(), payload, key)
        except Exception:
            pass
    except Exception as exc:
        return _err(f"effect enqueue failed: {exc}")
    return _out(ok=True, status="requested", effect_key=key, containment=c,
                auto_approve_forbidden=c["auto_approve_forbidden"],
                ttl_policy=_g.TTL_POLICY,
                note="approval card via existing approval plumbing; timeout ≠ refusal")


def ctl_grant_decide(args: dict, **_: Any) -> str:
    """Apply a grant decision (actor guard: the initiator cannot approve their
    own request; unknown requester → fail-closed). approve → set_permission →
    epoch bump (grants of an older epoch die by construction). refuse → the
    request row stays pending (a timeout is NOT a refusal)."""
    try:
        from controller import grants as _g
    except Exception as exc:
        return _err(f"grants module unavailable: {exc}")
    if not _g.grant_request_enabled():
        return _err("grant-request is disabled (controller.grant_request.enabled)")
    key = str(args.get("key") or "").strip()
    approve = bool(args.get("approve"))
    actor = str(args.get("actor") or "").strip()
    if not key:
        return _err("key is required")
    conn = _conn()
    try:
        result = _g.apply_decision(conn, key, approve, actor)
    finally:
        conn.close()
    if not result.get("ok"):
        return _err(result.get("error", "decision failed"))
    return _out(**result)


_TOOLS: dict[str, tuple[Any, str, dict, list[str]]] = {
    "ctl_request_grant": (ctl_request_grant,
                          "Request a narrow scope grant (scope-row path, no globs) through "
                          "the durable effect queue. Containment-lite decides whether the "
                          "request is already-enabled, a widening, or undecidable; "
                          "undecidable/credential-flagged requests go to a human and are "
                          "never auto-approved. Returns a receipt with the containment "
                          "verdict; approval arrives through the existing approval plumbing "
                          "(a timeout is not a refusal).",
                          {"desired": _str("Requested scope: absolute path (scope-row), no globs"),
                           "intent": _str("One-line why the scope is needed"),
                           "operations": _str("Optional JSON list of operation hints")},
                          ["desired"]),
    "ctl_grant_decide": (ctl_grant_decide,
                         "Apply a decision on a pending grant request: approve flips the "
                         "scope permission on and bumps its epoch (older-epoch grants die "
                         "by construction); refuse keeps the request pending (a timeout is "
                         "not a refusal). The initiator cannot approve their own request; "
                         "an unknown requester fails closed.",
                         {"key": _str("Request key as returned by ctl_request_grant (grant:<scope>)"),
                          "approve": _str("true to approve, false to refuse"),
                          "actor": _str("Who decides (user/session id); must not equal the requester")},
                         ["key", "approve", "actor"]),
    "ctl_status": (ctl_status,
                   "Show the controller queue: all tasks with their state and contract "
                   "version, plus the autonomy permission/epoch per scope. Pass task_id for "
                   "one task's steps, contract fields and recent events (newest 8). Use this "
                   "BEFORE talking or writing about queue state — never recall it. A "
                   "point-in-time snapshot only (as_of marks when): it cannot answer "
                   "historical questions like 'what ran yesterday', and the task list is the "
                   "newest 50 (has_more says if more exist). Does not modify anything and "
                   "cannot approve or start tasks.",
                   {"task_id": _str("Optional: drill into one task"),
                    "workdir": _str("Optional: only tasks queued for this workdir scope")},
                   []),
    "ctl_drain": (ctl_drain,
                  "Drain pending agent events (ack after visibility). Without "
                  "dry_run: marks all pending as acked. With dry_run=true: only "
                  "lists what a drain would ack (count + events), changing "
                  "nothing. Machine-channel material (decide digests, followup "
                  "wakes, pump replays) also surfaces read-only in ctl_status; "
                  "this is the write half — call it after you have absorbed the "
                  "events, so the queue does not grow unboundedly.",
                  {"dry_run": {"type": "boolean",
                               "description": "List pending events without acking "
                                              "(default false)"}},
                  []),
    "ctl_enqueue": (ctl_enqueue,
                    "Propose a new controller task (goal + workdir + optional steps, "
                    "acceptance criteria, dependencies on completed task_ids). The task "
                    "lands as draft with an unagreed contract: it is NOT dispatched until "
                    "a human explicitly agrees it. Use when you want work queued for later "
                    "or a follow-up recorded — not to start work yourself and not to "
                    "change an already-agreed contract (that is an operator command). "
                    "Enqueueing is proposing, never starting.",
                    {"goal": _str("One-line objective of the task"),
                     "workdir": _str("Absolute queue scope (project directory)"),
                     "steps": {"type": "array",
                               "items": {"type": "object",
                                         "properties": {"kind": _str("step kind"),
                                                        "title": _str("step title")},
                                         "required": ["title"]},
                               "description": "Optional plan: ordered checklist steps"},
                     "acceptance": {"type": "array", "items": {"type": "string"},
                                    "description": "Verifiable acceptance criteria"},
                     "validation_cmd": _str("REQUIRED machine predicate: shell command run "
                                            "in workdir when the task enters verifying; exit 0 "
                                            "is the only admissible 'done' evidence. Must be "
                                            "deterministic and actually check the acceptance "
                                            "criteria (S2.5 rejects green-but-vacuous)."),
                     "dependencies": {"type": "array", "items": {"type": "string"},
                                      "description": "task_ids that must complete first"},
                     "priority": {"type": "string", "enum": ["tail", "head"],
                                  "description": "Queue position among live tasks (default tail)"}},
                    ["goal", "workdir", "validation_cmd"]),
    "ctl_step_done": (ctl_step_done,
                      "Close one of your controller steps (done / blocked / noop) and "
                      "VERIFY it landed: the reply reports the status actually stored. "
                      "noop(reason) is the deliberate 'looked around, consciously did "
                      "nothing' outcome — a SUCCESS, not a failure, but the reason is "
                      "mandatory and repeats of the same reason are counted in the "
                      "ledger (3 identical noops = ask or change basis, don't sit). "
                      "Use it only for steps of the task you are executing. It does "
                      "not review, approve or complete the task — a passing review is "
                      "still separate. If the step is not in expected_status (default "
                      "pending), nothing is written: re-read with ctl_status instead "
                      "of blind-retrying.",
                      {"step_id": _str("Step id to finish"),
                       "status": {"type": "string", "enum": ["done", "blocked", "noop"],
                                  "description": "Default: done"},
                       "reason": _str("Required for noop: what you assessed and why "
                                      "inaction is the right call"),
                       "expected_status": {"type": "string",
                                           "description": "Precondition; default 'pending'."}},
                      ["step_id"]),
    "ctl_block": (ctl_block,
                  "Report a running task as blocked, with a reason, through the audited "
                  "transition path (illegal transitions are rejected). Use this when you "
                  "are stuck instead of ending the turn silently. It only blocks — it "
                  "never cancels, unblocks, or revives a task, and cannot be called on a "
                  "draft (use ctl_status to see the real state first).",
                  {"task_id": _str("Task to block"),
                   "reason": _str("Why it cannot proceed")},
                  ["task_id", "reason"]),
    "ctl_todo": (_ctl_todo,
                 "Intent notes on your own ledger (cognitive class: allowed even while "
                 "autonomy is paused). add: a thing you intend to do later, with optional "
                 "deadline_hint (free text) and origin_ref; list: your open notes; drop: "
                 "abandon one (soft delete, audit kept). The queue pump NEVER selects "
                 "from these — only a human materializes a todo into a contracted task, "
                 "so writing one is recording, not committing. A todo is a durable "
                 "intention; an intention you never write down is not durable.",
                 {"op": {"type": "string", "enum": ["add", "list", "drop"]},
                  "text": _str("The intention, one line (add)"),
                  "deadline_hint": _str("Optional free-text when it matters (e.g. 'before S2 acceptance')"),
                  "origin_ref": _str("Optional pointer to what prompted it (event/journal path)"),
                  "todo_id": _str("Target for drop"),
                  "owner": _str("Optional owner filter/label (default: this session)"),
                  "status": {"type": "string", "enum": ["open", "materialized", "dropped"],
                             "description": "list filter (default: all)"}},
                 ["op"]),
    "ctl_followup": (_ctl_followup,
                     "Register a due-date wake note (cognitive class): the ticker "
                     "delivers it on the AGENT channel when it comes due — you cannot "
                     "wake yourself with model text, only with a row like this. "
                     "kind='reminder' needs due_at (epoch seconds); kind='review' "
                     "needs period_s or rrule (periodic re-check); kind='reflect' "
                     "is the periodic heartbeat-initiative class (period_s, "
                     "model_class=cheap, inbound snapshot injected; whole class "
                     "gated by the owner flag). max_repeats is "
                     "REQUIRED (no implicit default, §1) for reminder/review and "
                     "read back in the "
                     "persisted row the reply carries. A shadow task is created "
                     "ONLY when you pass steps=[...] (S1) — wake-only notes have no "
                     "queue task. list: open rows with next_due (state filter "
                     "optional). fire_state: diagnose why a row is (or is not) "
                     "firing, no SQL. cancel retires one and cascades its shadow "
                     "task in one transaction. Text goes through the "
                     "scheduled-prompt tripwire at INSERT.",
                     {"op": {"type": "string", "enum": ["add", "list", "fire_state", "cancel"]},
                      "kind": {"type": "string", "enum": ["reminder", "review", "reflect"]},
                      "text": _str("What to do when it fires, one line (add)"),
                      "due_at": {"type": "number", "description": "Epoch seconds (reminder)"},
                      "period_s": {"type": "integer", "description": "Review period seconds"},
                      "rrule": _str("Optional RFC-style recurrence for review kind"),
                      "scope_task": _str("Task the wake belongs to (default: running task or session)"),
                      "recipient": {"type": "string", "enum": ["agent", "user"],
                                    "description": "Default agent (self-wake); user pings the owner in chat"},
                      "followup_id": _str("Target for cancel/fire_state"),
                      "max_repeats": {"type": "integer",
                                      "description": "REQUIRED: repeat cap 1..60 — explicit, "
                                                     "no implicit default; persisted and echoed back"},
                      "steps": {"type": "array",
                                 "items": {"type": "object",
                                           "properties": {"kind": _str("step kind"),
                                                          "title": _str("step title"),
                                                          "check_cmd": _str("Optional detector (rc=0 = ok)")},
                                           "required": ["title"]},
                                 "description": "Shadow-task plan: created ONLY when present (S1)"},
                      "check_cmd": _str("Detector for a stepless shadow (rc=0 = ok)"),
                      "state": {"type": "string",
                                "description": "list filter by row state (default: open set)"},
                      "times": {"type": "integer",
                                 "description": "L2: repeat cap 1..60 (needs agent_periodic_bounds); conflicts with explicit max_repeats"},
                      "expiry_h": {"type": "number",
                                    "description": "L2: horizon cap in hours, default 12 (needs agent_periodic_bounds)"},
                      "reason": _str("Why cancelling (cancel)")},
                     ["op"]),
    "ctl_step_add": (ctl_step_add,
                     "Add a step to an existing controller task (TZ controller-wake-"
                     "syscalls v1 §2.B): an optional check_cmd makes it a machine "
                     "check step — the pump's pre-gate runs the detector before any "
                     "LLM turn (rc=0 closes the step silently, rc!=0 wakes with the "
                     "report). Returns the persisted step row (read-back).",
                     {"task_id": _str("Task to add the step to"),
                      "kind": _str("Step kind (default: generic)"),
                      "title": _str("One-line step title"),
                      "check_cmd": _str("Optional detector command; rc=0 = pass"),
                      "checkpoint": {"type": "boolean",
                                     "description": "Counts as a checkpoint step (default true)"}},
                     ["task_id", "title"]),
    "ctl_decision": (_ctl_decision,
                     "The OUTCOME of a DECIDE wake-turn (S2.6). The wake message "
                     "lists decision material; your answer is exactly one of: "
                     "draft (say it with ctl_enqueue — a real contract, not here), "
                     "reprioritize (move a draft/ready task head or tail of its "
                     "scope queue), or noop (asserted success: you looked, nothing "
                     "to do, reason mandatory). A noop carries the same-reason "
                     "counter as step noops — repeated identical sittings surface "
                     "in the next digest, they do not hide.",
                     {"kind": {"type": "string", "enum": ["noop", "reprioritize"]},
                      "reason": _str("What was considered and why no action (noop) "
                                     "or why this order (reprioritize)"),
                      "task_id": _str("Target for reprioritize"),
                      "head": {"type": "boolean",
                               "description": "reprioritize: true = front of queue "
                                              "(default), false = back"}},
                     ["kind"]),
    "ctl_forecast": (ctl_forecast,
                     "Phase B Task B5: Predict the approval likelihood for a task's "
                     "proposed action. Returns a score (0.0-1.0, higher = more likely "
                     "approved), confidence (how certain the prediction is), basis "
                     "(human-readable factors that influenced the prediction), and "
                     "reversible (bool, can the action be undone). Use this BEFORE "
                     "asking a human to approve an irreversible or high-impact action: "
                     "a low score or low confidence is a signal to revise the contract, "
                     "add safeguards, or explain the trade-off. Read-only — never "
                     "approves, blocks, or changes the queue.",
                     {"task_id": _str("Task to forecast approval for")},
                     ["task_id"]),
}

# Tool classification in the spirit of MCP annotations (borrowed from NVIDIA's
# open-sourced Run:ai MCP server): a declaration the dispatch barrier reads
# instead of guessing mutability from the tool name.
TOOL_META: dict[str, dict[str, bool]] = {
    "ctl_status": {"readOnlyHint": True, "destructiveHint": False},
    "ctl_request_grant": {"readOnlyHint": False, "destructiveHint": False},
    "ctl_grant_decide": {"readOnlyHint": False, "destructiveHint": False},
    "ctl_drain": {"readOnlyHint": False, "destructiveHint": True},
    "ctl_enqueue": {"readOnlyHint": False, "destructiveHint": False},
    "ctl_step_done": {"readOnlyHint": False, "destructiveHint": False},
    "ctl_block": {"readOnlyHint": False, "destructiveHint": False},
    # S2.2: ledger-writing cognitive tools — mutability lives in the cognitive
    # ledger, not the world; dispatch admission comes from barrier.COGNITIVE_ACTIONS,
    # not from readOnlyHint (only ctl_status keeps the read-only survival path).
    "ctl_todo": {"readOnlyHint": False, "destructiveHint": False},
    "ctl_followup": {"readOnlyHint": False, "destructiveHint": False},
    "ctl_step_add": {"readOnlyHint": False, "destructiveHint": False},
    "ctl_decision": {"readOnlyHint": False, "destructiveHint": False},
    "ctl_forecast": {"readOnlyHint": True, "destructiveHint": False},
}


def is_read_only(name: str) -> bool:
    """Declared read-only tools keep working while the barrier blocks dispatch:
    a paused or epoch-stale queue still lets an agent look at the queue —
    reading is the recovery path, and the declaration is checked, not the name."""
    return TOOL_META.get(name, {}).get("readOnlyHint", False)

EMOJI = "🎛️"


def tool_defs() -> list[tuple[str, dict, Any]]:
    """(name, schema, handler) triples for ctx.register_tool."""
    try:
        from controller import grants as _g
        _grant_on = _g.grant_request_enabled()
    except Exception:
        _grant_on = False
    out = []
    for name, (handler, description, properties, required) in _TOOLS.items():
        if name in ("ctl_request_grant", "ctl_grant_decide") and not _grant_on:
            continue  # feature flag default OFF → catalog byte-identical
        parameters: dict[str, Any] = {"type": "object", "properties": properties}
        if required:
            parameters["required"] = required
        out.append((name, {"name": name, "description": description,
                           "parameters": parameters}, handler))
    return out
