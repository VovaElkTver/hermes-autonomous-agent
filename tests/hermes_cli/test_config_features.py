"""Feature-bundle CLI (`hermes config features <bundle> on|off|status`).

Contract: flipping a bundle writes every registered key through the SAME dotted-key
writer as ``hermes config set`` (auto bool coercion, fail-closed guards), never
touches keys outside the bundle, and reports current values from the RAW on-disk
config. Unknown bundles exit non-zero with a notice.
"""

import sys
from types import SimpleNamespace

import pytest
import hermes_yaml as yaml

from hermes_cli import feature_bundles
from hermes_cli.config import config_command


def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("model:\n  provider: nous\n", encoding="utf-8")
    return tmp_path


def _raw(tmp_path):
    return yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))


def _run(bundle, action):
    # Dispatch through the real command table, exactly like the CLI would.
    args = SimpleNamespace(config_command="features", bundle=bundle, action=action)
    config_command(args)


class TestFeaturesBundles:
    def test_unknown_bundle_exits_nonzero(self, tmp_path, monkeypatch, capsys):
        _home(tmp_path, monkeypatch)
        with pytest.raises(SystemExit) as exc:
            _run("no-such-bundle", "status")
        assert exc.value.code == 1
        assert "Unknown feature bundle" in capsys.readouterr().err

    def test_bundle_listing_without_name(self, tmp_path, monkeypatch, capsys):
        _home(tmp_path, monkeypatch)
        _run(None, "status")
        out = capsys.readouterr().out
        assert "steering" in out

    def test_on_writes_all_keys_true(self, tmp_path, monkeypatch):
        _home(tmp_path, monkeypatch)
        _run("steering", "on")
        raw = _raw(tmp_path)
        assert raw["context_steer"]["enabled"] is True
        assert raw["steer_repeat"]["enabled"] is True
        assert raw["steering_reminders_enabled"] is True
        assert raw["steering_empty_result_nudge"] is True
        assert raw["steering_context_threshold_nudge"] is True
        assert raw["steering"]["enabled"] is True

    def test_off_then_on_cycle(self, tmp_path, monkeypatch):
        _home(tmp_path, monkeypatch)
        _run("steering", "on")
        _run("steering", "off")
        raw = _raw(tmp_path)
        assert raw["context_steer"]["enabled"] is False
        assert raw["steering"]["enabled"] is False
        assert raw["steering_reminders_enabled"] is False
        _run("steering", "on")
        raw = _raw(tmp_path)
        assert raw["context_steer"]["enabled"] is True

    def test_status_reflects_raw_config(self, tmp_path, monkeypatch, capsys):
        _home(tmp_path, monkeypatch)
        before = feature_bundles.status_bundle("steering")
        assert all(value is None for _, value in before), "fresh config: keys absent"
        _run("steering", "on")
        after = dict(feature_bundles.status_bundle("steering"))
        assert after["context_steer.enabled"] is True

    def test_user_values_outside_bundle_untouched(self, tmp_path, monkeypatch):
        _home(tmp_path, monkeypatch)
        _run("steering", "on")
        # A user flag inside an unrelated section must survive the flip.
        raw = _raw(tmp_path)
        assert raw["model"]["provider"] == "nous"

    def test_apply_is_idempotent(self, tmp_path, monkeypatch):
        _home(tmp_path, monkeypatch)
        _run("steering", "on")
        snapshot = _raw(tmp_path)
        _run("steering", "on")
        assert _raw(tmp_path) == snapshot

    def test_apply_bundle_returns_written_pairs(self, tmp_path, monkeypatch):
        _home(tmp_path, monkeypatch)
        written = feature_bundles.apply_bundle("steering", True)
        assert written, "expected the steering keys to be reported"
        assert all(on is True for _, on in written)

    def test_status_command_output_contains_keys(self, tmp_path, monkeypatch, capsys):
        _home(tmp_path, monkeypatch)
        _run("steering", "on")
        captured = capsys.readouterr()
        _run("steering", "status")
        out = capsys.readouterr().out + captured.out
        assert "context_steer.enabled = True" in out


def test_features_status_prints_effective_config_path(tmp_path, monkeypatch, capsys):
    """Incident rtx5000 24.12: CLI wrote home A while gateway ran home B. Every
    features action must echo the effective config.yaml path."""
    from hermes_cli.config import _cmd_config_features
    import hermes_constants
    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: str(tmp_path / "hm"))
    ns = SimpleNamespace(config_command="features", bundle="steering", action="status")
    _cmd_config_features(ns)
    out = capsys.readouterr().out
    assert str(tmp_path / "hm" / "config.yaml") in out
