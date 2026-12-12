"""Periodic dispatcher pump: runs skill-health dispatcher on the hermes_events ticker.

This module wires the skill-health feedback loop (dispatcher → ctl_followup → ticker
→ ctl_agent_event → curator pass) to the hermes_events Registry (the kernel's answer
to cron). The pump handler is idempotent and gate-controlled.

Doctrine (Вл 12.12, periodic-no-cron-wsl):
- Carrier is hermes_events Registry (ticker-based, not systemd timer)
- Cadence: daily (period_s=86400) — one dispatcher pass per day
- Gate: config.yaml skill_health.dispatcher.enabled (default false)
- Handler is code-owned (register_code_owned_handlers, not DB row)

The handler calls dispatch_skill_health_review, which:
1. Runs the aggregator (selection_log → failure_patterns + skill_gap_registry)
2. If problems found, creates ctl_followup (kind=review, period_s=86400, rrule=DAILY)
3. The ctl_followup is then picked up by controller/ticker.py run_followups (15s scan)
4. run_followups wakes the agent via agent_events (ctl_agent_event ledger)
5. Layer C (curator pass) reads the ledger and calls LLM

This module is the **pump** that starts the loop (step 1-2). Steps 3-5 are downstream
and driven by the existing controller ticker.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# Event ID (hermes_events Registry key)
SKILL_HEALTH_DISPATCH_EVENT = "skill_health_dispatch"
SKILL_HEALTH_CURATOR_EVENT = "skill_health_curator"


def _dispatcher_gate_enabled() -> bool:
    """Read config.yaml skill_health.dispatcher.enabled (default false).

    Returns:
        True if enabled, False otherwise.
    """
    try:
        from hermes_cli.config import load_config_readonly
        
        cfg = load_config_readonly()
        skill_health = cfg.get("skill_health") or {}
        dispatcher = skill_health.get("dispatcher") or {}
        enabled = dispatcher.get("enabled", False)
        
        return bool(enabled)
    except Exception as exc:
        logger.warning("Dispatcher gate read failed (defaulting to disabled): %s", exc)
        return False


def skill_health_dispatch(ts: float) -> None:
    """Periodic: skill-health dispatcher pass on the hermes_events ticker.

    Cron запрещён (Вл 29.10) — только этот тикер. Gate ``skill_health.dispatcher.enabled``
    выключен по умолчанию: при enabled=false handler выходит БЕЗ записи state-файла
    и БЕЗ запуска dispatcher — поведение при выключенном флаге не меняется absolutely.

    State-file gate: ``~/.hermes/events/skill_health_dispatch.state``
    (``{"ts": ...}`` последнего успешного прохода); период = 86400 (daily).

    State пишется только после успешного dispatch — сбой = state не тронут = повтор
    на следующем re-arm'е (at-least-once).
    """
    from hermes_constants import get_hermes_home

    # Gate check
    if not _dispatcher_gate_enabled():
        logger.debug("Dispatcher gate disabled; skipping pass")
        return

    # State-file gate (interval check)
    state_dir = get_hermes_home() / "events"
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path = state_dir / "skill_health_dispatch.state"

    try:
        if state_path.exists():
            state_data = json.loads(state_path.read_text(encoding="utf-8"))
            last_ts = state_data.get("ts", 0)
            # interval = 86400 (daily)
            if ts - last_ts < 86400:
                logger.debug("Dispatcher interval not elapsed; skipping (last=%s, now=%s)", last_ts, ts)
                return
    except Exception as exc:
        logger.warning("Dispatcher state read failed (proceeding): %s", exc)

    # Run dispatcher
    try:
        from gateway.skill_health_dispatcher import dispatch_skill_health_review

        state_db = str(get_hermes_home() / "state.db")
        selection_db = str(get_hermes_home() / "cache" / "selection_evaluation.db")

        result = dispatch_skill_health_review(state_db, selection_db)

        flagged = result.get("flagged_skills", [])
        followup_id = result.get("followup_id")

        if flagged:
            logger.info("Dispatcher pass: flagged %d skills, followup %s", len(flagged), followup_id)
        else:
            logger.info("Dispatcher pass: no flagged skills")

        # Write state (only on success)
        state_path.write_text(
            json.dumps({"ts": ts, "flagged": flagged, "followup_id": followup_id}, ensure_ascii=False),
            encoding="utf-8",
        )

    except Exception as exc:
        logger.error("Dispatcher pass failed (state not written, retry on next tick): %s", exc)
        # State NOT written → at-least-once: next tick will retry


def _get_curator_gate_enabled() -> bool:
    """Read config.yaml skill_health.curator.enabled (default false).

    Returns:
        True if enabled, False otherwise.
    """
    try:
        from hermes_cli.config import load_config_readonly
        
        cfg = load_config_readonly()
        skill_health = cfg.get("skill_health") or {}
        curator = skill_health.get("curator") or {}
        enabled = curator.get("enabled", False)
        
        return bool(enabled)
    except Exception as exc:
        logger.warning("Curator gate read failed (defaulting to disabled): %s", exc)
        return False


def curator_pass(ts: float) -> None:
    """Periodic: skill-health curator pass on the hermes_events ticker.

    Gate ``skill_health.curator.enabled`` default false: handler exits without
    calling LLM when enabled=false.

    State-file gate: ``~/.hermes/events/curator_pass.state``
    (``{"ts": ...}`` of last successful pass); period = 3600 (hourly).
    """
    from hermes_constants import get_hermes_home

    # Gate check
    if not _get_curator_gate_enabled():
        logger.debug("Curator gate disabled; skipping pass")
        return

    # State-file gate (interval check)
    state_dir = get_hermes_home() / "events"
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path = state_dir / "curator_pass.state"

    try:
        if state_path.exists():
            state_data = json.loads(state_path.read_text(encoding="utf-8"))
            last_ts = state_data.get("ts", 0)
            # interval = 3600 (hourly)
            if ts - last_ts < 3600:
                logger.debug("Curator interval not elapsed; skipping (last=%s, now=%s)", last_ts, ts)
                return
    except Exception as exc:
        logger.warning("Curator state read failed (proceeding): %s", exc)

    # Run curator pass
    try:
        from gateway.curator_llm_pass import run_curator_pass

        state_db = str(get_hermes_home() / "state.db")
        selection_db = str(get_hermes_home() / "cache" / "selection_evaluation.db")

        processed = run_curator_pass(state_db, selection_db)

        if processed > 0:
            logger.info("Curator pass: processed %d events", processed)
        else:
            logger.info("Curator pass: no events processed")

        # Write state (only on success)
        state_path.write_text(
            json.dumps({"ts": ts, "processed": processed}, ensure_ascii=False),
            encoding="utf-8",
        )

    except Exception as exc:
        logger.error("Curator pass failed (state not written, retry on next tick): %s", exc)
        # State NOT written → at-least-once: next tick will retry


def register_skill_health_handlers(registry) -> None:
    """Register skill-health dispatcher + curator as periodic events — idempotent.

    An existing DB row keeps its schedule (``Registry.load()`` rebuilt it); the
    handler's state-file gate is the authoritative interval. Called from the
    gateway bootstrap after ``Registry.load()``. ``kind=periodic`` requires
    ``period_s`` (registry.py); auto-rearm ONLY after completion (processor.py).
    ``when=0.0``: absolute epoch — due on the first tick after registration;
    the state gate decides what the first fire actually does.

    Args:
        registry: hermes_events Registry instance
    """
    from hermes_events.registry import EventKind

    if registry.get(SKILL_HEALTH_DISPATCH_EVENT) is None:
        registry.register(
            id=SKILL_HEALTH_DISPATCH_EVENT,
            kind=EventKind.PERIODIC,
            when=0.0,  # due on first tick; state gate decides
            handler=skill_health_dispatch,
            period_s=86400.0,  # daily
            meta={"why": "skill-health dispatcher pump (Layer B: selection_log → ctl_followup)"},
        )
    
    if registry.get(SKILL_HEALTH_CURATOR_EVENT) is None:
        registry.register(
            id=SKILL_HEALTH_CURATOR_EVENT,
            kind=EventKind.PERIODIC,
            when=0.0,  # due on first tick; state gate decides
            handler=curator_pass,
            period_s=3600.0,  # hourly
            meta={"why": "skill-health curator pass (Layer C: LLM analysis → ledger)"},
        )