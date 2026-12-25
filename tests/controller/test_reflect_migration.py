"""Regression: living ctl_followup tables (pre-reflect CHECK) migrate on
ensure_schema without losing rows (TZ rtx5090-reflect-wake-class v1 defect:
IntegrityError 'CHECK constraint failed' on the first reflect add against an
old state.db)."""

import sqlite3

from controller import followups

OLD_DDL = """
CREATE TABLE ctl_followup (
  followup_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('reminder','review')),
  scope_task TEXT NOT NULL,
  scope_project TEXT,
  text TEXT NOT NULL,
  due_at REAL,
  period_s INTEGER,
  rrule TEXT,
  state TEXT NOT NULL DEFAULT 'pending'
       CHECK (state IN ('pending','awaiting_ack','done','cancelled')),
  recipient TEXT NOT NULL DEFAULT 'agent'
       CHECK (recipient IN ('agent','user')),
  dispatch_ref TEXT,
  last_fired_at REAL,
  retries INTEGER NOT NULL DEFAULT 0,
  repeat_beats INTEGER NOT NULL DEFAULT 300,
  max_repeats INTEGER NOT NULL DEFAULT 3,
  created_by TEXT NOT NULL,
  created_at REAL NOT NULL,
  provenance_json TEXT,
  steps_json TEXT
);
"""


def test_old_kind_check_migrates_and_preserves_rows(tmp_path):
    c = sqlite3.connect(tmp_path / "state.db")
    c.row_factory = sqlite3.Row
    c.executescript(OLD_DDL)
    c.execute("INSERT INTO ctl_followup(followup_id, kind, scope_task, text,"
              " created_by, created_at) VALUES ('fup-old', 'reminder',"
              " 'task-x', 'legacy', 'test', 1.0)")
    c.commit()

    followups.ensure_schema(c)

    # stored DDL now carries the reflect arm; legacy row survived intact
    ddl = c.execute("SELECT sql FROM sqlite_master WHERE name='ctl_followup'"
                    ).fetchone()["sql"]
    assert "reflect" in ddl
    row = dict(c.execute("SELECT * FROM ctl_followup WHERE followup_id='fup-old'"
                         ).fetchone())
    assert row["kind"] == "reminder" and row["text"] == "legacy"
    # idempotent: second pass is a no-op
    followups.ensure_schema(c)
    # reflect INSERT is accepted on the migrated table
    fid = followups.add(c, kind="reflect", scope_task="task-x", text="hb",
                        agent_id="mig", period_s=60, created_by="agent-tool",
                        now=100.0)
    assert isinstance(fid, str) and fid.startswith("fup-")
    kinds = {r["kind"] for r in c.execute(
        "SELECT kind FROM ctl_followup").fetchall()}
    assert {"reminder", "reflect"} <= kinds
