"""controller.queue — task selection (spec §17–19) for one scope.

Selection is deterministic code: state='ready', deps satisfied, not_before reached,
priority order. The LLM never picks the next task (a proposal can reorder via a
user-approved contract edit only).

Reselect-after-step (Architect-approved, variant A): order is pure
(-priority, updated_at) over ready+running — a running task holds NO sticky claim on
the queue. After each completed step the scheduler reselects, so a task continues
only while nothing outranks it; a head-requeued ready task runs its next step before
another task's following step. The in-flight run is never cut short: loop.py skips
dispatch for any task with an open run, so a step always finishes fully and a task
can never get a second concurrent run.

Task A2 (graph-first deps): when a PlanningControllerBridge is available (set via
``set_bridge``), task dependencies are resolved from the planning graph (BLOCKED_BY
edges) instead of the flat ``fields.dependencies`` JSON. The graph is the active
source of truth; the flat SQL path is a fallback for when the bridge is unavailable
or raises. This keeps the scheduler in sync with the same dependency model the
planning layer uses.

Task B4 (adaptive priority): when human is unavailable (sleeping/absent),
adjust priority based on forecast score and reversibility. Low-approval-score
irreversible tasks wait for human presence (priority penalty), while reversible
tasks with high approval scores get priority boost for auto-execution.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid

from . import model
from . import human_presence
from . import forecast
from . import night_sentinel as _night

logger = logging.getLogger(__name__)

OPEN_RUN_STATUSES = ("starting", "running", "interrupt_requested")

# --- Graph bridge wiring (Task A2) -------------------------------------------
# The bridge is injected (not imported at module level) to avoid a circular
# import and to let tests / callers control whether the graph is active.
_bridge = None


def set_bridge(bridge) -> None:
    """Inject a PlanningControllerBridge (or anything with ``get_task_dependencies``).

    When set, ``eligible()`` reads deps from the graph first and falls back to
    flat SQL only if the bridge is unavailable or raises. Call with ``None`` to
    disable the graph path.
    """
    global _bridge
    _bridge = bridge


def get_bridge():
    """Return the currently injected bridge, or None."""
    return _bridge


def has_open_run(conn, task_id: str) -> bool:
    """True while the task has a run that never reached a terminal status — the same
    non-terminal set reconcile.py scans. Dispatch must skip such a task: one run at a
    time per task, no mid-run kill (defense in depth for reselect-after-step)."""
    q = ",".join("?" * len(OPEN_RUN_STATUSES))
    row = conn.execute(
        f"SELECT 1 FROM ctl_run WHERE task_id=? AND run_status IN ({q}) LIMIT 1",
        (task_id, *OPEN_RUN_STATUSES)).fetchone()
    return row is not None


# --- Phase B Task B4: adaptive priority based on human presence + forecast ----
# When the human is unavailable (sleeping/absent), we want reversible, high-
# approval-score tasks to run autonomously while risky/irreversible tasks wait.
FORECAST_THRESHOLD = 0.5       # score >= this → likely auto-approved
BOOST_PENALTY = 100.0          # magnitude of the priority delta (applied to
                               # the contract's float priority; large enough to
                               # reorder but not to overflow anything realistic)


def _apply_human_absence_adjustments(
    conn: sqlite3.Connection,
    scope: str,
    task_id: str,
    base_priority: float,
) -> tuple[float, dict | None]:
    """Return (adjusted_priority, forecast_dict_or_None).

    If the human is available, or forecast is unavailable/fails, the base
    priority is returned unchanged and forecast is None. Otherwise:
    - reversible AND score >= threshold → priority + BOOST_PENALTY
    - irreversible AND score < threshold → priority - BOOST_PENALTY
    - irreversible AND score >= threshold → unchanged (auto-approvable)
    - reversible AND score < threshold → unchanged (neutral)

    A predictive branch is recorded in ctl_predictive_branch for every task
    whose priority was actually adjusted, so downstream analytics can trace
    which tasks were boosted vs. deferred and why.
    """
    # Fast path: human is here, no adjustment needed.
    if human_presence.available():
        return base_priority, None

    # Compute forecast (may raise LookupError — treat as "no forecast").
    try:
        fc = forecast.compute_approval_forecast(conn, task_id)
    except LookupError:
        logger.debug(f"B4: no forecast for task {task_id}; no adjustment")
        return base_priority, None
    except Exception as e:  # pragma: no cover - defensive
        logger.warning(f"B4: forecast failed for {task_id}: {e}")
        return base_priority, None

    score = float(fc.get("score", 0.0))
    reversible = bool(fc.get("reversible", True))
    likely_approved = score >= FORECAST_THRESHOLD

    adjusted = base_priority
    if reversible and likely_approved:
        # Auto-executable: boost so it runs while the human sleeps.
        adjusted = base_priority + BOOST_PENALTY
        outcome = "boost"
    elif (not reversible) and (not likely_approved):
        # Risky and low-confidence: defer until a human is present.
        adjusted = base_priority - BOOST_PENALTY
        outcome = "defer"
    else:
        # Neutral cases: reversible+low-score or irreversible+high-score.
        return base_priority, fc

    # Record the decision in ctl_predictive_branch for traceability.
    _record_predictive_branch(conn, task_id, fc, outcome,
                              base_priority, adjusted)
    return adjusted, fc


def _record_predictive_branch(
    conn: sqlite3.Connection,
    task_id: str,
    forecast_dict: dict,
    outcome: str,
    base_priority: float,
    adjusted_priority: float,
) -> None:
    """Persist a predictive-branch row recording this B4 decision.

    The row is tied to a synthetic forecast_id so the branch is discoverable
    per-task without polluting ctl_forecast (which is reserved for the B2
    prediction pipeline). Errors are logged and swallowed — tracking must
    never break task selection.
    """
    try:
        now = time.time()
        forecast_id = f"b4-{task_id}-{int(now)}"
        branch_id = str(uuid.uuid4())
        # Probability that the branch's outcome was taken: use forecast
        # confidence as a proxy for how sure we are in the classification.
        prob = float(forecast_dict.get("confidence", 0.5))
        expected_value = adjusted_priority - base_priority
        conditions = json.dumps({
            "score": forecast_dict.get("score"),
            "confidence": forecast_dict.get("confidence"),
            "reversible": forecast_dict.get("reversible"),
            "outcome": outcome,
            "base_priority": base_priority,
            "adjusted_priority": adjusted_priority,
            "threshold": FORECAST_THRESHOLD,
            "human_available": False,
        })
        metadata = json.dumps({"basis": forecast_dict.get("basis", [])})
        conn.execute(
            "INSERT INTO ctl_predictive_branch "
            "(branch_id, forecast_id, parent_branch_id, branch_label, "
            " probability, expected_value, scenario_conditions, status, "
            " created_at, updated_at, metadata) "
            "VALUES (?, ?, NULL, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (branch_id, forecast_id, f"B4:{outcome}", prob,
             expected_value, conditions, now, now, metadata),
        )
        conn.commit()
    except Exception as e:  # pragma: no cover - defensive
        logger.warning(
            f"B4: failed to record predictive branch for {task_id}: {e}"
        )


def eligible(conn, scope: str, now: float | None = None) -> list[dict]:
    now = now or time.time()
    rows = conn.execute(
        "SELECT t.*, c.fields AS cfields FROM ctl_task t"
        " JOIN ctl_contract_revision c ON c.task_id=t.task_id AND c.version=t.contract_version"
        " WHERE t.workdir=? AND t.state IN ('ready','running')",
        (scope,)).fetchall()
    out = []
    for r in rows:
        fields = json.loads(r["cfields"] or "{}")
        sc = fields.get("start_conditions") or {}
        not_before = sc.get("not_before", 0) if isinstance(sc, dict) else 0
        if not_before > now:
            continue
        # Task A2: graph-first deps, fallback to flat SQL
        deps = _resolve_dependencies(conn, r["task_id"], fields)
        if deps and not all(_dep_done(conn, d) for d in deps):
            continue
        pr = fields.get("priority", 0)
        try:
            pr = float(pr)
        except (TypeError, ValueError):
            pr = 0.0
        # Phase B Task B4: adaptive priority when human is absent.
        if _night.is_sentinel(r["goal"]):
            # Вечный хвостовой дежурный (Вл 27.12): тишина/окно решают, а не
            # absence-бусты; полоса приоритета зарезервирована в контракте.
            if r["state"] == "ready" and not _night.gate(now):
                continue
        else:
            pr, _fc = _apply_human_absence_adjustments(
                conn, scope, r["task_id"], pr)
        out.append({**dict(r), "priority": pr})
    out.sort(key=lambda t: (-t["priority"], t["updated_at"]))
    return out


def _resolve_dependencies(conn, task_id: str, fields: dict) -> list[str]:
    """Task A2: resolve task dependencies from the planning graph first, falling
    back to flat SQL (fields.dependencies) when the bridge is unavailable.

    The graph is the active source of truth; the flat path is the fallback.
    """
    bridge = get_bridge()
    if bridge is not None:
        try:
            graph_deps = bridge.get_task_dependencies(task_id)
            if graph_deps:
                logger.debug(
                    f"eligible: using graph deps for {task_id}: {graph_deps}"
                )
                return graph_deps
        except Exception as e:
            logger.warning(
                f"eligible: bridge.get_task_dependencies({task_id}) failed, "
                f"falling back to SQL: {e}"
            )
    # Fallback: flat SQL from contract fields
    deps = fields.get("dependencies") or []
    if isinstance(deps, str):
        try:
            deps = json.loads(deps or "[]")
        except (json.JSONDecodeError, TypeError):
            deps = []
    return deps


def _dep_done(conn, dep_task_id: str) -> bool:
    row = conn.execute("SELECT state FROM ctl_task WHERE task_id=?", (dep_task_id,)).fetchone()
    return bool(row and row["state"] == "completed")


def next_step(conn, task_id: str) -> dict | None:
    """First pending step whose depends_on are all done."""
    rows = conn.execute("SELECT * FROM ctl_step WHERE task_id=? ORDER BY rowid",
                        (task_id,)).fetchall()
    done = {r["step_id"] for r in rows if r["status"] == "done"}
    for r in rows:
        if r["status"] != "pending":
            continue
        import json
        if all(d in done for d in json.loads(r["depends_on"] or "[]")):
            return dict(r)
    return None
