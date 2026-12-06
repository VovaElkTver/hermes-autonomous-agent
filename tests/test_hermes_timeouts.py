"""Tests for hermes_timeouts.py — named timeout constants resolved through agent.deadline.

Covers the plan-7 acceptance contract:
* resolve_timeout precedence: config ``timeouts:`` > legacy env var > default, for
  every named constant;
* value preservation: every migrated call-site default equals the literal it replaced
  (zero behavior change);
* clamp_timeout applies to every resolved value (oversized -> MAX_SAFE_TIMEOUT_S);
* the documented ``timeouts:`` config section actually seeds DEFAULT_CONFIG.
"""

from __future__ import annotations

import inspect
from datetime import timedelta

import pytest

import hermes_timeouts
from agent.deadline import MAX_SAFE_TIMEOUT_S
from hermes_timeouts import (
    ALL_SPECS,
    BROWSER_DISCOVERY,
    CDP_CALL,
    EXCHANGE_TOKEN_HTTP,
    FAST_MODEL_CATALOG,
    GATEWAY_DISCOVERY,
    HTTP_CONNECT,
    KEYCHAIN_READ,
    KEYCHAIN_MIRROR_WRITE,
    OAUTH_PREFLIGHT,
    OAUTH_TOKEN_REFRESH,
    PROVIDER_READ,
    SHUTDOWN_GRACE,
    TOOL_WORKER_FUTURE,
    WS_OPEN,
    WS_CLOSE,
    TimeoutSpec,
    seconds,
)

# ---------------------------------------------------------------------------
# Every call-site literal this refactor replaced. The value-preservation test
# below fails if a default drifts from its literal — the one bug the migration
# must never introduce.
# ---------------------------------------------------------------------------

MIGRATED_SITES = [
    # (spec, old literal in seconds, what the call-site was)
    (OAUTH_PREFLIGHT, 5.0, "agent/anthropic_credentials.py — OAuth token refresh (donor :276)"),
    (OAUTH_PREFLIGHT, 5.0, "agent/anthropic_credentials.py — OAuth token exchange (donor :299)"),
    (FAST_MODEL_CATALOG, 3.0, "agent/auxiliary_client.py:769 — fast-model catalog lookup"),
    (KEYCHAIN_READ, 5.0, "agent/anthropic_credentials.py:273 — Keychain read"),
    (KEYCHAIN_READ, 5.0, "agent/anthropic_credentials.py:303 — Keychain payload read"),
    (OAUTH_TOKEN_REFRESH, 10.0, "agent/anthropic_credentials.py:466 — token refresh POST"),
    (KEYCHAIN_MIRROR_WRITE, 10.0, "agent/anthropic_credentials.py:607 — Keychain mirror write"),
    (EXCHANGE_TOKEN_HTTP, 15.0, "agent/anthropic_credentials.py:808 — token exchange POST"),
    (SHUTDOWN_GRACE, 5.0, "agent/anthropic_adapter.py:300 — claude --version subprocess"),
    (PROVIDER_READ, 900.0, "agent/anthropic_adapter.py:381 — _client_timeout read default"),
    (HTTP_CONNECT, 10.0, "agent/anthropic_adapter.py:382 — _client_timeout connect"),
    (BROWSER_DISCOVERY, 2.0, "tools/browser_launcher.py:384 — DevTools /json/version probe"),
    (GATEWAY_DISCOVERY, 5.0, "tools/bot_live_delivery.py:54 — authority discovery"),
    (GATEWAY_DISCOVERY, 5.0, "tools/bot_live_delivery.py:93 — authority discovery (async)"),
    (WS_OPEN, 10.0, "tools/bot_live_delivery.py:100 — authority WS open_timeout"),
    (TOOL_WORKER_FUTURE, 300.0, "model_tools.py:132 — worker-thread future.result"),
    (CDP_CALL, 30.0, "tools/browser_cdp_tool.py:406-408 — safe_timeout default"),
    (WS_CLOSE, 5.0, "tools/browser_cdp_tool.py:282 — close_timeout"),
]

# The migration replaces literals with resolved values; a config override must
# move the effective timeout, not just the default.
ALL_ENV_VARS = {
    spec.env_var: spec
    for spec in ALL_SPECS
    if spec.env_var
}


def _clear_timeouts_section(monkeypatch):
    monkeypatch.setattr("agent.deadline._timeouts_section", dict)


@pytest.fixture
def clean_env(monkeypatch):
    _clear_timeouts_section(monkeypatch)
    for name in ALL_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


class TestSpecShape:
    def test_all_specs_frozen_with_required_fields(self):
        for spec in ALL_SPECS:
            assert isinstance(spec, TimeoutSpec)
            assert spec.name
            assert isinstance(spec.default, timedelta)
            assert spec.default > timedelta(0)
            assert spec.config_key
            assert spec.env_var is None or spec.env_var.startswith("HERMES_")

    def test_names_are_unique(self):
        names = [spec.name for spec in ALL_SPECS]
        assert len(names) == len(set(names))

    def test_config_keys_are_unique(self):
        keys = [spec.config_key for spec in ALL_SPECS]
        assert len(keys) == len(set(keys))

    def test_spec_is_immutable(self):
        with pytest.raises(Exception):
            OAUTH_PREFLIGHT.default = timedelta(seconds=99)

    def test_seconds_returns_plain_float(self):
        assert seconds(OAUTH_PREFLIGHT) == 5.0
        assert isinstance(seconds(OAUTH_PREFLIGHT), float)

    def test_resolve_applies_clamp_timeout(self, monkeypatch):
        # Oversized default -> platform-safe cap (the #83220 class).
        giant = TimeoutSpec(
            name="giant", default=timedelta(days=400), env_var=None, config_key="x.giant",
        )
        monkeypatch.setattr("agent.deadline._timeouts_section", dict)
        assert giant.resolve() == MAX_SAFE_TIMEOUT_S

    def test_resolve_reads_config_then_env_then_default(self, monkeypatch):
        spec = TimeoutSpec(
            name="layered", default=timedelta(seconds=7), env_var="HERMES_TEST_LAYERED_S",
            config_key="a.layered",
        )
        monkeypatch.delenv("HERMES_TEST_LAYERED_S", raising=False)
        monkeypatch.setattr("agent.deadline._timeouts_section", dict)
        assert spec.resolve() == 7.0
        # env beats default
        monkeypatch.setenv("HERMES_TEST_LAYERED_S", "11")
        assert spec.resolve() == 11.0
        # config beats env
        monkeypatch.setattr("agent.deadline._timeouts_section", lambda: {"a": {"layered": 21}})
        assert spec.resolve() == 21.0


