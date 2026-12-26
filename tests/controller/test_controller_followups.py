"""Async follow-ups contract (plan item 3, mini-spec 20261103, v2).

Consequences are durable rows the ticker scans on its own interval counter.
v2 recipient model: DEFAULT RECIPIENT IS THE AGENT — fire enqueues a controller
task in the scope of ``scope_task`` (inherits owner/workdir/project), and the
follow-up closes when that task goes terminal. ``recipient='user'`` keeps the
v1 chat-delivery cadence (repeat beats + exhaustion notice). All clocks are
explicit (now=...) — no wall-clock dependence.
"""

import sqlite3

import pytest

from controller import followups, model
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
    """A real task whose lane (owner/workdir/project) consequences inherit."""
    return model.create_task(conn, owner="vovak", workdir=str(tmp_path),
                             goal="корневая задача темы", project_id="proj-1")


class _Deliver:
    """Recording deliverer: truthy per attempt, optionally failing N first calls."""

    def __init__(self, fail_first=0):
        self.sent: list[str] = []
        self.fail_first = fail_first

    def __call__(self, receipt):
        if self.fail_first > 0:
            self.fail_first -= 1
            raise RuntimeError("transport refused (simulated)")
        self.sent.append(receipt["text"])
        return "sent"


def _row(conn, fid):
    return dict(conn.execute("SELECT * FROM ctl_followup WHERE followup_id=?", (fid,)).fetchone())


# ---- wake consumption contract (26.12): transport acceptance ≠ delivery ----

def test_session_reminder_parks_until_acked(conn):
    """Ledger sink returns msg_id → row parks in awaiting_ack with the event id;
    only an acked ledger event closes it done."""
    fid = followups.add(conn, kind="reminder", scope_task="session:s1", text="разбуди",
                        due_at=100.0)
    assert followups.scan(conn, _Deliver(), now=101.0) == [fid]
    row = _row(conn, fid)
    assert row["state"] == "awaiting_ack"
    ref = row["dispatch_ref"]
    assert ref and ref != "agent-channel"
    ev = conn.execute("SELECT state FROM ctl_agent_event WHERE msg_id=?",
                      (ref,)).fetchone()
    assert ev is not None and ev[0] == "pending"

    # within the repeat window no re-fire happens
    assert followups.scan(conn, _Deliver(), now=111.0) == []

    # agent turn acks the event → next scan closes the row
    from controller import agent_events
    agent_events.ack(conn, [ref], now=200.0)
    assert followups.scan(conn, _Deliver(), now=201.0) == [fid]
    assert _row(conn, fid)["state"] == "done"


def test_session_reminder_repeats_then_escalates(conn):
    """Unconsumed wakes re-fire each repeat window up to max_repeats, then the
    owner chat gets ONE escalation line — never silent death."""
    user = _Deliver()
    fid = followups.add(conn, kind="reminder", scope_task="session:s2",
                        text="разбуди", due_at=100.0, max_repeats=2,
                        repeat_beats=300)
    assert followups.scan(conn, user, now=101.0) == [fid]        # 1-я доставка
    assert followups.scan(conn, user, now=401.0) == [fid]        # окно прошло: 2-я
    row = _row(conn, fid)
    assert row["state"] == "done"
    assert row["dispatch_ref"] == "escalated-chat"
    assert any("не потреблён" in t for t in user.sent)


def test_session_reminder_refused_send_stays_pending(conn):
    """A refusing AGENT sink (not chat transport) restarts the window."""
    fid = followups.add(conn, kind="reminder", scope_task="session:s3",
                        text="разбуди", due_at=100.0)
    assert followups.scan(conn, _Deliver(), now=101.0,
                          agent_deliver=_Deliver(fail_first=1)) == []
    row = _row(conn, fid)
    assert row["state"] == "pending"
    assert row["retries"] == 0


def _dispatched_tasks(conn):
    return conn.execute(
        "SELECT * FROM ctl_task WHERE goal LIKE '[followup %' ORDER BY created_at"
    ).fetchall()


