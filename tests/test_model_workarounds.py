"""Unit tests for the per-model workaround ("костыль") admin module and its gates.

Covers:
* ``resolve_model_workarounds`` — matching (exact / spelling-tolerant / provider-qualified
  reverse), defaults layering, per-model override, deep-merge of request extra_body,
  tolerant bool coercion, and the pure no-op for empty/missing config.
* ``merge_model_workaround_extra_body`` — A-wiring merge into ``agent.request_overrides``.
* ``transcript_append_kwargs`` — B persistence gate (reasoning stripped when False, intact
  when None/True).
* ``_build_replay_entry`` — B replay gate (reasoning dropped when False, kept otherwise).
"""

from __future__ import annotations

import importlib
import types

from agent.model_workarounds import (
    REASONING_PERSIST_KEYS,
    REASONING_REPLAY_KEYS,
    merge_model_workaround_extra_body,
    resolve_model_workarounds,
    strip_reasoning_for_persist,
    strip_reasoning_for_replay,
)


# ---------------------------------------------------------------------------
# resolver
# ---------------------------------------------------------------------------
def test_noop_without_config():
    assert resolve_model_workarounds(None, "qwen435") == {
        "extra_body": {},
        "reasoning_persist": True,
        "reasoning_replay": True,
    }
    assert resolve_model_workarounds({}, "") == {
        "extra_body": {},
        "reasoning_persist": True,
        "reasoning_replay": True,
    }


