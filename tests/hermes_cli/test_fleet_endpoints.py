"""Fleet endpoint registry + start-after-update reconcile (Vovak 2026-12-22).

Covers: single-source endpoint resolution (env -> config -> built-in), the v57
stale-host migration, and the boot-time reconcile seam.
"""

from __future__ import annotations

import os

import pytest
import hermes_yaml as yaml

import hermes_cli.config as cfg_mod
from hermes_cli.config_defaults import DEFAULT_CONFIG
from hermes_cli.fleet_endpoints import FLEET_ENDPOINTS, STALE_HOST_REMAPS, fleet_endpoint


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _write(home, doc):
    (home / "config.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")


def test_defaults_section_matches_registry():
    # Drift guard: the materialised config section must equal the registry.
    assert DEFAULT_CONFIG["fleet"] == FLEET_ENDPOINTS


def test_resolver_builtin_default(home, monkeypatch):
    monkeypatch.delenv("EMBED_URL", raising=False)
    assert fleet_endpoint("embeddings") == FLEET_ENDPOINTS["embeddings"]


def test_resolver_env_wins(home, monkeypatch):
    monkeypatch.setenv("EMBED_URL", "http://10.0.0.9:9/v1/embeddings")
    assert fleet_endpoint("embeddings", env_var="EMBED_URL") == "http://10.0.0.9:9/v1/embeddings"


def test_resolver_config_wins_over_builtin(home):
    _write(home, {"_config_version": 57, "fleet": {"llm_main": "http://10.0.0.7:7/v1"}})
    assert fleet_endpoint("llm_main") == "http://10.0.0.7:7/v1"
    # Unnamed keys still resolve to the built-in.
    assert fleet_endpoint("embeddings") == FLEET_ENDPOINTS["embeddings"]


def test_v57_remaps_stale_host(home):
    _write(home, {
        "_config_version": 56,
        "plugins": {"sqlite": {"embedding_url": "http://192.168.9.99:8003/v1/embeddings"}},
        "keep": ["http://192.168.9.99:8004/x"],
        "untouched": "http://192.168.1.10:1234",
    })
    from hermes_cli.config import migrate_config

    migrate_config(interactive=False, quiet=True)

    raw = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert raw["_config_version"] == 58
    assert raw["plugins"]["sqlite"]["embedding_url"] == \
        "http://192.168.9.100:8003/v1/embeddings"
    assert raw["keep"][0] == "http://192.168.9.100:8004/x"
    assert raw["untouched"] == "http://192.168.1.10:1234"
    # Idempotent: a rerun on the migrated file changes nothing.
    stale = [old for old, _ in STALE_HOST_REMAPS]
    text = (home / "config.yaml").read_text(encoding="utf-8")
    assert not any(old in text for old in stale)


def test_reconcile_migrates_lagged_stamp(home, monkeypatch):
    _write(home, {
        "_config_version": 56,
        "plugins": {"sqlite": {"embedding_url": "http://192.168.9.99:8003/v1/embeddings"}},
    })
    assert cfg_mod.reconcile_config_at_start() is True
    raw = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert raw["_config_version"] == 58
    assert ".99" not in str(raw)
    # Current stamp: no-op.
    assert cfg_mod.reconcile_config_at_start() is False


def test_v58_self_provisions_internals_mcp(home, monkeypatch):
    # Stamp 57 + no mcp_servers entry -> migration 58 registers the bundled adapter
    # with THIS checkout's interpreter (paths resolved, not hardcoded).
    _write(home, {"_config_version": 57, "model": {"provider": "nous"}})
    from hermes_cli.config import migrate_config

    migrate_config(interactive=False, quiet=True)
    raw = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    entry = raw["mcp_servers"]["hermes-internals"]
    assert entry["enabled"] is True
    import sys as _sys
    from hermes_cli.config_defaults import DEFAULT_CONFIG as _DC

    expected_ver = _DC["_config_version"]
    assert raw["_config_version"] == expected_ver >= 58
    assert entry["args"] == [str(_repo_root() / "hermes-internals-mcp" / "internals_server.py")]
    # Operator's existing entry is never touched.
    _write(home, {
        "_config_version": 57,
        "mcp_servers": {"hermes-internals": {"command": "/custom/python", "enabled": False}},
    })
    migrate_config(interactive=False, quiet=True)
    raw = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert raw["mcp_servers"]["hermes-internals"]["command"] == "/custom/python"


def _repo_root():
    from pathlib import Path

    import hermes_cli

    return Path(hermes_cli.__file__).resolve().parent.parent


def test_reconcile_noop_when_current(home):
    _write(home, {"_config_version": DEFAULT_CONFIG["_config_version"], "model": {"provider": "nous"}})
    assert cfg_mod.reconcile_config_at_start() is False
