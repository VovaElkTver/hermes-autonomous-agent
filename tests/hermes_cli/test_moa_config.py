import pytest

from agent.errors import MoAPresetNotFoundError
from hermes_cli.moa_config import (
    DEFAULT_MOA_AGGREGATOR,
    DEFAULT_MOA_PRESET_NAME,
    DEFAULT_MOA_REFERENCE_MODELS,
    exact_moa_preset_name,
    normalize_moa_config,
    resolve_moa_preset,
)


def test_moa_slot_picker_excludes_unconfigured_providers(monkeypatch):
    from hermes_cli import moa_cmd

    captured = {}
    monkeypatch.setattr(moa_cmd, "load_picker_context", lambda: object())

    def fake_build(_context, **kwargs):
        captured.update(kwargs)
        return {
            "providers": [
                {"slug": "moa", "models": ["default"]},
                {"slug": "opencode-go", "models": ["deepseek-v4-pro"]},
            ]
        }

    monkeypatch.setattr(moa_cmd, "build_models_payload", fake_build)

    assert [row["slug"] for row in moa_cmd._model_options()] == ["opencode-go"]
    assert captured["include_unconfigured"] is False


def _enabled_refs(refs):
    return [{**slot, "enabled": True} for slot in refs]


def test_normalize_moa_config_uses_default_named_preset():
    cfg = normalize_moa_config({})

    assert cfg["default_preset"] == DEFAULT_MOA_PRESET_NAME
    assert list(cfg["presets"]) == [DEFAULT_MOA_PRESET_NAME]
    assert cfg["reference_models"] == _enabled_refs(DEFAULT_MOA_REFERENCE_MODELS)
    assert cfg["aggregator"] == DEFAULT_MOA_AGGREGATOR








def test_exact_preset_matching_skips_disabled_presets():
    """A disabled preset must not match the implicit bare-name switch path.

    Regression for #55187: with ``enabled: false`` presets, a plain model
    switch whose name collides with a preset key (e.g. ``default``) silently
    pivoted the session onto the MoA virtual provider. The per-preset
    ``enabled`` opt-out must gate this implicit match.
    """
    config = {
        "presets": {
            "default": {"enabled": False},
            "klo": {"enabled": False},
        },
    }
    assert exact_moa_preset_name(config, "default") is None
    assert exact_moa_preset_name(config, "klo") is None






def test_resolve_missing_moa_preset_has_actionable_error():
    cfg = {
        "default_preset": "日常对话-高峰",
        "presets": {"日常对话-高峰": {}, "日常对话-非高峰": {}},
    }

    with pytest.raises(MoAPresetNotFoundError) as exc_info:
        resolve_moa_preset(cfg, "日常对话-高峰期")

    message = str(exc_info.value)
    assert "日常对话-高峰期" in message
    assert "日常对话-高峰" in message
    assert "日常对话-非高峰" in message


def test_missing_moa_preset_is_non_retryable():
    from agent.error_classifier import FailoverReason, classify_api_error

    result = classify_api_error(
        MoAPresetNotFoundError("MoA preset 'old' was not found"),
        provider="moa",
        model="old",
    )

    assert result.reason == FailoverReason.model_not_found
    assert result.retryable is False
    assert result.should_fallback is False








def _preset(**extra):
    base = {
        "reference_models": [{"provider": "openrouter", "model": "anthropic/claude-opus-4.8"}],
        "aggregator": {"provider": "openrouter", "model": "anthropic/claude-opus-4.8"},
    }
    base.update(extra)
    return {"default_preset": "p", "presets": {"p": base}}






# ── validate_moa_payload (write-boundary validation, #64156) ─────────────────
#
# normalize_moa_config is deliberately tolerant at READ time (hand-edited
# configs degrade to defaults). validate_moa_payload is the strict WRITE-time
# counterpart: it must flag exactly the payloads normalize would silently
# repair, so API save paths reject them instead of corrupting user config.


def _valid_preset_payload():
    return {
        "reference_models": [{"provider": "openrouter", "model": "deepseek/deepseek-v4-pro"}],
        "aggregator": {"provider": "openrouter", "model": "anthropic/claude-opus-4.8"},
    }




