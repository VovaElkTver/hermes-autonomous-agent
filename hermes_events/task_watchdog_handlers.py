"""tasks_kernel stalled-task watchdog on the hermes_events ticker (task 7).

Carrier doctrine (Вл 29.10): the hermes_events Registry is the ONLY scheduler —
no cron, no systemd timers, no external duplicate. The handler is a gate shell:
``tasks_kernel.watchdog.enabled`` (config.yaml, default false) exits before
touching the DB; the scan itself is tasks_kernel.watchdog.scan — deterministic,
no LLM, no task work, only state transitions + owner notification.

TODO(phase 2, after acceptance): auto-retry of idempotent tasks — between the
scan and the notification, redeliver tasks whose meta marks them idempotent.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

TASK_WATCHDOG_EVENT = "task_watchdog"

# Same defaults as tasks_kernel/watchdog.py and hermes_cli.config_defaults;
# the config block is authoritative when present.
DEFAULT_STALL_THRESHOLD_S = 1800.0
DEFAULT_WAIT_THRESHOLD_S = 86400.0
DEFAULT_SCAN_PERIOD_S = 300.0
DEFAULT_NOTIFY_CAP = 10


def _watchdog_cfg() -> dict:
    from hermes_cli.config import load_config_readonly  # late import: facade seam
    try:
        cfg = (load_config_readonly().get("tasks_kernel") or {}).get("watchdog") or {}
    except Exception:  # health: allow BLE001 -- a broken config must not kill the ticker
        cfg = {}
    return cfg if isinstance(cfg, dict) else {}


def task_watchdog_scan(ts: float) -> None:
    """Periodic handler: flag stalled queue heads, notify the owner.

    Gate: ``tasks_kernel.watchdog.enabled`` default false — exits without
    touching the DB. INFO-logs per transition and per notification (inside
    tasks_kernel.watchdog.scan).
    """
    if not _watchdog_cfg().get("enabled", False):
        return
    from tasks_kernel import watchdog  # late import: facade seam
    cfg = _watchdog_cfg()
    res = watchdog.scan(
        ts,
        t_run=float(cfg.get("stall_threshold_s") or DEFAULT_STALL_THRESHOLD_S),
        t_wait=float(cfg.get("wait_threshold_s") or DEFAULT_WAIT_THRESHOLD_S),
        notify_cap=int(cfg.get("notify_cap") or DEFAULT_NOTIFY_CAP),
        retry_s=float(cfg.get("scan_period_s") or DEFAULT_SCAN_PERIOD_S),
    )
    if res["stalled"] or res["notified"]:
        logger.info("task watchdog: %s", res)


def task_boot_scan() -> None:
    """Startup reconciliation (task 7b): flag running rows stalled at process
    start, before the ticker's first periodic scan — a restart must never leave
    tasks waiting in an undefined state. Same gate as the periodic scan
    (``tasks_kernel.watchdog.enabled``, default false)."""
    if not _watchdog_cfg().get("enabled", False):
        return
    from tasks_kernel import watchdog  # late import: facade seam
    res = watchdog.boot_scan()
    if res["stalled"]:
        logger.info("task watchdog boot-scan: %s", res)


def register_task_watchdog_handlers(registry) -> None:
    """Register the watchdog as a periodic event — idempotent across restarts
    (same pattern as dispatcher_handlers.register_dispatcher_handlers)."""
    from hermes_events.registry import EventKind
    if registry.get(TASK_WATCHDOG_EVENT) is not None:
        return
    cfg = _watchdog_cfg()
    period = float(cfg.get("scan_period_s") or DEFAULT_SCAN_PERIOD_S)
    registry.register(
        id=TASK_WATCHDOG_EVENT,
        kind=EventKind.PERIODIC,
        when=0.0,
        handler=task_watchdog_scan,
        period_s=period if period > 0 else DEFAULT_SCAN_PERIOD_S,
        meta={"why": "tasks_kernel stalled-task watchdog on the hermes_events ticker"},
    )