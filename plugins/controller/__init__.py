"""controller plugin hooks — the hook surface of the managed-autonomy controller.

Off unless config `controller.enabled: true` (plugins.entries.controller.settings.enabled
or top-level `controller.enabled`). Feature-flag discipline per the spec's task:
implementation lands under a disabled-by-default flag.

Wiring:
  pre_tool_call    -> dispatch barrier for autonomous-origin actions (epoch re-read at
                      dispatch time closes the pause race; supervisor tags children as
                      autonomous by session registry).
  post_tool_call   -> budget accounting per task_id (survives restart, not per-worker).
  transform_tool_result -> agent-event push seam (brief 2): pending ctl_agent_event rows
                      are injected into tool results; read-only, ack stays ctl_drain's.
  register()       -> restart recovery (Q5): operator /restart marker -> non-autonomous;
                      no marker (crash) -> continue with epoch bump; unfinished runs to
                      'unknown' awaiting verify (no blind retry).
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
from pathlib import Path

logger = logging.getLogger("controller")

_ctx = None
_lock_obj = threading.RLock()
_tls = threading.local()
_scope_by_session: dict[str, str] = {}
# S1.4 (TЗ thinking-enable): the worker process is spawned by make_worker WITH
# HERMES_CONTROLLER_TASK_ID in its environment — until now the hook side never
# read it, so the controller_task_id kwarg was always None: the tool_calls
# budget stayed at 0/NULL and budget_exhausted was identically False (same
# class as the 09.11 budget_exhausted fix). Resolution order: hook kwarg
# (explicit) -> dispatch env (the real path) -> scope fallback (pre only).
_TASK_ENV = "HERMES_CONTROLLER_TASK_ID"


def _enabled() -> bool:
    try:
        if _ctx is not None and _ctx.get_config("enabled", False):
            return True
    except Exception:
        pass
    # top-level config.yaml: controller.enabled (same source the core router uses)
    try:
        from gateway.run_inbound import _ctl_flag_on
        return _ctl_flag_on()
    except Exception:
        return False


# ---- structured deny contract + epoch guard (TZ deny→grant, mechanism A/PR1) ----
_EPOCH_GUARD = None


def _guard():
    global _EPOCH_GUARD
    if _EPOCH_GUARD is None:
        from controller.deny import EpochGuard
        _EPOCH_GUARD = EpochGuard()
    return _EPOCH_GUARD


def _scope_epoch(db, scope):
    try:
        from controller import model as _m
        return _m.get_permission(db, scope)["execution_epoch"] if scope else 0
    except Exception:
        return 0


def _db():
    """Per-thread state.db connection. sqlite3 enforces thread affinity and the
    gateway serves subagent tool hooks on worker threads: a module-level shared
    connection fails closed on every autonomous dispatch from a foreign thread
    (the 19.10 deleg_84b72e21 barrier outage)."""
    conn = getattr(_tls, "conn", None)
    if conn is None:
        from controller import model
        conn = model.connect()
        _tls.conn = conn
    return conn


# ---- dispatch barrier --------------------------------------------------------

def _default_scope() -> str:
    """Last-resort queue scope when a session has neither a pin nor a cwd
    record: the process working directory (tasks are queued per workdir)."""
    from pathlib import Path
    return str(Path.cwd().resolve())


def _resolve_live_scope(task_id: str) -> str:
    """Live session→scope (claim rtx5000 delegate-workdir-scope, defect 2):
    the session's terminal cwd record — seeded with the child's spawn workdir,
    refreshed after every completed command — resolved to the nearest managed
    scope up the tree. Explicit pins in ``_scope_by_session`` still win over
    the live record; the process cwd is the last resort. Any resolver failure
    falls back to the legacy process-cwd scope (no regression)."""
    try:
        from controller import scope as _scope_mod
        scope = _scope_mod.resolve_session_scope(_db(), task_id, _default_scope())
        _diagnose_scope(task_id, scope)
        return scope
    except Exception:
        return _default_scope()


def _diagnose_scope(task_id: str, scope: str) -> None:
    """Claim rtx5000 stage C, acceptance #5: a dispatch that lands under a
    non-managed scope must be readable in the log WITHOUT re-inference from
    restart-erased in-memory state — which input was missing: the session's
    cwd record (the seed) or the permission row. Fires only on the degraded
    paths; a clean record→managed-scope resolution stays quiet."""
    try:
        from controller import scope as _scope_mod
        import tools.terminal_tool as tt
        conn = _db()
        recorded = tt.get_session_cwd(task_id)  # same read resolve_session_scope does
        managed = _scope_mod.managed_scope(conn, scope)
        if recorded:
            base = str(Path(recorded).resolve())
            if managed is None:
                logger.warning(
                    "controller scope: task=%s recorded cwd=%s has no "
                    "ctl_autonomy_permission row up its tree; the barrier "
                    "fails 'never enabled' — no managed scope exists there",
                    task_id, base)
        else:
            if managed is None:
                logger.warning(
                    "controller scope: task=%s has no session cwd record "
                    "(seed lost or never written) AND no managed scope above "
                    "the process cwd (%s); the barrier fails 'never enabled'",
                    task_id, scope)
            else:
                logger.info(
                    "controller scope: task=%s has no session cwd record; "
                    "resolved to managed scope %s above the process cwd",
                    task_id, scope)
    except Exception:
        pass  # diagnostics must never disturb the barrier


def _origin_of(task_id: str, session_id: str) -> str:
    """Children spawned through delegate_task are the autonomous origin; operator
    sessions are interactive. supervisor's registry is the tag source (Q4 decision)."""
    try:
        from tools.delegate_tool_registry import _active_subagents
        with _lock_obj:
            return "autonomous" if task_id in _active_subagents else "user"
    except Exception:
        return "user"


