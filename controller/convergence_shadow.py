"""controller.convergence_shadow — T1-2: under-explored convergence telemetry.

Donor invariant (P1 shadow pattern): pure telemetry. This module reads the
existing ctl_* data and writes ONE ctl_event row when a task looks like
"complex acceptance, answered fast, never explored outside the anchor
basin". It MUST NOT affect any prompt, verdict or flow — the controller
loop calls it fire-and-forget and nothing reads the event back.

Signals (all from existing data): acceptance-criteria count × turns used
(ctl_run rows for the task) × tool diversity (distinct tool names in the
step's artifact items). Trigger: complex (acceptance ≥ 3) AND turns ≤ 4
AND zero breadth-ish tools."""
from __future__ import annotations

import logging

from controller import model

logger = logging.getLogger(__name__)

# Breadth-ish tools of OUR registry (grep toolsets.py: search/recall/browse
# names): a task that never touched one converged inside its first guess.
BREADTH_TOOLS = frozenset({
    "web_search", "x_search", "session_search", "search", "search_files",
    "ccr_retrieve", "browser", "web_extract", "recall",
})

COMPLEXITY_MIN_ACCEPTANCE = 3
MAX_TURNS = 4


def is_breadth(tool_name: str) -> bool:
    n = str(tool_name).lower()
    return n in BREADTH_TOOLS or "search" in n or "recall" in n


def evaluate(conn, *, task_id: str, turns_used: int,
             tool_names: list[str]) -> dict | None:
    """Pure signal evaluation: the shadow payload when the pattern holds,
    None otherwise. No writes here — emission is the caller's job."""
    c = model.current_contract(conn, task_id)
    acc = c.get("acceptance")
    acc = [a for a in acc if isinstance(a, str)] if isinstance(acc, list) else []
    distinct = sorted({str(t) for t in tool_names if t})
    complex_task = len(acc) >= COMPLEXITY_MIN_ACCEPTANCE
    fast = 1 <= turns_used <= MAX_TURNS
    no_breadth = not any(is_breadth(t) for t in distinct)
    if not (complex_task and fast and no_breadth):
        return None
    return {"acceptance_count": len(acc), "turns_used": turns_used,
            "tool_diversity": len(distinct), "tools": distinct}


def maybe_emit_after_step(conn, *, task_id: str, artifacts: list) -> bool:
    """Post-step completion hook: evaluate the signals and, on a hit, emit a
    `convergence_shadow` event (once per task — idempotency_key absorbs the
    repeat steps). Returns whether an event row was written. Never raises:
    the donor invariant is that shadow telemetry cannot affect the agent."""
    try:
        row = conn.execute("SELECT COUNT(*) AS n FROM ctl_run WHERE task_id=?",
                           (task_id,)).fetchone()
        turns_used = int(row["n"]) if row else 0
        tool_names = [str(it.get("tool") or "") for it in artifacts
                      if isinstance(it, dict)]
        payload = evaluate(conn, task_id=task_id, turns_used=turns_used,
                           tool_names=tool_names)
        if payload is None:
            return False
        eid = model.emit(conn, kind="convergence_shadow", origin="controller",
                         task_id=task_id, payload=payload,
                         idempotency_key=f"convergence_shadow:{task_id}")
        return eid is not None
    except Exception as exc:
        logger.debug("convergence_shadow eval failed (ignored): %s", exc)
        return False