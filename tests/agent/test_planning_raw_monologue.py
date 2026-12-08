"""Raw model-monologue capture for planning stages (Вл 08.12: GEPA / post-processing material).

Covers FileArtifactStore.save_raw and the best-effort hook in MultiStagePlanner._generate:
the unparsed model text of every stage attempt is persisted to ``raw-monologue.jsonl`` in the
run dir, survives a parked/abandoned run, and never breaks planning when the store hiccups.
"""

import json
import os
import sys

import pytest

# Test the tree this file lives in (the worktree), not a pinned sibling checkout.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _REPO_ROOT)

from agent.planning_multistage import (
    FileArtifactStore,
    MultiStagePlanner,
)


def run(coro):
    import asyncio
    return asyncio.run(coro)


class Cfg:
    contract_alias = "planner"
    researcher_alias = "research"
    planner_alias = "heavy"
    reviewer_alias = "review"
    max_revisions = 2
    format_retries = 1


CONTRACT_OK = json.dumps({
    "goal": "add restore", "requirements": [{"id": "R1", "description": "restore works",
                                             "acceptance": ["roundtrip test passes"]}],
    "constraints": [], "non_goals": [], "unknowns": [],
}, ensure_ascii=False)
RESEARCH_OK = json.dumps({"facts": [{"claim": "c", "source": "a.py:12"}], "assumptions": [],
                          "unresolved": [], "blocking_questions": []}, ensure_ascii=False)
RESEARCH_QUESTIONS = json.dumps({"facts": [], "assumptions": [], "unresolved": [],
                                 "blocking_questions": ["which backend?"]}, ensure_ascii=False)
STRATEGY_OK = json.dumps({"chosen": "reuse kernel snapshot", "reasons": ["cheapest"],
                          "rejected": [{"approach": "files", "reason": "no atomicity"}],
                          "revisit_if": ["concurrent writes required"],
                          "alternatives_considered": True}, ensure_ascii=False)
PLAN_OK = json.dumps({
    "approach_ref": "decision-001",
    "tasks": [{"id": "T1", "goal": "g", "requirement_ids": ["R1"], "depends_on": [],
               "inputs": [], "outputs": ["o"], "verification": ["run tests"], "risks": []}],
}, ensure_ascii=False)
REVIEW_OK = json.dumps({"approved": True, "findings": []}, ensure_ascii=False)


def make_runner(script, calls):
    def run_stage(*, role, model_alias, system_prompt, user_prompt):
        calls.append({"role": role, "user_prompt": json.loads(user_prompt)})
        fn = script[len(calls) - 1]
        return fn(role, user_prompt)
    return run_stage


def _read_jsonl(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def test_save_raw_writes_jsonl_record(tmpdir):
    store = FileArtifactStore(str(tmpdir))
    path = store.save_raw(role="contract", text='{"goal": "g"}', meta={"attempt": 0})
    assert os.path.basename(path) == "raw-monologue.jsonl"
    recs = _read_jsonl(path)
    assert len(recs) == 1
    assert recs[0]["role"] == "contract"
    assert recs[0]["text"] == '{"goal": "g"}'
    assert recs[0]["meta"] == {"attempt": 0}
    assert "ts" in recs[0]


def test_plan_captures_raw_monologue_every_stage(tmpdir):
    calls = []
    script = [
        lambda r, u: CONTRACT_OK,
        lambda r, u: RESEARCH_OK,
        lambda r, u: STRATEGY_OK,
        lambda r, u: PLAN_OK,
        lambda r, u: REVIEW_OK,
    ]
    store = FileArtifactStore(str(tmpdir))
    planner = MultiStagePlanner(config=Cfg(), run_stage=make_runner(script, calls), store=store)
    result = run(planner.plan(task="add restore"))
    assert result["status"] != "needs_input"

    raw_path = os.path.join(store.run_dir, "raw-monologue.jsonl")
    assert os.path.exists(raw_path), "raw monologue file must exist after a full run"
    recs = _read_jsonl(raw_path)
    roles = [r["role"] for r in recs]
    # every stage that ran left its raw text behind
    for expected in ("contract", "researcher", "planner"):
        assert expected in roles, f"missing raw monologue for stage {expected}"
    # the captured text is the model's raw output, byte-identical to what the runner returned
    contract_rec = next(r for r in recs if r["role"] == "contract")
    assert contract_rec["text"] == CONTRACT_OK
    assert all("attempt" in r["meta"] for r in recs)


def test_parked_run_keeps_monologue(tmpdir):
    """needs_input park (research blocking_questions) still leaves the raw monologue on disk."""
    calls = []
    script = [
        lambda r, u: CONTRACT_OK,
        lambda r, u: RESEARCH_QUESTIONS,
    ]
    store = FileArtifactStore(str(tmpdir))
    planner = MultiStagePlanner(config=Cfg(), run_stage=make_runner(script, calls), store=store)
    result = run(planner.plan(task="add restore"))
    assert result["status"] == "needs_input"
    assert result.get("artifact_dir") == store.run_dir

    raw_path = os.path.join(store.run_dir, "raw-monologue.jsonl")
    assert os.path.exists(raw_path), "monologue must survive a parked run"
    recs = _read_jsonl(raw_path)
    roles = [r["role"] for r in recs]
    assert "contract" in roles and "researcher" in roles


def test_save_raw_failure_is_non_fatal(tmpdir):
    """A store whose save_raw explodes must not break planning (auxiliary capture)."""
    class BrokenRawStore(FileArtifactStore):
        def save_raw(self, *, role, text, meta=None):
            raise OSError("disk on fire")

    calls = []
    script = [
        lambda r, u: CONTRACT_OK,
        lambda r, u: RESEARCH_OK,
        lambda r, u: STRATEGY_OK,
        lambda r, u: PLAN_OK,
        lambda r, u: REVIEW_OK,
    ]
    store = BrokenRawStore(str(tmpdir))
    planner = MultiStagePlanner(config=Cfg(), run_stage=make_runner(script, calls), store=store)
    result = run(planner.plan(task="add restore"))
    # planning completed despite the raw-capture failure; structured artifacts still saved
    assert result["status"] != "needs_input"
    assert os.path.exists(os.path.join(store.run_dir, "index.jsonl"))


def test_store_without_save_raw_is_skipped(tmpdir):
    """A store lacking save_raw (alternate implementation) → hook skips, planning unaffected."""
    class NoRawStore:
        def __init__(self, base):
            self._inner = FileArtifactStore(base)
            self.run_dir = self._inner.run_dir

        def save(self, *, kind, content, input_refs):
            return self._inner.save(kind=kind, content=content, input_refs=input_refs)

        def mark_reviewed(self, version, plan_ref, review_ref):
            return self._inner.mark_reviewed(version, plan_ref, review_ref)

    calls = []
    script = [
        lambda r, u: CONTRACT_OK,
        lambda r, u: RESEARCH_OK,
        lambda r, u: STRATEGY_OK,
        lambda r, u: PLAN_OK,
        lambda r, u: REVIEW_OK,
    ]
    store = NoRawStore(str(tmpdir))
    planner = MultiStagePlanner(config=Cfg(), run_stage=make_runner(script, calls), store=store)
    result = run(planner.plan(task="add restore"))
    assert result["status"] != "needs_input"
    assert not os.path.exists(os.path.join(store.run_dir, "raw-monologue.jsonl"))