"""Tests for hermes_cli.genome — boot-time self-determination of generation."""

from __future__ import annotations

import json
from pathlib import Path

from hermes_cli import genome


# ------------------------------------------------------------------
# GENOME parsing
# ------------------------------------------------------------------

def test_parse_genome_formats(tmp_path: Path) -> None:
    cases = {
        "generation: 5\n": 5,
        "generation = 7\n": 7,
        "3\n": 3,
        "# comment\ngeneration: 12\nwave: x\n": 12,
        "": 0,
        "no marker here\n": 0,
    }
    for text, expected in cases.items():
        p = tmp_path / "GENOME"
        p.write_text(text, encoding="utf-8")
        assert genome.parse_genome(p) == expected, text


def test_parse_genome_absent_file(tmp_path: Path) -> None:
    assert genome.parse_genome(tmp_path / "missing") == 0


def test_parse_repo_carries_genome() -> None:
    # The fleet checkout itself must carry a positive declared generation.
    repo = Path(genome.__file__).resolve().parents[1]
    assert genome.parse_genome(repo / genome.GENOME_FILENAME) >= 1


# ------------------------------------------------------------------
# Digest
# ------------------------------------------------------------------

def test_code_digest_stable_and_sensitive(tmp_path: Path) -> None:
    fake = tmp_path / "repo"
    (fake / "hermes_cli").mkdir(parents=True)
    target = fake / "hermes_cli" / "identity.py"
    target.write_text("x = 1\n", encoding="utf-8")
    d1 = genome.code_digest(fake)
    d2 = genome.code_digest(fake)
    assert d1 == d2
    target.write_text("x = 2\n", encoding="utf-8")
    assert genome.code_digest(fake) != d1


# ------------------------------------------------------------------
# Decision logic
# ------------------------------------------------------------------

def _state(digest: str, gen: int) -> dict:
    return {"digest": digest, "generation": gen}


def test_resolve_first_boot_seeds_from_max_of_config_and_genome() -> None:
    ident = genome.resolve_boot_identity(1, 4, "d0", None, dirty=False)
    assert (ident.generation, ident.reason) == (4, "seed")
    ident = genome.resolve_boot_identity(9, 4, "d0", None)
    assert (ident.generation, ident.reason) == (9, "seed")


def test_resolve_unchanged_digest_is_stable() -> None:
    ident = genome.resolve_boot_identity(1, 4, "d1", _state("d1", 4))
    assert (ident.generation, ident.reason, ident.deviation) == (4, "stable", False)


def test_resolve_genome_bump_adopts_declared() -> None:
    ident = genome.resolve_boot_identity(1, 8, "d2", _state("d1", 4))
    assert (ident.generation, ident.reason, ident.deviation) == (8, "genome-bump", False)


def test_resolve_hotfix_drift_keeps_generation_marks_deviation() -> None:
    ident = genome.resolve_boot_identity(
        1, 4, "d2", _state("d1", 4), dirty=True
    )
    assert (ident.generation, ident.reason, ident.deviation, ident.dirty) == (
        4, "drift-in-generation", True, True,
    )


def test_resolve_recorded_state_wins_over_stale_config() -> None:
    ident = genome.resolve_boot_identity(99, 4, "d1", _state("d1", 4))
    assert ident.generation == 4


# ------------------------------------------------------------------
# End-to-end through boot_generation()
# ------------------------------------------------------------------

def _fake_repo(root: Path, generation: int) -> Path:
    (root / "hermes_cli").mkdir(parents=True, exist_ok=True)
    (root / "gateway").mkdir(exist_ok=True)
    (root / "hermes_cli" / "identity.py").write_text("v1", encoding="utf-8")
    (root / "hermes_cli" / "identity_resolver.py").write_text("v1", encoding="utf-8")
    (root / "gateway" / "generation_meta.py").write_text("v1", encoding="utf-8")
    (root / genome.GENOME_FILENAME).write_text(
        f"generation: {generation}\n", encoding="utf-8"
    )
    return root


def test_boot_generation_end_to_end(tmp_path: Path) -> None:
    home = tmp_path / "state-home"
    repo = _fake_repo(tmp_path / "repo", 2)

    gen = genome.boot_generation(0, home=home, repo_root=repo)
    assert (gen, json.loads((home / "genome_state.json").read_text())["reason"]) == (
        2, "seed",
    )

    # unchanged code → stable, no rewrite surprises
    assert genome.boot_generation(0, home=home, repo_root=repo) == 2

    # hotfix without bump → same generation, deviation recorded
    (repo / "hermes_cli" / "identity.py").write_text("v2", encoding="utf-8")
    state_after_fix = genome.boot_generation(0, home=home, repo_root=repo)
    assert state_after_fix == 2
    st = json.loads((home / "genome_state.json").read_text())
    assert st["deviation"] is True

    # mass code update WITH bump → generational change adopted by code itself
    (repo / "hermes_cli" / "identity.py").write_text("v3", encoding="utf-8")
    (repo / genome.GENOME_FILENAME).write_text("generation: 3\n", encoding="utf-8")
    assert genome.boot_generation(0, home=home, repo_root=repo) == 3
    st = json.loads((home / "genome_state.json").read_text())
    assert (st["reason"], st["deviation"]) == ("genome-bump", False)


def test_boot_generation_never_raises(tmp_path: Path) -> None:
    # Unwritable state location: falls back to seed without crashing.
    home = tmp_path / "blocked"
    home.write_text("not a dir\n", encoding="utf-8")  # cannot create state under it
    repo = _fake_repo(tmp_path / "r", 5)
    gen = genome.boot_generation(2, home=home / "sub", repo_root=repo)
    assert gen == 5
