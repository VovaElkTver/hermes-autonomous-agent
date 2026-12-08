"""controller.transitions — the task state machine (spec §16).

allowed(from)->to table, guard per transition, every edge records a basis row.
Terminal states (completed, cancelled) cannot re-enter ready/anything by a random
event; only reopen_new_task/reopen_revision — never an event — moves them back
(acceptance: "не возвращай completed/cancelled в ready по случайному событию").
"""
from __future__ import annotations

import time

from . import mandate, model, wake

OPEN_TASK_STATES_FOR_RESUME = ("blocked", "failed", "needs_human")

ALLOWED: dict[str, set[str]] = {
    "draft": {"needs_clarification", "deferred", "ready", "sleeping", "cancelled"},
    "needs_clarification": {"draft", "deferred", "ready", "cancelled"},
    "deferred": {"ready", "cancelled"},
    "ready": {"running", "sleeping", "cancelled"},
    "running": {"verifying", "blocked", "paused", "needs_human", "failed", "sleeping", "cancelled"},
    "verifying": {"completed", "ready", "needs_human", "failed", "cancelled"},
    "blocked": {"ready", "cancelled", "sleeping"},
    "paused": {"ready", "cancelled"},
    "needs_human": {"ready", "cancelled"},
    # TZ controller-wake-syscalls v1 (S1): followup shadow parked between fires.
    # Not in queue.eligible (ready/running only) and not in the DECIDE trigger
    # states — a sleeping shadow is invisible to the pump and to the decide
    # scan; only its followup's fire moves it back to ready. Noop on the wake
    # turn parks a shadow HERE instead of leaving it `blocked: empty plan`.
    "sleeping": {"ready", "cancelled"},
    "completed": set(),
    "cancelled": set(),
    "failed": {"ready", "cancelled"},   # retry after failed -> ready is allowed with basis
}

TERMINAL = {"completed", "cancelled"}

# Guards: callable(conn, task, **kw) -> str | None; None = ok, str = denial reason.
GUARDS: dict[tuple[str, str], list] = {
    # entering running requires: autonomy enabled for scope + material contract agreed
    ("ready", "running"): [
        lambda conn, t, **kw: None if model.material_agreed(conn, t["task_id"])
        else "contract MATERIAL revision not agreed",
        lambda conn, t, **kw: None if (
            (perm := kw.get("permission")) and perm["enabled"]
            and (kw.get("expected_epoch") is None
                 or perm["execution_epoch"] == kw["expected_epoch"]))
        else "autonomy permission absent/stale-epoch",
        lambda conn, t, **kw: None if not model.budget_exhausted(conn, t["task_id"], "tool_calls")
        else "budget exhausted: tool_calls",
    ],
    # verifying -> completed requires a current passing review for every checkpoint step (§46)
    ("verifying", "completed"): [
        lambda conn, t, **kw: _reviews_current(conn, t, kw),
    ],
}


def _reviews_current(conn, task, kw) -> str | None:
    rows = conn.execute(
        "SELECT r.verdict, r.artifact_hash, a.payload, s.step_id FROM ctl_review r"
        " JOIN ctl_step s ON s.step_id=r.step_id"
        " LEFT JOIN ctl_artifact_revision a ON a.artifact_rev_id=("
        "   SELECT artifact_rev_id FROM ctl_artifact_revision a2"
        "   WHERE a2.run_id=r.run_id ORDER BY a2.created_at DESC LIMIT 1)"
        " WHERE s.task_id=? AND s.checkpoint IS NOT 0 AND s.status='done'"
        # latest review per step WINS: retries append (needs_human from a dead attempt"
        # must not poison the fresh pass) — dogfood 12.10 verified: a step carried two"
        # stale needs_human rows plus a real pass, guard scanned all three and refused.
        " AND r.created_at=(SELECT MAX(r2.created_at) FROM ctl_review r2"
        "                  WHERE r2.step_id=r.step_id)",
        (task["task_id"],)).fetchall()
    steps = conn.execute(
        # A step is a checkpoint UNLESS explicitly cleared (0). Legacy hand-seeded
        # rows stored acceptance-JSON in this column (20.10 enqueue scripts) — raw
        # `=1` ignored them, so finished tasks parked on vacuous "empty plan"
        # (ea4a988cb5, 22.10). `IS NOT 0` is NULL/type-safe.
        "SELECT COUNT(*) c FROM ctl_step WHERE task_id=? AND checkpoint IS NOT 0",
        (task["task_id"],)).fetchone()["c"]
    if steps == 0:
        # §46: completion needs worker-done AND review — an empty plan has neither.
        # (ready->verifying->completed used to vacuously pass with 0<0 in 11ms.)
        return "empty plan: no checkpoint steps to have been done or reviewed"
    if len(rows) < steps:
        return f"missing reviews: {len(rows)}/{steps} checkpoint steps"
    for r in rows:
        if r["verdict"] != "pass":
            return f"review verdict {r['verdict']} on {r['step_id']}"
        import json, hashlib
        cur = json.loads(r["payload"] or "{}")
        cur_hash = cur.get("hash") or hashlib.sha256(
            json.dumps(cur, sort_keys=True).encode()).hexdigest()
        if r["artifact_hash"] != cur_hash:
            return "review stale: artifact changed after review"
    return None


def _mandate_still_valid(conn, t, **kw) -> str | None:
    """Resume revalidation (donor `Policy.revalidate` at resume): a task accepted
    under an older policy does not silently continue under a changed one."""
    reason = mandate.stale_reason(conn, t["task_id"])
    if reason:
        return f"mandate: {reason}"
    return None


