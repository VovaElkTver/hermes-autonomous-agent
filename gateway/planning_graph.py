"""
PlanningGraph — граф планирования на LadybugDB.

Структура planning данных (task graph):
- Task nodes: id, goal, owner, state, created_at
- Decision nodes: id, text, task_id, created_at (contract revisions)
- Artifact nodes: id, kind, text, task_id, created_at (step outputs etc.)
- Session nodes: id, parent_session_id, status, created_at (branch topology)
- BLOCKED_BY rel: Task -> Task (зависимости задач)
- DEPENDS_ON rel: Decision -> Decision (цепочки решений)
- BELONGS_TO rel: Decision -> Task, Artifact -> Task
- BRANCHED_FROM rel: Session -> Session (топология веток сессий)

LadybugDB — чистый граф без embeddings (vector extensions не работают).
Semantic search по planning artifacts — в LanceDB-слое (gateway/planning_store.py).

Слои разделения (layer separation):
- LadybugDB: структура и связи (кто от кого зависит, что к какой задаче относится)
- LanceDB:   семантика (поиск похожих contract/artifact текстов)
"""

import os
import time
import logging
from typing import Optional, Any

logger = logging.getLogger(__name__)

try:
    import ladybug as lb
    LADYBUG_AVAILABLE = True
except ImportError:
    LADYBUG_AVAILABLE = False
    lb = None


def ladybug_available(retry: bool = True) -> bool:
    """Re-checkable ladybug availability.

    A boot-time transient import failure must not latch 'unavailable' for the
    process life (same pattern as ladybug_graph_db.ladybug_available): the
    planning write-path self-heals on a later call once the import works.
    """
    global LADYBUG_AVAILABLE, lb
    if LADYBUG_AVAILABLE:
        return True
    if not retry:
        return False
    try:
        import ladybug as _lb
        lb = _lb
        LADYBUG_AVAILABLE = True
        return True
    except Exception:
        return False


