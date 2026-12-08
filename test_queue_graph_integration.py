#!/usr/bin/env python3
"""Integration test: Task A2 end-to-end with real PlanningControllerBridge.

Verifies that queue.eligible() can use a real bridge (not just mocks) and that
the graph-first deps path works with the actual PlanningGraph implementation.
"""
import json
import sqlite3
import tempfile
from pathlib import Path
import sys

# Add project to path
sys.path.insert(0, str(Path(__file__).parent))

from controller import model, queue as Q
from gateway.planning_controller_bridge import PlanningControllerBridge


def test_integration_with_real_bridge():
    """Test queue.eligible() with a real PlanningControllerBridge."""
    print("=" * 70)
    print("Task A2 Integration Test: Real Bridge")
    print("=" * 70)

    with tempfile.TemporaryDirectory() as tmpdir:
        # Setup: create state.db with tasks
        state_db = f"{tmpdir}/state.db"
        ladybug_db = f"{tmpdir}/planning_graph.lbug"
        lancedb_path = f"{tmpdir}/planning_lancedb"

        conn = sqlite3.connect(state_db)
        conn.executescript("""
            CREATE TABLE ctl_task (
                task_id TEXT PRIMARY KEY, owner TEXT, project_id TEXT, workdir TEXT,
                goal TEXT, state TEXT, contract_version INTEGER, kanban_ref TEXT,
                created_at REAL, updated_at REAL
            );
            CREATE TABLE ctl_contract_revision (
                task_id TEXT, version INTEGER, change_class TEXT,
                fields TEXT, supersedes INTEGER, agreed_at REAL
            );
            CREATE TABLE ctl_artifact_revision (
                artifact_rev_id TEXT PRIMARY KEY, task_id TEXT, run_id TEXT,
                kind TEXT, payload TEXT, created_at REAL
            );
        """)

        workdir = f"{tmpdir}/work"
        Path(workdir).mkdir(parents=True, exist_ok=True)

        # task-A depends on task-B (in contract)
        conn.execute(
            "INSERT INTO ctl_task VALUES "
            "('task-A', 'agent', 'p', ?, 'goal A', 'ready', 1, NULL, 1.0, 2.0)",
            (workdir,)
        )
        fields = json.dumps({"dependencies": ["task-B"], "priority": 0})
        conn.execute(
            "INSERT INTO ctl_contract_revision VALUES "
            "('task-A', 1, 'MATERIAL', ?, NULL, 1.0)",
            (fields,)
        )

        # task-B has no deps, is completed
        conn.execute(
            "INSERT INTO ctl_task VALUES "
            "('task-B', 'agent', 'p', ?, 'goal B', 'completed', 1, NULL, 1.0, 2.0)",
            (workdir,)
        )
        conn.execute(
            "INSERT INTO ctl_contract_revision VALUES "
            "('task-B', 1, 'MATERIAL', '{}', NULL, 1.0)"
        )

        # task-C depends on task-D (in contract), but task-D doesn't exist
        # so both graph and SQL will block task-C
        conn.execute(
            "INSERT INTO ctl_task VALUES "
            "('task-C', 'agent', 'p', ?, 'goal C', 'ready', 1, NULL, 1.0, 2.0)",
            (workdir,)
        )
        fields = json.dumps({"dependencies": ["task-D"], "priority": 0})
        conn.execute(
            "INSERT INTO ctl_contract_revision VALUES "
            "('task-C', 1, 'MATERIAL', ?, NULL, 1.0)",
            (fields,)
        )

        conn.commit()
        conn.close()

        # Initialize bridge and sync tasks
        print("\n1. Initializing bridge and syncing tasks...")
        bridge = PlanningControllerBridge(
            state_db_path=state_db,
            ladybug_path=ladybug_db,
            lancedb_path=lancedb_path,
        )

        stats = bridge.sync_all_tasks()
        print(f"   Synced: {stats}")
        assert stats["synced"] == 3

        # Verify graph has BLOCKED_BY edges
        print("\n2. Verifying graph deps...")
        deps_a = bridge.get_task_dependencies("task-A")
        print(f"   task-A deps: {deps_a}")
        assert sorted(deps_a) == ["task-B"]

        deps_c = bridge.get_task_dependencies("task-C")
        print(f"   task-C deps: {deps_c}")
        # task-C has dep on task-D (which doesn't exist but the edge is still created)
        assert deps_c == ["task-D"]

        # Test queue.eligible() with bridge injected
        print("\n3. Testing queue.eligible() with bridge...")
        Q.set_bridge(bridge)

        # Open state.db with controller.model (which uses the schema)
        c = sqlite3.connect(state_db)
        c.row_factory = sqlite3.Row

        result = Q.eligible(c, workdir)
        print(f"   Eligible tasks: {[t['task_id'] for t in result]}")

        # task-A should be eligible (graph deps: task-B is completed)
        # task-C should be blocked (graph deps: task-D doesn't exist → not completed)
        task_ids = {t["task_id"] for t in result}
        assert "task-A" in task_ids
        assert "task-C" not in task_ids

        print("\n4. Testing without bridge (fallback to SQL)...")
        Q.set_bridge(None)

        result_no_bridge = Q.eligible(c, workdir)
        print(f"   Eligible tasks: {[t['task_id'] for t in result_no_bridge]}")

        # Without bridge: task-A eligible (SQL deps: task-B is completed)
        # task-C blocked (SQL deps: task-D doesn't exist)
        task_ids_no_bridge = {t["task_id"] for t in result_no_bridge}
        assert "task-A" in task_ids_no_bridge
        assert "task-C" not in task_ids_no_bridge

        c.close()
        bridge.graph.close()

        print("\n" + "=" * 70)
        print("✅ Integration test PASSED")
        print("=" * 70)


if __name__ == "__main__":
    test_integration_with_real_bridge()