# ---- agent path (default): fire = wake the AGENT, never the human's chat ----
# TZ controller-wake-syscalls v1: a stepless (wake-only) follow-up creates NO
# task (S1 — the `blocked: empty plan` noise class is gone); the consequence is
# the wake text itself, delivered on the agent channel (S2 — never chat). A
# step spec creates a shadow task parked in `sleeping` (invisible to pump and
# DECIDE), woken to `ready` on the fire.

def _agent_events(conn):
    from controller import agent_events
    agent_events.ensure_schema(conn)
    return [dict(r) for r in conn.execute(
        "SELECT msg_id, kind, payload, state FROM ctl_agent_event ORDER BY created_at")]


def test_agent_reminder_without_steps_wakes_agent_channel_no_task(conn, scope_task):
    fid = followups.add(conn, kind="reminder", scope_task=scope_task,
                        text="проверить свежий PR", due_at=100.0,
                        created_by="user-directive", now=0.0)
    d = _Deliver()
    assert followups.scan(conn, d, now=99.0) == []          # not yet due
    assert followups.scan(conn, d, now=101.0) == [fid]      # fired → agent channel
    assert d.sent == []                                     # nothing to the human (S2)
    assert _dispatched_tasks(conn) == []                    # S1: no task, no steps

    row = _row(conn, fid)
    assert row["state"] == "done" and row["dispatch_ref"] == "agent-channel"
    evts = _agent_events(conn)
    assert len(evts) == 1 and "проверить свежий PR" in evts[0]["payload"]


def test_agent_reminder_with_steps_parks_shadow_task(conn, scope_task):
    """S1: the shadow exists from ADD time, parked in `sleeping` — not
    `blocked: empty plan`, not `ready`. The fire wakes it in place."""
    fid = followups.add(conn, kind="reminder", scope_task=scope_task,
                        text="проверить PR", due_at=100.0,
                        steps=[{"kind": "check", "title": "CI green",
                                "check_cmd": "test -f out"}], now=0.0)
    row = _row(conn, fid)
    assert row["dispatch_ref"] is not None
    task = conn.execute("SELECT * FROM ctl_task WHERE task_id=?",
                        (row["dispatch_ref"],)).fetchone()
    assert task is not None and task["state"] == "sleeping"   # parked, invisible
    assert row["state"] == "pending"
    checks = conn.execute("SELECT check_cmd FROM ctl_step WHERE task_id=?",
                          (row["dispatch_ref"],)).fetchall()
    assert checks[0]["check_cmd"] == "test -f out"
    assert conn.execute("SELECT 1 FROM ctl_state_transition WHERE task_id=? "
                        "AND to_state='blocked'", (row["dispatch_ref"],)).fetchone() is None

    d = _Deliver()
    assert followups.scan(conn, d, now=101.0) == [fid]       # fire → wake in place
    task2 = conn.execute("SELECT state FROM ctl_task WHERE task_id=?",
                         (row["dispatch_ref"],)).fetchone()
    assert task2["state"] == "ready"                          # pump picks it up
    assert d.sent == []                                       # still nothing to chat


def test_agent_reminder_no_duplicate_and_closes_on_delivery(conn, scope_task):
    fid = followups.add(conn, kind="reminder", scope_task=scope_task, text="echo",
                        due_at=10.0, created_by="agent-proposal", now=0.0)
    d = _Deliver()
    assert followups.scan(conn, d, now=11.0) == [fid]        # wake delivered → done
    assert _row(conn, fid)["state"] == "done"                 # consequence closed
    assert _dispatched_tasks(conn) == []
    assert followups.scan(conn, d, now=900.0) == []           # rests after done


