"""Subsystem catalog for agents (Вл 25.12: agents must know SUBSYSTEMS, not
config keys): every bundle carries a human description, describe_bundles()
resolves live on/off state (env-first overrides respected), and ctl_status
surfaces the catalog so any turn sees what systems exist and their states."""

import json

import pytest

from hermes_cli import feature_bundles


def test_every_bundle_has_a_system_description():
    missing = [b for b in feature_bundles.bundle_names()
               if not feature_bundles.BUNDLE_DESCRIPTIONS.get(b, "").strip()]
    assert missing == []


def test_describe_bundles_reflects_live_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("model:\n  provider: nous\n", encoding="utf-8")
    by_name = {d["name"]: d for d in feature_bundles.describe_bundles()}
    assert by_name["target-accept"]["enabled"] is False
    assert "accept" in by_name["target-accept"]["description"].lower()

    feature_bundles.apply_bundle("target-accept", True)
    by_name = {d["name"]: d for d in feature_bundles.describe_bundles()}
    assert by_name["target-accept"]["enabled"] is True


def test_env_first_override_visible_for_reflect_wake(tmp_path, monkeypatch):
    """reflect-wake was activated via env (drop-in), config key absent — the
    catalog must show the EFFECTIVE state, not just the raw config."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("model:\n  provider: nous\n", encoding="utf-8")
    monkeypatch.delenv("HERMES_REFLECT_WAKE", raising=False)
    monkeypatch.setattr(feature_bundles, "_read_raw_safe", dict)
    from controller import followups
    monkeypatch.setattr(followups, "_heartbeat_dedup_cache", None)

    by_name = {d["name"]: d for d in feature_bundles.describe_bundles()}
    # no env, no config -> OFF
    assert by_name["reflect-wake"]["enabled"] is False
    # owner flips the process-level switch -> catalog says ON even without config
    monkeypatch.setenv("HERMES_REFLECT_WAKE", "1")
    by_name = {d["name"]: d for d in feature_bundles.describe_bundles()}
    assert by_name["reflect-wake"]["enabled"] is True


def test_ctl_status_carries_subsystem_catalog(tmp_path, monkeypatch):
    import sqlite3
    import plugins.controller.agent_tools as at
    from controller import model as _model
    conn = _model.connect(tmp_path / "state.db")
    monkeypatch.setattr(at, "_conn", lambda: conn)
    res = json.loads(at.ctl_status({}))
    subs = res["subsystems"]
    names = {s["name"]: s for s in subs}
    # FULL catalog: core + bundles + optional layers, all with descriptions
    assert "core.ticker" in names and "core.grants" in names
    assert "steering" in names and "reflect-wake" in names
    assert "memory.sqlite" in names and "recall.hybrid" in names
    assert all(s["description"].strip() for s in subs)
    assert {s["category"] for s in subs} == {"core", "bundle", "optional-layer"}
    conn.close()
