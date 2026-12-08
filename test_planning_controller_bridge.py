#!/usr/bin/env python3
"""
test_planning_controller_bridge — тесты моста PlanningGraph ↔ controller.

Проверяет:
1. Синхронизация задач из state.db
2. Синхронизация contract revisions
3. Синхронизация artifact revisions
4. Semantic search через LanceDB
5. Получение зависимостей задач
"""

import sys
import sqlite3
import tempfile
from pathlib import Path

# Добавить проект в path
sys.path.insert(0, str(Path(__file__).parent))

from gateway.planning_controller_bridge import PlanningControllerBridge


def create_test_state_db(db_path: str):
    """Создать тестовую state.db с controller данными."""
    conn = sqlite3.connect(db_path)
    
    # Создать таблицы
    conn.executescript("""
        CREATE TABLE ctl_task (
            task_id TEXT PRIMARY KEY,
            owner TEXT,
            project_id TEXT,
            workdir TEXT,
            goal TEXT,
            state TEXT,
            contract_version INTEGER,
            kanban_ref TEXT,
            created_at REAL,
            updated_at REAL
        );
        
        CREATE TABLE ctl_contract_revision (
            task_id TEXT,
            version INTEGER,
            change_class TEXT,
            fields TEXT,
            supersedes INTEGER,
            agreed_at REAL
        );
        
        CREATE TABLE ctl_artifact_revision (
            artifact_rev_id TEXT PRIMARY KEY,
            task_id TEXT,
            run_id TEXT,
            kind TEXT,
            payload TEXT,
            created_at REAL
        );
    """)
    
    # Добавить тестовые данные
    conn.execute("""
        INSERT INTO ctl_task VALUES (
            'task-001', 'agent', 'proj-1', '/tmp/work',
            'Test task 1', 'ready', 1, 'kanban-1',
            1234567890.0, 1234567891.0
        )
    """)
    
    conn.execute("""
        INSERT INTO ctl_task VALUES (
            'task-002', 'agent', 'proj-1', '/tmp/work2',
            'Test task 2', 'draft', 1, 'kanban-1',
            1234567892.0, 1234567893.0
        )
    """)
    
    # Contract revisions
    conn.execute("""
        INSERT INTO ctl_contract_revision VALUES (
            'task-001', 1, 'MATERIAL',
            '{"goal": "Test task 1", "acceptance": "All tests pass"}',
            NULL, 1234567890.5
        )
    """)
    
    conn.execute("""
        INSERT INTO ctl_contract_revision VALUES (
            'task-002', 1, 'MATERIAL',
            '{"goal": "Test task 2", "acceptance": "Code reviewed"}',
            NULL, 1234567892.5
        )
    """)
    
    # Artifact revisions
    conn.execute("""
        INSERT INTO ctl_artifact_revision VALUES (
            'art-001', 'task-001', 'run-001', 'document',
            '{"type": "report", "content": "Test report"}',
            1234567890.6
        )
    """)
    
    conn.commit()
    conn.close()


def test_bridge():
    """Тест моста."""
    print("=" * 70)
    print("PlanningControllerBridge Test Suite")
    print("=" * 70)
    
    with tempfile.TemporaryDirectory() as tmpdir:
        state_db = f"{tmpdir}/state.db"
        ladybug_db = f"{tmpdir}/planning_graph.lbug"
        lancedb_path = f"{tmpdir}/planning_lancedb"
        
        # 1. Создать тестовую state.db
        print("\n1. Creating test state.db...")
        create_test_state_db(state_db)
        print(f"   ✅ Test state.db created: {state_db}")
        
        # 2. Инициализировать мост
        print("\n2. Initializing bridge...")
        bridge = PlanningControllerBridge(
            state_db_path=state_db,
            ladybug_path=ladybug_db,
            lancedb_path=lancedb_path
        )
        print("   ✅ Bridge initialized")
        
        # 3. Синхронизировать все задачи
        print("\n3. Syncing all tasks...")
        stats = bridge.sync_all_tasks()
        print(f"   ✅ Synced: {stats}")
        assert stats['total'] == 2
        assert stats['synced'] == 2
        assert stats['failed'] == 0
        
        # 4. Проверить статистику графа
        print("\n4. Checking graph stats...")
        graph_stats = bridge.get_stats()
        print(f"   Graph stats: {graph_stats}")
        assert graph_stats['graph']['tasks'] == 2
        assert graph_stats['graph']['decisions'] == 2
        assert graph_stats['graph']['artifacts'] == 1
        
        # 5. Проверить зависимости
        print("\n5. Checking task dependencies...")
        deps = bridge.get_task_dependencies('task-001')
        print(f"   Dependencies for task-001: {deps}")
        # В тестовых данных нет зависимостей
        assert len(deps) == 0
        
        # 6. Semantic search
        print("\n6. Testing semantic search...")
        results = bridge.search_similar_planning(
            query="test task",
            limit=3
        )
        print(f"   Search results: {len(results)} items")
        assert len(results) > 0
        
        # 7. Синхронизация одной задачи
        print("\n7. Testing single task sync...")
        success = bridge.sync_task('task-001')
        print(f"   Sync task-001: {success}")
        assert success is True
        
        print("\n" + "=" * 70)
        print("✅ ALL TESTS PASSED!")
        print("=" * 70)