def test_agent_review_periodic_without_piling_steps(conn, scope_task):
    """Piling prevention is the task's: an open shadow is never fired over."""
    fid = followups.add(conn, kind="review", scope_task=scope_task, text="обзор темы",
                        period_s=60,
                        steps=[{"kind": "check", "title": "обзор", "check_cmd": "true"}],
                        created_by="user-directive", now=0.0)
    d = _Deliver()
    assert followups.scan(conn, d, now=61.0) == [fid]
    ref_a = _row(conn, fid)["dispatch_ref"]
    assert conn.execute("SELECT state FROM ctl_task WHERE task_id=?",
                        (ref_a,)).fetchone()["state"] == "ready"

    assert followups.scan(conn, d, now=122.0) == []           # prev cycle still open
    assert len(_dispatched_tasks(conn)) == 1                  # never piles up

    model.set_task_state(conn, ref_a, "completed")
    assert followups.scan(conn, d, now=130.0) == [fid]        # slot free → next cycle
    ref_b = _row(conn, fid)["dispatch_ref"]
    assert ref_b != ref_a and _row(conn, fid)["state"] == "pending"
    assert len(_dispatched_tasks(conn)) == 2

    followups.cancel(conn, fid)                                # S4: cascade
    assert conn.execute("SELECT state FROM ctl_task WHERE task_id=?",
                        (ref_b,)).fetchone()["state"] == "cancelled"
    assert followups.scan(conn, d, now=300.0) == []


def test_agent_scope_task_gone_rests_silently(conn):
    """S1: wake-only rows need no owner lane — a vanished scope no longer
    produces a notice; the self-contained wake text is still delivered."""
    fid = followups.add(conn, kind="reminder", scope_task="task-gone", text="проверить X",
                        due_at=10.0, created_by="user-directive", now=0.0)
    d = _Deliver()
    assert followups.scan(conn, d, now=11.0) == [fid]
    assert _row(conn, fid)["state"] == "done"
    assert d.sent == []                                       # no chat notice (S2)
    assert len(_agent_events(conn)) == 1
    assert followups.scan(conn, d, now=999.0) == []


# ---- explicit user-recipient path: v1 semantics preserved --------------------

def test_user_reminder_repeats_then_unavailable_notice(conn):
    fid = followups.add(conn, kind="reminder", scope_task="t1", text="test",
                        due_at=0.0, recipient="user", repeat_beats=10, max_repeats=2,
                        created_by="user-directive", now=0.0)
    d = _Deliver()
    t = 0.0
    for expected in ([fid], [fid], []):   # initial + 1 repeat; 3rd attempt closes out
        fired = followups.scan(conn, d, now=t)
        assert fired == expected, f"at t={t}: {fired} != {expected}"
        t += 11.0
    followups.scan(conn, d, now=t)        # exhaustion → unavailable notice + done
    assert _row(conn, fid)["state"] == "done"
    notices = [s for s in d.sent if "не дозвонилось" in s]
    real_sends = [s for s in d.sent if s == "test"]
    assert len(notices) == 1 and len(real_sends) <= 2


def test_user_delivery_failure_keeps_row_durable_with_backoff(conn):
    fid = followups.add(conn, kind="reminder", scope_task="t1", text="hello",
                        due_at=5.0, recipient="user", repeat_beats=10,
                        created_by="user-directive", now=0.0)
    broken = _Deliver(fail_first=1)
    fired = followups.scan(conn, broken, now=10.0)
    assert fired == []                       # refused → not counted as fired
    row = _row(conn, fid)
    assert row["state"] == "pending" and row["retries"] == 1   # durable open work
    ok = _Deliver()
    assert followups.scan(conn, ok, now=15.0) == []            # inside backoff window
    assert followups.scan(conn, ok, now=21.0) == [fid]         # window passed → fires
    assert ok.sent == ["hello"]


# ---- general contract ----------------------------------------------------------

def test_scope_rule_and_validation(conn):
    with pytest.raises(ValueError):
        followups.add(conn, kind="reminder", scope_task="t", text="x")            # no due_at
    with pytest.raises(ValueError):
        followups.add(conn, kind="review", scope_task="t", text="x")              # no period
    with pytest.raises(ValueError):
        followups.add(conn, kind="cron", scope_task="t", text="x", due_at=1.0)    # bad kind
    with pytest.raises(ValueError):
        followups.add(conn, kind="reminder", scope_task="t", text="x", due_at=1.0,
                      recipient="broadcast")                                      # bad recipient


