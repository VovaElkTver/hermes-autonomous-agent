"""Д12.4: an oversized ``model.context_length`` pin is clamped at the advertised ceiling.

Incident 29.11 (WSL): pin 250K against a provider advertising 131K made the runtime push
requests over the provider ceiling until it refused them; the config had to be fixed by
hand. The clamp makes the effective window ``min(pin, advertised)`` while a pin BELOW
advertised still wins (the legitimate pin use: an endpoint that cannot report its
window) and an unknown advertised value fail-opens to the pin.
"""
import agent.context_pin as cp
from agent.context_pin import clamped_pin_context_length


def test_pin_above_advertised_is_clamped(monkeypatch):
    monkeypatch.setattr(cp, "advertised_context_length", lambda model, base_url="": 131_072)
    assert clamped_pin_context_length("qwen-27b", "http://192.168.9.100:8002/v1", 250_000) == 131_072


def test_pin_below_advertised_still_wins(monkeypatch):
    monkeypatch.setattr(cp, "advertised_context_length", lambda model, base_url="": 262_144)
    assert clamped_pin_context_length("qwen-27b", "", 200_000) == 200_000


def test_unknown_advertised_fails_open_to_the_pin(monkeypatch):
    monkeypatch.setattr(cp, "advertised_context_length", lambda model, base_url="": None)
    assert clamped_pin_context_length("some-model", "", 524_288) == 524_288


def test_lookup_error_fails_open_to_the_pin(monkeypatch):
    def boom(model, base_url=""):
        raise RuntimeError("cache corrupt")
    monkeypatch.setattr(cp, "advertised_context_length", boom)
    assert clamped_pin_context_length("some-model", "", 524_288) == 524_288


def test_resolver_step_zero_applies_the_clamp(monkeypatch):
    monkeypatch.setattr(cp, "advertised_context_length", lambda model, base_url="": 131_072)
    from agent.model_metadata import get_model_context_length
    assert get_model_context_length("qwen-27b", base_url="", config_context_length=250_000) == 131_072
