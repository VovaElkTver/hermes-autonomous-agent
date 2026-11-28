"""Session housekeeping / stall / catalog-refresh watcher loops, bound onto ``GatewayRunner`` via the MRO.

``gateway.run`` internals are imported lazily inside method bodies (import cycle), so
``patch("gateway.run.X")`` keeps intercepting them at call time.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import Counter
from typing import Any, Dict, Optional

from gateway.session_stall import (
    format_session_stall_notification,
    resolve_session_idle_seconds_from_activity,
    should_clear_session_stall_notification,
    should_emit_session_stall_notification,
)

# Log-record parity with the origin module.
logger = logging.getLogger("gateway.run")

_SESSION_STORE_PRUNE_INTERVAL = 3600.0  # once per hour


def deafness_scan(window_s: float = 300.0, min_refusals: int = 3) -> list:
    """One pass of the admission-deafness contour: group the refusal ledger by
    (platform, chat), alert the deaf ones, clear the alert key for the recovered
    ones (recurrence is news again). Separate from the async watcher so the
    contour is testable without a GatewayRunner (incident 28.11 matrix-deafness)."""
    from gateway import session_envelope
    rows = session_envelope.recent_refusals(window_s)
    grouped: dict[Any, list] = {}
    for ts, platform, chat, clause in rows:
        grouped.setdefault((platform, chat), []).append(clause)
    from controller import alerts, model
    conn = model.connect()
    fired: list = []
    try:
        for (platform, chat), clauses in grouped.items():
            if len(clauses) < min_refusals:
                continue
            key = f"admission-deafness:{platform}:{chat}"
            line = alerts.maybe_alert(
                conn, key, "admission-deafness", backoff_s=3600.0,
                platform=platform, chat=chat, n=len(clauses),
                window_min=int(window_s // 60), clauses=",".join(sorted(set(clauses))[:3]))
            if line:
                alerts.deliver(line, f"{platform}:{chat}" if platform and chat else "")
                fired.append(line)
        live_keys = {f"admission-deafness:{p}:{c}" for (p, c), cl in grouped.items()
                     if len(cl) >= min_refusals}
        for row in conn.execute("SELECT alert_key FROM ctl_alert_state"
                                " WHERE alert_key LIKE 'admission-deafness:%'"):
            if row["alert_key"] not in live_keys:
                alerts.clear_alert(conn, row["alert_key"])
    finally:
        conn.close()
    return fired


async def _interruptible_sleep(runner, seconds: int) -> None:
    """Sleep in 1s increments so the watcher stops quickly when ``runner._running`` flips."""
    for _ in range(seconds):
        if not runner._running:
            break
        await asyncio.sleep(1)


class GatewaySessionWatchersMixin:
    """Session housekeeping / stall / catalog-refresh watcher loops for GatewayRunner."""

    async def _session_housekeeping_watcher(self, interval: int = 300):
        """Reclaim resources without ending durable conversations."""
        await asyncio.sleep(60)
        while self._running:
            try:
                await self._session_housekeeping()
            except Exception as e:
                logger.debug("Session housekeeping error: %s", e)
            await _interruptible_sleep(self, interval)

    async def _session_housekeeping(self) -> None:
        """Idle/pressure agent-cache sweeps plus the hourly SessionStore prune."""
        try:
            if evicted := self._sweep_idle_cached_agents():
                logger.info("Agent cache idle sweep: evicted %d agent(s)", evicted)
        except Exception as e:
            logger.debug("Idle agent sweep failed: %s", e)
        # Neither LRU cap nor idle TTL knows what a cached transcript costs in memory.
        try:
            # Neither the LRU cap nor the idle TTL is aware of how much memory a cached transcript costs, so
            # a busy gateway keeps every warm session's tool output resident until RSS hits the cgroup limit
            # (#80764). Shed LRU transcripts once the heap is over budget; they reload from the persisted
            # session on the next turn.
            self._sweep_agent_cache_under_pressure()
        except Exception as e:
            logger.debug("Agent cache pressure sweep failed: %s", e)
        # Prune stale SessionStore entries: the dict + sessions.json otherwise grow unbounded.
        prune_ts = getattr(self, "_last_session_store_prune_ts", 0.0)  # tests may omit
        if time.time() - prune_ts > _SESSION_STORE_PRUNE_INTERVAL:
            try:
                max_age = int(getattr(self.config, "session_store_max_age_days", 0) or 0)
                if max_age > 0 and (n := await self.async_session_store.prune_old_entries(max_age)):
                    logger.info("SessionStore prune: dropped %d stale entries", n)
            except Exception as e:
                logger.debug("SessionStore prune failed: %s", e)
            self._last_session_store_prune_ts = time.time()

    def _session_stall_timeout_seconds(self) -> float:
        """Return configured stall timeout (seconds); 0 disables the watchdog."""
        from gateway.run import _float_env
        return _float_env("HERMES_SESSION_STALL_TIMEOUT", 300)

    def _session_activity_for_stall(self, session_key: str) -> Optional[dict]:
        """Stall-progress snapshot from ``AIAgent.get_activity_summary()`` only; no other clocks.

        See #72039.
        """
        from gateway.run import _AGENT_PENDING_SENTINEL
        agent = (getattr(self, "_running_agents", None) or {}).get(session_key)
        if agent is None or agent is _AGENT_PENDING_SENTINEL:
            return None
        try:
            summary = agent.get_activity_summary()
        except Exception:  # incl. AttributeError: agent without an activity summary
            return None
        return summary if isinstance(summary, dict) else None

    def _stall_candidates(self) -> dict[str, tuple[Any, Any]]:
        """session_key -> (adapter, pending event) from every live adapter's pending slot (default
        + multiplex profiles, deduped by identity), then the overflow queues; first one wins."""
        candidates: dict[str, tuple[Any, Any]] = {}
        maps = (getattr(self, "adapters", {}), *getattr(self, "_profile_adapters", {}).values())
        adapters = {id(a): a for m in maps for a in list(m.values()) if a is not None}
        for adapter in adapters.values():
            pending = getattr(adapter, "_pending_messages", None) or {}
            for session_key, event in list(pending.items()):
                if session_key and session_key not in candidates and event is not None:
                    candidates[session_key] = (adapter, event)
        for session_key, overflow in list((getattr(self, "_queued_events", None) or {}).items()):
            if not session_key or session_key in candidates or not overflow:
                continue
            source = getattr(overflow[0], "source", None)
            if source is not None and (adapter := self._delivery_adapter_for(source)) is not None:
                candidates[session_key] = (adapter, overflow[0])
        return candidates

    async def _check_session_stalls(self, timeout_seconds: float) -> int:
        """Notify once per stall episode for pending inbound sessions; returns notices sent."""
        if getattr(self, "_session_stall_notified", None) is None:  # tests may build bare runners
            self._session_stall_notified = {}
        notified_map = self._session_stall_notified
        sent, now, candidates = 0, time.time(), self._stall_candidates()
        # Every candidate carries a non-None pending event, so has_pending_inbound is always True.
        for session_key, (adapter, pending_event) in list(candidates.items()):
            activity = self._session_activity_for_stall(session_key)
            idle_seconds = resolve_session_idle_seconds_from_activity(activity, now=now)
            if should_clear_session_stall_notification(
                timeout_seconds=timeout_seconds, idle_seconds=idle_seconds, has_pending_inbound=True
            ):
                notified_map.pop(session_key, None)
            if idle_seconds is None or not should_emit_session_stall_notification(
                timeout_seconds=timeout_seconds, idle_seconds=idle_seconds,
                has_pending_inbound=True, already_notified=bool(notified_map.get(session_key)),
            ):
                continue
            if await self._notify_session_stall(
                session_key, adapter, pending_event, idle_seconds, activity or {},
                timeout_seconds, notified_map,
            ):
                sent += 1
        # Drop latches for sessions that no longer appear in any pending map.
        for key in [k for k in notified_map if k not in candidates]:
            notified_map.pop(key, None)
        return sent

    async def _notify_session_stall(self, session_key: str, adapter, pending_event,
                                    idle_seconds: float, activity: dict, timeout_seconds: float,
                                    notified_map: dict) -> bool:
        """Log one stall episode and deliver the notice. True only when sent (latched);
        undeliverable (no chat_id) latches without sending; send failures never latch."""
        from gateway.run import _STALL_NOTIFY_SEND_TIMEOUT_SECONDS
        logger.warning(
            "Session stall detected: session=%s idle=%.0fs (timeout=%.0fs, ~%d min); pending "
            "inbound present | last_activity=%s | provenance=%s (agent.session_stall_timeout)",
            session_key, idle_seconds, timeout_seconds, max(1, int(idle_seconds // 60)),
            activity.get("last_activity_desc") or activity.get("last_activity_description")
            or "unknown",
            activity.get("provenance") or activity.get("last_activity_provenance") or "unknown",
        )
        source = getattr(pending_event, "source", None)
        if not getattr(source, "chat_id", None):
            logger.warning("Session stall notify skipped (no chat_id): session=%s", session_key)
            notified_map[session_key] = True  # cannot deliver; latch to avoid log spam every tick
            return False
        # Re-read pending state + activity IMMEDIATELY before delivery: the snapshot ages while
        # earlier candidates await sends; an agent that progressed (or drained its queue) must not
        # get a false stall notice. Abort with the latch un-set so the next tick re-evaluates.
        # See #76354.
        still_pending = (
            (getattr(adapter, "_pending_messages", None) or {}).get(session_key) is not None
            or bool((getattr(self, "_queued_events", None) or {}).get(session_key))
        )
        fresh_idle = resolve_session_idle_seconds_from_activity(
            self._session_activity_for_stall(session_key), now=time.time()
        )
        if not still_pending or (fresh_idle is not None and fresh_idle < timeout_seconds):
            logger.info("Session stall notify aborted (no longer stale): session=%s pending=%s "
                        "fresh_idle=%s", session_key, still_pending, fresh_idle)
            notified_map.pop(session_key, None)  # re-arm so a FUTURE genuine stall notifies again
            return False
        from gateway.warning_notifications import present_notification
        from gateway.run import _async_profile_runtime_scope
        try:
            metadata = self._thread_metadata_for_source(source)
            notice = format_session_stall_notification(idle_seconds)
            result = None
            async def send_notice():
                nonlocal result
                # Bound the send: a wedged adapter transport (network hang, dead websocket) must not
                # block the watcher pass — siblings would go unevaluated and the watcher stop.
                result = await asyncio.wait_for(
                    adapter.send(str(source.chat_id), notice, metadata=metadata),
                    timeout=_STALL_NOTIFY_SEND_TIMEOUT_SECONDS,
                )
            async with _async_profile_runtime_scope(self._resolve_profile_home_for_source(source)):
                presented = await present_notification(send_notice, platform=source.platform)
            if not presented:
                notified_map[session_key] = True  # suppressed: latch so the stall is not re-evaluated every tick
                return False
            # Adapters often return SendResult(success=False) instead of raising.
            if result is not None and getattr(result, "success", True) is False:
                raise RuntimeError(getattr(result, "error", "send returned success=False"))
        except TimeoutError:
            logger.warning(
                "Session stall notify send timed out after %.0fs for %s; will retry next tick",
                _STALL_NOTIFY_SEND_TIMEOUT_SECONDS, session_key,
            )
            return False
        except Exception as exc:
            logger.warning("Session stall notify failed for %s: %s", session_key, exc)
            return False
        notified_map[session_key] = True
        return True

    async def _model_catalog_refresh_watcher(self) -> None:
        """Refresh the /model picker's remote catalogs every TTL window. The picker itself only
        refreshes on a cold/stale open, so if nobody opens ``/model`` the cache never updates."""
        from hermes_cli.model_catalog import refresh_catalogs, refresh_interval_seconds
        await asyncio.sleep(30)  # let startup settle
        while self._running:
            try:
                await asyncio.to_thread(refresh_catalogs)
            except Exception as exc:
                logger.debug("Model catalog refresh failed: %s", exc)
            try:
                interval = refresh_interval_seconds()
            except Exception:
                interval = 1200.0
            deadline = time.monotonic() + interval
            while self._running and time.monotonic() < deadline:
                await asyncio.sleep(min(30.0, max(0.0, deadline - time.monotonic())))

    async def _heartbeat_watcher(self, interval: float = 15.0) -> None:
        """Loop-level liveness: touch ``$HERMES_HOME/gateway-heartbeat`` every tick so the
        out-of-band watchdog can detect a wedged event loop (process alive, loop dead).
        An idle gateway logs ZERO lines per minute, so log freshness is NOT a liveness
        signal — this file's mtime is. Payload: "<pid> <epoch>". Errors are swallowed:
        a flaky fs must not kill the supervised task, a stale file is fail-visible
        (watchdog treats missing/stale as unknown, not dead)."""
        import os
        from pathlib import Path
        hb = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes")) / "gateway-heartbeat"
        while self._running:
            try:
                hb.write_text(f"{os.getpid()} {time.time():.0f} {self._receive_pulse_json()}")
            except Exception:
                logger.debug("heartbeat write failed", exc_info=True)
            await _interruptible_sleep(self, int(max(1, interval)))

    def _receive_pulse_map(self) -> dict:
        """L1 deafness sensor (rtx5090-gateway-deafness contour): platform -> seconds since
        that platform's last receive evidence. Only adapters that publish
        ``receive_evidence_age()`` are measured; others report ``"unknown"`` and a missing
        heartbeat is fail-visible — the watchdog must never read absence as death.
        Platforms whose adapter never got created report ``"no_adapter"`` (deaf by R1 class).
        Keys are platform NAMES (Enum ``.value``) so the map stays JSON-serializable —
        ``Platform`` is a plain Enum, and an un-serialized enum key would silently drop
        the whole map at the json boundary."""
        def _key(name: Any) -> str:
            value = getattr(name, "value", None)
            return str(value if value is not None else name)

        pulses: dict = {}
        for name, adapter in dict(getattr(self, "adapters", None) or {}).items():
            key = _key(name)
            fn = getattr(adapter, "receive_evidence_age", None)
            try:
                pulses[key] = fn() if callable(fn) else "unknown"
            except Exception:
                pulses[key] = "unknown"
        failed = getattr(self, "_failed_platforms", None) or {}
        names = failed.keys() if isinstance(failed, dict) else failed
        for name in names:
            pulses.setdefault(_key(name), "no_adapter")
        return pulses

    def _receive_pulse_json(self) -> str:
        import json
        try:
            return json.dumps(self._receive_pulse_map(), sort_keys=True, separators=(",", ":"))
        except Exception:
            return "{}"

    async def _stale_transport_guard(self, interval: float = 60.0, threshold_s: float = 600.0,
                                     startup_grace_s: float = 120.0) -> None:
        """Д2 (incident 28.11: gateway lived 9h15m with the loop alive and Matrix unprocessed).

        ``start_loop_liveness_watchdog`` proves the loop dispatches; it cannot see a dead
        sync task inside a healthy loop. A connected Matrix adapter stamps ``_last_sync_ts``
        on every applied sync response (``_absorb_sync``) — long-polling advances it even
        with zero traffic, so its age is a true transport-freshness clock. Past
        ``threshold_s`` (10 min per the fleet TZ) on two consecutive ticks: one critical
        diag line + ``request_restart`` (drain-aware; durable inbound admissions in the
        state store survive the bounce). Opt out: ``gateway.stale_transport_watchdog=false``.
        """
        config = getattr(self, "config", None)
        if config is not None and not getattr(config, "stale_transport_watchdog", True):
            return
        if config is not None:
            threshold_s = float(getattr(config, "stale_transport_threshold_s", threshold_s))
        strikes: dict = {}
        await _interruptible_sleep(self, int(max(1, startup_grace_s)))
        while getattr(self, "_running", True):
            now = time.time()
            for name, adapter in list((getattr(self, "adapters", None) or {}).items()):
                if getattr(adapter, "_client", None) is None:
                    continue  # not connected: nothing to declare fresh
                ts = float(getattr(adapter, "_last_sync_ts", 0.0) or 0.0)
                if ts <= 0:
                    continue  # never completed a sync: connect path owns that failure
                if now - ts > threshold_s:
                    strikes[name] = strikes.get(name, 0) + 1
                    if strikes[name] >= 2:
                        logger.critical(
                            "stale transport (Д2 guard): %s last sync %.0fs ago > %.0fs; "
                            "requesting gateway restart, queued inbound persists",
                            name, now - ts, threshold_s)
                        self.request_restart(via_service=True)
                        return
                else:
                    strikes[name] = 0
            await _interruptible_sleep(self, int(max(1, interval)))

    async def _admission_deafness_guard(self, interval: float = 60.0, window_s: float = 300.0,
                                        min_refusals: int = 3) -> None:
        """Admission-deafness contour (incident 28.11: Д4/Д7 shipped a red admission
        contract and the gateway refused EVERY matrix text for 36 min while the Д2
        stale-sync guard above stayed silent — refusals do not stall the sync, so
        transport freshness proved nothing). The ledger in
        ``gateway.session_envelope._refuse`` is the choke-point record; K refusals for
        one chat inside W means that chat is deaf: alert the owner once per persisting
        condition (backoff ladder via ctl_alert_state), delivered to the deaf chat
        itself — sending works there, receiving is what died. Restart deliberately NOT
        requested: the cause is deterministic contract code, a bounce re-runs it.
        Opt out: ``gateway.admission_deafness_watchdog=false``.
        """
        config = getattr(self, "config", None)
        if config is not None and not getattr(config, "admission_deafness_watchdog", True):
            return
        await _interruptible_sleep(self, 90)  # boot/reconnect churn refuses things legitimately
        while getattr(self, "_running", True):
            try:
                fired = await asyncio.to_thread(deafness_scan, window_s, min_refusals)
                for line in fired:
                    logger.critical("admission deafness: %s", line)
            except Exception as exc:  # a broken contour must log, never strand the loop
                logger.debug("admission deafness guard error: %s", exc)
            await _interruptible_sleep(self, int(max(1, interval)))

    async def _session_stall_watcher(self, interval: float = 30.0):
        """Pending-inbound + stale-activity stall watchdog. Progress comes only from
        ``get_activity_summary()``; pending inbound is a notify policy gate, not a progress clock.
        Notify-only: never kills the turn (contrast ``gateway_timeout`` / ``shutdown_watchdog``).

        See #72016.
        See #72039.
        """
        # Short initial delay so startup reconnect noise does not false-fire.
        await asyncio.sleep(min(30.0, max(1.0, float(interval))))
        while self._running:
            try:
                if (timeout := self._session_stall_timeout_seconds()) > 0:
                    await self._check_session_stalls(timeout)
            except Exception as exc:
                logger.debug("Session stall watcher error: %s", exc)
            await _interruptible_sleep(self, max(1, int(float(interval))))