def _on_pre_tool_call(tool_name: str = "", args: dict | None = None, task_id: str = "",
                      session_id: str = "", **kw):
    if not _enabled():
        return None
    try:
        from controller import barrier
        origin = _origin_of(task_id, session_id)
        if origin != "autonomous":
            return None
        # S2.1: the cognitive class is dispatched WITHOUT the permission/epoch
        # gate (human-approved constant; ledger discipline holds inside each
        # tool). This is what lets a paused or untasked child still think.
        if barrier.is_cognitive(tool_name):
            return None
        scope = _scope_by_session.get(session_id) or _resolve_live_scope(task_id)
        try:
            from controller.deny import deny_contract_enabled
            if deny_contract_enabled():
                # generation-guard (read-side): stamp the turn's scope epoch; a later
                # mismatch inside the same turn arms the policy_reloaded marker.
                _guard().observe(kw.get("turn_id") or session_id or task_id or "",
                                 _scope_epoch(_db(), scope))
        except Exception:
            pass  # the guard must never disturb dispatch
        task_id_ctl = kw.get("controller_task_id") or os.environ.get(_TASK_ENV) \
            or _task_for_scope(_db(), scope)
        ok, why = barrier.check(_db(), scope=scope, origin=origin, task_id=task_id_ctl)
        if not ok:
            # S1.4 (TЗ thinking-enable): a spent tool_calls budget is not a silent
            # stall — the running task is blocked and the ctl_event row recorded,
            # so the stop is a visible state change, not 'the next call got
            # refused' (reached only through the env/kwarg path, not scope).
            if task_id_ctl and "budget" in (why or ""):
                from controller import model as _m
                try:
                    _m.block_on_budget_exhausted(_db(), task_id_ctl, "tool_calls")
                except Exception as _exc:
                    logger.warning("controller budget-block transition failed: %s", _exc)
            from . import agent_tools
            if agent_tools.is_read_only(tool_name):
                # Declared read-only tools survive a blocked dispatch: looking at
                # the queue is the recovery path when autonomy is paused/stale.
                return None
            if tool_name == "ctl_request_grant":
                # A grant request is a queue row, not a world effect: the denied
                # side must be able to ask, else the deny→grant contract is a lie
                # for exactly the population it was built for (omp-review §1).
                return None
            deny_mod = None
            try:
                from controller import deny as deny_mod
            except Exception:
                pass
            if deny_mod is not None and deny_mod.deny_contract_enabled():
                deny_mod.emit_deny_event("barrier.dispatch",
                                         {"tool": tool_name, "origin": origin}, scope,
                                         conn=_db())
                # request_grant is only offered when the grant channel exists
                # (omp-review-v2 Q5: promising an option whose tool is absent
                # from the catalog is lying to the agent).
                _opts = ["wait_scope_enablement"]
                try:
                    from controller.grants import grant_request_enabled as _gre
                    if _gre():
                        _opts = ["request_grant", "wait_scope_enablement"]
                except Exception:
                    pass
                return {"action": "block", "message": deny_mod.render(deny_mod.deny_block(
                    gate="barrier.dispatch",
                    denied={"tool": tool_name, "origin": origin},
                    scope=scope,
                    rule_missing=why or "enable the scope for this workdir",
                    options=_opts))}
            return {"action": "block",
                    "message": f"[controller] autonomous dispatch blocked: {why}"}
    except Exception as exc:
        logger.warning("controller barrier error (fail-closed): %s", exc)
        return {"action": "block", "message": f"[controller] barrier error: {exc}"}
    return None


