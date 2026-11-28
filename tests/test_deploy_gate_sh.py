import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "deploy_gate.sh"

# Regression for the 20261128 matrix-deafness incident: the Д4/Д7 merge shipped
# (and was pushed) with the admission contract test RED on the merge commit itself,
# while the red was attributed to home_io_guard "pre-existing on baseline" — baseline
# was green. The gate mechanically diffs failing test ids candidate vs baseline, so a
# merge that introduces a red contract cannot deploy on an eyeballed verdict.

INCIDENT_MERGE = "5a31ab98f31"   # merge that shipped the broken admission state
INCIDENT_BASE = "f5beedf9407"     # pre-merge main: contract test green here
RESCUE = "cab008d9a4c"            # admission fix: no new failures vs INCIDENT_BASE
SUITE = "tests/gateway/test_native_admission_metadata.py"


def _has(rev: str) -> bool:
    return subprocess.run(["git", "-C", str(REPO), "cat-file", "-e", f"{rev}^{{commit}}"],
                          capture_output=True, check=False).returncode == 0


def _gate(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(SCRIPT), *args, "--", SUITE],
                          capture_output=True, text=True, cwd=REPO,
                          env=dict(os.environ), timeout=600, check=False)


def test_script_is_valid_bash():
    r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr


def test_gate_refuses_the_incident_merge_that_was_deployed():
    """The merge that actually shipped deaf: the gate must name the new red and
    exit 1. Called WITHOUT an explicit baseline: candidate^1 (pre-merge main) is
    exactly the tree prod ran before — the default must be the right comparison,
    not an operator choice."""
    if not (_has(INCIDENT_MERGE) and _has(INCIDENT_BASE)):
        import pytest
        pytest.skip("incident refs not in this clone")
    r = _gate(INCIDENT_MERGE)
    assert r.returncode == 1, (r.returncode, r.stdout[-800:], r.stderr[-800:])
    assert "test_native_codec_closed_metadata_contract_and_reply_expected" in r.stderr


def test_gate_passes_the_rescue_over_the_same_baseline():
    if not (_has(RESCUE) and _has(INCIDENT_BASE)):
        import pytest
        pytest.skip("rescue refs not in this clone")
    r = _gate(RESCUE, INCIDENT_BASE)
    assert r.returncode == 0, (r.returncode, r.stdout[-800:], r.stderr[-800:])
    assert "GATE GREEN" in r.stdout
