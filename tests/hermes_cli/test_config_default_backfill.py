"""Default-key backfill: after ``hermes update``, config.yaml carries every DEFAULT_CONFIG key.

``get_missing_config_fields()`` compares against the RAW on-disk config (the merged
``load_config()`` deep-merges DEFAULT_CONFIG and could never report a missing key), and
``backfill_missing_config_defaults()`` materialises the missing keys with their default
values — idempotently, never overwriting a user value, no per-version migration entry
required for new keys.
"""

import sys

import pytest
import hermes_yaml as yaml

from hermes_cli import config as cfg_mod
from hermes_cli.moa_config import skip_deep_merge

DEFAULTS = cfg_mod.DEFAULT_CONFIG


def _latest_version() -> int:
    return int(DEFAULTS["_config_version"])


def _write(home, config):
    (home / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")


def _read(home):
    return yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))


def _missing_default_keys(raw, defaults=DEFAULTS, prefix=""):
    """Every non-``_`` default key absent from *raw* (same traversal the backfill uses)."""
    missing = []
    for key, default in defaults.items():
        if key.startswith("_"):
            continue
        full = f"{prefix}.{key}" if prefix else key
        if key not in raw:
            missing.append(full)
        elif (isinstance(default, dict) and isinstance(raw.get(key), dict)
                and not skip_deep_merge(prefix, key)):
            missing.extend(_missing_default_keys(raw[key], default, full))
    return missing


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def test_backfill_adds_missing_keys_with_defaults(home):
    seeded = {"model": {"provider": "nous"}}
    _write(home, seeded)

    written = cfg_mod.backfill_missing_config_defaults()

    assert written, "a stripped config must report written keys"
    raw = _read(home)
    assert _missing_default_keys(raw) == []
    # defaults landed verbatim for every key the seeded config did not mention
    for key, default in DEFAULTS.items():
        if not key.startswith("_") and not isinstance(default, dict) and key not in seeded:
            assert raw[key] == default, key


def test_backfill_preserves_user_values_and_foreign_keys(home):
    _write(home, {
        "_config_version": 7,
        "model": {"provider": "custom-x"},
        "custom_providers": [{"name": "mine", "base_url": "http://localhost"}],
    })

    cfg_mod.backfill_missing_config_defaults()

    raw = _read(home)
    assert raw["_config_version"] == 7
    assert raw["model"]["provider"] == "custom-x"
    assert raw["custom_providers"] == [{"name": "mine", "base_url": "http://localhost"}]


def test_backfill_fills_partially_present_nested_section(home):
    _write(home, {"terminal": {"cwd": "/tmp"}})

    cfg_mod.backfill_missing_config_defaults()

    raw = _read(home)
    assert raw["terminal"]["cwd"] == "/tmp"  # user value kept
    for key in DEFAULTS["terminal"]:
        if not key.startswith("_"):
            assert key in raw["terminal"], key


def test_backfill_is_idempotent(home):
    _write(home, {"model": {"provider": "nous"}})

    first = cfg_mod.backfill_missing_config_defaults()
    assert first
    before = (home / "config.yaml").read_bytes()
    second = cfg_mod.backfill_missing_config_defaults()

    assert second == []
    assert (home / "config.yaml").read_bytes() == before


def test_backfill_skips_underscore_keys(home):
    _write(home, {"model": {"provider": "nous"}})  # no _config_version on disk

    cfg_mod.backfill_missing_config_defaults()

    raw = _read(home)
    for key in DEFAULTS:
        if key.startswith("_"):
            assert key not in raw, key


def test_backfill_respects_skip_deep_merge_presets(home):
    _write(home, {"moa": {"presets": {"keep_a": {}}}})

    cfg_mod.backfill_missing_config_defaults()

    raw = _read(home)
    assert set(raw["moa"]["presets"]) == {"keep_a"}


