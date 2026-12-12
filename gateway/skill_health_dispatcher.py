"""Skill health dispatcher — event-driven wake via ctl_followup (Layer B, FIXED).

The aggregator (Layer A) writes deterministic findings to failure_patterns +
skill_gap_registry. This module closes the loop: when it finds problems, it
creates a ctl_followup row (kind=review) so the ticker's followups scan wakes
the agent to analyze the data and propose a fix.

Doctrine (Вл 14.11, periodic-no-cron-wsl):
- Carrier is ctl_followup (kind=review, scope_task=skill-health-review)
- The ticker's run_followups scan (15s cadence) reads due ctl_followup rows
- For each due row: enqueue to ctl_agent_event + call agent_event_sink
- Durable (commit-before-watermark), idempotent on followup_id, machine-noise only

The dispatcher is deterministic and cheap: it only creates the followup row.
The LLM curator pass (Layer C) is a separate, later concern — this module
never calls an LLM and never patches a skill itself.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from controller import followups
from gateway.skill_health_aggregator import aggregate_skill_health

logger = logging.getLogger(__name__)

# Canonical scope for skill-health reviews (created on first dispatch)
SKILL_HEALTH_SCOPE = "skill-health-review"


def _ensure_scope_task(conn: sqlite3.Connection) -> str:
    """Ensure the scope-task for skill-health reviews exists.

    Creates it if missing (idempotent). The task serves as the durable scope
    for followups.add() calls.

    ctl_task DDL (canonical, from hermes_state_common.py:909):
        CREATE TABLE IF NOT EXISTS ctl_task (
            task_id TEXT PRIMARY KEY, owner TEXT NOT NULL, project_id TEXT,
            workdir TEXT NOT NULL, goal TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'draft', contract_version INTEGER NOT NULL DEFAULT 1,
            kanban_ref TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
        )

    Returns:
        The task_id (either existing or newly created).
    """
    # Ensure ctl_task table exists (canonical DDL from hermes_state_common.py:909)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ctl_task (
            task_id TEXT PRIMARY KEY, owner TEXT NOT NULL, project_id TEXT, workdir TEXT NOT NULL,
            goal TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'draft', contract_version INTEGER NOT NULL DEFAULT 1,
            kanban_ref TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
        )
    """)
    
    # Check if scope-task exists by goal (not task_id — that's auto-generated)
    row = conn.execute(
        "SELECT task_id FROM ctl_task WHERE goal = ? LIMIT 1",
        (SKILL_HEALTH_SCOPE,)
    ).fetchone()
    
    if row:
        logger.debug("Scope-task %s already exists", row["task_id"])
        return row["task_id"]
    
    # Create scope-task (canonical schema: contract_version, REAL timestamps)
    task_id = f"task-{SKILL_HEALTH_SCOPE}"
    now = time.time()
    conn.execute(
        "INSERT INTO ctl_task (task_id, owner, project_id, workdir, goal, state, contract_version, kanban_ref, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (task_id, "system", "", str(Path.home()), SKILL_HEALTH_SCOPE, "active", 1, "", now, now)
    )
    conn.commit()
    logger.info("Created scope-task %s for skill-health reviews", task_id)
    return task_id


def dispatch_skill_health_review(
    state_db_path: str,
    selection_db_path: str | None = None,
) -> dict[str, Any]:
    """Run the aggregator; if problems are found, create a review followup.

    Args:
        state_db_path: path to the gateway's state.db (holds ctl_task, ctl_followup).
        selection_db_path: path to selection_evaluation.db (defaults to aggregator's).

    Returns:
        {
            'flagged_skills': list[str],  # skills that crossed a threshold
            'followup_id': str | None,    # created followup id, if any
        }
    """
    flagged = aggregate_skill_health(selection_db_path)
    if not flagged:
        logger.info("skill-health dispatcher: no flagged skills, no followup created")
        return {"flagged_skills": [], "followup_id": None}

    skill_names = [s["skill_name"] for s in flagged]
    
    # Build summary text (what the agent will see when woken)
    summary_lines = [
        f"- {s['skill_name']}: success_rate={s['success_rate']:.2f}, "
        f"timeout_rate={s['timeout_rate']:.2f}, n={s['total']}"
        for s in flagged
    ]
    text = (
        f"SKILL HEALTH REVIEW\n"
        f"Skill health review: {len(flagged)} skill(s) crossed the failure threshold. "
        f"Analyze failure_patterns and propose a fix (do NOT auto-apply — merge via owner).\n"
        + "\n".join(summary_lines)
    )

    # Ensure scope-task exists (idempotent)
    conn = sqlite3.connect(state_db_path)
    conn.row_factory = sqlite3.Row
    try:
        scope_task_id = _ensure_scope_task(conn)
        
        # Check if pending followup already exists for this scope (skip if so)
        existing = conn.execute(
            "SELECT followup_id FROM ctl_followup WHERE scope_task = ? AND state = 'pending' LIMIT 1",
            (scope_task_id,)
        ).fetchone()
        
        if existing:
            logger.info("Pending followup %s already exists for scope, skipping", existing["followup_id"])
            return {"flagged_skills": skill_names, "followup_id": existing["followup_id"]}
        
        # Create followup (kind=review, recipient=agent, scope_task=<generated task_id>)
        # Carrier: rrule="FREQ=DAILY" + due_at=now (first fire on next scan, daily thereafter)
        # followups.add generates its own followup_id (new_id("fu"))
        followups.add(
            conn,
            kind="review",
            scope_task=scope_task_id,
            text=text,
            recipient="agent",
            rrule="FREQ=DAILY",
            due_at=time.time(),  # first fire on next scan; rrule re-plates daily
        )
        conn.commit()
        
        # Get the newly created followup_id
        new_row = conn.execute(
            "SELECT followup_id FROM ctl_followup WHERE scope_task = ? ORDER BY created_at DESC LIMIT 1",
            (scope_task_id,)
        ).fetchone()
        followup_id = new_row["followup_id"] if new_row else None
        
    finally:
        conn.close()

    logger.info(
        "skill-health dispatcher: created followup %s for %d skill(s) %s",
        followup_id, len(flagged), skill_names,
    )
    return {
        "flagged_skills": skill_names,
        "followup_id": followup_id,
    }


def main() -> None:
    """CLI entry: run one dispatch pass. Exits 0 always (informational)."""
    import argparse
    from hermes_constants import get_hermes_home

    parser = argparse.ArgumentParser(description="Skill health dispatcher (one pass)")
    parser.add_argument("--state-db", default=None, help="state.db path (default: HERMES_HOME/state.db)")
    parser.add_argument("--selection-db", default=None, help="selection_evaluation.db path")
    args = parser.parse_args()

    home = get_hermes_home()
    state_db = args.state_db or str(home / "state.db")
    result = dispatch_skill_health_review(state_db, args.selection_db)
    if result["followup_id"]:
        print(f"Created followup {result['followup_id']} for skills: {result['flagged_skills']}")
    else:
        print("No flagged skills; no followup created.")


if __name__ == "__main__":
    main()