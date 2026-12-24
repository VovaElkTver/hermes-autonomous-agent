"""TZ rtx5090-reflect-wake-class v1 — приёмка (machine checks).

Each test mirrors an acceptance item from the TZ, not internals:
1. `reflect` is a valid kind; add(kind="reflect") passes validation and
   rejects class-foreign args (due_at/rrule/steps/check_cmd/recipient/model).
2. A due reflect-wake injects the INBOUND SNAPSHOT into the wake payload
   (durable agent channel, model_class=cheap; never chat).
3. jitter desync: two agent_ids with different crc32-mod do not share their
   first wake moment; the phase is stable across calls/restarts.
4. per-node wakes/min budget caps the series (excess never hits the channel).
5. owner flag disables/enables the CLASS; there is no agent-facing switch.
6. seeded regression: artifacts present under non-empty inbound; ZERO
   attributable artifacts => a named ``reflect_degenerate`` ctl_event.
7. reminder/review untouched (the pre-existing acceptance suite still passes).
"""

import sqlite3

import pytest

from controller import agent_events, followups, model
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


@pytest.fixture()
def reflect_on(monkeypatch):
    """The owner flip: env seam only — the tool surface has no such op."""
    monkeypatch.setenv("HERMES_REFLECT_WAKE", "1")


def _row(conn, fid):
    return dict(conn.execute("SELECT * FROM ctl_followup WHERE followup_id=?",
                             (fid,)).fetchone())


def _events(conn, kind=None):
    agent_events.ensure_schema(conn)
    rows = conn.execute(
        "SELECT msg_id, kind, payload, state, created_at FROM ctl_agent_event"
        " ORDER BY created_at").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = __import__("json").loads(d["payload"])
        if kind is None or d["kind"] == kind:
            out.append(d)
    return out


def _ctl_events(conn, kind):
    json = __import__("json")
    rows = conn.execute("SELECT kind, payload FROM ctl_event WHERE kind=?"
                        " ORDER BY ts", (kind,)).fetchall()
    return [{"kind": r["kind"], "payload": json.loads(r["payload"])}
            for r in rows]


def _seed_inbound(conn, session_id, msgs):
    conn.execute("INSERT INTO sessions(id, source, started_at)"
                 " VALUES (?, 'test', 0.0)", (session_id,))
    for ts, role, text in msgs:
        conn.execute(
            "INSERT INTO messages(session_id, role, content, timestamp, active)"
            " VALUES (?,?,?,?,1)", (session_id, role, text, ts))
    conn.commit()


# ---- 1. kind validation ------------------------------------------------------

def test_reflect_kind_add_passes_and_rejects_foreign_args(conn, scope_task):
    fid = followups.add(conn, kind="reflect", scope_task=scope_task,
                        text="свернуть инбаунд", created_by="agent-tool",
                        now=1000.0, full=True)
    row = fid
    assert row["kind"] == "reflect"
    assert row["model_class"] == "cheap"          # TZ §2: cheap by default
    assert row["period_s"] == 1800                # TZ §2: 30 min default
    assert row["state"] == "pending"
    # clock comes back as due_at = created + jitter phase; due exists at all
    assert row["due_at"] is not None and row["due_at"] > 1000.0

    with pytest.raises(ValueError):
        followups.add(conn, kind="reflect", scope_task=scope_task, text="x",
                      due_at=5.0, now=1000.0)
    with pytest.raises(ValueError):
        followups.add(conn, kind="reflect", scope_task=scope_task, text="x",
                      rrule="FREQ=MINUTELY;INTERVAL=5", now=1000.0)
    with pytest.raises(ValueError):
        followups.add(conn, kind="reflect", scope_task=scope_task, text="x",
                      steps=[{"kind": "check", "title": "t"}], now=1000.0)
    with pytest.raises(ValueError):
        followups.add(conn, kind="reflect", scope_task=scope_task, text="x",
                      check_cmd="true", now=1000.0)
    with pytest.raises(ValueError):
        followups.add(conn, kind="reflect", scope_task=scope_task, text="x",
                      recipient="user", now=1000.0)
    with pytest.raises(ValueError):
        followups.add(conn, kind="reflect", scope_task=scope_task, text="x",
                      model_class="frontier", now=1000.0)


