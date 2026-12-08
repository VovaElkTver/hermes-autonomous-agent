"""Phase B Task B2 — Forecast: approval prediction with confidence scoring.

Predicts whether a task's proposed action will be approved, based on:
- Historical approval rates for similar tasks
- Contract quality (completeness, acceptance criteria, restrictions)
- Reversibility of the action
- Presence of external side effects

The forecast module integrates with controller.model (task/contract/approval data),
controller.transitions (state machine), and controller.effects (side-effect queue).

Scoring:
- score: 0.0-1.0 (0=likely rejected, 1=likely approved)
- confidence: 0.0-1.0 (how certain we are in the score)
- basis: list of factors that influenced the prediction
- reversible: bool (can the action be undone?)

Usage:
    from controller.forecast import compute_approval_forecast
    forecast = compute_approval_forecast(conn, "task-123")
    # forecast = {"score": 0.75, "confidence": 0.8, "basis": [...], "reversible": True}
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from . import model


def compute_approval_forecast(conn: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    """Predict approval likelihood for a task's proposed action.

    Returns:
        {
            "score": float  # 0.0-1.0, higher = more likely approved
            "confidence": float  # 0.0-1.0, how certain we are
            "basis": list[str]  # human-readable factors
            "reversible": bool  # can the action be undone?
        }

    Raises:
        LookupError: if task_id does not exist
    """
    task = model.get_task(conn, task_id)
    if task is None:
        raise LookupError(f"no such task: {task_id}")

    # Gather signals
    hist_rate = _historical_approval_rate(conn, task_id)
    quality = _contract_quality(conn, task_id)
    reversible = _check_reversibility(conn, task_id)
    has_effects = _has_external_side_effects(conn, task_id)

    # Score components
    score = 0.5  # neutral prior
    confidence = 0.3  # start low, grow with evidence
    basis = []

    # Historical approval rate (strongest signal if we have data)
    if hist_rate is not None:
        # Blend historical rate with prior
        n = _approval_sample_size(conn, task_id)
        weight = min(1.0, n / 5.0)  # need ~5 samples for full weight
        score = score * (1 - weight) + hist_rate * weight
        confidence += 0.3 * weight
        basis.append(f"historical approval rate: {hist_rate:.2f} ({n} samples)")

    # Contract quality
    score += (quality - 0.5) * 0.3  # quality boosts or penalizes
    confidence += 0.2
    basis.append(f"contract quality: {quality:.2f}")

    # Reversibility
    if reversible:
        score += 0.15
        confidence += 0.1
        basis.append("action is reversible")
    else:
        score -= 0.1
        confidence += 0.1
        basis.append("action is irreversible (requires extra care)")

    # External side effects
    if has_effects:
        score -= 0.2
        confidence += 0.15
        basis.append("task has external side effects (lower approval likelihood)")

    # Clamp score to [0, 1]
    score = max(0.0, min(1.0, score))
    confidence = max(0.0, min(1.0, confidence))

    return {
        "score": score,
        "confidence": confidence,
        "basis": basis,
        "reversible": reversible,
    }


def _historical_approval_rate(conn: sqlite3.Connection, task_id: str) -> float | None:
    """Compute historical approval rate for similar tasks.

    Looks at tasks in the same scope (workdir) with similar contract structure.
    Returns approval rate (0.0-1.0) or None if no history.
    """
    task = model.get_task(conn, task_id)
    if task is None:
        return None

    # Find similar tasks: same workdir, similar action_class (from contract)
    # For MVP: look at all tasks in the same scope
    rows = conn.execute(
        "SELECT task_id FROM ctl_task WHERE workdir=? AND task_id != ? LIMIT 50",
        (task["workdir"], task_id),
    ).fetchall()

    if not rows:
        return None

    approved = 0
    total = 0
    for row in rows:
        other_id = row["task_id"]
        # Check if this task has any approvals
        approval_row = conn.execute(
            "SELECT 1 FROM ctl_approval WHERE task_id=? LIMIT 1",
            (other_id,),
        ).fetchone()
        if approval_row:
            approved += 1
        total += 1

    if total == 0:
        return None

    return approved / total


def _approval_sample_size(conn: sqlite3.Connection, task_id: str) -> int:
    """Count how many similar tasks we have for historical comparison."""
    task = model.get_task(conn, task_id)
    if task is None:
        return 0
    row = conn.execute(
        "SELECT COUNT(*) c FROM ctl_task WHERE workdir=? AND task_id != ?",
        (task["workdir"], task_id),
    ).fetchone()
    return row["c"] if row else 0


def _contract_quality(conn: sqlite3.Connection, task_id: str) -> float:
    """Assess contract completeness and clarity (0.0-1.0).

    Heuristics:
    - Has acceptance criteria? (+0.3)
    - Has restrictions? (+0.2)
    - Has allowed_actions? (+0.2)
    - Has validation_cmd? (+0.2)
    - Has budgets defined? (+0.1)
    """
    contract = model.current_contract(conn, task_id)
    if not contract:
        return 0.0

    score = 0.0

    # Acceptance criteria
    if contract.get("acceptance"):
        score += 0.3

    # Restrictions
    if contract.get("restrictions"):
        score += 0.2

    # Allowed actions
    if contract.get("allowed_actions"):
        score += 0.2

    # Validation command
    if contract.get("validation_cmd"):
        score += 0.2

    # Budgets
    budgets = contract.get("budgets", {})
    if budgets and any(v > 0 for v in budgets.values()):
        score += 0.1

    return min(1.0, score)


def _check_reversibility(conn: sqlite3.Connection, task_id: str) -> bool:
    """Determine if the task's action is reversible.

    Heuristics:
    - Check ctl_event rows for irreversible operation markers.
    - Check the contract's allowed_actions for irreversible tools.
    - Otherwise, assume reversible (conservative default for unknown actions).

    Irreversible action patterns (MVP):
    - delete, destroy, remove, send, post, push, deploy
    """
    # Check contract for irreversible actions
    contract = model.current_contract(conn, task_id)
    if contract:
        allowed = contract.get("allowed_actions", [])
        irreversible_patterns = {"delete", "destroy", "remove", "send", "post", "push", "deploy"}
        for action in allowed:
            action_lower = str(action).lower()
            if any(pattern in action_lower for pattern in irreversible_patterns):
                return False

    # Check events for irreversible markers
    rows = conn.execute(
        "SELECT payload FROM ctl_event WHERE task_id=? AND kind LIKE '%irreversible%'",
        (task_id,),
    ).fetchall()
    if rows:
        return False

    # Default: reversible
    return True


def _has_external_side_effects(conn: sqlite3.Connection, task_id: str) -> bool:
    """Check if the task has external side effects (network, filesystem writes, etc.).

    Looks at the contract's allowed_actions for external-facing tools.
    """
    contract = model.current_contract(conn, task_id)
    if not contract:
        return False

    allowed = contract.get("allowed_actions", [])
    # External-facing tool patterns (MVP)
    external_patterns = {
        "terminal", "browser", "web_search", "web_extract",
        "send_message", "post", "email", "github", "git.push",
    }
    for action in allowed:
        action_lower = str(action).lower()
        if any(pattern in action_lower for pattern in external_patterns):
            return True

    return False