def _task_for_scope(conn, scope: str):
    row = conn.execute("SELECT task_id FROM ctl_task WHERE workdir=? AND state='running'"
                       " ORDER BY updated_at DESC LIMIT 1", (scope,)).fetchone()
    return row["task_id"] if row else None


# ---- budget accounting -------------------------------------------------------

def _on_post_tool_call(tool_name: str = "", args: dict | None = None, task_id: str = "",
                       session_id: str = "", **kw):
    if not _enabled() or kw.get("status") not in {"ok", "error"}:
        return
    try:
        from controller import model
        # Strict (no scope fallback): budget accounting must hit the RIGHT task —
        # crediting another scope's task would corrupt its limit check.
        tid = kw.get("controller_task_id") or os.environ.get(_TASK_ENV)
        if not tid:
            return
        model.add_budget(_db(), tid, "tool_calls", 1)
    except Exception as exc:
        logger.debug("controller budget accounting failed: %s", exc)
    return


# ---- agent-event push seam ---------------------------------------------------

def _on_transform_tool_result(tool_name: str = "", args: dict | None = None,
                              result: object = None, **kw):
    """Push seam for the AGENT channel (brief 2): while the controller is enabled,
    pending ctl_agent_event rows are injected into tool results so any turn absorbs
    queued machine material in its tool channel (agent_events docstring). Read-only:
    event state is never touched here — ack happens only via ctl_drain.

    Why not post_tool_call: that hook is observer-only — its return value is dropped
    by _emit_post_tool_call_hook and ``result`` is an immutable str passed by value,
    so nothing a hook does to kwargs reaches the model. transform_tool_result is the
    one seam whose string return replaces the result before it enters context."""
    if not _enabled():
        return None
    try:
        # generation-guard marker (TZ deny→grant, I3 read-side): the first tool result
        # of a turn whose scope epoch advanced since the turn started carries the
        # marker — the agent re-checks policy instead of blind-retrying a refusal.
        from controller.deny import POLICY_RELOADED_MARKER, deny_contract_enabled
        if deny_contract_enabled() and _guard().take(
                kw.get("turn_id") or kw.get("session_id") or kw.get("task_id") or ""):
            base = result if isinstance(result, str) and result else ""
            return (POLICY_RELOADED_MARKER + "\n" + base) if base else POLICY_RELOADED_MARKER
    except Exception:
        pass
    try:
        conn = _db()
        # Gated on the table existing, like the ctl_status read seam: a read-only
        # declaration must not CREATE inside the hook (no ensure_schema here).
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                            " AND name='ctl_agent_event'").fetchone():
            return None
        rows = conn.execute(
            "SELECT msg_id, kind, payload, created_at FROM ctl_agent_event"
            " WHERE state='pending' ORDER BY created_at, msg_id").fetchall()
        if not rows or not isinstance(result, str):
            return None
        import json
        first = rows[0]
        try:
            body = json.dumps(json.loads(first["payload"]), ensure_ascii=False)
        except (TypeError, ValueError):
            body = str(first["payload"])
        note = (f"\n[agent_events] {len(rows)} pending: {first['kind']}, "
                f"{body[:100]}...")
        return result + note
    except Exception as exc:
        logger.debug("controller agent-event injection failed: %s", exc)
        return None