def test_validate_moa_payload_agrees_with_clean_slot():
    """Contract: a payload validate accepts must survive normalize UNCHANGED in
    its slots — validate and _clean_slot can never disagree (else a payload
    could pass validation and still be swapped for defaults)."""
    from hermes_cli.moa_config import validate_moa_payload

    payload = {"presets": {"p": _valid_preset_payload()}}
    assert validate_moa_payload(payload) == []

    cfg = normalize_moa_config(payload)
    # Slots survive with only the canonical enabled=True default added — no
    # provider/model swap, no defaults substitution.
    assert cfg["presets"]["p"]["reference_models"] == _enabled_refs(payload["presets"]["p"]["reference_models"])
    assert cfg["presets"]["p"]["aggregator"] == payload["presets"]["p"]["aggregator"]


def test_config_key_aggregator_fields_are_the_slot_fields_clean_slot_keeps():
    """``config set`` recognizes exactly the aggregator fields the normalizer keeps (no drift)."""
    from hermes_cli.moa_config import _AGGREGATOR_SLOT_FIELDS, _clean_slot

    slot = {"provider": "p", "model": "m", "reasoning_effort": "high", "base_url": "http://127.0.0.1:1/v1",
            "extra": "dropped"}
    assert set(_clean_slot(slot)) == _AGGREGATOR_SLOT_FIELDS


def test_print_config_marks_aggregator_as_billed_and_warns_on_provider_mismatch(capsys):
    """#112359: the aggregator is the acting model billed for the run; when it sits on a
    different provider than the main model, ``hermes moa list``/``configure`` say so.
    The shipped default aggregator is the LAN endpoint (bare ``custom`` + base_url), so a
    cloud main model still draws the mismatch notice."""
    from hermes_cli import moa_cmd

    moa_cmd._print_config({"model": {"provider": "openai-codex"}})

    out = capsys.readouterr().out
    # Default preset's aggregator is on the local custom endpoint → the notice names both providers.
    notice = next(line for line in out.splitlines() if "Aggregator is on" in line)
    assert "custom" in notice and "openai-codex" in notice


@pytest.mark.parametrize("cfg", [{"model": {"provider": "custom"}}, {}])
def test_billing_notice_silent_when_providers_match_or_main_unknown(cfg, capsys):
    from hermes_cli import moa_cmd

    moa_cmd._print_config(cfg)

    out = capsys.readouterr().out
    assert "Aggregator is on" not in out


# ── Per-slot max_tokens ────────────────────────────────────────────────────






# --- fanout cadence normalization (every_n) ---








# --- privacy_filter normalization ---


# ── Local MoE defaults (directive 11.12: MoE default = 192.168.9.100:8012) ─────────────


def test_default_slots_resolve_to_local_endpoint_without_external_providers():
    """Shipped defaults = the LAN endpoint: no openai-codex/openrouter anywhere in the default."""
    import json

    from hermes_cli.moa_config import MOA_LOCAL_BASE_URL, MOA_LOCAL_MODEL

    cfg = normalize_moa_config({})
    preset = cfg["presets"][DEFAULT_MOA_PRESET_NAME]

    assert preset["reference_models"] == [
        {"provider": "custom", "model": MOA_LOCAL_MODEL, "base_url": MOA_LOCAL_BASE_URL, "enabled": True}]
    assert preset["aggregator"] == {"provider": "custom", "model": MOA_LOCAL_MODEL,
                                    "base_url": MOA_LOCAL_BASE_URL}
    flat = json.dumps(cfg)
    assert "openai-codex" not in flat and "openrouter" not in flat


def test_seeded_config_defaults_carry_the_local_endpoint():
    """The DEFAULT_CONFIG moa section (what a fresh/merged config.yaml is seeded with) must match
    the module defaults — the two default surfaces must not drift."""
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    from hermes_cli.moa_config import MOA_LOCAL_BASE_URL, MOA_LOCAL_MODEL

    seeded = DEFAULT_CONFIG["moa"]["presets"]["default"]
    assert seeded["reference_models"] == [{"provider": "custom", "model": MOA_LOCAL_MODEL,
                                           "base_url": MOA_LOCAL_BASE_URL}]
    assert seeded["aggregator"] == {"provider": "custom", "model": MOA_LOCAL_MODEL,
                                    "base_url": MOA_LOCAL_BASE_URL}


