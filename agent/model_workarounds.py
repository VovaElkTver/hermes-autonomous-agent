"""Per-model workaround ("костыль") administration.

Admin surface for model-specific quirks, expressed as *data* in config rather than
per-model code. Two families of workarounds:

* **Request-side** (костыль A) — a per-model ``request`` payload that is deep-merged
  into the provider's ``extra_body`` (e.g. SGLang/Qwen ``chat_template_kwargs:
  {enable_thinking: false}``). Reuses the same per-model spelling-tolerant matching as
  ``agent.reasoning_overrides``.
* **State-side** (костыль B) — per-model gates that keep ``reasoning_content`` out of
  the durable transcript / replay: ``reasoning_persist`` (don't write it to state.db)
  and ``reasoning_replay`` (don't re-inject it on session resume).

Config schema::

    agent:
      model_workaround_defaults:          # applies to every model (safe no-ops by default)
        reasoning_persist: true
        reasoning_replay: true
        request: {}                       # global request extra_body (optional)
      model_workarounds:                  # per-model, spelling-tolerant; overrides defaults
        qwen435:
          request:
            chat_template_kwargs:
              enable_thinking: false
          reasoning_persist: false
          reasoning_replay: false

Resolution is a pure function of ``(cfg, model)`` so it is unit-testable without a
gateway. Defaults are deliberately *no-ops* (persist/replay stay ``True``) so enabling
the module never changes behaviour unless an entry opts in.
"""

from __future__ import annotations

from typing import Any

# Private by convention in hermes_constants but the canonical spelling-tolerance helper
# every per-model override (reasoning_overrides, provider_routing) already reuses.
from hermes_constants import _canonical_model_variants

# Durable-transcript keys that carry a model's thinking text. When
# ``reasoning_persist`` is False these are stripped before the row is written so the
# thinking does not accumulate in state.db. Kept in sync with
# ``gateway/session_transcript._ASSISTANT_ONLY_KEYS``.
REASONING_PERSIST_KEYS: tuple[str, ...] = (
    "reasoning",
    "reasoning_content",
    "reasoning_details",
    "codex_reasoning_items",
)

# Replay fields that carry thinking text re-injected on resume. When ``reasoning_replay``
# is False these are dropped from the replay entry so the prior thinking does not bloat the
# reconstructed prompt. Kept in sync with ``gateway/run._ASSISTANT_REPLAY_FIELDS`` (the
# thinking-text subset).
REASONING_REPLAY_KEYS: tuple[str, ...] = (
    "reasoning",
    "reasoning_content",
    "reasoning_details",
    "codex_reasoning_items",
)

_DEFAULTS = {"reasoning_persist": True, "reasoning_replay": True, "request": {}}


def _deep_merge(base: Any, override: Any) -> Any:
    """Deep-merge ``override`` onto ``base`` (dicts merged recursively; scalars / lists in
    ``override`` win wholesale). Neither input is mutated."""
    if not isinstance(base, dict) or not isinstance(override, dict):
        return override
    out = {**base}
    for k, v in override.items():
        out[k] = _deep_merge(base.get(k), v) if (k in base and isinstance(base.get(k), dict)) else v
    return out


def _coerce_bool(value: Any, fallback: bool) -> bool:
    """Tolerant YAML bool: only a real False / "false" / "no" / "off" disables; anything
    unset/empty falls back. A stray truthy value keeps the fallback."""
    if value is None:
        return fallback
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in {"", "false", "no", "off", "0"}
    return bool(value)


