"""Контракт on/off для code-side handler'ов hermes_events (A7-wiring, пункт 3a).

Тесты refusal_watch/heartbeat_probe в репозитории отсутствуют (инстанс-侧),
поэтому домашний адрес handler-контрактов — tests/hermes_events/ рядом с
test_contract.py (ядро периодики).
"""

import io
import json

import pytest

from hermes_events.handlers import (
    MEMORY_CONSOLIDATION_EVENT,
    memory_consolidation,
    register_code_owned_handlers,
)
from hermes_events.processor import EventProcessor
from hermes_events.registry import EventKind, Registry
from hermes_events.store import EventStore

# Эпоха-масштаб: interval-gate сравнивает с реальным system epoch (ts от processor'а).
_EPOCH = 1_700_000_000.0


class FakeClock:
    def __init__(self, t: float = _EPOCH):
        self.t = t

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def _patch_config(monkeypatch, consolidation: dict) -> None:
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {"memory": {"consolidation": consolidation}},
    )


def _patch_run_consolidation(monkeypatch) -> list:
    calls = []

    def fake(db_path, config=None):
        calls.append((db_path, config))
        return {"duplicates_found": 0, "duplicates_invalidated": 0}

    monkeypatch.setattr("agent.memory_consolidation.run_consolidation", fake)
    return calls


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _write_state(home, ts: float) -> None:
    (home / "events").mkdir(parents=True, exist_ok=True)
    (home / "events" / "memory_consolidation.state").write_text(json.dumps({"ts": ts}))


def _touch_db(home) -> None:
    # handler требует существования memory.sqlite (как CLI-диспетч); сам файл
    # не открывается — run_consolidation подменён monkeypatch'ем.
    (home / "memory.sqlite").touch()


def _read_state(home) -> float:
    return json.loads((home / "events" / "memory_consolidation.state").read_text())["ts"]


# -- (a) флаг выключен: поведение не меняется absolutely ----------------------


def test_disabled_is_noop_no_state_no_db(monkeypatch, home):
    _patch_config(monkeypatch, {"enabled": False})
    calls = _patch_run_consolidation(monkeypatch)
    memory_consolidation(_EPOCH)
    assert calls == []
    assert not (home / "events" / "memory_consolidation.state").exists()
    assert not (home / "events").exists()  # выключенный флаг: даже state-каталог не создаётся
    assert not (home / "memory.sqlite").exists()


def test_disabled_default_config_is_noop(monkeypatch, home):
    # секция отсутствует вовсе (дефолт схемы enabled=False) — тот же no-op
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly", lambda: {"memory": {}})
    calls = _patch_run_consolidation(monkeypatch)
    memory_consolidation(_EPOCH)
    assert calls == []
    assert not (home / "events" / "memory_consolidation.state").exists()


def test_disabled_leaves_existing_state_untouched(monkeypatch, home):
    _write_state(home, 1.0)
    _patch_config(monkeypatch, {"enabled": False, "interval_days": 7})
    calls = _patch_run_consolidation(monkeypatch)
    memory_consolidation(_EPOCH)
    assert calls == []
    assert _read_state(home) == 1.0  # state не перечитан-перезаписан


# -- (b)+(c) флаг включён: interval-gate и вызов run_consolidation ------------


def test_enabled_first_run_consolidates_and_writes_state(monkeypatch, home):
    _touch_db(home)
    _patch_config(monkeypatch, {
        "enabled": True, "interval_days": 7,
        "dedup_threshold": 0.9, "decay_days": 30, "max_facts_per_pass": 500,
    })
    calls = _patch_run_consolidation(monkeypatch)
    memory_consolidation(_EPOCH)
    assert len(calls) == 1
    db_path, cfg = calls[0]
    assert db_path == home / "memory.sqlite"  # та же деривация, что CLI-диспетч
    assert cfg == {"dedup_threshold": 0.9, "decay_days": 30, "max_facts": 500}
    assert _read_state(home) == _EPOCH


