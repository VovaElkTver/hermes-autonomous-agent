"""Skill-catalog lint: caps, delta-gate, catalog report."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.skill_lint import (MAX_SKILL_LINES, delta_gate,
                              lint_catalog, skill_lines)


def _mk(tmp_path, name, lines):
    d = tmp_path / name
    d.mkdir(parents=True)
    p = d / "SKILL.md"
    p.write_text("\n".join(f"line {i}" for i in range(lines)))
    return p


def test_over_cap_and_totals(tmp_path):
    _mk(tmp_path, "big", MAX_SKILL_LINES + 1)
    _mk(tmp_path, "small", 10)
    soul = tmp_path / "SOUL.md"
    soul.write_text("x\n" * 10)
    rep = lint_catalog(tmp_path, soul)
    assert rep["over_cap_skills"] == [("big/SKILL.md", MAX_SKILL_LINES + 1)]
    assert rep["total_lines"] == MAX_SKILL_LINES + 11
    assert not rep["catalog_over"] and not rep["soul_over"]


def test_delta_gate_only_changed(tmp_path):
    big = _mk(tmp_path, "big", MAX_SKILL_LINES + 1)
    ok = _mk(tmp_path, "ok", 50)
    assert delta_gate(big) is True
    assert delta_gate(ok) is False
    soul = tmp_path / "S.md"
    soul.write_text("y\n" * (81))
    rep = lint_catalog(tmp_path, soul)
    assert rep["soul_over"] is True
    assert skill_lines(big) == MAX_SKILL_LINES + 1