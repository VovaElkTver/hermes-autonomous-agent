#!/usr/bin/env python3
"""
Test suite for PlanningGraph + PlanningStore + migrate_planning.

Tests:
1. PlanningGraph schema init + idempotent re-open
2. PlanningGraph tasks/dependencies/decisions/artifacts/branches
3. PlanningStore store + vector search + filters
4. migrate_planning_from_state_db end-to-end on a synthetic state.db
"""

import sys
import os
import json
import sqlite3
import tempfile
from pathlib import Path

project_path = Path(__file__).parent
sys.path.insert(0, str(project_path))


def _make_fake_state_db(path: str) -> None:
    """Создать минимальный state.db с реальной схемой planning-таблиц."""
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE ctl_task (
            task_id TEXT, owner TEXT, project_id TEXT, workdir TEXT,
            goal TEXT, state TEXT, contract_version INTEGER,
            kanban_ref TEXT, created_at REAL, updated_at REAL
        );
        CREATE TABLE ctl_contract_revision (
            task_id TEXT, version INTEGER, change_class TEXT,
            fields TEXT, supersedes INTEGER, agreed_at REAL
        );
        CREATE TABLE ctl_artifact_revision (
            artifact_rev_id TEXT, task_id TEXT, run_id TEXT,
            kind TEXT, payload TEXT, created_at REAL
        );
        CREATE TABLE session_branches (
            branch_id TEXT, parent_session_id TEXT, child_session_id TEXT,
            base_message_uid TEXT, created_at REAL, created_by_turn TEXT,
            join_strategy TEXT, joined_at REAL, status TEXT, meta_json TEXT
        );
    """)
    # 2 tasks, one blocking the other
    conn.execute("INSERT INTO ctl_task VALUES "
                 "('t-alpha', '@owner', '', '/wd', 'goal alpha: build router', "
                 "'completed', 1, NULL, 1000.0, 1001.0)")
    conn.execute("INSERT INTO ctl_task VALUES "
                 "('t-beta', '@owner', '', '/wd', 'goal beta: label pipeline', "
                 "'blocked', 1, NULL, 1002.0, 1003.0)")
    # 2 contract revisions for t-alpha, v2 supersedes v1
    conn.execute("INSERT INTO ctl_contract_revision VALUES "
                 "('t-alpha', 1, 'INITIAL', "
                 + repr(json.dumps({"goal": "build router for metrics"})) + ", NULL, 1000.5)")
    conn.execute("INSERT INTO ctl_contract_revision VALUES "
                 "('t-alpha', 2, 'MATERIAL', "
                 + repr(json.dumps({"goal": "build router + labels", "acceptance": ["n>=50"]}))
                 + ", 1, 1005.5)")
    # 1 artifact for t-beta
    conn.execute("INSERT INTO ctl_artifact_revision VALUES "
                 "('art-x1', 't-beta', 'run-1', 'step_output', "
                 + repr(json.dumps({"items": [{"stdout_tail": "labels done"}]})) + ", 1006.0)")
    # 1 session branch
    conn.execute("INSERT INTO session_branches VALUES "
                 "('b-1', 'sess-parent', 'sess-child', 'uid-1', 1007.0, NULL, "
                 "'note', NULL, 'joined', '{}')")
    conn.commit()
    conn.close()


def test_planning_graph_schema():
    """Test PlanningGraph schema init + idempotent re-open."""
    print("1. Testing PlanningGraph schema...")

    from gateway.planning_graph import PlanningGraph, LADYBUG_AVAILABLE

    if not LADYBUG_AVAILABLE:
        print("   ⚠️  Skipping (LadybugDB not available)")
        return True

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "pg.lbug")
        g = PlanningGraph(db_path)

        # Schema created — all node/rel tables queryable
        stats = g.get_stats()
        assert stats['tasks'] == 0
        assert stats['decisions'] == 0
        assert stats['artifacts'] == 0
        assert stats['sessions'] == 0
        print(f"   ✅ Empty schema OK: {stats}")

        g.close()

        # Re-open: schema is idempotent (CREATE ... IF NOT EXISTS)
        g2 = PlanningGraph(db_path)
        stats2 = g2.get_stats()
        assert stats2 == stats
        g2.close()
        print("   ✅ Re-open idempotent")

    print("   ✅ Schema test passed")
    return True


def test_planning_graph_operations():
    """Test tasks, dependencies, decisions, artifacts, branches."""
    print("\n2. Testing PlanningGraph operations...")

    from gateway.planning_graph import PlanningGraph, LADYBUG_AVAILABLE

    if not LADYBUG_AVAILABLE:
        print("   ⚠️  Skipping (LadybugDB not available)")
        return True

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "pg_ops.lbug")
        g = PlanningGraph(db_path)

        # Tasks + BLOCKED_BY
        g.add_task("t1", "goal one", "@a", "pending", created_at=100.0)
        g.add_task("t2", "goal two", "@b", "blocked", created_at=101.0)
        g.add_dependency("t1", "t2")

        deps = g.get_task_dependencies("t1")
        assert deps == ["t2"], f"deps mismatch: {deps}"
        print("   ✅ Task + BLOCKED_BY dependency")

        # Task update via MERGE (no duplicate)
        g.add_task("t1", "goal one v2", "@a", "completed", created_at=100.0)
        t1 = g.get_task("t1")
        assert t1['state'] == 'completed'
        assert len(g.get_all_tasks()) == 2
        print("   ✅ MERGE upsert (no duplicates)")

        # Decisions + DEPENDS_ON
        g.add_decision("d1", '{"goal": "v1"}', "t1", created_at=102.0)
        g.add_decision("d2", '{"goal": "v2"}', "t1", created_at=103.0)
        g.add_decision_dependency("d2", "d1")
        decisions = g.get_task_decisions("t1")
        assert len(decisions) == 2
        assert [d['id'] for d in decisions] == ["d1", "d2"]  # ordered by created_at
        print("   ✅ Decisions + DEPENDS_ON chain")

        # Artifacts
        g.add_artifact("a1", "step_output", "output text", "t1", created_at=104.0)
        artifacts = g.get_task_artifacts("t1")
        assert len(artifacts) == 1
        assert artifacts[0]['kind'] == "step_output"
        print("   ✅ Artifacts")

        # Branches
        g.add_branch("b1", "sp", "sc", status="joined", created_at=105.0)
        stats = g.get_stats()
        assert stats['sessions'] == 2
        assert stats['branched_from_rels'] == 1
        print("   ✅ Session branches")

        g.close()

    print("   ✅ Operations test passed")
    return True


def test_planning_store():
    """Test PlanningStore store + vector search + filters."""
    print("\n3. Testing PlanningStore...")

    try:
        import lancedb
    except ImportError:
        print("   ⚠️  Skipping (lancedb not available)")
        return True

    from gateway.planning_store import PlanningStore, get_embedding, EMBED_DIM

    with tempfile.TemporaryDirectory() as tmpdir:
        store = PlanningStore(Path(tmpdir) / "planning_lance")

        # Embedding sanity (works offline via hash fallback)
        emb = get_embedding("router GEPA metrics")
        assert len(emb) == EMBED_DIM == 2048
        assert emb == get_embedding("router GEPA metrics")  # cached, deterministic
        print(f"   ✅ Embedding dim={len(emb)} (deterministic, cached)")

        # Store artifacts
        store.add_artifact("run-1", "art-1", "contract",
                           "goal: build a router for GEPA metrics", {"task_id": "run-1"})
        store.add_artifact("run-1", "art-2", "step_output",
                           "miner.py output: admit-rate 0.42", {"task_id": "run-1"})
        store.add_artifact("run-2", "art-3", "contract",
                           "goal: unrelated weather dashboard", {"task_id": "run-2"})

        assert store.count() == 3
        print("   ✅ Stored 3 artifacts")

        # Search: identical text must match exactly (cos ~1.0)
        results = store.search_similar("goal: build a router for GEPA metrics",
                                       limit=1, threshold=0.99)
        assert len(results) == 1
        assert results[0]['id'] == "planning-run-1-art-1"
        print("   ✅ Exact-match search")

        # run_id filter
        results_r2 = store.search_similar("anything", limit=5,
                                          run_id="run-2", threshold=0.0)
        assert all(r['session_id'] == "run-2" for r in results_r2)
        assert len(results_r2) == 1
        print("   ✅ run_id filter")

        # layer isolation: planning records only
        for r in results_r2:
            assert r['layer'] == 'planning'
        print("   ✅ layer='planning' isolation")

    print("   ✅ PlanningStore test passed")
    return True


def test_migration_end_to_end():
    """Test migrate_planning_from_state_db on a synthetic state.db."""
    print("\n4. Testing migration end-to-end...")

    try:
        import lancedb
    except ImportError:
        print("   ⚠️  Skipping (lancedb not available)")
        return True

    from gateway.planning_graph import PlanningGraph, LADYBUG_AVAILABLE
    from gateway.migrate_planning import migrate_planning_from_state_db

    if not LADYBUG_AVAILABLE:
        print("   ⚠️  Skipping (LadybugDB not available)")
        return True

    with tempfile.TemporaryDirectory() as tmpdir:
        state_db = os.path.join(tmpdir, "state.db")
        lbug = os.path.join(tmpdir, "planning_graph.lbug")
        lance = os.path.join(tmpdir, "planning_lancedb")

        _make_fake_state_db(state_db)

        # Dry run first: counts only
        dry = migrate_planning_from_state_db(state_db, lbug, lance, dry_run=True)
        assert dry['tasks'] == 2 and dry['decisions'] == 2
        assert dry['artifacts'] == 1 and dry['branches'] == 1
        assert not os.path.exists(lbug)
        print("   ✅ Dry-run counts correct, nothing written")

        # Real migration
        stats = migrate_planning_from_state_db(state_db, lbug, lance)
        assert stats['tasks'] == 2
        assert stats['decisions'] == 2
        assert stats['artifacts'] == 1
        assert stats['branches'] == 1
        print(f"   ✅ Migrated: {stats['tasks']} tasks, {stats['decisions']} decisions, "
              f"{stats['artifacts']} artifacts, {stats['branches']} branches")

        # Verify graph contents
        g = PlanningGraph(lbug)
        gs = g.get_stats()
        assert gs['tasks'] == 2
        assert gs['decisions'] == 2
        assert gs['artifacts'] == 1
        assert gs['sessions'] == 2
        assert gs['depends_on_rels'] == 1  # v2 supersedes v1 -> DEPENDS_ON
        assert gs['branched_from_rels'] == 1

        # Decision ids are <task_id>-v<version>
        decisions = g.get_task_decisions("t-alpha")
        assert [d['id'] for d in decisions] == ["t-alpha-v1", "t-alpha-v2"]
        g.close()
        print("   ✅ Graph contents verified (ids, supersedes chain, branches)")

        # Verify LanceDB contents
        from gateway.planning_store import PlanningStore
        store = PlanningStore(Path(lance))
        assert store.count() == 3  # 2 contracts + 1 artifact
        results = store.search_similar("build router", limit=5, threshold=0.0)
        # metadata stored as JSON string in LanceDBMemoryStore
        assert len(results) >= 1
        print(f"   ✅ LanceDB: {store.count()} records, search returns {len(results)}")

        # Re-migration is idempotent (MERGE-based): counts stay the same
        stats2 = migrate_planning_from_state_db(state_db, lbug, lance)
        assert stats2['tasks'] == 2
        g = PlanningGraph(lbug)
        assert g.get_stats()['tasks'] == 2, "Re-migration duplicated tasks!"
        g.close()
        print("   ✅ Re-migration idempotent (MERGE upserts)")

    print("   ✅ Migration test passed")
    return True


def main():
    print("=" * 70)
    print("PlanningGraph + PlanningStore + Migration Test Suite")
    print("=" * 70)

    tests = [
        test_planning_graph_schema,
        test_planning_graph_operations,
        test_planning_store,
        test_migration_end_to_end,
    ]

    passed = failed = 0
    for test in tests:
        try:
            if test():
                passed += 1
            else:
                failed += 1
        except Exception as e:
            print(f"\n❌ TEST FAILED: {e}")
            import traceback
            traceback.print_exc()
            failed += 1

    print("\n" + "=" * 70)
    if failed == 0:
        print(f"✅ ALL {passed} TESTS PASSED!")
    else:
        print(f"❌ {failed} TESTS FAILED, {passed} passed")
    print("=" * 70)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())