"""Tests for hermes_cli.identity — instance name / id helpers."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from hermes_cli import identity


# ------------------------------------------------------------------
# Slug validation
# ------------------------------------------------------------------

@pytest.mark.parametrize(
    "name, valid",
    [
        ("hermes", True),
        ("rtx5090", True),
        ("a", True),
        ("a-b_c.d", True),
        ("x" * 32, True),
        ("", False),
        ("UPPER", False),
        ("has space", False),
        ("-lead", False),
        ("trail-", False),
        ("x" * 33, False),
        ("ünicode", False),
    ],
)
def test_validate_slug(name: str, valid: bool) -> None:
    assert identity.validate_instance_slug(name) is valid


# ------------------------------------------------------------------
# Config reads
# ------------------------------------------------------------------

@pytest.fixture()
def tmp_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_PROFILE", raising=False)
    return tmp_path


def _write_config(home: Path, content: str) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(textwrap.dedent(content), encoding="utf-8")


def test_identity_name_default(tmp_home: Path) -> None:
    _write_config(tmp_home, "")
    assert identity.identity_name() == "hermes"


def test_identity_name_explicit(tmp_home: Path) -> None:
    _write_config(tmp_home, """\
        identity:
          name: rtx5090
          id: "inst-abc"
        """)
    assert identity.identity_name() == "rtx5090"
    assert identity.instance_label() == "rtx5090"
    assert identity.identity_id() == "inst-abc"


def test_instance_label_none_when_default(tmp_home: Path) -> None:
    _write_config(tmp_home, """\
        identity:
          name: hermes
        """)
    assert identity.instance_label() is None


def test_instance_label_none_when_missing(tmp_home: Path) -> None:
    _write_config(tmp_home, "")
    assert identity.instance_label() is None
    assert identity.identity_id() is None


# ------------------------------------------------------------------
# Generation marker (lineage, 30 Nov 2026)
# ------------------------------------------------------------------

def _repo_genome() -> int:
    from hermes_cli.genome import GENOME_FILENAME, parse_genome

    return parse_genome(Path(__file__).resolve().parents[2] / GENOME_FILENAME)


def test_generation_default_seeded_from_genome(tmp_home: Path) -> None:
    # Genome doctrine (20 Dec 2026): the code carries its own generation;
    # a fresh install boots at the GENOME value shipped with the checkout.
    _write_config(tmp_home, "")
    assert identity.identity_generation() == _repo_genome()


def test_generation_missing_key_seeded_from_genome(tmp_home: Path) -> None:
    _write_config(tmp_home, """\
        identity:
          name: rtx5090
        """)
    assert identity.identity_generation() == _repo_genome()


def test_generation_explicit_still_seed_floor(tmp_home: Path) -> None:
    _write_config(tmp_home, """\
        identity:
          name: rtx5090
          generation: 3
        """)
    assert identity.identity_generation() == max(3, _repo_genome())


def test_generation_malformed_clamps_to_seed_floor(tmp_home: Path) -> None:
    for bad in ("abc", -7, None, ""):
        _write_config(tmp_home, f"""\
            identity:
              name: rtx5090
              generation: {bad!r}
            """)
        assert identity.identity_generation() == _repo_genome()