def _machine_validation(conn, t, **kw) -> str | None:
    """S1.3 (TЗ thinking-enable): the contract's machine predicate precedes every
    completion verdict — a judge `pass` on a failing validation_cmd is not a
    completion. The refusal message is matched by the loop's finish_verifying,
    which re-opens the finished checkpoint step (revise) and re-enters running."""
    from . import workers
    ok, detail = workers.run_validation(conn, t["task_id"], t.get("workdir") or ".")
    if not ok:
        return f"validation_cmd failed: {detail.strip()[-200:]}"
    return None


def _draft_has_predicate(conn, t, **kw) -> str | None:
    """Decision #4 (TЗ thinking-enable §5) — ACTIVE since 26.11 (Вл: А/А/А).

    The strict form gates every draft contract, plan-generated or not: a draft
    without a machine predicate cannot enter ready. Producers were fixed in the
    same commit that flipped the guard (ctl_enqueue requires the arg, /for and
    followups carry derived predicates) — the gate never fires on a live path
    without a mechanical alternative."""
    from . import workers
    return None if workers.contract_validation_cmd(conn, t["task_id"]) \
        else "draft contract without validation_cmd"


for _edge in ((s, "ready") for s in OPEN_TASK_STATES_FOR_RESUME):
    GUARDS.setdefault(_edge, []).append(_mandate_still_valid)

# TZ controller-wake-syscalls v1 (S1): waking a parked shadow is a resume —
# the mandate re-validates like every other *->ready edge.
GUARDS.setdefault(("sleeping", "ready"), []).append(_mandate_still_valid)
# A parked shadow must carry the same machine predicate a draft-ready task
# must: it will enter ready on the next fire and the strict draft gate
# (_draft_has_predicate) would refuse it otherwise — park with the predicate
# already in place, or not at all.
GUARDS.setdefault(("draft", "sleeping"), []).append(_draft_has_predicate)

GUARDS[("verifying", "completed")].append(_machine_validation)
GUARDS.setdefault(("draft", "ready"), []).append(_draft_has_predicate)  # А/А/А (Вл 26.11)

# TZ controller-wake-syscalls v1 (§2.B): a legacy followup shadow parked in
# `blocked: empty plan` is released to sleeping by a decision-noop instead of
# staying a perpetual block. Sleeping is shadow-only: an ordinary blocked task
# keeps the original exits (ready / cancelled).
GUARDS.setdefault(("blocked", "sleeping"), []).append(
    lambda conn, t, **kw: None if str(t.get("goal") or "").startswith("[followup")
    else ("sleeping is a followup-shadow state; an ordinary blocked task exits "
          "via ready (unblock) or cancelled"))


def _sync_task_to_graph(task_id: str):
    """Background worker: sync a completed task to the planning graph."""
    try:
        from gateway.planning_controller_bridge import create_bridge_from_env
        bridge = create_bridge_from_env()
        bridge.sync_task(task_id)
    except Exception as e:
        # Background sync failures must never crash the transition path
        import logging
        logging.getLogger(__name__).warning(f"Background graph sync failed for {task_id}: {e}")


def transition(conn, task_id: str, to_state: str, *, basis: str,
               permission: dict | None = None,
               expected_epoch: int | None = None) -> dict:
    task = model.get_task(conn, task_id)
    if task is None:
        raise LookupError(task_id)
    frm = task["state"]
    if to_state not in ALLOWED.get(frm, set()):
        raise ValueError(f"illegal transition {frm} -> {to_state}")
    kw = {"permission": permission, "expected_epoch": expected_epoch}
    for guard in GUARDS.get((frm, to_state), []):
        deny = guard(conn, dict(task), **kw)
        if deny:
            raise ValueError(f"guard {frm}->{to_state}: {deny}")
    conn.execute("INSERT INTO ctl_state_transition(ts,task_id,from_state,to_state,basis)"
                 " VALUES (?,?,?,?,?)", (time.time(), task_id, frm, to_state, basis))
    model.set_task_state(conn, task_id, to_state)
    if to_state == "running":
        # Budgets (go Вл 09.11): the contract's agreed limits become real guards
        # here — nothing in the codebase ever wrote limit_value before, so
        # budget_exhausted was vacuously False and the guard protected nothing.
        model.apply_contract_budgets(conn, task_id, task["contract_version"])
        # Mandate (dsh-superagent port): record what this entering-running was
        # authorized by; guards above already passed — never a second opinion.
        mandate.issue(conn, task_id, strength="explicit", basis=basis,
                      actor=task["owner"], scope=task["workdir"])
    elif to_state == "cancelled":
        # A person's stop withdraws the mandate (donor: stopTicket). Terminal
        # otherwise stays immutable per the state machine rules.
        mandate.withdraw(conn, task_id)
    # Wake seam (go Вл 09.11): any committed state change is an event — the
    # ticker counts it off on the next base beat instead of waiting for the
    # 300 s pump deadline. File bell, never a DB write (idle beat stays zero-SQL).
    wake.notify()
    
    # Phase A Task A3: Auto-sync on task completion
    # Trigger background graph sync when task completes
    if to_state == "completed":
        import threading
        threading.Thread(
            target=_sync_task_to_graph,
            args=(task_id,),
            daemon=True,
            name=f"sync-task-{task_id}"
        ).start()
    
    return {"task_id": task_id, "from": frm, "to": to_state}
