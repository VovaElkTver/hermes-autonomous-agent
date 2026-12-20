"""Genome: boot-time self-determination of the agent generation from code.

Doctrine (Architect, 20 Dec 2026): «the agent performs an update and loads
new code — our own code determines the generation, like a genome».  The
generation marker is derived at startup from the deployed code itself,
not hand-written into config.yaml:

- ``GENOME`` (repo root) carries the fleet-wide generation number set by
  whoever lands a mass code update: pulling the code pulls its generation.
- A content digest over core modules detects any code change between boots.
- Decision on change: ``GENOME`` raised → adopt it (generational change);
  otherwise the change is same-generation drift (hotfix) and is recorded
  as an intra-generation deviation.
- ``identity.generation`` in config.yaml remains only as a *seed* for the
  first boot with no recorded state; after that the recorded state rules
  and config is ignored (stale seeds must not mask a derived reality).

Never raises — identity helpers must never take a consumer down (same
contract as ``hermes_cli.identity``).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

__all__ = [
    "GENOME_FILENAME",
    "BootIdentity",
    "code_digest",
    "genomes_state_path",
    "parse_genome",
    "resolve_boot_identity",
]

GENOME_FILENAME = "GENOME"

#: Code paths whose content defines this agent's lineage.  The digest is
#: deliberately git-independent so it works from plain checkouts too.
_CORE_RELPATHS: tuple[str, ...] = (
    "hermes_cli/identity.py",
    "hermes_cli/identity_resolver.py",
    "gateway/generation_meta.py",
    "GENOME",
)


@dataclass(frozen=True)
class BootIdentity:
    """Result of boot-time generation resolution."""

    generation: int
    reason: str            # seed | stable | genome-bump | drift-in-generation
    deviation: bool        # True when code changed without a genome bump
    digest: str
    dirty: bool            # working tree has uncommitted changes


def parse_genome(path: str | Path | None) -> int:
    """Return the declared generation from a ``GENOME`` file.

    Accepts ``generation: N``, ``generation=N`` or any leading integer line;
    malformed or missing files yield ``0`` (legacy / no marker).
    """
    if path is None:
        path = Path(__file__).resolve().parents[1] / GENOME_FILENAME
    try:
        text = Path(path).read_text(encoding="utf-8")
    except Exception:
        return 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" in stripped:
            key, value = stripped.split("=", 1)
        elif ":" in stripped:
            key, value = stripped.split(":", 1)
        else:
            key, value = "generation", stripped
        if key.strip().lower() != "generation":
            continue
        digits = "".join(ch for ch in value.strip() if ch.isdigit())
        if digits:
            return max(0, int(digits))
        break
    return 0


def code_digest(root: str | Path | None = None) -> str:
    """Deterministic sha256 over the core-module contents of *root."""
    base = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    hasher = hashlib.sha256()
    for rel in _CORE_RELPATHS:
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\x00")
        try:
            hasher.update((base / rel).read_bytes())
        except Exception:
            hasher.update(b"<absent>")
        hasher.update(b"\xff")
    return hasher.hexdigest()


def genomes_state_path(home: str | Path | None = None) -> Path:
    """Path of the persisted last-seen genome state under *home*."""
    if home is None:
        env = os.environ.get("HERMES_HOME", "").strip()
        home = Path(env) if env else Path.home() / ".hermes"
    return Path(home) / "genome_state.json"


def resolve_boot_identity(
    config_seed: int,
    declared_genome: int,
    digest: str,
    state: dict | None,
    dirty: bool = False,
) -> BootIdentity:
    """Pure decision logic for boot-time generation resolution.

    Semantics (doctrine: the code defines the generation):

    - no recorded state → seed from ``max(config_seed, declared_genome)``;
    - unchanged digest → keep the recorded generation verbatim;
    - changed digest with ``declared_genome > recorded`` → generational
      change declared by the code itself, adopt the new number;
    - changed digest otherwise → intra-generation drift: generation is
      kept, flagged as deviation.
    """
    if not state:
        gen = max(int(config_seed or 0), int(declared_genome or 0))
        return BootIdentity(gen, "seed", False, digest, dirty)
    recorded = int(state.get("generation", 0))
    if state.get("digest") == digest:
        return BootIdentity(recorded, "stable", False, digest, dirty)
    if int(declared_genome or 0) > recorded:
        return BootIdentity(
            int(declared_genome), "genome-bump", False, digest, dirty
        )
    return BootIdentity(recorded, "drift-in-generation", True, digest, dirty)


def boot_generation(config_seed: int, home: str | Path | None = None,
                    repo_root: str | Path | None = None) -> int:
    """Convenience wrapper: derive current generation, persist, return it.

    Persists the resolved (digest, generation) pair on success; any failure
    degrades to ``max(config_seed, parse_genome())`` without persisting.
    """
    try:
        root = Path(repo_root) if repo_root is not None else Path(
            __file__).resolve().parents[1]
        digest = code_digest(root)
        declared = parse_genome(root / GENOME_FILENAME)
        state_path = genomes_state_path(home)
        state = None
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            state = None
        dirty = _tree_dirty(root)
        ident = resolve_boot_identity(config_seed, declared, digest, state, dirty)
        _persist(state_path, ident, declared)
        return ident.generation
    except Exception:
        fallback = parse_genome(
            (Path(repo_root) if repo_root else Path(__file__).resolve().parents[1])
            / GENOME_FILENAME
        )
        return max(int(config_seed or 0), fallback)


def _persist(state_path: Path, ident: BootIdentity, declared: int) -> None:
    payload = {
        "digest": ident.digest,
        "generation": ident.generation,
        "reason": ident.reason,
        "deviation": ident.deviation,
        "dirty": ident.dirty,
        "declared_genome": declared,
        "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, state_path)


def _tree_dirty(root: Path) -> bool:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        return out.returncode == 0 and bool(out.stdout.strip())
    except Exception:
        return False
