"""T1-4 — machine-actionable CONTINUE reasons.

The judge may answer a per-criterion state vocabulary
(not_run|failed|stale|incomplete|covered); workers.py passes it through as a
structured list. Missing field -> covered-only behavior unchanged."""
import json
import sqlite3

import pytest

import plugins.supervisor.judge as jd
from controller import model, workers
from hermes_state_common import SCHEMA_SQL


def test_parse_states_valid_and_missing():
    assert jd._parse_states([{"i": 1, "state": "covered"},
                             {"i": 2, "state": "STALE"}], 2) == \
        [{"i": 1, "state": "covered"}, {"i": 2, "state": "stale"}]
    assert jd._parse_states(None, 2) is None
    assert jd._parse_states("nope", 2) is None
    assert jd._parse_states([], 2) is None


def test_parse_states_drops_hallucinations():
    out = jd._parse_states([{"i": 9, "state": "covered"},   # out of range
                            {"i": 1, "state": "great"},     # bad state
                            {"i": "x", "state": "failed"},  # bad index
                            {"i": 2, "state": "not_run"}], 2)
    assert out == [{"i": 2, "state": "not_run"}]


def test_build_messages_requests_states_only_with_criteria():
    msgs = jd.build_messages("g", [{"tool": "t"}], 1000, criteria=["c1"])
    assert "states" in msgs[1]["content"]
    msgs = jd.build_messages("g", [{"tool": "t"}], 1000)
    assert "states" not in msgs[1]["content"]


@pytest.fixture()
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "state.db")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA_SQL)
    yield c
    c.close()


def test_workers_passes_states_through(conn, tmp_path, monkeypatch):
    tid = model.create_task(conn, owner="v", workdir=str(tmp_path), goal="g")
    model.revise_contract(conn, tid, {"acceptance": ["c1", "c2"]}, "editorial")
    sid = model.add_step(conn, tid, kind="do", title="s")
    rf = workers.make_review(conn, judge_cfg={"model": "fake"})

    class J:
        def __call__(self, cfg, goal, history, criteria=None):
            return {"verdict": "revise", "reason": "c2 contradicted",
                    "instruction": "", "covered": [1], "degraded": False,
                    "states": [{"i": 1, "state": "covered"},
                               {"i": 2, "state": "failed"}]}

    monkeypatch.setattr(jd, "review", J())
    v = rf({"run_id": "r"}, {"step_id": sid, "task_id": tid, "title": "s"},
           [{"stdout_tail": "out", "returncode": 0}])
    assert v["verdict"] == "revise"
    assert v["criterion_states"] == [{"i": 1, "state": "covered"},
                                     {"i": 2, "state": "failed"}]
    assert "CRITERION_STATES: " + json.dumps(v["criterion_states"]) in v["detail"]


def test_workers_missing_states_stays_covered_only(conn, tmp_path, monkeypatch):
    tid = model.create_task(conn, owner="v", workdir=str(tmp_path), goal="g")
    sid = model.add_step(conn, tid, kind="do", title="s")
    rf = workers.make_review(conn, judge_cfg={"model": "fake"})

    class J:
        def __call__(self, cfg, goal, history, criteria=None):
            return {"verdict": "revise", "reason": "off track",
                    "instruction": "", "covered": [], "degraded": False,
                    "states": None}

    monkeypatch.setattr(jd, "review", J())
    v = rf({"run_id": "r"}, {"step_id": sid, "task_id": tid, "title": "s"},
           [{"stdout_tail": "out", "returncode": 0}])
    assert v["criterion_states"] is None
    assert "CRITERION_STATES" not in v["detail"]