# ---- 2. inbound snapshot injection ------------------------------------------

def test_reflect_wake_injects_inbound_snapshot(conn, scope_task, reflect_on):
    _seed_inbound(conn, "sess-1", [
        (900.0, "user", "вопрос про диск"),
        (1000.0, "assistant", "уже смотрю"),
        (1450.0, "user", "и что там с PR?"),
        (1500.0, "user", "второе свежее сообщение"),
    ])
    fid = followups.add(conn, kind="reflect", scope_task=scope_task,
                        text="heartbeat", created_by="agent-tool", now=1400.0)
    # first fire exactly at the jittered moment the row itself carries
    sent_to_chat = []
    fired = followups.scan(conn, lambda r: sent_to_chat.append(r) or True,
                           now=_row(conn, fid)["due_at"] + 1)
    assert fired == [fid]
    ev = _events(conn, agent_events.REFLECT_EVENT_KIND)
    assert len(ev) == 1                          # durable agent channel exactly once
    p = ev[0]["payload"]
    texts = [m["content"] for m in p["inbound"]]
    assert "и что там с PR?" in texts and "второе свежее сообщение" in texts
    assert "вопрос про диск" not in texts        # answered -> outside snapshot
    assert p["stalled_running"] == 0
    assert p["model_class"] == "cheap"           # TZ §2: the class rides the wake
    assert sent_to_chat == []                    # never the user's chat
    # SQL read-back: the fire ledger carries the same snapshot
    fire = dict(conn.execute(
        "SELECT * FROM ctl_reflect_fire WHERE followup_id=?", (fid,)).fetchone())
    assert fire["msg_id"] == ev[0]["msg_id"]
    import json as _json
    assert len(_json.loads(fire["snapshot_json"])) == 2


@pytest.fixture()
def conn_setup():
    return True


def test_reflect_quiet_tick_without_material(conn, scope_task, reflect_on):
    fid = followups.add(conn, kind="reflect", scope_task=scope_task,
                        text="heartbeat", created_by="agent-tool", now=1000.0)
    row = _row(conn, fid)
    base_due = row["due_at"]
    fired = followups.scan(conn, lambda r: True, now=row["due_at"] + 1)
    assert fired == []                           # quiet: no channel touch
    row = _row(conn, fid)
    assert row["last_fired_at"] is not None      # the timer itself lived
    assert row["due_at"] == row["last_fired_at"] + row["period_s"]
    assert base_due <= row["last_fired_at"]
    assert _events(conn) == []                   # nothing enqueued quietly


def test_reflect_stalled_task_alone_justifies_wake(conn, scope_task, reflect_on):
    conn.execute("INSERT INTO ctl_task(task_id, owner, workdir, goal, state,"
                 " created_at, updated_at) VALUES ('t-stall', 'vovak', '/tmp',"
                 " 'висит', 'running', 1.0, 1.0)")
    conn.commit()
    fid = followups.add(conn, kind="reflect", scope_task=scope_task,
                        text="heartbeat", created_by="agent-tool", now=1000.0)
    row = _row(conn, fid)
    fired = followups.scan(conn, lambda r: True, now=row["due_at"] + 1)
    assert fired == [fid]
    ev = _events(conn, agent_events.REFLECT_EVENT_KIND)
    assert len(ev) == 1 and ev[0]["payload"]["stalled_running"] == 1
    assert ev[0]["payload"]["inbound"] == []


# ---- 3. jitter ----------------------------------------------------------------

