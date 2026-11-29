"""TZ controller-wake-syscalls v1 — §3 приёмка (machine checks).

Each test mirrors an acceptance item from the TZ, not the internals:
1. S1 regression — wake-only followup leaves NO blocked empty-plan task;
   two periods fire; cancel leaves a clean state.db.
2. S3 regression — explicit max_repeats=1 persists as 1; steps arrive as
   typed structures, not JSON strings; add returns the persisted row.
3. S2 — a decide tick in an interactive session produces ZERO chat
   messages: the digest lands on the agent channel (ctl_agent_event).
4. check_cmd — rc=0: zero wakes in the window (step closes silently);
   rc!=0: exactly one wake carrying the detector report.
"""

import json
import sqlite3
import time

import pytest

from controller import agent_events, decide, followups, loop, model
from controller import transitions
from hermes_state_common import SCHEMA_SQL


@pytest.fixture()
def conn(tmp_path):
    c = sqlite3.connect(tmp_path / "state.db")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA_SQL)
    yield c
    c.close()


@pytest.fixture()
def scope_task(conn, tmp_path):
    return model.create_task(conn, owner="vovak", workdir=str(tmp_path),
                             goal="корневая задача темы", project_id="proj-1")


def _row(conn, fid):
    return dict(conn.execute("SELECT * FROM ctl_followup WHERE followup_id=?",
                             (fid,)).fetchone())


def _agent_events(conn):
    agent_events.ensure_schema(conn)
    return [dict(r) for r in conn.execute(
        "SELECT msg_id, kind, payload, state FROM ctl_agent_event ORDER BY created_at")]


def _followup_tasks(conn):
    """The S1 defect class: followup shadow / empty-plan tasks in the queue."""
    return [dict(r) for r in conn.execute(
        "SELECT * FROM ctl_task WHERE goal LIKE '[followup %' ORDER BY created_at")]


# ---- 1. S1 regression -------------------------------------------------------

def test_s1_wake_only_no_blocked_empty_plan_two_periods_fire_cancel_clean(conn, scope_task):
    fid = followups.add(conn, kind="reminder", scope_task=scope_task,
                        text="проверить свежий PR", due_at=100.0,
                        created_by="user-directive", now=0.0)
    d = _Deliver()
    assert followups.scan(conn, d, now=101.0) == [fid]
    # queue state: NO followup shadow / empty-plan task has been created (S1)
    assert _followup_tasks(conn) == []
    # second period of a periodic review fires too (re-plated, not piled up)
    rid = followups.add(conn, kind="review", scope_task=scope_task,
                        text="обзор CI", period_s=60, created_by="user-directive",
                        now=0.0)
    assert followups.scan(conn, d, now=61.0) == [rid]
    assert followups.scan(conn, d, now=121.0) == [rid]      # second cycle
    assert _followup_tasks(conn) == []
    # cancel → the whole thing is clean in state.db (S4: no dangling refs)
    assert followups.cancel(conn, rid, "не нужно") is True
    assert _row(conn, rid)["state"] == "cancelled"
    assert _followup_tasks(conn) == []


class _Deliver:
    def __init__(self):
        self.sent: list = []

    def __call__(self, receipt):
        self.sent.append(receipt["text"])
        return "sent"


# ---- 2. S3 regression -------------------------------------------------------

def test_s3_max_repeats_explicit_persists_as_given(conn, scope_task):
    fid = followups.add(conn, kind="review", scope_task=scope_task,
                        text="обзор CI", period_s=60, max_repeats=1,
                        created_by="user-directive", now=0.0)
    row = _row(conn, fid)
    assert row["max_repeats"] == 1          # the stored value is the SENSE, not a default


def test_s3_steps_arrive_typed_not_json_strings(conn, scope_task):
    fid = followups.add(conn, kind="review", scope_task=scope_task,
                        text="обзор CI", period_s=60, max_repeats=2,
                        steps=[{"kind": "check", "title": "дет", "check_cmd": "true"},
                               {"kind": "generic", "title": "ещё"}],
                        created_by="user-directive", now=0.0)
    row = _row(conn, fid)
    steps = json.loads(row["steps_json"])   # typed structures, not a string blob
    assert isinstance(steps, list) and all(isinstance(s, dict) for s in steps)
    assert steps[0]["check_cmd"] == "true"
    # the shadow task exists and its steps are persisted (S1: steps -> shadow)
    shadow = conn.execute("SELECT dispatch_ref FROM ctl_followup WHERE followup_id=?",
                          (fid,)).fetchone()["dispatch_ref"]
    assert shadow is not None and shadow != "agent-channel"
    srows = [dict(r) for r in conn.execute(
        "SELECT * FROM ctl_step WHERE task_id=? ORDER BY rowid", (shadow,))]
    assert [s["check_cmd"] for s in srows] == ["true", None]
    # add returns the persisted row (full=True), not a bare id
    fid2 = followups.add(conn, kind="reminder", scope_task=scope_task,
                         text="напомнить про деплой", due_at=500.0,
                         max_repeats=1, full=True, created_by="user-directive",
                         now=0.0)
    assert isinstance(fid2, dict) and fid2["followup_id"] and fid2["max_repeats"] == 1


# ---- 3. S2: decide tick never touches chat ---------------------------------