def pump(scope: str, *, worker_fn=None, review_fn=None, max_steps: int = 20) -> list[dict]:
    """Drive the autonomous cycle for one scope (queue + loop). The engine is pure and
    tested; worker_fn is host-provided (headless executor or delegate dispatch) and
    review_fn defaults to the supervisor checkpoint. Safe to call from a periodic tick or a
    completion watcher: permission is re-checked at dispatch, so a paused queue no-ops."""
    from controller import loop as _loop
    if worker_fn is None:
        def worker_fn(run, task, step):
            return {"status": "failed", "artifacts": [],
                    "error": "no worker bound (increment-2 binding PR pending)"}
    if review_fn is None:
        review_fn = lambda run, step, arts: {"verdict": "needs_human",
                                             "detail": "no reviewer bound"}
    return _loop.run_cycle(_db(), scope=scope, worker_fn=worker_fn,
                           review_fn=review_fn, max_steps=max_steps)



import subprocess as _sp
import time as _time
_last_pump = 0.0


def _pump_spawn_kwargs() -> dict:
    """Same OS branch as the worker spawn (controller.workers._spawn_kwargs).
    Resolved once at plugin-import time so a missing/failing import can't ride
    inside _maybe_pump's broad except and silently kill the pump spawn."""
    try:
        from controller.workers import _spawn_kwargs
        return _spawn_kwargs()
    except Exception:
        import os as _os
        if _os.name == "nt":
            return {"creationflags": 0x00000200 | 0x00000008}  # NEW_PROCESS_GROUP|DETACHED
        return {"start_new_session": True}


_PUMP_SPAWN_KWARGS = _pump_spawn_kwargs()


def _maybe_pump(scope: str) -> None:
    """Fire-and-forget detached pump after a turn (spec §20 loop runner). Cooldown
    prevents spawn thrash; the pump process itself no-ops when permission is off or
    the queue is empty, so worker-session endings re-pumping is self-limiting."""
    global _last_pump
    with _lock_obj:
        if _time.time() - _last_pump < 30:
            return
        _last_pump = _time.time()
    try:
        import sys
        _sp.Popen([sys.executable, "-m", "controller.pump_cli", "--scope", scope],
                  cwd=str(Path(__file__).resolve().parents[2]),
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  **_PUMP_SPAWN_KWARGS)
    except Exception as exc:
        logger.debug("controller pump spawn failed: %s", exc)


def _on_post_llm_call(session_id: str = "", task_id: str = "", **kw):
    if not _enabled():
        return
    try:
        scope = _scope_by_session.get(session_id) or _resolve_live_scope(task_id or kw.get("task_id", ""))
        _maybe_pump(scope)
    except Exception as exc:
        logger.debug("controller post-llm pump check failed: %s", exc)
    return


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
    ctx.register_hook("post_tool_call", _on_post_tool_call)
    ctx.register_hook("post_llm_call", _on_post_llm_call)
    ctx.register_hook("transform_tool_result", _on_transform_tool_result)
    try:
        from . import agent_tools
        for _name, _schema, _handler in agent_tools.tool_defs():
            ctx.register_tool(name=_name, toolset="controller", schema=_schema,
                              handler=_handler, emoji=agent_tools.EMOJI,
                              check_fn=_enabled)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("controller: agent tools registration failed: %s", exc,
                       exc_info=True)
    if _enabled():
        logger.info("controller: managed autonomy enabled (flag on)")
        try:
            from controller import commands as _cmds, reconcile as _rec
            mode = _cmds.on_restart(_db(), scope="default")
            rep = _rec.recover(_db(), verify_fn=lambda r: "not_started")
            logger.info("controller recovery: mode=%s unresolved_runs=%s",
                        mode["mode"], [x["run_id"] for x in rep])
        except Exception as exc:
            logger.warning("controller recovery failed: %s", exc)
        # The autonomy loop itself now runs IN THIS PROCESS: one daemon thread,
        # fixed cadence, no background scheduler for the mechanics. Ownership (flock) makes it a
        # gateway singleton even though CLI/worker processes also load this plugin.
        try:
            from agent import safe_mode as _safe_mode
            if _safe_mode.is_safe():
                logger.info("SAFE MODE: controller pump not started")
            else:
                from controller import ticker as _ticker
                started = _ticker.start_default()
                logger.info("controller ticker: %s",
                            "in-thread scheduler started" if started
                            else "not started (another live gateway owns the loop)")
        except Exception as exc:
            logger.warning("controller ticker start failed: %s", exc)
