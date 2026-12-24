"""Curator LLM settings resolution tests.

Contract (lesson of 1a3cbefdb6, a deploy-specific constant that broke every other
node): endpoint/model resolve as env > config > fleet default; the config keys
live in DEFAULT_CONFIG so the post-update backfill materializes them everywhere.
"""

from hermes_cli.config_defaults import DEFAULT_CONFIG
from gateway.curator_llm_pass import (
    DEFAULT_LLM_ENDPOINT,
    DEFAULT_LLM_MODEL,
    _llm_settings,
)


def _isolate_env(monkeypatch):
    for key in ("HERMES_CURATOR_ENDPOINT", "HERMES_CURATOR_MODEL", "HERMES_CURATOR_TIMEOUT_S"):
        monkeypatch.delenv(key, raising=False)


def test_fleet_default_is_shared_gpu_gate_not_loopback():
    assert "127.0.0.1" not in DEFAULT_LLM_ENDPOINT  # the 1a3cbefdb6 regression guard
    health = DEFAULT_CONFIG["curator"]["health_llm"]
    assert health["endpoint"] == DEFAULT_LLM_ENDPOINT
    assert health["model"] == DEFAULT_LLM_MODEL


def test_config_override_and_timeout(monkeypatch):
    _isolate_env(monkeypatch)
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {"curator": {"health_llm": {"endpoint": "http://10.0.0.9:9000/v1/chat/completions",
                                            "model": "glm-x",
                                            "timeout_s": 7}}},
    )
    endpoint, model, timeout = _llm_settings()
    assert (endpoint, model, timeout) == ("http://10.0.0.9:9000/v1/chat/completions", "glm-x", 7)


def test_env_beats_config(monkeypatch):
    monkeypatch.setenv("HERMES_CURATOR_ENDPOINT", "http://10.0.0.1:7000/v1")
    monkeypatch.setenv("HERMES_CURATOR_MODEL", "fallback-model")
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {"curator": {"llm_endpoint": "http://from.config:1/v1"}},
    )
    endpoint, model, timeout = _llm_settings()
    assert endpoint == "http://10.0.0.1:7000/v1"
    assert model == "fallback-model"
    assert timeout == 30  # unset everywhere -> built-in default


def test_bad_timeout_falls_back(monkeypatch):
    _isolate_env(monkeypatch)
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {"curator": {"timeout_s": "nonsense"}},
    )
    _, _, timeout = _llm_settings()
    assert timeout == 30


def test_broken_config_still_resolves(monkeypatch):
    _isolate_env(monkeypatch)
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    endpoint, model, timeout = _llm_settings()
    assert endpoint == DEFAULT_LLM_ENDPOINT
    assert model == DEFAULT_LLM_MODEL
    assert timeout == 30