def test_s2_decide_tick_lands_on_agent_channel_not_chat(conn, scope_task):
    model.set_permission(conn, str(_scope_of(conn, scope_task)),
                         enabled=True, granted_via="user-command")
    decide.ensure_schema(conn)
    wm = decide._watermark(conn)
    tid = model.create_task(conn, owner="agent", workdir=str(_scope_of(conn, scope_task)),
                            goal="[followup] legacy тень")
    conn.execute("INSERT INTO ctl_state_transition(ts, task_id, from_state, to_state, basis)"
                 " VALUES (?,?,?,?,?)", (wm + 1.0, tid, "running", "completed", "test"))
    conn.commit()
    sent = []

    def agent_deliver(msg):
        sent.append(msg)
        return agent_events.enqueue(conn, kind=agent_events.DECIDE_EVENT_KIND,
                                    payload={"text": msg})

    fired = decide.decide_tick(conn, agent_deliver=agent_deliver)
    assert fired is True
    assert len(sent) == 1 and "DECIDE" in sent[0]
    ev = _agent_events(conn)
    assert len(ev) == 1 and ev[0]["kind"] == agent_events.DECIDE_EVENT_KIND
    assert ev[0]["state"] == "pending"      # drained by the operator sink, not chat


def _scope_of(conn, task_id):
    return conn.execute("SELECT workdir FROM ctl_task WHERE task_id=?",
                        (task_id,)).fetchone()["workdir"]


# ---- 4. check_cmd pre-gate ---------------------------------------------------

def _prepared_task(conn, scope, check_cmd, step_title="шаг"):
    tid = model.create_task(conn, owner="agent", workdir=scope, goal="задача")
    sid = model.add_step(conn, tid, "check", step_title, check_cmd=check_cmd)
    fields = model.current_contract(conn, tid)
    fields["validation_cmd"] = "true"
    model.revise_contract(conn, tid, fields, "MATERIAL")
    model.agree_contract(conn, tid)
    transitions.transition(conn, tid, "ready", basis="test contract agreed")
    return tid, sid


def test_check_cmd_rc0_zero_wakes_step_closes_silently(conn, tmp_path):
    scope = str(tmp_path)
    model.set_permission(conn, scope, enabled=True, granted_via="user-command")
    tid, sid = _prepared_task(conn, scope, "echo ok; exit 0")
    calls = []

    def worker(run, task, step):
        calls.append(step["step_id"])
        return {"status": "finished", "artifacts": []}

    def review(run, step, artifacts):
        return {"verdict": "pass", "detail": "ok"}

    log = loop.run_cycle(conn, scope=scope, worker_fn=worker, review_fn=review)
    assert calls == []                                   # zero LLM wakes
    assert any(e.get("check_cmd") == "pass" for e in log)
    row = conn.execute("SELECT status FROM ctl_step WHERE step_id=?", (sid,)).fetchone()
    assert row["status"] == "done"


def test_eta_prediction_rides_a_justified_wake(conn, scope_task):
    """TZ §2.D: a DECIDE wake about a scope with a long run carries the ETA
    prediction (s_per_step × остаток, rendered from the step-logger's
    metrics row); a run without metrics gets an honest «нет данных», and
    the prediction never manufactures a wake on its own."""
    import controller.decide as D
    scope = _scope_of(conn, scope_task)
    model.set_permission(conn, scope, enabled=True, granted_via="user-command")
    D.ensure_schema(conn)

    tid, sid = _prepared_task(conn, scope, None)
    import controller.transitions as T
    perm = model.get_permission(conn, scope)
    T.transition(conn, tid, "running", basis="test", permission=perm)
    # the step-logger's own accounting: 30 s/step, 1 done of 3 → 60 s left
    model.emit(conn, kind="step-metrics", origin="step-logger", task_id=tid,
               payload={"s_per_step": 30.0, "steps_done": 1, "steps_total": 3})

    # a second running task with NO metrics: the absence is visible
    tid2, _ = _prepared_task(conn, scope, None)
    T.transition(conn, tid2, "running", basis="test", permission=perm)

    now = time.time() + 100
    conn.execute(
        "INSERT INTO ctl_state_transition(ts,task_id,from_state,to_state,basis)"
        " VALUES (?,?,?,?,?)", (now, tid, "running", "completed", "test"))
    lines, _ = D.scan(conn, now=now)
    joined = "\n".join(lines)
    assert f"task {tid[-8:]}" in joined and "ETA" in joined
    assert "1 мин" in joined                       # 30 s × 2 remaining
    assert f"task {tid2[-8:]}" in joined
    assert "нет данных ETA" in joined
    # scan is a PURE reader: the watermark advances only after the wake was
    # attempted (a failed delivery gets another look, durable, no loss).
    # So the same justified wake re-presents its ETA until decide_tick
    # advances the watermark — that is the contract, not a storm.
    lines2, _ = D.scan(conn, now=now + 1000)
    assert any("ETA" in l for l in lines2)


def test_check_cmd_rc_nonzero_exactly_one_wake_with_report(conn, tmp_path):
    scope = str(tmp_path)
    model.set_permission(conn, scope, enabled=True, granted_via="user-command")
    tid, sid = _prepared_task(conn, scope, "echo 'CI RED: build 42 failed'; exit 1")
    calls = []

    def worker(run, task, step):
        calls.append((step["step_id"], step.get("brief") or ""))
        return {"status": "finished", "artifacts": []}

    def review(run, step, artifacts):
        return {"verdict": "pass", "detail": "ok"}

    loop.run_cycle(conn, scope=scope, worker_fn=worker, review_fn=review,
                   max_steps=4)
    assert len(calls) == 1                               # ONE wake, not N detector logs
    step_id, brief = calls[0]
    assert step_id == sid
    assert "[check_cmd rc!=0]" in brief
    assert "CI RED: build 42 failed" in brief