def test_slot_runtime_resolves_local_slot_with_no_provider_config():
    """A bare ``custom`` slot + base_url resolves through the direct-alias rung: no provider config,
    no env key, no network — keyless-local placeholder + the chat_completions wire."""
    from agent.moa_loop import _slot_runtime
    from hermes_cli.moa_config import DEFAULT_MOA_AGGREGATOR, MOA_LOCAL_BASE_URL, MOA_LOCAL_MODEL

    runtime = _slot_runtime(dict(DEFAULT_MOA_AGGREGATOR))

    assert runtime["base_url"] == MOA_LOCAL_BASE_URL
    assert runtime["model"] == MOA_LOCAL_MODEL
    assert runtime["api_mode"] == "chat_completions"
    assert runtime["api_key"]  # keyless-local placeholder, never empty


def test_slot_without_base_url_keeps_provider_only_resolution(monkeypatch):
    """Opt-in external slot (no base_url): resolution behaves exactly as before — no explicit
    base_url is passed to the ladder."""
    from agent import moa_loop
    from hermes_cli import runtime_provider

    captured = {}

    def fake_resolve(*, requested, target_model=None, explicit_api_key=None, explicit_base_url=None, **kwargs):
        captured.update(requested=requested, target_model=target_model, explicit_base_url=explicit_base_url)
        return {"provider": requested, "base_url": "https://cloud.example/v1", "api_key": "k",
                "api_mode": "chat_completions"}

    monkeypatch.setattr(runtime_provider, "resolve_runtime_provider", fake_resolve)
    moa_loop._runtime_cache.clear()
    try:
        runtime = moa_loop._slot_runtime({"provider": "openrouter", "model": "anthropic/claude-opus-4.8"})
    finally:
        moa_loop._runtime_cache.clear()

    assert captured == {"requested": "openrouter", "target_model": "anthropic/claude-opus-4.8",
                        "explicit_base_url": None}
    assert runtime["base_url"] == "https://cloud.example/v1"


def test_external_provider_slots_remain_available_as_explicit_optin():
    """Removing external providers from the DEFAULTS must not remove the mechanism: an explicit
    preset naming openai-codex/openrouter normalizes and validates unchanged."""
    from hermes_cli.moa_config import validate_moa_payload

    payload = {"presets": {"cloud": {
        "reference_models": [{"provider": "openai-codex", "model": "gpt-5.5"}],
        "aggregator": {"provider": "openrouter", "model": "anthropic/claude-opus-4.8"}}}}
    assert validate_moa_payload(payload) == []

    cfg = normalize_moa_config(payload)
    preset = cfg["presets"]["cloud"]
    assert preset["reference_models"] == [{"provider": "openai-codex", "model": "gpt-5.5", "enabled": True}]
    assert preset["aggregator"] == {"provider": "openrouter", "model": "anthropic/claude-opus-4.8"}


def test_base_url_slot_passes_write_validation_and_blank_is_rejected():
    """Write boundary: base_url is a legal slot field; a blank one is a half-filled slot."""
    from hermes_cli.moa_config import validate_moa_payload

    good = {"presets": {"p": {
        "reference_models": [{"provider": "custom", "model": "m", "base_url": "http://127.0.0.1:1/v1"}],
        "aggregator": {"provider": "custom", "model": "m", "base_url": "http://127.0.0.1:1/v1"}}}}
    assert validate_moa_payload(good) == []

    blank = {"presets": {"p": {
        "reference_models": [{"provider": "custom", "model": "m", "base_url": "  "}],
        "aggregator": {"provider": "custom", "model": "m"}}}}
    problems = validate_moa_payload(blank)
    assert problems and "base_url" in problems[0]


def test_moa_off_behavior_unchanged_by_local_defaults():
    """MoA off (no active preset) and disabled presets behave exactly as before the default swap:
    the toggle keys are untouched by the local-endpoint change."""
    cfg = normalize_moa_config({})
    assert cfg["active_preset"] == ""  # off
    assert cfg["presets"][DEFAULT_MOA_PRESET_NAME]["enabled"] is True
    assert cfg["presets"][DEFAULT_MOA_PRESET_NAME]["fanout"] == "user_turn"

    off = normalize_moa_config({"presets": {"default": {"enabled": False}}})
    preset = resolve_moa_preset(off)
    assert preset["enabled"] is False