class TestThreeLevelOverride:
    """(a) resolve_timeout override changes the effective value: config > env > default."""

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.name)
    def test_default_level(self, clean_env, spec):
        assert spec.resolve() == spec.default.total_seconds()

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.name)
    def test_env_level_beats_default(self, clean_env, spec):
        if not spec.env_var:
            pytest.skip("spec has no env bridge")
        clean_env.setenv(spec.env_var, "3.5")
        assert spec.resolve() == 3.5

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.name)
    def test_config_level_beats_env(self, clean_env, spec):
        if not spec.env_var:
            pytest.skip("spec has no env bridge")
        clean_env.setenv(spec.env_var, "3.5")
        clean_env.setattr(
            "agent.deadline._timeouts_section",
            lambda key=spec.config_key: _nested(key),
        )
        assert spec.resolve() == 4.25


def _nested(dotted: str) -> dict:
    """Build ``{"a": {"b": 4.25}}`` from ``"a.b"`` — the shape ``_lookup_dotted`` walks."""
    parts = dotted.split(".")
    node: dict = {}
    cursor = node
    for part in parts[:-1]:
        cursor[part] = {}
        cursor = cursor[part]
    cursor[parts[-1]] = 4.25
    return node


class TestValuePreservation:
    """(b) every migrated call-site default is identical to the literal it replaced."""

    @pytest.mark.parametrize("spec,old,what", MIGRATED_SITES, ids=[w for _, _, w in MIGRATED_SITES])
    def test_default_equals_old_literal(self, clean_env, spec, old, what):
        assert spec.resolve() == old, f"{spec.name} ({what}) drifted from its migrated literal"


class TestClampApplied:
    """(c) clamp_timeout applies to every resolved value."""

    def test_oversized_config_value_clamped(self, monkeypatch):
        monkeypatch.setattr(
            "agent.deadline._timeouts_section",
            lambda: {"auth": {"oauth_preflight": 10**12}},
        )
        assert OAUTH_PREFLIGHT.resolve() == MAX_SAFE_TIMEOUT_S

    def test_oversized_env_value_clamped(self, clean_env):
        clean_env.setenv(OAUTH_PREFLIGHT.env_var, str(10**12))
        assert OAUTH_PREFLIGHT.resolve() == MAX_SAFE_TIMEOUT_S

    @pytest.mark.parametrize("spec", ALL_SPECS, ids=lambda s: s.name)
    def test_resolution_never_exceeds_safe_cap(self, clean_env, spec):
        resolved = spec.resolve()
        assert resolved is None or resolved <= MAX_SAFE_TIMEOUT_S


class TestConfigDefaultsSeed:
    """The documented ``timeouts:`` section must reach DEFAULT_CONFIG (plan item 7.4)."""

    def test_timeouts_section_seeded_with_every_spec_key(self):
        from hermes_cli.config_defaults import DEFAULT_CONFIG

        section = DEFAULT_CONFIG.get("timeouts")
        assert isinstance(section, dict)
        for spec in ALL_SPECS:
            node = section
            for part in spec.config_key.split("."):
                assert isinstance(node, dict) and part in node, f"timeouts.{spec.config_key} not seeded"
                node = node[part]
            # Seeded value documents the default; None means the built-in default applies.
            assert node is None or isinstance(node, (int, float))


class TestResolutionFailureFailsOpen:
    """A broken config read must never break a call-site that resolves a timeout."""

    def test_broken_resolver_falls_back_to_default(self, monkeypatch):
        def _boom(*args, **kwargs):
            raise RuntimeError("config unreadable")

        # resolve() imports agent.deadline.resolve_timeout lazily; patch the source.
        monkeypatch.setattr("agent.deadline.resolve_timeout", _boom)
        assert OAUTH_PREFLIGHT.resolve() == 5.0


def test_module_is_stdlib_only_import_safe():
    """hermes_timeouts imports nothing from hermes at module level (hermes_constants pattern):
    only stdlib plus the lazy agent.deadline resolver inside functions."""
    source = inspect.getsource(hermes_timeouts)
    module_level = [
        line for line in source.splitlines()
        if line.startswith(("import ", "from "))
    ]
    for line in module_level:
        assert not line.startswith("from agent"), f"module-level agent import: {line}"
        assert not line.startswith("from hermes_cli"), f"module-level hermes_cli import: {line}"
    # The lazy resolver inside resolve() is what every constant actually goes through:
    # patching agent.deadline.resolve_timeout changes the effective value (proven by
    # TestThreeLevelOverride), so the indirection is real, not decorative.