def test_enabled_within_interval_skips(monkeypatch, home):
    _write_state(home, _EPOCH - 1000.0)  # прошлый проход 1000 s назад < 7 дней
    _patch_config(monkeypatch, {"enabled": True, "interval_days": 7})
    calls = _patch_run_consolidation(monkeypatch)
    memory_consolidation(_EPOCH)
    assert calls == []
    assert _read_state(home) == _EPOCH - 1000.0  # gate не продвинулся


def test_enabled_after_interval_runs(monkeypatch, home):
    _touch_db(home)
    _write_state(home, _EPOCH - 86400 - 1)
    _patch_config(monkeypatch, {"enabled": True, "interval_days": 1})
    calls = _patch_run_consolidation(monkeypatch)
    memory_consolidation(_EPOCH)
    assert len(calls) == 1
    assert _read_state(home) == _EPOCH  # state продвинулся после успешного прохода


def test_enabled_missing_db_skips_without_state(monkeypatch, home):
    _patch_config(monkeypatch, {"enabled": True, "interval_days": 7})
    calls = _patch_run_consolidation(monkeypatch)
    memory_consolidation(_EPOCH)
    assert calls == []
    assert not (home / "events" / "memory_consolidation.state").exists()


def test_corrupt_state_treated_as_never_run(monkeypatch, home):
    _touch_db(home)
    (home / "events").mkdir(parents=True, exist_ok=True)
    (home / "events" / "memory_consolidation.state").write_text("not-json")
    _patch_config(monkeypatch, {"enabled": True, "interval_days": 7})
    calls = _patch_run_consolidation(monkeypatch)
    memory_consolidation(_EPOCH)
    assert len(calls) == 1
    assert _read_state(home) == _EPOCH


# -- registry: kind=periodic с period_s, идемпотентность -----------------------


def test_registration_periodic_with_period_s(tmp_path, monkeypatch):
    _patch_config(monkeypatch, {"enabled": False, "interval_days": 2})
    reg = Registry(FakeClock(), store=EventStore(tmp_path / "events.db"))
    register_code_owned_handlers(reg)
    ev = reg.get(MEMORY_CONSOLIDATION_EVENT)
    assert ev is not None
    assert ev.kind is EventKind.PERIODIC
    assert ev.period_s == 2 * 86400
    assert ev.handler_ref == "hermes_events.handlers:memory_consolidation"
    assert ev.t == 0.0  # due на первом же тике после регистрации


def test_registration_idempotent_keeps_schedule(tmp_path, monkeypatch):
    _patch_config(monkeypatch, {"enabled": True, "interval_days": 7})
    reg = Registry(FakeClock(), store=EventStore(tmp_path / "events.db"))
    register_code_owned_handlers(reg)
    ev = reg.get(MEMORY_CONSOLIDATION_EVENT)
    ev.t = 555.0  # расписание после re-arm'ов
    reg.save(ev)
    register_code_owned_handlers(reg)
    assert reg.get(MEMORY_CONSOLIDATION_EVENT).t == 555.0
    assert len(reg) == 1


def test_registration_invalid_interval_defaults_to_seven_days(tmp_path, monkeypatch):
    _patch_config(monkeypatch, {"enabled": True, "interval_days": "abc"})
    reg = Registry(FakeClock(), store=EventStore(tmp_path / "events.db"))
    register_code_owned_handlers(reg)
    assert reg.get(MEMORY_CONSOLIDATION_EVENT).period_s == 7 * 86400


# -- полный путь processor'а с реальным handler'ом -----------------------------


def test_processor_fires_registered_handler(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    (home / "memory.sqlite").touch()
    _patch_config(monkeypatch, {"enabled": True, "interval_days": 1})
    calls = _patch_run_consolidation(monkeypatch)

    clock = FakeClock()
    reg = Registry(clock, store=EventStore(tmp_path / "events.db"))
    register_code_owned_handlers(reg)
    proc = EventProcessor(registry=reg, clock=clock, journal_path=io.StringIO())
    clock.advance(1)
    assert proc.tick() == 1
    proc._run_one(MEMORY_CONSOLIDATION_EVENT)

    assert len(calls) == 1
    assert calls[0][0] == home / "memory.sqlite"
    ev = reg.get(MEMORY_CONSOLIDATION_EVENT)
    assert ev.t == clock.now() + 86400  # auto-rearm от completion, не от плана