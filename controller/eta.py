"""controller.eta — ETA prediction for long runs (TZ controller-wake-syscalls
v1, §2.D, доктрина Архитектора 21.10: «ответ без предсказания — дефект
агента»).

The controller only RENDERS the prediction; the step-logger is the source:
it writes one metrics row per step into the event ledger —

    ctl_event(kind='step-metrics', task_id=...,
               payload={"s_per_step": 13.5, "steps_done": 12, "steps_total": 48})

— and the ETA is ``s_per_step × remaining steps``. A run without metrics on
file gets an honest "нет данных", never a guess: an absence of a prediction
is a visible defect, a fabricated one is a lie.
"""
from __future__ import annotations

import json
import sqlite3

STEP_METRICS_KIND = "step-metrics"


def step_metrics(conn: sqlite3.Connection, task_id: str) -> dict | None:
    """The newest step-metrics row for the task (or None: the logger has
    written nothing yet — that absence is the visible defect)."""
    row = conn.execute(
        "SELECT payload FROM ctl_event WHERE task_id=? AND kind=?"
        " ORDER BY ts DESC, rowid DESC LIMIT 1",
        (task_id, STEP_METRICS_KIND)).fetchone()
    if row is None:
        return None
    try:
        payload = json.loads(row["payload"] or "{}")
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _remaining_steps(conn: sqlite3.Connection, task_id: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) c FROM ctl_step WHERE task_id=?"
        " AND checkpoint IS NOT 0 AND status NOT IN ('done','cancelled')",
        (task_id,)).fetchone()["c"]


def eta_seconds(conn: sqlite3.Connection, task_id: str) -> float | None:
    """s_per_step × remaining steps. None when the source data is absent:
    a prediction without a measured speed is a guess, and guesses do not
    ride the wake event."""
    m = step_metrics(conn, task_id)
    if not m:
        return None
    try:
        s_per_step = float(m["s_per_step"])
    except (KeyError, TypeError, ValueError):
        return None
    if s_per_step <= 0:
        return None
    remaining = _remaining_steps(conn, task_id)
    # The logger's own accounting wins; fall back to the live step ledger.
    total = m.get("steps_total")
    done = m.get("steps_done")
    if total is not None and done is not None:
        remaining = max(0, int(total) - int(done))
    return s_per_step * remaining


def eta_line(conn: sqlite3.Connection, task_id: str) -> str | None:
    """The human/machine line a wake event carries, or None when no
    prediction is supportable (the absence is visible, not guessed)."""
    seconds = eta_seconds(conn, task_id)
    if seconds is None:
        return None
    remaining = _remaining_steps(conn, task_id)
    if remaining == 0:
        return f"ETA ≈ 0 (остатка шагов нет; task {task_id[-8:]})"
    if seconds >= 3600:
        human = f"≈ {seconds / 3600:.1f} ч"
    elif seconds >= 60:
        human = f"≈ {seconds / 60:.0f} мин"
    else:
        human = f"≈ {seconds:.0f} с"
    return f"ETA {human} ({remaining} шаг(ов) осталось, task {task_id[-8:]})"
