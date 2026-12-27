"""controller.night_sentinel — вечный хвостовой дежурный (Вл 27.12).

Инвариант владельца: «как минимум одна задача „отложенная на ночь“ есть
всегда, в хвосте очереди». Реализация без cron и без периодики: обычная задача
ctl_task в собственном скоупе (workdir по умолчанию HERMES_HOME/night-sentinel)
с зарезервированным приоритетом -1e6 — сортировка (-priority, updated_at)
держит её позади любых нормальных задач.

Дозирование выстрела (не чаще раза в сутки и только в тишине):
  * not_before в start_conditions — машинный суточный gap (уже существующий
    механизм eligible());
  * gate() в queue.eligible() пускает готовую задачу лишь при тишине человека
    >= idle_minutes и в опциональном окне локального времени.

Задача живёт тем же governed-конвейером, что и всё (мандат, approval,
бюджеты); это не скилл и не правило, а код ядра контроллера.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

logger = logging.getLogger("controller.night_sentinel")

MARKER = "[NIGHT-SENTINEL]"        # распознавание задачи-дежурного в goal
PRIORITY_BAND = -1_000_000.0       # зарезервированный хвостовой диапазон
_ID_PREFIX = "task-night"

DEFAULTS = {
    "enabled": True,
    "idle_minutes": 180,           # тишина, после которой можно работать
    "min_gap_hours": 20,           # не чаще раза в сутки
    "window": "",                  # "22:00-10:00"; "" = всегда
    "max_minutes": 40,             # бюджет времени одной смены дежурного
    "workdir": "",                 # default: HERMES_HOME/night-sentinel
    "goal": "",
}


def _cfg() -> dict:
    from hermes_cli.config import load_config

    cfg = load_config() or {}
    section = (cfg.get("controller") or {}).get("night_sentinel") or {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in section.items() if v not in (None, "")})
    return out


def is_sentinel(goal: str | None) -> bool:
    return bool(goal) and MARKER in goal


def _in_window(spec: str, now: float | None = None) -> bool:
    """«HH:MM-HH:MM» локального времени; пустая строка = всегда разрешено."""
    if not spec:
        return True
    try:
        a, b = spec.split("-", 1)
        h1, m1 = (int(x) for x in a.split(":")[:2])
        h2, m2 = (int(x) for x in b.split(":")[:2])
    except (ValueError, AttributeError):
        logger.warning("night_sentinel.window: не понимаю спецификацию %r", spec)
        return True
    t = time.localtime(now if now is not None else time.time())
    cur = t.tm_hour * 60 + t.tm_min
    lo, hi = h1 * 60 + m1, h2 * 60 + m2
    return cur >= lo and cur < hi if lo <= hi else (cur >= lo or cur < hi)


def gate(now: float | None = None) -> bool:
    """Пуск дежурного прямо сейчас? Только тишина + окно (gap даёт not_before)."""
    c = _cfg()
    if not c.get("enabled"):
        return False
    from . import human_presence

    idle_s = time.time() - human_presence.last_activity()
    if idle_s < float(c["idle_minutes"]) * 60:
        return False
    return _in_window(c["window"], now)


def _default_goal(c: dict) -> str:
    return (
        f"{MARKER} Ночной дежурный: ToDo sweep, steering-audit "
        f"(~/.hermes-dev/scripts/steering_audit.py), сверка незакрытых "
        f"claims; отчёт одним сообщением."
    )


def workdir_of(c: dict) -> str:
    wd = c.get("workdir") or ""
    if wd:
        return str(Path(wd).expanduser())
    # HERMES_HOME canon (Вл 27.12): no literal ~/.hermes fallback.
    from hermes_cli.config import get_hermes_home
    return str((get_hermes_home() / "night-sentinel").resolve())


def _next_not_before(conn, c: dict, wd: str, now: float) -> float:
    row = conn.execute(
        "SELECT MAX(updated_at) FROM ctl_task WHERE workdir=?"
        " AND goal LIKE ? AND state IN ('completed','cancelled')",
        (wd, f"%{MARKER}%"),
    ).fetchone()
    last = row[0] if row and row[0] else 0.0
    return max(now, last + float(c["min_gap_hours"]) * 3600)


def ensure(conn) -> str | None:
    """Создать дежурного, если живого нет; вернуть task_id или None."""
    c = _cfg()
    if not c.get("enabled"):
        return None
    from . import model

    wd = workdir_of(c)
    Path(wd).mkdir(parents=True, exist_ok=True)
    rows = conn.execute(
        "SELECT task_id, state FROM ctl_task WHERE workdir=? AND goal LIKE ?"
        " AND state NOT IN ('completed','failed','cancelled')",
        (wd, f"%{MARKER}%"),
    ).fetchall()
    if rows:
        # Самолечение после апдейта: живой дежурный, севший в draft или
        # заблокированный старым кодом ('empty plan' до seeding-фикса),
        # доводится до ready штатными переходами.
        from . import transitions
        for t in rows:
            if t["state"] in ("draft", "blocked"):
                transitions.transition(conn, t["task_id"], "ready",
                                       basis="night-sentinel heal")
        return None
    goal = c["goal"] or _default_goal(c)
    if MARKER not in goal:
        goal = f"{MARKER} {goal}"
    tid = model.create_task(conn, owner="agent", workdir=wd, goal=goal,
                            project_id="night-sentinel")
    _stamp_contract(conn, tid, c)
    # Дежурство как один шаг-инструкция: worker получит title брифом
    # («Controlled step»), как у followup-теней; без шага loop паркирует
    # задачу в 'blocked: empty plan' сразу после ready->running.
    model.add_step(conn, tid, "step",
                   "Ночной дежурный: прогнать steering_audit.py по state.db, "
                   "сделать ToDo-sweep по ~/.hermes-dev/ToDo.md, сверить "
                   "незакрытые claims; итог — одним сообщением владельцу.")
    # draft -> ready немедленно (предикат уже в контракте): «вечная» задача не
    # требует продюсера; guards отработают штатно, wake.notify() разбудит тикер.
    from . import transitions
    transitions.transition(conn, tid, "ready", basis="night-sentinel ensure")
    perm = model.get_permission(conn, wd)
    if not perm.get("enabled"):
        # Автономия только этого служебного скоупа; источник 'reconcile' =
        # «applied by infrastructure» (те же epoch-строки в логе владельца).
        model.set_permission(conn, wd, enabled=True, granted_via="reconcile")
        logger.info("night-sentinel scope enabled: %s", wd)
    logger.info("night-sentinel recreated: %s (workdir=%s)", tid, wd)
    return tid


def _stamp_contract(conn, task_id: str, c: dict) -> None:
    """EDITORIAL-ревизия: хвостовой приоритет, машинный предикат, суточный gap."""
    from . import model

    row = conn.execute(
        "SELECT fields FROM ctl_contract_revision WHERE task_id=? AND version=("
        "SELECT MAX(version) FROM ctl_contract_revision WHERE task_id=?)",
        (task_id, task_id),
    ).fetchone()
    fields = json.loads(row["fields"] or "{}") if row else {}
    fields["priority"] = PRIORITY_BAND
    fields["validation_cmd"] = "test -w \"$HOME\""  # машинный предикат для draft->ready
    sc = fields.get("start_conditions") or {}
    if isinstance(sc, dict):
        sc["not_before"] = _next_not_before(conn, c, workdir_of(c), time.time())
        fields["start_conditions"] = sc
    model.revise_contract(conn, task_id, fields, "EDITORIAL")


def ensure_for_scopes(conn, scopes=None) -> None:
    """Точка вызова из ticker.run_pump: идемпотентное поддержание инварианта."""
    try:
        ensure(conn)
    except Exception:  # дежурный не должен ломать pump
        logger.exception("night_sentinel.ensure failed")