class PlanningGraph:
    """
    Граф планирования в LadybugDB.

    Хранит структуру: Task/Decision/Artifact/Session nodes +
    BLOCKED_BY/DEPENDS_ON/BELONGS_TO/BRANCHED_FROM relationships.
    """

    def __init__(self, db_path: str):
        """
        Инициализация planning-графа.

        Args:
            db_path: Путь к .lbug файлу
        """
        if not ladybug_available():
            raise ImportError("ladybug not installed. Install: pip install ladybug>=0.23.1")

        self.db_path = db_path
        parent_dir = os.path.dirname(db_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)

        self.db = lb.Database(db_path)
        self.conn = lb.Connection(self.db)

        self._init_schema()
        logger.info(f"✅ PlanningGraph initialized: {db_path}")

    def _init_schema(self):
        """Инициализация схемы planning-графа."""
        # Task nodes
        self.conn.execute("""
            CREATE NODE TABLE IF NOT EXISTS Task(
                id STRING PRIMARY KEY,
                goal STRING,
                owner STRING,
                state STRING,
                created_at DOUBLE
            )
        """)

        # Decision nodes (contract revisions)
        self.conn.execute("""
            CREATE NODE TABLE IF NOT EXISTS Decision(
                id STRING PRIMARY KEY,
                text STRING,
                task_id STRING,
                created_at DOUBLE
            )
        """)

        # Artifact nodes (step outputs, documents etc.)
        self.conn.execute("""
            CREATE NODE TABLE IF NOT EXISTS Artifact(
                id STRING PRIMARY KEY,
                kind STRING,
                text STRING,
                task_id STRING,
                created_at DOUBLE
            )
        """)

        # Session nodes (branch topology)
        self.conn.execute("""
            CREATE NODE TABLE IF NOT EXISTS Session(
                id STRING PRIMARY KEY,
                parent_session_id STRING,
                status STRING,
                created_at DOUBLE
            )
        """)

        # Relationships
        self.conn.execute("""
            CREATE REL TABLE IF NOT EXISTS BLOCKED_BY(
                FROM Task TO Task
            )
        """)

        self.conn.execute("""
            CREATE REL TABLE IF NOT EXISTS DEPENDS_ON(
                FROM Decision TO Decision
            )
        """)

        self.conn.execute("""
            CREATE REL TABLE IF NOT EXISTS BELONGS_TO(
                FROM Decision TO Task
            )
        """)

        self.conn.execute("""
            CREATE REL TABLE IF NOT EXISTS PRODUCED_BY(
                FROM Artifact TO Task
            )
        """)

        self.conn.execute("""
            CREATE REL TABLE IF NOT EXISTS BRANCHED_FROM(
                FROM Session TO Session
            )
        """)

    # --- Tasks ------------------------------------------------------------

    def add_task(self, task_id: str, goal: str, owner: str,
                 state: str = 'pending', created_at: Optional[float] = None) -> str:
        """Добавить (или обновить) Task node."""
        self.conn.execute(
            "MERGE (t:Task {id: $id}) "
            "SET t.goal = $goal, t.owner = $owner, t.state = $state, "
            "t.created_at = $created_at",
            {
                "id": task_id,
                "goal": goal,
                "owner": owner,
                "state": state,
                "created_at": float(created_at if created_at is not None else time.time()),
            }
        )
        logger.debug(f"Task added: {task_id}")
        return task_id

    def update_task_state(self, task_id: str, state: str) -> None:
        """Обновить состояние задачи."""
        self.conn.execute(
            "MATCH (t:Task {id: $id}) SET t.state = $state",
            {"id": task_id, "state": state}
        )

    def add_dependency(self, task_id: str, blocked_by: str) -> None:
        """Добавить зависимость: task блокируется blocked_by."""
        self.conn.execute(
            "MERGE (t1:Task {id: $task_id}) "
            "MERGE (t2:Task {id: $blocked_by}) "
            "MERGE (t1)-[:BLOCKED_BY]->(t2)",
            {"task_id": task_id, "blocked_by": blocked_by}
        )
        logger.debug(f"Dependency added: {task_id} BLOCKED_BY {blocked_by}")

    def detect_cycle(self, task_id: str) -> list[str] | None:
        """DFS-based cycle detection on BLOCKED_BY edges reachable from *task_id*.

        Returns the cycle as a list of task_ids (e.g. ["A", "B", "A"]) if a
        cycle is found, or ``None`` if the subgraph is acyclic.

        Called by :meth:`would_create_cycle` at enqueue time.
        """
        # Build adjacency: task -> [tasks it BLOCKED_BY (depends on)]
        # Use a stack-based iterative DFS with three-colour marking
        # (WHITE=unvisited, GREY=in current path, BLACK=fully explored).
        WHITE, GREY, BLACK = 0, 1, 2
        colour: dict[str, int] = {}
        parent: dict[str, str | None] = {}

        def _neighbours(tid: str) -> list[str]:
            """Direct BLOCKED_BY successors (tasks this task depends on)."""
            result = self.conn.execute(
                "MATCH (t:Task {id: $tid})-[:BLOCKED_BY]->(dep:Task) "
                "RETURN dep.id",
                {"tid": tid},
            )
            return [row[0] for row in result]

        stack: list[tuple[str, list[str], int]] = [(task_id, _neighbours(task_id), 0)]
        colour[task_id] = GREY

        while stack:
            node, neighbours, idx = stack[-1]
            if idx < len(neighbours):
                stack[-1] = (node, neighbours, idx + 1)
                nb = neighbours[idx]
                nb_colour = colour.get(nb, WHITE)
                if nb_colour == GREY:
                    # Back-edge → cycle found. Reconstruct the cycle path.
                    # The cycle is: nb → ... → current_node → nb
                    # Collect nodes from the stack from nb down to current.
                    cycle = []
                    found = False
                    for s_node, _, _ in reversed(stack):
                        cycle.append(s_node)
                        if s_node == nb:
                            found = True
                            break
                    if found:
                        cycle.reverse()
                        cycle.append(nb)  # close the cycle
                        return cycle
                    # Fallback: if reconstruction failed, return simple cycle
                    return [nb, nb]
                if nb_colour == WHITE:
                    colour[nb] = GREY
                    parent[nb] = node
                    stack.append((nb, _neighbours(nb), 0))
            else:
                colour[node] = BLACK
                stack.pop()

        return None

    def would_create_cycle(self, task_id: str, new_deps: list[str]) -> list[str] | None:
        """Check whether adding BLOCKED_BY edges from *task_id* to each id in
        *new_deps* would create a cycle in the dependency graph.

        Returns the cycle path (list of task_ids) if a cycle would be created,
        or ``None`` if safe.

        For each proposed dependency D, we check whether D can already reach
        task_id via existing BLOCKED_BY edges — if so, adding task_id → D
        closes a cycle.
        """
        if task_id in new_deps:
            # Direct self-dependency
            return [task_id, task_id]

        for dep in new_deps:
            # Simulate the edge task_id → dep, then check if dep → … → task_id
            # already exists.  We do a BFS from *dep* following BLOCKED_BY
            # edges; if we reach *task_id*, the proposed edge creates a cycle.
            visited: set[str] = set()
            queue: list[str] = [dep]
            # Track predecessors for cycle reconstruction (None = start node)
            predecessor: dict[str, str | None] = {dep: None}
            found = False
            while queue:
                current = queue.pop(0)
                if current == task_id:
                    found = True
                    break
                if current in visited:
                    continue
                visited.add(current)
                deps = self.get_task_dependencies(current)
                for d in deps:
                    if d not in visited and d not in predecessor:
                        predecessor[d] = current
                        queue.append(d)

            if found:
                # Reconstruct cycle: task_id → dep → … → task_id
                # Walk backwards from task_id through predecessors to dep
                cycle = [task_id]
                node = dep
                while node is not None and node != task_id:
                    cycle.append(node)
                    node = predecessor.get(node)
                    # Guard against infinite loop on malformed data
                    if len(cycle) > 1000:
                        break
                cycle.append(task_id)  # Close the cycle
                return cycle

        return None

    def get_task_dependencies(self, task_id: str) -> list[str]:
        """Получить прямые зависимости задачи (кого блокирует)."""
        result = self.conn.execute(
            "MATCH (t:Task {id: $task_id})-[:BLOCKED_BY]->(dep:Task) "
            "RETURN dep.id AS id",
            {"task_id": task_id}
        )
        return [row[0] for row in result]

    def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        """Получить Task node по id."""
        result = self.conn.execute(
            "MATCH (t:Task {id: $id}) "
            "RETURN t.id AS id, t.goal AS goal, t.owner AS owner, "
            "t.state AS state, t.created_at AS created_at",
            {"id": task_id}
        )
        rows = list(result)
        if not rows:
            return None
        row = rows[0]
        return {
            'id': row[0], 'goal': row[1], 'owner': row[2],
            'state': row[3], 'created_at': row[4],
        }

    def get_all_tasks(self) -> list[dict[str, Any]]:
        """Получить все задачи."""
        result = self.conn.execute(
            "MATCH (t:Task) RETURN t.id AS id, t.goal AS goal, t.owner AS owner, "
            "t.state AS state, t.created_at AS created_at ORDER BY t.created_at"
        )
        return [
            {'id': r[0], 'goal': r[1], 'owner': r[2], 'state': r[3], 'created_at': r[4]}
            for r in result
        ]

    # --- Decisions ----------------------------------------------------------

    def add_decision(self, decision_id: str, text: str, task_id: str,
                     created_at: Optional[float] = None,
                     link_to_task: bool = True) -> str:
        """
        Добавить Decision node (contract revision).

        Args:
            link_to_task: создать ли связь Decision-[:BELONGS_TO]->Task
        """
        self.conn.execute(
            "MERGE (d:Decision {id: $id}) "
            "SET d.text = $text, d.task_id = $task_id, d.created_at = $created_at",
            {
                "id": decision_id,
                "text": text,
                "task_id": task_id,
                "created_at": float(created_at if created_at is not None else time.time()),
            }
        )
        if link_to_task:
            self.conn.execute(
                "MATCH (d:Decision {id: $id}) "
                "MATCH (t:Task {id: $task_id}) "
                "MERGE (d)-[:BELONGS_TO]->(t)",
                {"id": decision_id, "task_id": task_id}
            )
        logger.debug(f"Decision added: {decision_id}")
        return decision_id

    def add_decision_dependency(self, decision_id: str, depends_on: str) -> None:
        """Добавить связь: decision зависит от decision (supersedes-цепочка)."""
        self.conn.execute(
            "MATCH (d1:Decision {id: $id}) "
            "MATCH (d2:Decision {id: $dep}) "
            "MERGE (d1)-[:DEPENDS_ON]->(d2)",
            {"id": decision_id, "dep": depends_on}
        )

    def get_task_decisions(self, task_id: str) -> list[dict[str, Any]]:
        """Получить все решения задачи."""
        result = self.conn.execute(
            "MATCH (d:Decision {task_id: $task_id}) "
            "RETURN d.id AS id, d.text AS text, d.created_at AS created_at "
            "ORDER BY d.created_at",
            {"task_id": task_id}
        )
        return [{'id': r[0], 'text': r[1], 'created_at': r[2]} for r in result]

    # --- Artifacts ----------------------------------------------------------

    def add_artifact(self, artifact_id: str, kind: str, text: str, task_id: str,
                     created_at: Optional[float] = None,
                     link_to_task: bool = True) -> str:
        """
        Добавить Artifact node.

        Args:
            link_to_task: создать ли связь Artifact-[:PRODUCED_BY]->Task
        """
        self.conn.execute(
            "MERGE (a:Artifact {id: $id}) "
            "SET a.kind = $kind, a.text = $text, a.task_id = $task_id, "
            "a.created_at = $created_at",
            {
                "id": artifact_id,
                "kind": kind,
                "text": text,
                "task_id": task_id,
                "created_at": float(created_at if created_at is not None else time.time()),
            }
        )
        if link_to_task:
            self.conn.execute(
                "MATCH (a:Artifact {id: $id}) "
                "MATCH (t:Task {id: $task_id}) "
                "MERGE (a)-[:PRODUCED_BY]->(t)",
                {"id": artifact_id, "task_id": task_id}
            )
        logger.debug(f"Artifact added: {artifact_id}")
        return artifact_id

    def get_task_artifacts(self, task_id: str) -> list[dict[str, Any]]:
        """Получить все артефакты задачи."""
        result = self.conn.execute(
            "MATCH (a:Artifact {task_id: $task_id}) "
            "RETURN a.id AS id, a.kind AS kind, a.text AS text, "
            "a.created_at AS created_at ORDER BY a.created_at",
            {"task_id": task_id}
        )
        return [{'id': r[0], 'kind': r[1], 'text': r[2], 'created_at': r[3]} for r in result]

    # --- Sessions (branch topology) ------------------------------------------

    def add_branch(self, branch_id: str, parent_session_id: str,
                   child_session_id: str, status: str = 'open',
                   created_at: Optional[float] = None) -> str:
        """
        Зарегистрировать ветвление сессии: создаёт Session nodes для
        parent/child (если нет) и связь BRANCHED_FROM child -> parent.
        """
        now = float(created_at if created_at is not None else time.time())

        self.conn.execute(
            "MERGE (s:Session {id: $id}) SET s.status = $status, s.created_at = $created_at",
            {"id": parent_session_id, "status": status, "created_at": now}
        )
        self.conn.execute(
            "MERGE (s:Session {id: $id}) "
            "SET s.parent_session_id = $parent, s.status = $status, s.created_at = $created_at",
            {"id": child_session_id, "parent": parent_session_id,
             "status": status, "created_at": now}
        )
        self.conn.execute(
            "MATCH (child:Session {id: $child}) "
            "MATCH (parent:Session {id: $parent}) "
            "MERGE (child)-[:BRANCHED_FROM]->(parent)",
            {"child": child_session_id, "parent": parent_session_id}
        )
        logger.debug(f"Branch added: {child_session_id} BRANCHED_FROM {parent_session_id}")
        return branch_id

    # --- Stats ----------------------------------------------------------------

    def get_stats(self) -> dict[str, Any]:
        """Получить статистику графа планирования."""
        def _count(cypher: str) -> int:
            return next(iter(self.conn.execute(cypher)))[0]

        return {
            'tasks': _count("MATCH (t:Task) RETURN count(t)"),
            'decisions': _count("MATCH (d:Decision) RETURN count(d)"),
            'artifacts': _count("MATCH (a:Artifact) RETURN count(a)"),
            'sessions': _count("MATCH (s:Session) RETURN count(s)"),
            'blocked_by_rels': _count("MATCH ()-[r:BLOCKED_BY]->() RETURN count(r)"),
            'depends_on_rels': _count("MATCH ()-[r:DEPENDS_ON]->() RETURN count(r)"),
            'branched_from_rels': _count("MATCH ()-[r:BRANCHED_FROM]->() RETURN count(r)"),
            'db_path': self.db_path,
        }

    def close(self):
        """Закрыть соединение (освобождает .lbug для повторного открытия)."""
        try:
            if self.conn:
                self.conn.close()
        except Exception as e:
            logger.debug(f"conn.close failed: {e}")
        finally:
            self.conn = None
            self.db = None


