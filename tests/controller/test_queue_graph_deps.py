"""Test Task A2: queue.eligible() graph-first deps with SQL fallback.

Verifies:
1. When bridge is set, eligible() reads deps from graph (BLOCKED_BY edges)
2. When bridge raises, eligible() falls back to flat SQL
3. When bridge returns empty deps, eligible() falls back to flat SQL
4. When bridge is not set, eligible() uses flat SQL only
5. Graph deps override flat SQL when available
"""
import json
import pytest
from unittest.mock import Mock

from controller import model, queue as Q


@pytest.fixture()
def env(tmp_path):
    """Setup test environment with state.db and workdir."""
    c = model.connect(tmp_path / "c.db")
    wd = tmp_path / "work"
    wd.mkdir()
    yield c, str(wd)
    Q.set_bridge(None)  # cleanup: always reset bridge after test
    c.close()


@pytest.fixture()
def mock_bridge():
    """Create a mock PlanningControllerBridge with get_task_dependencies."""
    bridge = Mock()
    bridge.get_task_dependencies = Mock(return_value=[])
    return bridge


def _create_task_with_deps(conn, task_id, workdir, deps, state="ready"):
    """Helper: create a task with dependencies in its contract."""
    conn.execute(
        "INSERT INTO ctl_task VALUES (?,?,?,?,?,?,?,?,?,?)",
        (task_id, "agent", "proj", str(workdir), f"goal {task_id}",
         state, 1, None, 1.0, 2.0)
    )
    fields = json.dumps({"dependencies": deps, "priority": 0})
    conn.execute(
        "INSERT INTO ctl_contract_revision (task_id,version,change_class,fields,supersedes,agreed_at)"
        " VALUES (?,?,?,?,?,?)",
        (task_id, 1, "MATERIAL", fields, None, 1.0)
    )
    conn.commit()


def test_eligible_uses_graph_deps_when_bridge_set(env, mock_bridge):
    """When bridge is set, eligible() reads deps from graph, not flat SQL."""
    c, wd = env

    # Create task-A that depends on task-B (in flat SQL)
    _create_task_with_deps(c, "task-A", wd, ["task-B"])
    _create_task_with_deps(c, "task-B", wd, [], state="completed")

    # Set bridge to return NO deps for task-A (graph says no deps)
    mock_bridge.get_task_dependencies.return_value = []
    Q.set_bridge(mock_bridge)

    # eligible should include task-A (graph says no deps)
    result = Q.eligible(c, wd)
    assert len(result) == 1
    assert result[0]["task_id"] == "task-A"

    # Verify bridge was called
    mock_bridge.get_task_dependencies.assert_called_once_with("task-A")


def test_eligible_falls_back_to_sql_when_bridge_raises(env, mock_bridge):
    """When bridge raises, eligible() falls back to flat SQL deps."""
    c, wd = env

    # Create task-A that depends on task-B (in flat SQL)
    _create_task_with_deps(c, "task-A", wd, ["task-B"])
    # task-B is NOT completed, so task-A should be blocked

    # Set bridge to raise an exception
    mock_bridge.get_task_dependencies.side_effect = RuntimeError("LadybugDB error")
    Q.set_bridge(mock_bridge)

    # eligible should fall back to SQL, find deps, and block task-A
    result = Q.eligible(c, wd)
    assert len(result) == 0  # task-A is blocked by task-B

    # Verify bridge was called (and raised)
    mock_bridge.get_task_dependencies.assert_called_once_with("task-A")


def test_eligible_falls_back_to_sql_when_bridge_returns_empty(env, mock_bridge):
    """When bridge returns empty deps, eligible() falls back to flat SQL."""
    c, wd = env

    # Create task-A that depends on task-B (in flat SQL)
    _create_task_with_deps(c, "task-A", wd, ["task-B"])
    # task-B is NOT completed, so task-A should be blocked

    # Set bridge to return empty list (task not in graph yet)
    mock_bridge.get_task_dependencies.return_value = []
    Q.set_bridge(mock_bridge)

    # eligible should fall back to SQL, find deps, and block task-A
    result = Q.eligible(c, wd)
    assert len(result) == 0  # task-A is blocked by task-B

    # Verify bridge was called
    mock_bridge.get_task_dependencies.assert_called_once_with("task-A")