def test_per_model_request_merge():
    cfg = {
        "agent": {
            "model_workarounds": {
                "qwen435": {
                    "request": {"chat_template_kwargs": {"enable_thinking": False}},
                    "reasoning_persist": False,
                    "reasoning_replay": False,
                }
            }
        }
    }
    b = resolve_model_workarounds(cfg, "qwen435")
    assert b["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
    assert b["reasoning_persist"] is False
    assert b["reasoning_replay"] is False


def test_spelling_tolerant_match():
    # Separator spelling is canonicalised (dash <-> dot); it is NOT case- or slug-rewrite
    # tolerant, so the query uses a real variant of the entry key's slug.
    cfg = {
        "agent": {
            "model_workarounds": {
                "qwen.4.35b.a3b": {"request": {"x": 1}, "reasoning_persist": False}
            }
        }
    }
    assert resolve_model_workarounds(cfg, "qwen-4-35b-a3b")["reasoning_persist"] is False
    assert resolve_model_workarounds(cfg, "qwen-4-35b-a3b")["extra_body"] == {"x": 1}
    # A different slug resolves to the pure no-op.
    assert resolve_model_workarounds(cfg, "qwen435") == {
        "extra_body": {},
        "reasoning_persist": True,
        "reasoning_replay": True,
    }


def test_provider_qualified_reverse_match():
    cfg = {
        "agent": {
            "model_workarounds": {
                "sglang/qwen435": {"request": {"y": 2}, "reasoning_replay": False}
            }
        }
    }
    # The transport feeds the bare slug after stripping "provider/model"; the bare form
    # must still match a provider-qualified key (reverse lookup).
    assert resolve_model_workarounds(cfg, "qwen435")["extra_body"] == {"y": 2}
    assert resolve_model_workarounds(cfg, "qwen435")["reasoning_replay"] is False


def test_defaults_layering_and_override():
    cfg = {
        "agent": {
            "model_workaround_defaults": {
                "reasoning_persist": False,
                "request": {"a": 1, "nested": {"k": 0}},
            },
            "model_workarounds": {
                "m2": {"request": {"nested": {"k2": 2}}, "reasoning_persist": True},
            },
        }
    }
    # m2: defaults.request deep-merged under m2.request; nested preserved, m2 key added.
    b = resolve_model_workarounds(cfg, "m2")
    assert b["extra_body"] == {"a": 1, "nested": {"k": 0, "k2": 2}}
    assert b["reasoning_persist"] is True  # per-model wins over default False
    # Unknown model falls back to defaults.
    assert resolve_model_workarounds(cfg, "other")["reasoning_persist"] is False
    assert resolve_model_workarounds(cfg, "other")["extra_body"] == {"a": 1, "nested": {"k": 0}}


def test_string_bool_coercion():
    cfg = {
        "agent": {
            "model_workarounds": {
                "m": {"reasoning_persist": "false", "reasoning_replay": "off"},
            }
        }
    }
    b = resolve_model_workarounds(cfg, "m")
    assert b["reasoning_persist"] is False
    assert b["reasoning_replay"] is False


# ---------------------------------------------------------------------------
# strip helpers
# ---------------------------------------------------------------------------
def test_strip_persist_drops_reasoning_keys():
    msg = {"role": "assistant", "content": "hi", "reasoning_content": "thought", "reasoning": "r"}
    out = strip_reasoning_for_persist(msg, persist=False)
    assert out is msg
    for k in REASONING_PERSIST_KEYS:
        assert k not in out
    assert out["content"] == "hi"


def test_strip_persist_noop_when_true():
    msg = {"role": "assistant", "content": "hi", "reasoning_content": "thought"}
    out = strip_reasoning_for_persist(msg, persist=True)
    assert out is msg
    assert msg.get("reasoning_content") == "thought"


def test_strip_replay_drops_reasoning_keys():
    entry = {"role": "assistant", "content": "a", "reasoning_content": "t", "codex_reasoning_items": [1]}
    out = strip_reasoning_for_replay(entry, replay=False)
    assert out is entry
    for k in REASONING_REPLAY_KEYS:
        assert k not in out


# ---------------------------------------------------------------------------
# A-wiring: merge into request_overrides
# ---------------------------------------------------------------------------
def test_merge_model_workaround_extra_body():
    class Agent:
        model = "qwen435"
        request_overrides = {"extra_body": {"chat_template_kwargs": {"trust_remote_code": True}}}

    cfg = {
        "agent": {
            "model_workarounds": {
                "qwen435": {"request": {"chat_template_kwargs": {"enable_thinking": False}}}
            }
        }
    }
    a = Agent()
    merge_model_workaround_extra_body(a, cfg)
    # Deep-merged: per-model workaround adds a key without clobbering the provider-level one.
    assert a.request_overrides["extra_body"]["chat_template_kwargs"] == {
        "trust_remote_code": True,
        "enable_thinking": False,
    }


def test_merge_noop_when_no_workaround():
    class Agent:
        model = "nomatch"
        request_overrides = {}

    a = Agent()
    merge_model_workaround_extra_body(a, {"agent": {}})
    assert a.request_overrides == {}


# ---------------------------------------------------------------------------
# B gates in the gateway functions
# ---------------------------------------------------------------------------
def _session_transcript():
    return importlib.import_module("gateway.session_transcript")


def _run():
    return importlib.import_module("gateway.run")


def test_transcript_persist_gate():
    st = _session_transcript()
    msg = {"role": "assistant", "content": "hi", "reasoning_content": "thought"}
    # Gated off: the thinking keys stay present (``_BOUND_TEXT_KEYS`` iterates them) but their
    # values are nulled so they bind as NULL and never accumulate in state.db.
    kwargs = st.transcript_append_kwargs("s", dict(msg), reasoning_persist=False)
    for k in REASONING_PERSIST_KEYS:
        assert kwargs.get(k) is None
    assert kwargs["content"] == "hi"
    # Default (None): current behaviour — reasoning value present on an assistant row.
    kwargs_default = st.transcript_append_kwargs("s", dict(msg))
    assert kwargs_default.get("reasoning_content") == "thought"


def test_replay_gate():
    run = _run()
    msg = {"role": "assistant", "content": "a", "reasoning_content": "thought"}
    entry_off = run._build_replay_entry("assistant", "a", dict(msg), reasoning_replay=False)
    for k in REASONING_REPLAY_KEYS:
        assert k not in entry_off
    assert entry_off["content"] == "a"
    entry_on = run._build_replay_entry("assistant", "a", dict(msg))
    assert entry_on.get("reasoning_content") == "thought"