def test_jitter_stable_and_desynced(conn, scope_task):
    # stability: crc32-based phase identical across repeated calls (hash() would drift)
    ph1 = followups.reflect_phase("agent-x", 1800)
    ph2 = followups.reflect_phase("agent-x", 1800)
    assert ph1 == ph2 and 0 <= ph1 < 1800
    # two ids with different mod do not phase-lock their first wake
    ids = ["a", "b", "c", "d"]
    a, b = next((x, y) for i, x in enumerate(ids) for y in ids[i + 1:]
                if followups.reflect_phase(x, 60) != followups.reflect_phase(y, 60))
    fid_a = followups.add(conn, kind="reflect", scope_task=scope_task, text="r",
                          agent_id=a, period_s=60, created_by="agent-tool",
                          now=1000.0)
    fid_b = followups.add(conn, kind="reflect", scope_task=scope_task, text="r",
                          agent_id=b, period_s=60, created_by="agent-tool",
                          now=1000.0)
    da = _row(conn, fid_a)["due_at"]
    db = _row(conn, fid_b)["due_at"]
    assert abs(da - db) == abs(followups.reflect_phase(a, 60)
                               - followups.reflect_phase(b, 60)) != 0


# ---- 4. per-node wakes/min budget ---------------------------------------------

def test_per_node_budget_caps_series(conn, tmp_path, scope_task, reflect_on,
                                     monkeypatch):
    monkeypatch.setenv("HERMES_REFLECT_MAX_WPM", "1")
    _seed_inbound(conn, "sess-b", [(1720.0, "user", "живой вопрос"),
                                   (1740.0, "user", "ещё вопрос")])
    fid = followups.add(conn, kind="reflect", scope_task=scope_task, text="hb",
                        period_s=45, agent_id="budget-agent",
                        created_by="agent-tool", now=1700.0)
    t0 = _row(conn, fid)["due_at"]
    del tmp_path
    assert followups.scan(conn, lambda r: True, now=t0 + 1) == [fid]
    assert len(_events(conn, agent_events.REFLECT_EVENT_KIND)) == 1
    # second tick 45 s later: budget=1/min blocks the excess silently
    t_second = t0 + 1 + 45
    assert followups.scan(conn, lambda r: True, now=t_second) == []
    assert len(_events(conn, agent_events.REFLECT_EVENT_KIND)) == 1   # channel untouched
    # third tick: the 60 s rolling window rolled past the first fire -> allowed
    # (a FRESH unanswered message appears since the previous reflect)
    conn.execute("INSERT INTO messages(session_id, role, content, timestamp,"
                 " active) VALUES ('sess-b', 'user', 'третий вопрос', ?, 1)",
                 (t_second + 1,))
    conn.commit()
    t_third = t0 + 1 + 90
    assert followups.scan(conn, lambda r: True, now=t_third) == [fid]
    events = _events(conn, agent_events.REFLECT_EVENT_KIND)
    assert len(events) == 2


# ---- 5. owner flag --------------------------------------------------------------

def test_owner_flag_disables_whole_class_agents_cannot(conn, scope_task,
                                                       monkeypatch):
    # default OFF (no env, no config): the timer lives, the channel is silent
    monkeypatch.delenv("HERMES_REFLECT_WAKE", raising=False)
    _seed_inbound(conn, "sess-f", [(1700.0, "user", "привет")])
    fid = followups.add(conn, kind="reflect", scope_task=scope_task, text="hb",
                        period_s=60, agent_id="flagged", created_by="agent-tool",
                        now=1000.0)
    row = _row(conn, fid)
    fired = followups.scan(conn, lambda r: True, now=row["due_at"] + 1)
    assert fired == [] and _events(conn) == []
    assert _row(conn, fid)["last_fired_at"] is not None
    # owner flips ON -> the very next window wakes with material present
    monkeypatch.setenv("HERMES_REFLECT_WAKE", "1")
    row = _row(conn, fid)
    fired = followups.scan(conn, lambda r: True, now=row["due_at"] + 1)
    assert fired == [fid]


# ---- 6. seeded regression: degeneracy audit -------------------------------------

