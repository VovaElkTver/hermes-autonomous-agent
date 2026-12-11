"""Code-side event handlers (importable refs for the durable registry).

A registry row stores ``module:qualname`` — these functions must stay
importable at boot; renaming one parks its events loud on load, never silent.
"""

from __future__ import annotations

import logging

_log = logging.getLogger("hermes_events.handlers")


def heartbeat_probe(ts: float) -> None:
    """Smoke handler: proves the tick->queue->execute path end to end."""
    _log.info("heartbeat_probe fired at %s", ts)


MEMORY_CONSOLIDATION_EVENT = "memory_consolidation"
_DEFAULT_INTERVAL_DAYS = 7  # схема: hermes_cli/config_defaults.py memory.consolidation


def _consolidation_period_s(cfg: dict) -> float:
    """``interval_days * 86400``; missing/invalid/non-positive → schema default (7 days)."""
    try:
        period = float(cfg.get("interval_days", _DEFAULT_INTERVAL_DAYS)) * 86400
    except (TypeError, ValueError):
        return _DEFAULT_INTERVAL_DAYS * 86400
    return period if period > 0 else _DEFAULT_INTERVAL_DAYS * 86400


def memory_consolidation(ts: float) -> None:
    """Periodic: memory.consolidation cycle (B2: dedup + decay) on the L1 sqlite store.

    Cron запрещён (Вл 29.10) — только этот тикер. Флаг ``memory.consolidation.enabled``
    выключен по умолчанию: при enabled=false handler выходит БЕЗ записи state-файла
    и БЕЗ открытия DB — поведение при выключенном флаге не меняется absolutely.
    Interval-gate: state-файл ``~/.hermes/events/memory_consolidation.state``
    (``{"ts": ...}`` последнего УСПЕШНОГО прохода); период =
    ``memory.consolidation.interval_days * 86400``. State пишется только после
    успешного ``run_consolidation`` — сбой = state не тронут = повтор на следующем
    re-arm'е (at-least-once). db_path — та же деривация, что CLI-диспетч
    (``hermes_cli/main_agent_cmds.py``): ``get_hermes_home() / "memory.sqlite"``.
    """
    import json

    from hermes_cli.config import load_config_readonly
    from hermes_constants import get_hermes_home

    cfg = (load_config_readonly().get("memory") or {}).get("consolidation") or {}
    if not cfg.get("enabled", False):
        return  # флаг выключен: ни state, ни DB

    home = get_hermes_home()
    state = home / "events" / "memory_consolidation.state"
    try:
        last = float(json.loads(state.read_text()).get("ts", 0.0))
    except (OSError, ValueError, TypeError, AttributeError):
        last = 0.0  # нет state / повреждён = ещё не запускалось
    if ts - last < _consolidation_period_s(cfg):
        return  # интервал не выдержан

    db_path = get_hermes_home() / "memory.sqlite"
    if not db_path.exists():
        _log.warning("memory_consolidation: no %s — skip (state untouched)", db_path)
        return

    from agent.memory_consolidation import run_consolidation

    summary = run_consolidation(db_path, {
        "dedup_threshold": cfg.get("dedup_threshold", 0.95),
        "decay_days": cfg.get("decay_days", 60),
        "max_facts": cfg.get("max_facts_per_pass", 1000),
    })
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"ts": ts}))
    _log.info("memory_consolidation done: %s", summary)


def register_code_owned_handlers(registry) -> None:
    """Register this module's handlers as periodic events — idempotent across restarts.

    An existing DB row keeps its schedule (``Registry.load()`` rebuilt it); the
    handler's state-file gate is the authoritative interval. Called from the
    gateway bootstrap after ``Registry.load()``. ``kind=periodic`` requires
    ``period_s`` (registry.py); auto-rearm ONLY after completion (processor.py).
    ``when=0.0``: absolute epoch — due on the first tick after registration;
    the state gate decides what the first fire actually does.
    """
    from hermes_cli.config import load_config_readonly
    from hermes_events.registry import EventKind

    if registry.get(MEMORY_CONSOLIDATION_EVENT) is not None:
        return
    try:
        cfg = (load_config_readonly().get("memory") or {}).get("consolidation") or {}
    except Exception:  # health: allow BLE001 -- boot must not die on a config read
        cfg = {}
    registry.register(
        id=MEMORY_CONSOLIDATION_EVENT,
        kind=EventKind.PERIODIC,
        when=0.0,
        handler=memory_consolidation,
        period_s=_consolidation_period_s(cfg),
        meta={"why": "memory.consolidation cycle (B2) on the hermes_events ticker"},
    )


def refusal_watch(ts: float) -> None:
    """Periodic (600 s): refusals of gateway inbound messages — data-driven.

    Дайджест строк 'Native admission refused' из journalctl против прошлого
    состояния (~/.hermes/events/refusal_watch.state): новый отказ = сообщение
    в тред, тишина = молчание. Cron запрещён (Вл 29.10) — только этот тикер.
    First run = baseline (не будит комнату старьём эпохи SINCE).
    """
    import json
    import subprocess
    import urllib.request
    from pathlib import Path

    from hermes_constants import get_hermes_home

    home = get_hermes_home()
    state = home / "events" / "refusal_watch.state"
    state.parent.mkdir(parents=True, exist_ok=True)
    try:
        tok = (home / "rtx5090_token").read_text().strip()
    except OSError:
        _log.warning("refusal_watch: no token, skip")
        return
    r = subprocess.run(
        ["journalctl", "--user", "-u", "hermes-gateway", "--since",
         "2026-10-29 00:00", "--no-pager"],
        capture_output=True, text=True, timeout=30, check=False)
    lines = [ln for ln in r.stdout.splitlines()
             if "Native admission refused" in ln or "Native replay refused" in ln]
    ids = [ln.split("message=")[-1].strip() for ln in lines if "message=" in ln]
    prev = set()
    first_run = not state.exists()
    if not first_run:
        prev = set(json.loads(state.read_text()).get("ids", []))
    new = [i for i in ids if i not in prev]
    state.write_text(json.dumps({"ids": ids}))
    if first_run or not new:
        return  # baseline (не будим старьём) или тишина
    body = (f"refusal-watch: новых отказов: {len(new)}. Последние: {', '.join(new[-3:])}. "
            "Важное повтори — оно не сохранилось (текст из-за E2EE мне недоступен).")
    room = "%21yzPjsOSdMSfUfZKtVk%3Amx.elk.mobi"
    txn = f"rw{int(ts * 1000)}"
    url = f"https://mx.elk.mobi/_matrix/client/v3/rooms/{room}/send/m.room.message/{txn}"
    payload = {"msgtype": "m.text", "body": body,
               "m.relates_to": {"rel_type": "m.thread",
                                "event_id": "$AjyUaH00y_pl_F2ljdk6F8Kv13O2pElAI7vw2nW3k9A"}}
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": "Bearer " + tok,
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            _log.info("refusal_watch posted: %s", resp.read()[:80])
    except Exception as exc:
        _log.warning("refusal_watch: send failed: %r", exc)