def test_sync_creates_blocked_by_edges():
    """Task A1: Verify that fields.dependencies from the latest contract revision
    are synced as BLOCKED_BY edges in the planning graph."""
    import json as _json

    print("\n--- test_sync_creates_blocked_by_edges ---")

    with tempfile.TemporaryDirectory() as tmpdir:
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

        # task-A depends on task-B and task-C; task-B has no deps
        conn.execute(
            "INSERT INTO ctl_task VALUES "
            "('task-A', 'agent', 'p', '/w', 'goal A', 'ready', 2, NULL, 1.0, 2.0)"
        )
        conn.execute(
            "INSERT INTO ctl_task VALUES "
            "('task-B', 'agent', 'p', '/w', 'goal B', 'ready', 1, NULL, 1.0, 2.0)"
        )
        conn.execute(
            "INSERT INTO ctl_task VALUES "
            "('task-C', 'agent', 'p', '/w', 'goal C', 'completed', 1, NULL, 1.0, 2.0)"
        )

        # v1 for task-A: no deps (simulates earlier revision)
        conn.execute(
            "INSERT INTO ctl_contract_revision VALUES "
            "('task-A', 1, 'MINOR', '{}', NULL, 1.0)"
        )
        # v2 for task-A: latest revision carries dependencies
        deps_json = _json.dumps({"dependencies": ["task-B", "task-C"]})
        conn.execute(
            "INSERT INTO ctl_contract_revision VALUES "
            "('task-A', 2, 'MATERIAL', ?, NULL, 2.0)",
            (deps_json,),
        )
        # v1 for task-B: no deps
        conn.execute(
            "INSERT INTO ctl_contract_revision VALUES "
            "('task-B', 1, 'MATERIAL', '{}', NULL, 1.0)"
        )
        conn.commit()
        conn.close()

        bridge = PlanningControllerBridge(
            state_db_path=state_db,
            ladybug_path=ladybug_db,
            lancedb_path=lancedb_path,
        )

        # Sync all tasks
        stats = bridge.sync_all_tasks()
        assert stats["synced"] == 3, f"Expected 3 synced, got {stats}"

        # Verify BLOCKED_BY edges for task-A
        deps_a = bridge.get_task_dependencies("task-A")
        assert sorted(deps_a) == ["task-B", "task-C"], (
            f"Expected ['task-B', 'task-C'], got {deps_a}"
        )
        print(f"  task-A deps: {deps_a}")

        # Verify no deps for task-B
        deps_b = bridge.get_task_dependencies("task-B")
        assert deps_b == [], f"Expected [], got {deps_b}"
        print(f"  task-B deps: {deps_b}")

        # Verify graph stats reflect the edges
        graph_stats = bridge.get_stats()["graph"]
        assert graph_stats["blocked_by_rels"] == 2, (
            f"Expected 2 BLOCKED_BY rels, got {graph_stats}"
        )
        print(f"  blocked_by_rels: {graph_stats['blocked_by_rels']}")

        bridge.graph.close()

    print("  ✅ test_sync_creates_blocked_by_edges PASSED")


if __name__ == "__main__":
    test_bridge()
    test_sync_creates_blocked_by_edges()