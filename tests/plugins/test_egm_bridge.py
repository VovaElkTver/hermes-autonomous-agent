"""Regression tests for the EGM bridge plugin (prompt compiler + verifier)."""
import importlib.util
import json
import os
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "egm_bridge", _ROOT / "plugins" / "egm" / "__init__.py")
egm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(egm)

EGM = Path.home() / "projects" / "elephant-goldfish-model"

needs_clone = pytest.mark.skipif(not (EGM / "agents").is_dir(),
                                 reason="pinned EGM clone absent")


@needs_clone
def test_personas_discovered_from_clone_not_copied():
    out = json.loads(egm.handle_personas({}))
    assert out["sha"] != ""
    assert "egm-design" in out["personas"]
    assert any("feature-spec" in s for s in out["standards"])


@needs_clone
def test_prepare_emits_lease_scoped_paths_and_reads_personas(tmp_path):
    target = tmp_path / "doc.md"
    target.write_text("# t\n")
    prep = json.loads(egm.handle_prepare({
        "target": str(target), "repo": str(tmp_path),
        "outdir": str(tmp_path / "out"),
        "reviewers": ["design", "egm-style"]}))
    assert "error" not in prep
    assert len(prep["delegate_tasks"]) == 2
    assert set(prep["expected_reports"]) == {"design", "style"}
    for persona, report in prep["expected_reports"].items():
        assert report.endswith(os.sep + persona + os.sep + "report.md")  # lease pitfall 28.11
    for t in prep["delegate_tasks"]:
        assert str(EGM / "agents") in t["context"]  # persona path, not copied text
        assert "ONLY allowed write" in t["context"]


def test_prepare_rejects_missing_target(tmp_path):
    prep = json.loads(egm.handle_prepare({"target": str(tmp_path / "nope.md")}))
    assert "error" in prep


@needs_clone
def test_check_missing_report_is_failure_not_pass(tmp_path):
    (tmp_path / "design").mkdir()
    (tmp_path / "design" / "report.md").write_text(
        "# Goldfish report\n## Counts\nBlockers: 1, Majors: 2, Nits: 0\n")
    chk = json.loads(egm.handle_check(
        {"outdir": str(tmp_path), "reviewers": ["egm-design", "ghost"]}))
    assert chk["ok"] is False
    assert any("ghost: not run" in f for f in chk["failed_reviewers"])
    assert chk["matrix"]["design"]["Blocker"] == 1
    assert chk["matrix"]["design"]["Major"] == 2


def test_check_empty_report_fails(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "report.md").write_text("")
    chk = json.loads(egm.handle_check({"outdir": str(tmp_path), "reviewers": ["a"]}))
    assert chk["ok"] is False
    assert any("empty" in f for f in chk["failed_reviewers"])


@needs_clone
def test_pipeline_gate_contracts(tmp_path):
    """28.11 contract: gate 2 (comprehension pre-filter, standard none) and
    gate 1 (implementation-readiness with bound standard) compile on the
    existing bridge with zero plugin changes."""
    target = tmp_path / "plan.md"
    target.write_text("# plan\n")
    g2 = json.loads(egm.handle_prepare({
        "reviewers": ["egm-comprehension"], "target": str(target),
        "standard": "none", "outdir": str(tmp_path / "g2")}))
    ctx2 = g2["delegate_tasks"][0]["context"]
    assert "comprehension.md" in ctx2 and "Standard: none" in ctx2
    assert g2["expected_reports"]["comprehension"].endswith("comprehension" + os.sep + "report.md")
    g1 = json.loads(egm.handle_prepare({
        "reviewers": ["egm-implementation-readiness"], "target": str(target),
        "standard": "implementation-readiness-standard",
        "outdir": str(tmp_path / "g1")}))
    ctx1 = g1["delegate_tasks"][0]["context"]
    assert "implementation_readiness.md" in ctx1
    assert "implementation-readiness-standard.md" in ctx1
    assert "MISSING" not in ctx1


@needs_clone
def test_expected_reports_keys_survive_windows_separators(tmp_path):
    """Win bug 29.11: persona key must survive backslash paths on ANY host."""
    assert egm._report_key("C:\\Users\\user\\egm-out\\design\\report.md") == "design"
    assert egm._report_key("/home/u/out/comprehension/report.md") == "comprehension"
    target = tmp_path / "doc.md"
    target.write_text("# t\n")
    prep = json.loads(egm.handle_prepare({
        "target": str(target), "repo": str(tmp_path),
        "outdir": "C:\\Users\\user\\projects\\egm-out",
        "reviewers": ["design", "comprehension"]}))
    assert set(prep["expected_reports"]) == {"design", "comprehension"}

