"""Regression tests for ``gateway.dialogue_chain``.

Hermetic: every test builds a tiny in-memory ``state.db`` so the suite never
touches the real 7.7GB store (and stays clear of the live-state.db guard in
``tests/conftest.py``). The scenarios pin the two properties the owner cares
about for the dialogue-chain / remap mechanism:

* **schema resilience** — a missing or renamed column degrades to a documented
  fallback instead of crashing (an agent update may reshape ``state.db``);
* **canonical chain** — the prev-pointer chain is built over canonical
  (``active = 1``) rows, de-duplicated by ``message_uid``.
"""

from __future__ import annotations

import sqlite3

import pytest

from gateway.dialogue_chain import (
    build_prev_map,
    compute_dialogue_chain,
    remap_node_key,
    resolve_columns,
)


def _db(cols: list[str], rows: list[tuple]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(f"CREATE TABLE messages ({', '.join(cols)})")
    ph = ",".join("?" * len(cols))
    conn.executemany(
        f"INSERT INTO messages ({', '.join(cols)}) VALUES ({ph})", rows
    )
    conn.commit()
    return conn


FULL = ["id", "session_id", "message_uid", "active", "display_order",
        "timestamp", "role", "content"]


def test_canonical_chain_active_filter_and_version_exclusion():
    conn = _db(FULL, [
        (1, "S", "a1", 1, 1, 100.0, "user", "A"),
        (2, "S", "b1", 1, 2, 101.0, "assistant", "B"),
        (3, "S", "c1", 1, 3, 102.0, "user", "C"),
        (4, "S", "a1", 0, 1, 100.0, "user", "A-old"),  # compacted version
    ])
    recs = compute_dialogue_chain(conn)
    assert [r["message_uid"] for r in recs] == ["a1", "b1", "c1"]
    assert recs[0]["prev_message_uid"] is None
    assert recs[1]["prev_message_uid"] == "a1"
    assert recs[2]["prev_message_uid"] == "b1"


def test_duplicate_active_rows_are_deduped():
    conn = _db(
        ["id", "session_id", "message_uid", "active", "display_order",
         "timestamp", "role"],
        [(1, "S", "a1", 1, 1, 100.0, "user"),
         (5, "S", "a1", 1, 1, 100.0, "user")],
    )
    assert len(compute_dialogue_chain(conn)) == 1


def test_missing_message_uid_derives_stable_key():
    conn = _db(
        ["id", "session_id", "active", "display_order", "timestamp", "role"],
        [(1, "S", 1, 1, 100.0, "user"),
         (2, "S", 1, 2, 101.0, "assistant")],
    )
    recs = compute_dialogue_chain(conn)
    assert len(recs) == 2
    assert all(r["message_uid"].startswith("derived_") for r in recs)
    assert recs[1]["prev_message_uid"] == recs[0]["message_uid"]
    # derived keys are deterministic across calls
    again = compute_dialogue_chain(conn)
    assert [r["message_uid"] for r in again] == [r["message_uid"] for r in recs]


def test_missing_active_column_is_ignored_not_fatal():
    conn = _db(
        ["id", "session_id", "message_uid", "display_order", "timestamp",
         "role"],
        [(1, "S", "a1", 1, 100.0, "user"),
         (2, "S", "b1", 2, 101.0, "assistant"),
         (3, "S", "a1", 1, 100.0, "user")],
    )
    # active_only defaults True, but the schema has no active column
    assert [r["message_uid"] for r in compute_dialogue_chain(conn)] == ["a1", "b1"]


def test_missing_display_order_falls_back_to_timestamp():
    conn = _db(
        ["id", "session_id", "message_uid", "active", "timestamp", "role"],
        [(1, "S", "b1", 1, 200.0, "assistant"),
         (2, "S", "a1", 1, 100.0, "user")],
    )
    recs = compute_dialogue_chain(conn)
    assert [r["message_uid"] for r in recs] == ["a1", "b1"]
    assert recs[1]["prev_message_uid"] == "a1"


def test_build_prev_map():
    conn = _db(
        ["id", "session_id", "message_uid", "active", "display_order",
         "timestamp", "role"],
        [(1, "S", "a1", 1, 1, 100.0, "user"),
         (2, "S", "b1", 1, 2, 101.0, "assistant")],
    )
    assert build_prev_map(compute_dialogue_chain(conn)) == {"a1": None, "b1": "a1"}


def test_remap_node_key_maps_legacy_and_passes_unknown_through():
    mapping = {"6d73d6bb43004b83": "canonical_uid"}
    assert remap_node_key("msg_6d73d6bb43004b83", mapping) == "canonical_uid"
    assert remap_node_key("6d73d6bb43004b83", mapping) == "canonical_uid"
    # unknown keys are never silently dropped
    assert remap_node_key("msg_unknown", mapping) == "msg_unknown"


def test_resolve_columns_full_schema():
    conn = _db(FULL, [])
    cols = resolve_columns(conn)
    assert cols["uid"] == "message_uid"
    assert cols["active"] == "active"
    assert cols["order"] == "display_order"
    assert cols["session"] == "session_id"


def test_missing_messages_table_raises_clear_error():
    conn = sqlite3.connect(":memory:")  # no messages table
    with pytest.raises(RuntimeError):
        compute_dialogue_chain(conn)