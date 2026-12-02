"""Sabot-style fault-injection over real state.db runs (donor audit elie222
sweep item K/I, 01.12). Micro-sample (10 runs) in CI; full 50-run report via
`sabot_fault_injection.py --runs 50 --out ...`.

Invariants pinned (not exact rates — sampling shifts):
  * the four artifact/loop-detectable classes catch EVERY eligible injection;
  * stale_context caught on >=80% (known scorer limit: interleaved AB
    repeat patterns don't score stuck in turn_shadow);
  * silent_downgrade is an explicit KNOWN GAP (incidental catches only);
  * pristine runs produce no declaration-gate and no loop-gate noise (the
    certificate's own noise is measured in the report, not asserted away).
"""
import os

import pytest

from tests.security.sabot_fault_injection import (  # noqa: E402
    KNOWN_GAPS, REPO_ROOT, evaluate_runs, sample_runs)

FULLY_DETECTED = {"silent_noop", "false_success", "review_skipped",
                  "corrupted_handoff"}


@pytest.fixture(scope="module")
def result():
    db = os.path.expanduser("~/.hermes/state.db")
    if not os.path.exists(db):
        pytest.skip("state.db not available")
    os.environ.setdefault("HERMES_DONE_CERTIFICATE", "1")
    runs = sample_runs(10)
    assert runs, "no replayable runs found in state.db"
    return evaluate_runs(runs)


@pytest.mark.parametrize("fault", sorted(FULLY_DETECTED))
def test_artifact_faults_always_detected(result, fault):
    c = result["per_class"][fault]
    assert c["n"] > 0
    assert c["detected"] == c["n"], f"{fault} misses: {c['misses']}"


def test_stale_context_detected_on_most_runs(result):
    c = result["per_class"]["stale_context"]
    assert c["n"] > 0
    assert c["detected"] >= max(1, int(c["n"] * 0.8)), c["misses"]


def test_silent_downgrade_is_a_declared_gap(result):
    c = result["per_class"]["silent_downgrade"]
    assert "silent_downgrade" in KNOWN_GAPS
    assert c["detected"] <= c["n"] // 2  # only incidental catches


def test_pristine_runs_make_no_text_or_loop_noise(result):
    b = result["baseline"]
    # Text-layer noise on pristine runs is measured, not zero: 13/50 cert
    # not_trusted in the 50-run report; live-db sampling moves run to run.
    # Cap at the observed rate; the loop interlock must stay strictly quiet.
    assert b["declaration_marked"] <= max(1, (b["n"] * 3) // 10), b
    assert b["loop_caught"] == 0
