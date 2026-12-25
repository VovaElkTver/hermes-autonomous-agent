"""Feature bundles: named groups of config flags flipped together.

``hermes config features <bundle> on|off|status`` — one command activates a
coherent feature surface (e.g. ``steering``) without the user having to know
every flag name. Writes go through :func:`set_config_value` (the same dotted-key
writer as ``hermes config set``), so comment-preserving save semantics,
fail-closed write guards and auto bool-coercion all apply unchanged. Overrides
outside the bundle keys are never touched.

Adding a bundle = one entry in :data:`FEATURE_BUNDLES`. Keys must be known
config paths; unknown/renamed keys fail loudly at flip time instead of silently
writing a dead value.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

# Bundle registry: bundle name -> ordered dotted-key -> value-when-"on".
# "off" writes the complement (True <-> False); non-bool entries would need an
# explicit off-value — keep every entry boolean until such a need appears.
FEATURE_BUNDLES: dict[str, dict[str, bool]] = {
    # Steering / system-reminders surface (levels A+B): unified <system-reminder>
    # tag + steering rule registry seams + repeat-failure seed rule.
    "steering": {
        "context_steer.enabled": True,
        "steer_repeat.enabled": True,
        "steering_reminders_enabled": True,
        "steering.enabled": True,
        "steering_empty_result_nudge": True,
        "steering_context_threshold_nudge": True,
    },
    # TZ rtx5090-reflect-wake-class v1: the heartbeat-initiative wake class
    # (`reflect` ctl_followup kind; inbound-snapshot injection, crc32 jitter,
    # per-node wakes/min budget, model_class=cheap). Owner-only activation —
    # the agent tool surface has no switch for it.
    "reflect-wake": {
        "reflect_wake.enabled": True,
    },
    # TZ-memdoor-5090-v2 L2: per-task caps on agent-registered periodics
    # (times<=60, expiry horizon, no overlap). OFF keeps the tool refusing
    # times/expiry_h outright.
    "agent-periodic-bounds": {
        "agent_periodic_bounds.enabled": True,
    },
    # target_accept: accept-target contract gates (default OFF in defaults).
    "target-accept": {
        "target_accept.enabled": True,
    },
    # Planning sync to LadybugDB/LanceDB (Вл 22.12: OFF until explicitly enabled
    # — the mechanism must be turned on deliberately, per profile).
    "planning-sync": {
        "planning.enabled": True,
        "planning.auto_sync": True,
    },
    # S3 HEARTBEAT_OK dedup of periodic review answers (bare-token / identical
    # body skips the wake). Default OFF keeps byte-for-byte pre-S3 behavior.
    "heartbeat-dedup": {
        "heartbeat_dedup.enabled": True,
    },
}

#: Optional bundle preconditions: bundle -> callable returning None when the
#: environment satisfies activation, else a human-readable reason. Consulted on
#: "on" only (turning a feature OFF never needs a provider). RuntimeErrors raised
#: here surface as clean CLI errors via _run_write_command.
PRECONDITIONS: dict[str, Callable[[], Optional[str]]] = {}


def _check_planning_embeddings() -> Optional[str]:
    """planning-sync needs a LIVE embeddings endpoint at flip time: without it
    the store would fill with zero-vector rows awaiting backfill (honest but
    useless until the provider returns). Returns an error reason or None."""
    try:
        from gateway.dialogue_watcher import _embed
        vectors = _embed(["precondition-ping"])
        if vectors and len(vectors[0]) > 0 and any(vectors[0]):
            return None
        return "embedding endpoint resolved but returned empty/zero vectors"
    except Exception as exc:
        return (f"embedding endpoint unreachable ({exc}); planning-sync would "
                "only produce zero-vector rows")


# Registered here so bundle activation carries its provider gate with it.
PRECONDITIONS["planning-sync"] = _check_planning_embeddings


# ---------------------------------------------------------------------------
# Subsystem catalog (Вл 25.12: агент должен знать ПОДСИСТЕМЫ, а не ключи).
#
# Полный реестр = флиппаемые бандлы + всегда-живое ядро + опциональные слои с
# собственными конфиг-флагами. Каждый элемент честно резолвит своё состояние;
# категория подсказывает, откуда берётся состояние.
#

#: Always-on core of the autonomy loop (no flag: these ARE the fork).
_CORE_SUBSYSTEMS: list[tuple[str, str]] = [
    ("core.ticker",
     "Такт 1 Гц: pump (5 мин дренаж очередей), watchdog (30 мин), "
     "followups-scan (15 c), decide, sensorium."),
    ("core.task-queue",
     "Очередь ctl_task: строгий draft-гейт контракта → ready → running → "
     "терминалы; переходы через transitions + мандаты (ctl_mandate)."),
    ("core.agent-events",
     "Дюрабельный машинный канал ctl_agent_event: DECIDE-дайджесты, "
     "reflect-wake'и, followup-wakes. Никогда не попадает в чат человеку."),
    ("core.followups",
     "Followups v2: reminder (due_at), review (period_s/rrule, B4 re-plate), "
     "плюс kind=reflect при включённом reflect-wake."),
    ("core.decide",
     "S2.6 «решить, что делать»: событийный терн по watermark — переходы "
     "needs_human/completed/blocked, noop-эскалации, материал при пустой очереди."),
    ("core.outbox",
     "Исходящие: идемпотентные msg_id, порядок на беседу, dropped не "
     "переотправляется."),
    ("core.grants",
     "Узкие scope-гранты: ctl_request_grant → решение владельца → применение "
     "права; аудируемый путь расширения полномочий."),
]


def _raw_flag(path: str) -> bool:
    node: Any = _read_raw_safe()
    for segment in path.split("."):
        if not isinstance(node, dict) or segment not in node:
            return False
        node = node[segment]
    return bool(node)


#: Optional layers outside FEATURE_BUNDLES: own config gates, real subsystems.
_OPTIONAL_SUBSYSTEMS: list[tuple[str, str, str]] = [
    ("memory.sqlite", "sqlite L1 «Holographic»: facts/entities/FTS5-fallback "
     "+ векторы; включён когда memory.provider=sqlite.",
     "memory.provider"),
    ("memory.agent-session", "L4 иерархическая память сессий на LanceDB "
     "(episodes); плагин agent_session.",
     "agent_session.enabled"),
    ("memory.conversation-graph", "Граф сообщений NetworkX/LanceDB: identity "
     "binding, тракинг диалогов.", "conversation_graph.enabled"),
    ("recall.hybrid", "Гибридный RRF-recall: sqlite facts + lancedb episodes + "
     "ladybug граф в префетч контекста.", "agent.hybrid_recall.enabled"),
    ("emotional-system", "Phase-4 эмоциональный слой + выбор скиллов "
     "(tone-hint в промпт; НЕ выгейтнут полностью — смотри journal).",
     "emotional_system.enabled"),
]


def subsystem_catalog() -> list[dict]:
    """FULL subsystem view of the fork: core (always on) + flippable bundles +
    optional layers, each with a plain-language meaning and honest live state.
    This is what agents reason about; dotted keys are implementation."""
    cat: list[dict] = []
    for name, desc in _CORE_SUBSYSTEMS:
        cat.append({"name": name, "description": desc,
                    "category": "core", "enabled": True, "keys": []})
    cat.extend(describe_bundles())
    for name, desc, key in _OPTIONAL_SUBSYSTEMS:
        cat.append({"name": name, "description": desc, "category": "optional-layer",
                    "enabled": _raw_flag(key), "keys": [key]})
    return cat


#: Human/agent-facing identity of each subsystem: what it IS, not which keys
#: flip. Kept next to the registry so a bundle cannot land without its system
#: description (agents reason about subsystems, not dotted keys — Вл 25.12).
BUNDLE_DESCRIPTIONS: dict[str, str] = {
    # Steering / system-reminders surface (levels A+B): unified <system-reminder>
    # tag + steering rule registry seams + repeat-failure seed rule.
    "steering":
        "Steering: harness вставляет короткие system-reminder пометки между "
        "шагами (реестр правил условие→текст, cooldown/fingerprint).",
    # TZ rtx5090-reflect-wake-class v1: the heartbeat-initiative wake class.
    "reflect-wake":
        "Reflect wake: периодическая инициатива — агент просыпается по таймеру, "
        "смотрит снимок непросмотренного инбаунда и stalled-задач; пусто = тихий ход.",
    # TZ-memdoor-5090-v2 L2 caps on agent periodics.
    "agent-periodic-bounds":
        "Periodic bounds: ограничения на агентские периодические регистрации "
        "(times<=60, expiry-горизонт, без наложений одинаковых строк).",
    # target_accept: accept-target contract gates.
    "target-accept":
        "Target accept: контракты приёмки целей (accept-gates) в очереди задач.",
    # Planning sync to LadybugDB/LanceDB (Вл 22.12: OFF until explicitly enabled).
    "planning-sync":
        "Planning sync: мост ctl_task -> LadybugDB/LanceDB (граф зависимостей + "
        "семантический поиск артефактов). Требует живой embeddings-endpoint.",
    # S3 HEARTBEAT_OK dedup of periodic review answers.
    "heartbeat-dedup":
        "Heartbeat dedup: периодический ответ 'HEARTBEAT_OK' не будит никого "
        "(дедуп bare-token/идентичного тела ревью).",
}


def describe_bundles() -> list[dict]:
    """The SUBSYSTEM catalog agents should reason about: name, meaning, live
    on/off state, and the keys each maps to (keys are the implementation, the
    name is the interface). Read-only."""
    raw = _read_raw_safe()

    def _live(key: str) -> bool:
        node: Any = raw
        for segment in key.split("."):
            if not isinstance(node, dict) or segment not in node:
                return False
            node = node[segment]
        return bool(node)

    def _effective(name: str) -> bool:
        # Config is the base truth; a bundle may declare an env-first owner
        # switch that overrides the config value in the live process.
        if name == "reflect-wake":
            try:
                from controller.followups import reflect_enabled
                return reflect_enabled()
            except Exception:
                return False
        return all(_live(k) for k in FEATURE_BUNDLES[name])

    return [{"name": name,
             "description": BUNDLE_DESCRIPTIONS.get(name, ""),
             "category": "bundle",
             "enabled": _effective(name),
             "keys": sorted(FEATURE_BUNDLES[name])}
            for name in bundle_names()]


def bundle_names() -> list[str]:
    return sorted(FEATURE_BUNDLES)


def _resolved_value(key: str, root_cfg: dict[str, Any]) -> Any:
    node: Any = root_cfg
    for segment in key.split("."):
        if not isinstance(node, dict) or segment not in node:
            return None
        node = node[segment]
    return node


def _read_raw_safe() -> dict[str, Any]:
    from hermes_cli.config import read_raw_config

    try:
        return read_raw_config() or {}
    except Exception:
        return {}


def apply_bundle(name: str, turn_on: bool, *, log: Callable[[str], None] | None = None) -> list[tuple[str, bool]]:
    """Flip every key of bundle *name* to *turn_on*; returns the written pairs.

    Idempotent: keys already at the target value are still written (set is cheap and
    `save` semantics keep explicit user intent visible), so re-running ``on`` never
    half-applies after a manual partial edit.
    """
    from hermes_cli.config import set_config_value

    if turn_on:
        reason = PRECONDITIONS.get(name, lambda: None)()
        if reason:
            raise RuntimeError(f"bundle '{name}' precondition failed: {reason}")

    keys = FEATURE_BUNDLES.get(name)
    if keys is None:
        raise KeyError(f"unknown feature bundle: {name!r} (known: {', '.join(bundle_names())})")
    written: list[tuple[str, bool]] = []
    for key in keys:
        set_config_value(key, "true" if turn_on else "false")
        written.append((key, turn_on))
        if log is not None:
            log(f"{'✓' if turn_on else '✗'} {key} = {'true' if turn_on else 'false'}")
    return written


def status_bundle(name: str) -> list[tuple[str, Any]]:
    """Current raw-config value of every bundle key (None = absent)."""
    keys = FEATURE_BUNDLES.get(name)
    if keys is None:
        raise KeyError(f"unknown feature bundle: {name!r} (known: {', '.join(bundle_names())})")
    raw = _read_raw_safe()
    return [(key, _resolved_value(key, raw)) for key in keys]