def test_get_missing_config_fields_compares_raw_not_merged(home):
    term_defaults = DEFAULTS["terminal"]
    leaf = next(k for k, v in term_defaults.items()
                if not isinstance(v, dict) and not k.startswith("_"))
    _write(home, {"terminal": {}})

    missing = {field["key"]: field for field in cfg_mod.get_missing_config_fields()}

    assert f"terminal.{leaf}" in missing
    assert missing[f"terminal.{leaf}"]["default"] == term_defaults[leaf]
    # the merged loader (load_config) deep-merges DEFAULT_CONFIG, so the OLD comparison
    # against it reported nothing at all; the raw comparison must report the absent leaf.
    assert "terminal" not in missing  # section present; only its missing leaves are reported


def test_migrate_config_backfills_when_stamp_current(home):
    _write(home, {"_config_version": _latest_version(), "model": {"provider": "nous"}})

    results = cfg_mod.migrate_config(interactive=False, quiet=True)

    raw = _read(home)
    assert _missing_default_keys(raw) == []
    assert raw["model"]["provider"] == "nous"
    assert raw["_config_version"] == _latest_version()
    assert results["config_added"], "backfilled keys feed config_added"


def test_floor_refusal_leaves_file_untouched(home):
    _write(home, {"_config_version": 5, "model": {"provider": "nous"}})
    before = (home / "config.yaml").read_bytes()

    results = cfg_mod.migrate_config(interactive=False, quiet=True)

    assert (home / "config.yaml").read_bytes() == before
    assert results["warnings"]  # the support-floor message


def test_backfill_failure_never_raises_out_of_migrate_config(home, monkeypatch):
    _write(home, {"_config_version": _latest_version(), "model": {"provider": "nous"}})
    real_save = cfg_mod.save_config

    def _fail_backfill_write(config, *, strip_defaults=True, **kwargs):
        if not strip_defaults:
            raise RuntimeError("disk on fire")
        return real_save(config, strip_defaults=strip_defaults, **kwargs)

    monkeypatch.setattr(cfg_mod, "save_config", _fail_backfill_write)

    results = cfg_mod.migrate_config(interactive=False, quiet=True)  # must not raise

    assert any("backfill" in warning for warning in results["warnings"])
    raw = _read(home)
    assert raw["model"]["provider"] == "nous"
    assert _missing_default_keys(raw) != []  # the failed write landed nothing


def test_update_path_backfills_current_stamp_without_prompt(home, monkeypatch):
    """Version stamp current AND the check reports nothing new: the update path still
    materialises the missing keys (no prompt, no manual step)."""
    from hermes_cli import update_cmd_config

    _write(home, {"_config_version": _latest_version(), "model": {"provider": "nous"}})
    monkeypatch.setattr(cfg_mod, "get_missing_env_vars", lambda **_: [])
    monkeypatch.setattr(cfg_mod, "get_missing_config_fields", list)
    monkeypatch.setattr(update_cmd_config, "_restore_snapshot_safety_nets", lambda _sid: None)

    update_cmd_config._check_and_apply_config_migration()

    raw = _read(home)
    assert _missing_default_keys(raw) == []
    assert raw["model"]["provider"] == "nous"


def test_update_path_backfills_when_configure_declined(home, monkeypatch):
    """The user declines the configure prompt: migration steps are skipped, but the
    input-free default backfill still runs."""
    from hermes_cli import update_cmd_config

    _write(home, {"_config_version": _latest_version(), "model": {"provider": "nous"}})
    monkeypatch.setattr(cfg_mod, "get_missing_env_vars", lambda **_: [])
    monkeypatch.setattr(cfg_mod, "get_missing_config_fields", lambda: [{"key": "new.option"}])
    monkeypatch.setattr(update_cmd_config, "_restore_snapshot_safety_nets", lambda _sid: None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *_a: "n")

    update_cmd_config._check_and_apply_config_migration()

    raw = _read(home)
    assert _missing_default_keys(raw) == []
    assert raw["model"]["provider"] == "nous"