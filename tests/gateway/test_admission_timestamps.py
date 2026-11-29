"""Д12.3: admissions carry wall-clock stamps — an unacked input must be datable.

Incident 29.11 (Win): two admitted messages were killed by /reset and NOTHING recorded
when they were admitted; post-mortem could only bound them between unrelated events.
``admitted_at`` is written at admission, ``settled_at`` only at a TERMINAL transition —
an ``unknown`` fence is not a settlement and must not look like one.
"""
import time

from hermes_state import SessionDB
from hermes_state_runtime import (
    admit_session_input,
    begin_runtime_epoch,
    cancel_session_input,
    claim_session_input,
    settle_session_input,
)


def _db(tmp_path):
    db = SessionDB(tmp_path / "state.db")
    db.create_session("s1", source="gui")
    return db


def test_admission_stamps_admitted_at_and_no_settlement(tmp_path):
    db = _db(tmp_path)
    epoch = begin_runtime_epoch(db, instance_id="i1")
    before = time.time()
    row = admit_session_input(db, epoch=epoch, principal_id="p", session_id="s1",
                              request_id="r1", payload={"text": "hi"})
    assert row["admitted_at"] is not None
    assert before - 1 <= row["admitted_at"] <= time.time() + 1
    assert row["settled_at"] is None


def test_terminal_settlement_stamps_settled_at(tmp_path):
    db = _db(tmp_path)
    epoch = begin_runtime_epoch(db, instance_id="i1")
    admit_session_input(db, epoch=epoch, principal_id="p", session_id="s1",
                        request_id="r1", payload={"text": "hi"})
    claim = claim_session_input(db, epoch=epoch, session_id="s1")
    assert isinstance(claim, dict)
    before = time.time()
    settled = settle_session_input(db, epoch=epoch, admission_id=claim["admission_id"],
                                   generation=claim["generation"], outcome="completed")
    assert isinstance(settled, dict)
    assert settled["status"] == "terminal"
    assert settled["settled_at"] is not None and settled["settled_at"] >= before - 1
    assert settled["settled_at"] >= settled["admitted_at"]


def test_cancel_stamps_settled_at(tmp_path):
    db = _db(tmp_path)
    epoch = begin_runtime_epoch(db, instance_id="i1")
    admitted = admit_session_input(db, epoch=epoch, principal_id="p", session_id="s1",
                                   request_id="r1", payload={"text": "hi"})
    cancelled = cancel_session_input(db, epoch=epoch, admission_id=admitted["admission_id"])
    assert cancelled["status"] == "terminal" and cancelled["outcome"] == "cancelled"
    assert cancelled["settled_at"] is not None


def test_boot_unknown_fence_is_not_a_settlement(tmp_path):
    """A lost claim fences to 'unknown'; the stamp appears only when a human/update path
    finally settles it — otherwise 'settled' would lie about a turn nobody resolved."""
    db = _db(tmp_path)
    epoch = begin_runtime_epoch(db, instance_id="i1")
    admit_session_input(db, epoch=epoch, principal_id="p", session_id="s1",
                        request_id="r1", payload={"text": "hi"})
    claim_session_input(db, epoch=epoch, session_id="s1")
    # A new epoch sweeps the previous epoch's started claims to 'unknown'.
    from hermes_state_runtime import get_session_admission
    _sweep_stale_claims(db)
    row = get_session_admission(db, admission_id=_only_admission(db))
    assert row["status"] == "unknown"
    assert row["settled_at"] is None
    assert row["admitted_at"] is not None


def _sweep_stale_claims(db):
    from hermes_state_runtime import recover_session_inputs
    recover_session_inputs(db, epoch=begin_runtime_epoch(db, instance_id="i2"))


def _only_admission(db):
    with db._read_ctx() as conn:
        return conn.execute("SELECT admission_id FROM session_admissions LIMIT 1").fetchone()[0]
