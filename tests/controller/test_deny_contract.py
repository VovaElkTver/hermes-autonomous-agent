"""TZ deny→grant mechanism A (plan-v1 PR1): structured deny contract + epoch guard.

Acceptance from plan-v1: format unit-test (parse → keys → values from the rule), not
substring greps; epoch regression: deny → scope change mid-turn → next call sees the
new epoch answer, not the stale one. Feature flag default OFF → legacy text path.
"""
import pytest

from controller import deny as deny_mod
from controller.deny import (
    DENY_PREFIX,
    EpochGuard,
    POLICY_RELOADED_MARKER,
    deny_block,
    deny_contract_enabled,
    parse,
    render,
)

KEYS = {"gate", "denied", "scope", "rule_missing", "options"}


def _block():
    return deny_block(
        gate="delegate.spawn",
        denied={"workdir": "/proj", "scope": "/proj"},
        scope="/proj",
        rule_missing="enable scope '/proj' in ctl_autonomy_permission",
        options=["enable_scope", "pass_enabled_workdir"],
    )


def test_deny_block_shape_exact_keys():
    b = _block()
    assert set(b) == KEYS
    assert b["gate"] == "delegate.spawn"
    assert b["denied"]["workdir"] == "/proj"
    assert b["rule_missing"] == "enable scope '/proj' in ctl_autonomy_permission"
    assert b["options"] == ["enable_scope", "pass_enabled_workdir"]


def test_render_parse_roundtrip():
    b = _block()
    s = render(b)
    assert s.startswith(DENY_PREFIX + " ")
    assert parse(s) == b


def test_parse_rejects_non_deny_and_incomplete():
    assert parse("[controller] spawn refused: autonomy is off") is None
    assert parse(None) is None
    assert parse("") is None
    assert parse('[deny] {"gate": "x"}') is None  # missing contract keys
    assert parse('[deny] not-json') is None


def test_flag_default_on(monkeypatch):
    # owner 14.12: default ON («в дефолт конфиге параметры включены»)
    monkeypatch.setattr("hermes_cli.config.load_config_readonly",
                        lambda: {"controller": {}}, raising=False)
    assert deny_contract_enabled() is True


def test_flag_explicit_off(monkeypatch):
    monkeypatch.setattr("hermes_cli.config.load_config_readonly",
                        lambda: {"controller": {"deny_contract": {"enabled": False}}},
                        raising=False)
    assert deny_contract_enabled() is False


def test_flag_reads_config_when_on(monkeypatch):
    monkeypatch.setattr("hermes_cli.config.load_config_readonly",
                        lambda: {"controller": {"deny_contract": {"enabled": True}}},
                        raising=False)
    assert deny_contract_enabled() is True


def test_epoch_guard_quiet_without_revision(tmp_path):
    from controller import model
    conn = model.connect(tmp_path / "e.db")
    try:
        scope = str(tmp_path / "proj")
        model.set_permission(conn, scope, enabled=False, granted_via="user-command")
        e = model.get_permission(conn, scope)["execution_epoch"]
        g = EpochGuard()
        assert g.observe("t1", e) is False   # first call of the turn: stamp, quiet
        assert g.observe("t1", e) is False   # same epoch: still quiet
        assert g.take("t1") is False         # nothing pending
    finally:
        conn.close()


def test_epoch_guard_marks_on_mid_turn_revision(tmp_path):
    """Regression: deny → scope flipped mid-turn → next call sees the new epoch,
    armed with the policy_reloaded marker (I3 read-side, no new counter)."""
    from controller import model
    conn = model.connect(tmp_path / "e.db")
    try:
        scope = str(tmp_path / "proj")
        model.set_permission(conn, scope, enabled=False, granted_via="user-command")
        e1 = model.get_permission(conn, scope)["execution_epoch"]
        g = EpochGuard()
        assert g.observe("t1", e1) is False
        # human flips the scope mid-turn → set_permission bumps the epoch
        model.set_permission(conn, scope, enabled=True, granted_via="user-command")
        e2 = model.get_permission(conn, scope)["execution_epoch"]
        assert e2 > e1
        assert g.observe("t1", e2) is True          # mismatch → marker armed
        assert g.take("t1") is True                 # consumed once
        assert g.take("t1") is False
    finally:
        conn.close()


def test_epoch_guard_session_isolation(tmp_path):
    g = EpochGuard()
    assert g.observe("t1", 5) is False
    assert g.observe("t2", 99) is False   # other turn: fresh stamp, quiet
    assert g.observe("t1", 6) is True     # t1 saw a revision
    assert g.observe("t2", 99) is False   # t2 still quiet


def test_marker_text_is_actionable():
    assert POLICY_RELOADED_MARKER.startswith("[policy_reloaded:true]")
    assert "re-check permissions" in POLICY_RELOADED_MARKER