def test_seeded_regression_artifacts_vs_degenerate(conn, scope_task, reflect_on):
    json = __import__("json")
    _seed_inbound(conn, "sess-r", [
        (2000.0, "user", "входящее №1"), (2100.0, "user", "входящее №2")])
    # stalled line in ctl_task (running) per TZ §3 harness
    conn.execute("INSERT INTO ctl_task(task_id, owner, workdir, goal, state,"
                 " created_at, updated_at) VALUES ('t-r', 'vovak', '/tmp',"
                 " 'зависшая работа', 'running', 1.0, 1.0)")
    conn.commit()

    def fires_at(fid_add_now: float, period: int, agent_id: str) -> float:
        """Exact first-fire moment the implementation derives at add()."""
        return fid_add_now + followups.reflect_phase(agent_id, period)

    # --- non-degenerate: wake -> woken turn stamps an attributable artifact ---
    fid_ok = followups.add(conn, kind="reflect", scope_task=scope_task,
                           text="ok-line", period_s=60, agent_id="desync-a",
                           created_by="agent-tool", now=2200.0)
    t_fire = fires_at(2200.0, 60, "desync-a")
    assert followups.scan(conn, lambda r: True, now=t_fire) == [fid_ok]
    ev = _events(conn, agent_events.REFLECT_EVENT_KIND)[-1]
    ref = ev["payload"]["provenance_hint"]
    model.create_task(conn, owner="vovak", workdir="/tmp",
                      goal=f"[{ref}] ответ на входящее: 'входящее №2'")
    conn.commit()
    bad = followups.reflect_audit_degenerate(conn, now=t_fire + 61.0)
    assert bad == []
    fr = dict(conn.execute("SELECT artifact_count FROM ctl_reflect_fire"
                           " WHERE followup_id=?", (fid_ok,)).fetchone())
    assert fr["artifact_count"] >= 1              # the stamped task is attributable

    # --- degenerate: inbound present, woken turn produced NOTHING ----------
    # isolate from fid_ok (cancel): exactly one unaudited fire must remain
    followups.cancel(conn, fid_ok, "test isolation")
    # fresh unanswered message AFTER the row's cutoff keeps snapshot non-empty
    conn.execute("INSERT INTO messages(session_id, role, content, timestamp,"
                 " active) VALUES ('sess-r', 'user', 'входящее №3', 3050.0, 1)")
    conn.commit()
    fid_deg = followups.add(conn, kind="reflect", scope_task=scope_task,
                            text="deg-line", period_s=3600, agent_id="zzz-last",
                            created_by="agent-tool", now=3000.0)
    t_deg = fires_at(3000.0, 3600, "zzz-last")
    assert followups.scan(conn, lambda r: True, now=t_deg) == [fid_deg]
    n_before = len(_ctl_events(conn, "reflect_degenerate"))
    audit_hits = followups.reflect_audit_degenerate(conn, now=t_deg + 61.0)
    degenerate_events = _ctl_events(conn, "reflect_degenerate")
    assert audit_hits and len(degenerate_events) == n_before + 1
    payload = degenerate_events[-1]["payload"]
    assert payload["followup_id"] == fid_deg
    assert payload["snapshot_len"] >= 1           # woke WITH material...
    assert payload["tasks"] == 0                  # ...and produced zero artifacts
    json.loads(json.dumps(payload))               # machine-readable, JSON-clean


# ---- 7. reminder/review untouched -------------------------------------------------

def test_reminder_review_semantics_unchanged(conn, scope_task):
    class D:
        def __init__(self): self.sent = []
        def __call__(self, receipt): self.sent.append(receipt["text"]); return "sent"
    d = D()
    fid = followups.add(conn, kind="reminder", scope_task=scope_task,
                        text="разбуди", due_at=100.0, created_by="user-directive",
                        now=0.0)
    assert followups.scan(conn, d, now=101.0) == [fid]
    assert len(_events(conn, "followup-wake")) == 1     # landed on the agent channel
    rid = followups.add(conn, kind="review", scope_task=scope_task, text="обзор",
                        period_s=60, max_repeats=1, created_by="user-directive",
                        now=0.0)
    assert followups.scan(conn, d, now=61.0) == [rid]
    assert _row(conn, rid)["retries"] == 1        # window advanced as before
    assert all(_row(conn, x)["model_class"] == "standard"
               for x in (fid, rid))               # legacy rows carry the default