def resolve_model_workarounds(cfg: dict | None, model: str) -> dict[str, Any]:
    """Effective workaround bundle for *model*.

    Returns ``{"extra_body": {...}, "reasoning_persist": bool, "reasoning_replay": bool}``.
    Per-model entries (spelling-tolerant, first match wins) override
    ``agent.model_workaround_defaults``; unset values keep the module default (no-op).
    An empty/missing ``cfg`` or ``model`` yields the pure no-op bundle so callers can call it
    unconditionally.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    agent_cfg_raw = cfg.get("agent")
    agent_cfg: dict = agent_cfg_raw if isinstance(agent_cfg_raw, dict) else {}
    defaults_raw = agent_cfg.get("model_workaround_defaults")
    defaults: dict = defaults_raw if isinstance(defaults_raw, dict) else {}
    overrides_raw = agent_cfg.get("model_workarounds")
    overrides: dict = overrides_raw if isinstance(overrides_raw, dict) else {}

    # Global layer (explicit keys only; missing -> module default).
    req_default = defaults.get("request")
    persist_default = _coerce_bool(defaults.get("reasoning_persist"), _DEFAULTS["reasoning_persist"])
    replay_default = _coerce_bool(defaults.get("reasoning_replay"), _DEFAULTS["reasoning_replay"])

    entry: dict | None = None
    if model and isinstance(overrides, dict) and overrides:
        for variant in _canonical_model_variants(model):
            cand = overrides.get(variant)
            if isinstance(cand, dict):
                entry = cand
                break
        if entry is None:
            # Reverse lookup like reasoning_overrides: a provider-qualified key ("prov/m")
            # must still match the bare "m" slug the transport feeds after stripping.
            variant_set = set(_canonical_model_variants(model))
            for key, raw in overrides.items():
                if not isinstance(key, str) or "/" not in key or not isinstance(raw, dict):
                    continue
                forms = set(_canonical_model_variants(key.split("/")[-1]))
                if any(f in variant_set for f in forms):
                    entry = raw
                    break

    entry = entry or {}
    extra_body = _deep_merge(
        req_default if isinstance(req_default, dict) else {},
        entry.get("request") if isinstance(entry.get("request"), dict) else {},
    )
    persist = (
        entry["reasoning_persist"]
        if "reasoning_persist" in entry
        else persist_default
    )
    replay = (
        entry["reasoning_replay"]
        if "reasoning_replay" in entry
        else replay_default
    )
    return {
        "extra_body": extra_body,
        "reasoning_persist": _coerce_bool(persist, True),
        "reasoning_replay": _coerce_bool(replay, True),
    }


def _current_configured_model(cfg: dict) -> str:
    """The process's current model slug (``model.default``, fallback ``model.provider``);
    ``""`` when unset. Used to attribute the auto-resolved gate to the model the gateway
    is actually serving."""
    md = cfg.get("model")
    md = md if isinstance(md, dict) else {}
    return str(md.get("default") or md.get("provider") or "")


def effective_reasoning_flags(model: str = "") -> tuple[bool, bool]:
    """Auto-resolved ``(reasoning_persist, reasoning_replay)`` for *model* from the live
    config, for the low-level gateway drivers that do not carry the model themselves.

    * ``model`` empty → the process's currently configured model (single-model gateway).
    * No matching workaround entry, empty/missing config, or any error → no-op
      ``(True, True)`` so the module can be wired unconditionally without changing
      behaviour.

    Safe to call per transcript row / replay entry: the underlying config load is already
    cached in-process (``load_config_readonly``) and the resolution is a cheap dict walk.
    Multi-model gateways should pass the session's model explicitly; this fallback is the
    single-model convenience (documented limitation, not a per-session scoping claim).
    """
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly()
    except Exception:
        return (True, True)
    if not isinstance(cfg, dict):
        return (True, True)
    m = model or _current_configured_model(cfg)
    bundle = resolve_model_workarounds(cfg, m)
    return (bool(bundle["reasoning_persist"]), bool(bundle["reasoning_replay"]))


def strip_reasoning_for_persist(message: dict[str, Any], *, persist: bool) -> dict[str, Any]:
    """Drop the thinking keys from *message* before a transcript row is written, when
    ``persist`` is False. Returns the message (mutated in place and returned) so the
    caller can keep a single flow. No-op when persisting or when there is nothing to strip."""
    if persist:
        return message
    for key in REASONING_PERSIST_KEYS:
        message.pop(key, None)
    return message


def strip_reasoning_for_replay(entry: dict[str, Any], *, replay: bool) -> dict[str, Any]:
    """Drop the thinking fields from a replay entry when ``replay`` is False so prior
    thinking is not re-injected into the reconstructed prompt. No-op when replaying."""
    if replay:
        return entry
    for key in REASONING_REPLAY_KEYS:
        entry.pop(key, None)
    return entry


def merge_model_workaround_extra_body(agent: Any, cfg: dict | None) -> None:
    """Deep-merge the active model's request-side workaround ``extra_body`` into
    ``agent.request_overrides['extra_body']`` — the field the chat-completions transport
    already picks up. Call AFTER the custom_providers merge so the more-specific per-model
    workaround wins on a key conflict. No-op when the model has no ``request`` workaround.

    ``agent`` is a duck-typed object exposing ``.model`` and ``.request_overrides``; both are
    read via getattr so this is safe to call on any agent-like target.
    """
    bundle = resolve_model_workarounds(cfg, getattr(agent, "model", ""))
    extra = bundle.get("extra_body")
    if not isinstance(extra, dict) or not extra:
        return
    overrides = getattr(agent, "request_overrides", None)
    if not isinstance(overrides, dict):
        overrides = {}
    existing = overrides.get("extra_body")
    overrides["extra_body"] = _deep_merge(existing if isinstance(existing, dict) else {}, extra)
    agent.request_overrides = overrides
