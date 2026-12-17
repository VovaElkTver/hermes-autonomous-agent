"""T1-1 — evidence bound to a workspace diff fingerprint.

A judge pass stores the fingerprint of the workspace it graded; when the
workspace moves and the new review brings no evidence, the old pass is
stale (machine-only invalidation, no LLM)."""
import sqlite3
import subprocess

import pytest

import plugins.supervisor.judge as jd
from controller import model, workers
from hermes_state_common import SCHEMA_SQL


@pytest.fixture()
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "state.db")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA_SQL)
    yield c
    c.close()


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    g = lambda *a: subprocess.run(["git", *a], cwd=r, check=True, capture_output=True)
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    (r / "f.txt").write_text("v1\n")
    g("add", "f.txt")
    g("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return r


def _task_step(conn, repo, acceptance=None):
    tid = model.create_task(conn, owner="v", workdir=str(repo), goal="g")
    if acceptance:
        model.revise_contract(conn, tid, {"acceptance": acceptance}, "editorial")
    sid = model.add_step(conn, tid, kind="do", title="s")
    return tid, sid


class FakeJudge:
    def __init__(self, covered=None):
        self.covered = covered

    def __call__(self, cfg, goal, history, criteria=None):
        return {"verdict": "pass", "reason": "ok", "instruction": "",
                "covered": self.covered, "degraded": False}


def _review(conn, tid, sid, judge):
    """One review_fn round, persisted exactly like controller/loop.py does."""
    rf = workers.make_review(conn, judge_cfg={"model": "fake"})
    orig = jd.review
    jd.review = judge
    try:
        v = rf({"run_id": "r"}, {"step_id": sid, "task_id": tid, "title": "s"},
               [{"stdout_tail": "out", "returncode": 0}])
    finally:
        jd.review = orig
    model.add_review(conn, sid, "r", "ah", v.get("verdict", "revise"),
                     "controller-loop", v.get("detail", ""),
                     criteria_covered=v.get("criteria_covered"),
                     diff_fingerprint=v.get("diff_fingerprint"))
    return v


def test_clean_workspace_fingerprint_is_constant(conn, repo):
    assert workers.workspace_fingerprint(str(repo)) == "clean"
    assert workers.workspace_fingerprint("") == "clean"
    assert workers.workspace_fingerprint("/nonexistent") == "clean"


def test_pass_then_workspace_change_invalidates(conn, repo):
    tid, sid = _task_step(conn, repo)
    v1 = _review(conn, tid, sid, FakeJudge(covered=None))
    assert v1["verdict"] == "pass"
    assert v1["diff_fingerprint"] == "clean"
    # workspace moves; new review brings no evidence -> stale
    (repo / "f.txt").write_text("v2\n")
    v2 = _review(conn, tid, sid, FakeJudge(covered=None))
    assert v2["verdict"] == "revise"
    assert "stale evidence: workspace changed since last pass" in v2["detail"]
    # workspace restored -> fp matches the stored pass again -> pass stands
    (repo / "f.txt").write_text("v1\n")
    v3 = _review(conn, tid, sid, FakeJudge(covered=None))
    assert v3["verdict"] == "pass"


def test_changed_fingerprint_with_new_evidence_passes(conn, repo):
    tid, sid = _task_step(conn, repo)
    _review(conn, tid, sid, FakeJudge(covered=None))
    (repo / "f.txt").write_text("v2\n")
    # coverage of a criterion IS new evidence for the new fingerprint
    v = _review(conn, tid, sid, FakeJudge(covered=[1]))
    assert v["verdict"] == "pass"
    assert v["diff_fingerprint"] != "clean"


def test_untracked_file_changes_fingerprint(conn, repo):
    fp0 = workers.workspace_fingerprint(str(repo))
    (repo / "new.txt").write_text("untracked\n")
    assert workers.workspace_fingerprint(str(repo)) != fp0