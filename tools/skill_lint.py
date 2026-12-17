"""Skill-catalog context-price lint (hermes-teams soul-finance analog).

Guards against catalog drift: per-skill line cap, SOUL line cap, catalog-total
cap. Acceptance gate applies to the CHANGED skill only (legacy over-cap skills
are reported, not rejected); the CLI report is informational.
"""
from __future__ import annotations

from pathlib import Path

MAX_SKILL_LINES = 300
MAX_SOUL_LINES = 80
MAX_CATALOG_LINES = 45_000


def skill_lines(path: Path) -> int:
    return len(path.read_text(errors="replace").splitlines())


def over_cap_skills(catalog: Path, cap: int = MAX_SKILL_LINES,
                    top: int = 10) -> list[tuple[str, int]]:
    out = []
    for p in sorted(catalog.rglob("SKILL.md")):
        n = skill_lines(p)
        if n > cap:
            out.append((p.relative_to(catalog).as_posix(), n))
    out.sort(key=lambda t: -t[1])
    return out[:top]


def lint_catalog(catalog: Path, soul: Path) -> dict:
    total = sum(skill_lines(p) for p in catalog.rglob("SKILL.md"))
    soul_n = skill_lines(soul) if soul.exists() else 0
    return {
        "total_lines": total,
        "catalog_over": total > MAX_CATALOG_LINES,
        "soul_lines": soul_n,
        "soul_over": soul_n > MAX_SOUL_LINES,
        "over_cap_skills": over_cap_skills(catalog),
    }


def delta_gate(changed_skill: Path, cap: int = MAX_SKILL_LINES) -> bool:
    """True when the changed skill breaches the cap (acceptance reject signal)."""
    return changed_skill.exists() and skill_lines(changed_skill) > cap


if __name__ == "__main__":  # CLI: skill_lint.py <catalog> <soul.md>
    import json
    import sys
    cat = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / ".hermes/skills"
    soul = Path(sys.argv[2]) if len(sys.argv) > 2 else Path.home() / ".hermes/SOUL.md"
    print(json.dumps(lint_catalog(cat, soul), indent=1, ensure_ascii=False))