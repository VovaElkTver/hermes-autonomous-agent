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


def test_content_and_session_filter_bind_correctly():
    # regression: the SELECT-list placeholder (substr bound to content_limit)
    # must be fed before WHERE placeholders when both are present
    conn = _db(FULL, [
        (1, "S", "a1", 1, 1, 100.0, "user", "Hello"),
        (2, "S", "b1", 1, 2, 101.0, "assistant", "Hi"),
        (3, "T", "c1", 1, 1, 100.0, "user", "Other session"),
    ])
    recs = compute_dialogue_chain(conn, "S", include_content=True, content_limit=5)
    assert [r["message_uid"] for r in recs] == ["a1", "b1"]
    assert recs[0]["content"] == "Hello"
    assert recs[1]["content"] == "Hi"


def test_require_content_skips_empty_and_relinks():
    conn = _db(FULL, [
        (1, "S", "a1", 1, 1, 100.0, "user", "A"),
        (2, "S", "x1", 1, 2, 101.0, "user", ""),  # empty -> skipped
        (3, "S", "b1", 1, 3, 102.0, "user", "B"),
    ])
    recs = compute_dialogue_chain(conn, require_content=True)
    assert [r["message_uid"] for r in recs] == ["a1", "b1"]
    # prev links across the skipped message
    assert recs[1]["prev_message_uid"] == "a1"


def test_extra_columns_carried_and_degrade_to_none():
    cols = FULL + ["tool_name"]
    conn = _db(cols, [
        (1, "S", "a1", 1, 1, 100.0, "tool", "T", "web_search"),
        (2, "S", "b1", 1, 2, 101.0, "user", "Hi", None),
    ])
    recs = compute_dialogue_chain(conn, extra_columns=["tool_name"])
    assert recs[0]["tool_name"] == "web_search"
    assert recs[1]["tool_name"] is None
    # schema without the column: degrades to None, no crash
    conn2 = _db(FULL, [(1, "S", "a1", 1, 1, 100.0, "user", "Hi")])
    recs2 = compute_dialogue_chain(conn2, extra_columns=["tool_name"])
    assert recs2[0]["tool_name"] is None


def _ensure_networkx():
    """Use the real networkx when present; else install a minimal stub."""
    try:
        import networkx
        return
    except ImportError:
        pass
    import sys
    import types

    class _NodeView:
        def __init__(self, g):
            self._g = g

        def __call__(self, data=False):
            if data:
                return list(self._g._nodes.items())
            return list(self._g._nodes.keys())

        def __getitem__(self, key):
            return self._g._nodes[key]

        def __len__(self):
            return len(self._g._nodes)

        def __iter__(self):
            return iter(self._g._nodes)

    class _EdgeView:
        def __init__(self, g):
            self._g = g

        def __call__(self, data=False):
            if data:
                return list(self._g._edges)
            return [(u, v) for u, v, _ in self._g._edges]

        def __len__(self):
            return len(self._g._edges)

        def __iter__(self):
            return iter((u, v) for u, v, _ in self._g._edges)

    class _DiGraph:
        def __init__(self):
            self._nodes: dict = {}
            self._edges: list = []

        def add_node(self, name, **attrs):
            self._nodes.setdefault(name, {}).update(attrs)

        def add_edge(self, u, v, **attrs):
            self._edges.append((u, v, attrs))

        @property
        def nodes(self):
            return _NodeView(self)

        @property
        def edges(self):
            return _EdgeView(self)

        def __len__(self):
            return len(self._nodes)

    nx_mod = types.ModuleType("networkx")
    nx_mod.DiGraph = _DiGraph  # pyright: ignore[reportAttributeAccessIssue]
    sys.modules["networkx"] = nx_mod


def test_migrator_wiring_keys_by_message_uid_and_links_prev(tmp_path):
    import json

    _ensure_networkx()
    from gateway import migrate_history

    db_path = tmp_path / "state.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE sessions (id TEXT, source TEXT, chat_id TEXT,"
        " display_name TEXT, started_at REAL, ended_at REAL)"
    )
    conn.execute(
        "CREATE TABLE messages (id INTEGER, session_id TEXT, message_uid TEXT,"
        " active INTEGER, display_order INTEGER, timestamp REAL, role TEXT,"
        " content TEXT, tool_name TEXT)"
    )
    conn.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?)",
        ("S1", "matrix", "!room:elk", "Room", 100.0, None),
    )
    conn.executemany(
        "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (1, "S1", "a1", 1, 1, 100.0, "user", "Hello", None),
            (2, "S1", "b1", 1, 2, 101.0, "assistant", "Hi", None),
            (3, "S1", "x1", 0, 3, 102.0, "user", "compacted", None),
            (4, "S1", "e1", 1, 4, 103.0, "user", "", None),
        ],
    )
    conn.commit()
    conn.close()

    out_path = tmp_path / "graph.json"
    migrator = migrate_history.HistoryMigrator(str(db_path), str(out_path))
    stats = migrator.migrate()

    assert stats["total_messages"] == 2  # x1 (inactive) + e1 (empty) excluded
    data = json.loads(out_path.read_text(encoding="utf-8"))
    nodes = data["nodes"]
    edges = data["edges"]

    # message nodes keyed by message_uid (remap target), not row id
    assert "msg_a1" in nodes
    assert "msg_b1" in nodes
    assert "msg_1" not in nodes
    assert "msg_2" not in nodes

    # FOLLOWS edge follows the chain back-pointer
    follows = {(e["from"], e["to"]) for e in edges
               if e["data"].get("relation") == "FOLLOWS"}
    assert ("msg_a1", "msg_b1") in follows

    # node attrs carry the chain pointers
    assert nodes["msg_b1"]["prev_message_uid"] == "a1"
    assert nodes["msg_a1"]["prev_message_uid"] is None