def main():
    """Smoke-тест PlanningGraph."""
    import tempfile

    print("=== Testing PlanningGraph ===")

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "planning.lbug")
        g = PlanningGraph(db_path)

        # Tasks + dependencies
        g.add_task("t1", "goal one", "@owner", "pending")
        g.add_task("t2", "goal two", "@owner", "blocked")
        g.add_dependency("t1", "t2")

        deps = g.get_task_dependencies("t1")
        assert deps == ["t2"], f"Expected ['t2'], got {deps}"
        print(f"1. ✅ Task + BLOCKED_BY dependency: t1 -> {deps}")

        # Decisions
        g.add_decision("d1", '{"goal": "first contract"}', "t1")
        g.add_decision("d2", '{"goal": "second contract"}', "t1")
        g.add_decision_dependency("d2", "d1")
        decisions = g.get_task_decisions("t1")
        assert len(decisions) == 2
        print(f"2. ✅ Decisions: {len(decisions)} for t1")

        # Artifacts
        g.add_artifact("a1", "step_output", "some output text", "t1")
        artifacts = g.get_task_artifacts("t1")
        assert len(artifacts) == 1
        print(f"3. ✅ Artifacts: {len(artifacts)} for t1")

        # Branches
        g.add_branch("b1", "sess_parent", "sess_child")
        stats = g.get_stats()
        assert stats['tasks'] == 2
        assert stats['sessions'] == 2
        assert stats['branched_from_rels'] == 1
        print(f"4. ✅ Stats: {stats}")

        # Re-init idempotency (MERGE-based add_task) —LadybugDB forbids opening
        # the same DB twice in one process, so close first, then re-open.
        g.close()
        g2 = PlanningGraph(db_path)
        stats2 = g2.get_stats()
        assert stats2['tasks'] == 2, "Re-open should preserve data"
        # MERGE on existing task updates state instead of duplicating
        g2.add_task("t1", "goal one updated", "@owner", "completed")
        stats3 = g2.get_stats()
        assert stats3['tasks'] == 2, f"MERGE should not duplicate tasks, got {stats3['tasks']}"
        t1 = g2.get_task("t1")
        assert t1['state'] == 'completed', f"MERGE should update state, got {t1}"
        print("5. ✅ Re-open preserves data; MERGE upserts without duplicates")

        g2.close()

    print("✅ PlanningGraph test PASSED!")


if __name__ == "__main__":
    main()