def test_eligible_uses_sql_only_when_bridge_not_set(env):
    """When bridge is not set, eligible() uses flat SQL only (backward compat)."""
    c, wd = env

    # Create task-A that depends on task-B (in flat SQL)
    _create_task_with_deps(c, "task-A", wd, ["task-B"])
    # task-B is NOT completed, so task-A should be blocked

    # Ensure bridge is NOT set
    Q.set_bridge(None)

    # eligible should use SQL, find deps, and block task-A
    result = Q.eligible(c, wd)
    assert len(result) == 0  # task-A is blocked by task-B


def test_graph_deps_override_flat_sql_when_not_empty(env, mock_bridge):
    """When graph returns non-empty deps, they override flat SQL."""
    c, wd = env

    # Create task-A that depends on task-B in flat SQL
    _create_task_with_deps(c, "task-A", wd, ["task-B"])
    # task-B is NOT completed

    # Set bridge to return deps on task-C (which IS completed)
    _create_task_with_deps(c, "task-C", wd, [], state="completed")
    mock_bridge.get_task_dependencies.return_value = ["task-C"]
    Q.set_bridge(mock_bridge)

    # eligible should use graph deps (task-C is done), so task-A is eligible
    result = Q.eligible(c, wd)
    assert len(result) == 1
    assert result[0]["task_id"] == "task-A"

    # Verify bridge was called
    mock_bridge.get_task_dependencies.assert_called_once_with("task-A")


def test_multiple_tasks_mixed_graph_and_sql(env, mock_bridge):
    """Test mixed scenario: some tasks use graph deps, others fall back to SQL."""
    c, wd = env

    # task-A: flat SQL deps on task-B (NOT completed)
    _create_task_with_deps(c, "task-A", wd, ["task-B"])
    # task-B: no deps, NOT completed (ready state)
    _create_task_with_deps(c, "task-B", wd, [], state="ready")
    # task-C: flat SQL deps on task-D (completed)
    _create_task_with_deps(c, "task-C", wd, ["task-D"])
    # task-D: no deps, completed
    _create_task_with_deps(c, "task-D", wd, [], state="completed")

    # Bridge: task-A has NO graph deps (so fall back to SQL → blocked by task-B)
    # Bridge: task-C has graph deps on task-D (completed) → eligible
    def mock_deps(task_id):
        if task_id == "task-A":
            return []  # empty → fall back to SQL → blocked by task-B (not done)
        elif task_id == "task-C":
            return ["task-D"]  # graph deps → task-D is done → eligible
        return []

    mock_bridge.get_task_dependencies.side_effect = mock_deps
    Q.set_bridge(mock_bridge)

    result = Q.eligible(c, wd)
    # task-B (no deps) and task-C (deps satisfied) should be eligible
    # task-A should be blocked by task-B (not completed)
    # task-D is not in ready/running state so not in the query
    assert len(result) == 2
    task_ids = {t["task_id"] for t in result}
    assert task_ids == {"task-B", "task-C"}

    # Verify bridge was called for tasks in ready/running state
    calls = mock_bridge.get_task_dependencies.call_args_list
    task_ids_called = [call[0][0] for call in calls]
    assert "task-A" in task_ids_called
    assert "task-B" in task_ids_called
    assert "task-C" in task_ids_called


def test_bridge_getter_setter():
    """Test the bridge injection API."""
    mock_bridge = Mock()

    # Initially no bridge
    assert Q.get_bridge() is None

    # Set bridge
    Q.set_bridge(mock_bridge)
    assert Q.get_bridge() is mock_bridge

    # Clear bridge
    Q.set_bridge(None)
    assert Q.get_bridge() is None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])