def test_schema_in_canonical_sql(tmp_path):
    """The canonical SCHEMA_SQL must create ctl_followup on a fresh DB."""
    c = sqlite3.connect(tmp_path / "fresh.db")
    c.executescript(SCHEMA_SQL)
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "ctl_followup" in tables
    cols = {r[1] for r in c.execute("PRAGMA table_info(ctl_followup)")}
    assert {"recipient", "dispatch_ref"} <= cols
    c.close()


# ---- session-scope agent rows: wake-note class (24.11 defect fix) ----
# S2: the wake text is agent-channel text — it lands in the durable agent-event
# ledger (or the operator's sink), never in the user's chat body.

def test_session_review_wakes_agent_channel_and_cycles(conn):
    """A review auto-scoped to a session must deliver wakes to the agent
    channel each period (pre-fix: closed silently via LookupError, never
    fired; pre-S2: leaked into the user's chat)."""
    fid = followups.add(conn, kind="review", scope_task="session:abc",
                        text="проверить лог", period_s=60, max_repeats=2,
                        now=1000.0)
    d = _Deliver()
    fired = followups.scan(conn, d, now=1059.0)
    assert fired == [] and d.sent == []          # not due yet
    fired = followups.scan(conn, d, now=1060.0)
    assert fired == [fid] and d.sent == []       # agent channel, not chat
    assert len(_agent_events(conn)) == 1
    r = _row(conn, fid)
    assert r["state"] == "pending" and r["last_fired_at"] == 1060.0
    assert _dispatched_tasks(conn) == []          # no phantom headless task
    followups.scan(conn, d, now=1120.0)           # second cycle -> exhausted
    r = _row(conn, fid)
    assert r["state"] == "done" and r["dispatch_ref"] == "agent-channel"


def test_session_reminder_fires_once_and_closes(conn):
    """26.12 contract: fire parks the row in awaiting_ack (dispatch_ref=event
    id); an agent turn acking the ledger event closes it — transport accept
    alone no longer masquerades as delivery."""
    fid = followups.add(conn, kind="reminder", scope_task="session:abc",
                        text="одноразовый пуш", due_at=1000.0, now=900.0)
    d = _Deliver()
    followups.scan(conn, d, now=1001.0)
    assert d.sent == []                          # agent channel, not chat
    events = _agent_events(conn)
    assert len(events) == 1
    r = _row(conn, fid)
    assert r["state"] == "awaiting_ack"
    assert r["dispatch_ref"] == events[0]["msg_id"]
    # consumption half of the contract:
    from controller import agent_events
    agent_events.ack(conn, [events[0]["msg_id"]], now=1100.0)
    followups.scan(conn, d, now=1101.0)
    r = _row(conn, fid)
    assert r["state"] == "done"


def test_session_row_survives_agent_sink_refusal(conn):
    """A refusing AGENT sink (not chat transport) restarts the window: the
    row stays pending, the next scan retries — the consequence is durable."""
    fid = followups.add(conn, kind="review", scope_task="session:abc",
                        text="пережить сбой", period_s=60, max_repeats=5,
                        now=1000.0)
    d = _Deliver()
    def _refusing(receipt):
        raise RuntimeError("agent sink down (simulated)")
    fired = followups.scan(conn, d, now=1060.0, agent_deliver=_refusing)
    assert fired == []
    r = _row(conn, fid)
    assert r["state"] == "pending" and r["last_fired_at"] == 1060.0  # window restarts
    assert _agent_events(conn) == []                      # nothing queued
    fired = followups.scan(conn, d, now=1120.0)           # default sink → ledger
    assert fired == [fid]
    assert len(_agent_events(conn)) == 1
