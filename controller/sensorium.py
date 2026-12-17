"""Sensorium-lite: LLM-free supervisory dimensions for the ticker.

Four cheap dimensions over read-only SQL (no model call): momentum, approval
pressure, stale approvals, error rate — plus one decision rule. A metric
without a consumer is noise: the breach list is the consumer signal (heartbeat
+ warning from the ticker), not a dashboard ornament.
"""
from __future__ import annotations

import time


def compute(conn) -> dict:
    now = time.time()
    q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    m600 = now - 600
    momentum = q("SELECT COUNT(*) FROM messages WHERE timestamp >= ?", m600) / 10.0
    pressure = q("SELECT COUNT(*) FROM pending_approvals WHERE state = 'pending'")
    stale = q("SELECT COUNT(*) FROM pending_approvals"
              " WHERE state = 'pending' AND created_at < ?", now - 1800)
    errors = q("SELECT COUNT(*) FROM messages WHERE role = 'tool' AND timestamp >= ?"
               " AND content LIKE '%\"error\"%'", m600) / 10.0
    breach = []
    if pressure >= 5:
        breach.append("approval_pressure")
    if stale >= 1:
        breach.append("stale_approvals")
    if errors > 2.0:
        breach.append("error_rate")
    if momentum > 0 and errors / momentum > 0.5:
        breach.append("error_share")
    return {"momentum_per_min": round(momentum, 2),
            "approval_pressure": pressure,
            "stale_approvals": stale,
            "error_rate_per_min": round(errors, 2),
            "breach": breach}