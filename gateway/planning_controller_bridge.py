"""
planning_controller_bridge — мост между PlanningGraph и controller plugin.

Синхронизирует controller tasks/contracts/artifacts с LadybugDB графом.
Обеспечивает bidirectional sync: state.db ↔ LadybugDB ↔ LanceDB.

Использование:
    from gateway.planning_controller_bridge import PlanningControllerBridge
    
    bridge = PlanningControllerBridge(
        state_db_path="~/.hermes/state.db",
        ladybug_path="~/.hermes/planning_graph.lbug",
        lancedb_path="~/.hermes/planning_lancedb"
    )
    
    # Синхронизация после создания задачи
    bridge.sync_task(task_id)
    
    # Получение графа зависимостей
    deps = bridge.get_task_dependencies(task_id)
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Optional, Any

from gateway.planning_graph import PlanningGraph
from gateway.planning_store import PlanningStore

logger = logging.getLogger(__name__)


class PlanningControllerBridge:
    """
    Мост между controller plugin и PlanningGraph.
    
    Отвечает за:
    - Синхронизацию задач из state.db в LadybugDB
    - Обновление графа при изменении contract revisions
    - Semantic search по planning artifacts через LanceDB
    """
    
    def __init__(self, 
                 state_db_path: str,
                 ladybug_path: str,
                 lancedb_path: str):
        """
        Инициализация моста.
        
        Args:
            state_db_path: Путь к state.db (controller данные)
            ladybug_path: Путь к LadybugDB графу
            lancedb_path: Путь к LanceDB (semantic search)
        """
        self.state_db_path = state_db_path
        self.ladybug_path = ladybug_path
        self.lancedb_path = lancedb_path
        
        # Инициализировать LadybugDB граф
        self.graph = PlanningGraph(ladybug_path)
        
        # Инициализировать LanceDB store
        self.store = PlanningStore(Path(lancedb_path))
        
        logger.info("✅ PlanningControllerBridge initialized")

    def backfill_pending_embeddings(self, limit: int = 200) -> int:
        """Досчёт нуль-векторных planning-строк (endpoint был недоступен).

        Вызывается на auto_sync-пути: дёшево при здоровом провайдере
        (ноль pending → один list-scan), при вниз-провайдере не бросает."""
        try:
            return self.store.backfill_zero_vectors(limit=limit)
        except Exception as exc:
            logger.warning("planning embedding backfill skipped: %s", exc)
            return 0

    
    def sync_task(self, task_id: str) -> bool:
        """
        Синхронизировать одну задачу из state.db в LadybugDB.
        
        Args:
            task_id: ID задачи в controller
            
        Returns:
            True если синхронизация успешна
        """
        conn = sqlite3.connect(self.state_db_path)
        
        try:
            # Получить задачу
            task_row = conn.execute("""
                SELECT task_id, owner, workdir, goal, state, 
                       contract_version, created_at, updated_at
                FROM ctl_task
                WHERE task_id = ?
            """, (task_id,)).fetchone()
            
            if not task_row:
                logger.warning(f"Task {task_id} not found in state.db")
                return False
            
            # Добавить в LadybugDB
            self.graph.add_task(
                task_id=task_row[0],
                goal=task_row[3],
                owner=task_row[1],
                state=task_row[4],
                created_at=task_row[6]
            )
            
            # Синхронизировать contract revisions
            self._sync_contract_revisions(conn, task_id)
            
            # Синхронизировать artifact revisions
            self._sync_artifact_revisions(conn, task_id)
            
            logger.info(f"✅ Task {task_id} synced to LadybugDB")
            return True
            
        finally:
            conn.close()
    
    def _sync_contract_revisions(self, conn: sqlite3.Connection, task_id: str):
        """Синхронизировать contract revisions задачи."""
        revisions = conn.execute("""
            SELECT task_id, version, change_class, fields, 
                   supersedes, agreed_at
            FROM ctl_contract_revision
            WHERE task_id = ?
            ORDER BY version ASC
        """, (task_id,)).fetchall()
        
        for rev_row in revisions:
            rev_task_id, version, change_class, fields_json, supersedes, agreed_at = rev_row
            
            # Собрать текст Decision
            decision_id = f"{rev_task_id}-v{version}"
            try:
                fields = json.loads(fields_json) if fields_json else {}
            except (json.JSONDecodeError, TypeError):
                fields = {"raw": fields_json}
            
            decision_text = json.dumps({
                "version": version,
                "change_class": change_class,
                "supersedes": supersedes,
                "agreed_at": agreed_at,
                "fields": fields
            }, ensure_ascii=False)
            
            # Добавить в LadybugDB
            self.graph.add_decision(
                decision_id=decision_id,
                text=decision_text[:20000],
                task_id=rev_task_id
            )
            
            # Добавить связь DEPENDS_ON если есть supersedes
            if supersedes is not None:
                parent_decision_id = f"{rev_task_id}-v{supersedes}"
                try:
                    self.graph.conn.execute("""
                        MERGE (d1:Decision {id: $child_id})
                        MERGE (d2:Decision {id: $parent_id})
                        MERGE (d1)-[:DEPENDS_ON]->(d2)
                    """, {"child_id": decision_id, "parent_id": parent_decision_id})
                except Exception as e:
                    logger.warning(f"Failed to add DEPENDS_ON: {e}")
            
            # Добавить в LanceDB для semantic search
            self.store.add_artifact(
                run_id=rev_task_id,
                artifact_id=decision_id,
                kind='contract',
                text=decision_text,
                metadata={'task_id': rev_task_id, 'version': version}
            )
        
        # --- Task A1: Sync deps from latest contract revision to graph ---
        # Extract fields.dependencies from the latest revision and create
        # BLOCKED_BY edges so queue.eligible() can read graph deps.
        if revisions:
            latest_rev = revisions[-1]  # ORDER BY version ASC → last is latest
            latest_fields_json = latest_rev[3]
            try:
                latest_fields = json.loads(latest_fields_json) if latest_fields_json else {}
            except (json.JSONDecodeError, TypeError):
                latest_fields = {}

            deps = latest_fields.get("dependencies") or []
            if isinstance(deps, str):
                try:
                    deps = json.loads(deps or "[]")
                except (json.JSONDecodeError, TypeError):
                    deps = []

            if deps:
                dep_count = 0
                for dep_task_id in deps:
                    if not dep_task_id or dep_task_id == task_id:
                        continue  # skip self-reference or empty
                    try:
                        self.graph.add_dependency(task_id, dep_task_id)
                        dep_count += 1
                    except Exception as e:
                        logger.warning(
                            f"Failed to add BLOCKED_BY {task_id} -> {dep_task_id}: {e}"
                        )
                if dep_count:
                    logger.info(
                        f"✅ Synced {dep_count} BLOCKED_BY edges for {task_id}"
                    )

        logger.info(f"✅ Synced {len(revisions)} contract revisions for {task_id}")
    
    def _sync_artifact_revisions(self, conn: sqlite3.Connection, task_id: str):
        """Синхронизировать artifact revisions задачи."""
        artifacts = conn.execute("""
            SELECT artifact_rev_id, task_id, run_id, kind, 
                   payload, created_at
            FROM ctl_artifact_revision
            WHERE task_id = ?
            ORDER BY created_at ASC
        """, (task_id,)).fetchall()
        
        for art_row in artifacts:
            artifact_rev_id, art_task_id, run_id, kind, payload_json, created_at = art_row
            
            # Собрать текст Artifact
            artifact_text = payload_json or ""
            if kind:
                artifact_text = f"[{kind}] {artifact_text}"
            
            # Добавить в LadybugDB
            self.graph.add_artifact(
                artifact_id=artifact_rev_id,
                kind=kind or 'unknown',
                text=artifact_text[:20000],
                task_id=art_task_id,
                created_at=created_at
            )
            
            # Добавить в LanceDB
            self.store.add_artifact(
                run_id=run_id or art_task_id,
                artifact_id=artifact_rev_id,
                kind=kind or 'artifact',
                text=artifact_text,
                metadata={'task_id': art_task_id, 'run_id': run_id}
            )
        
        logger.info(f"✅ Synced {len(artifacts)} artifact revisions for {task_id}")
    
    def get_task_dependencies(self, task_id: str) -> list[str]:
        """
        Получить зависимости задачи (какие задачи должны быть завершены сначала).
        
        Args:
            task_id: ID задачи
            
        Returns:
            Список task_id которые блокируют эту задачу
        """
        result = self.graph.conn.execute("""
            MATCH (t1:Task {id: $task_id})-[:BLOCKED_BY]->(t2:Task)
            RETURN t2.id AS blocked_by
        """, {"task_id": task_id})
        
        # LadybugDB использует get_all() вместо fetchall()
        rows = result.get_all()
        return [row[0] for row in rows] if rows else []
    
    def search_similar_planning(self, query: str, 
                                task_id: Optional[str] = None,
                                limit: int = 5) -> list[dict]:
        """
        Semantic search по planning artifacts.
        
        Args:
            query: Поисковый запрос
            task_id: Фильтр по задаче (опционально)
            limit: Максимум результатов
            
        Returns:
            Список похожих artifacts с scores
        """
        results = self.store.search_similar(
            query=query,
            limit=limit,
            run_id=task_id
        )
        
        return results
    
    def sync_all_tasks(self) -> dict:
        """
        Синхронизировать все задачи из state.db.
        
        Returns:
            Статистика синхронизации
        """
        conn = sqlite3.connect(self.state_db_path)
        
        try:
            tasks = conn.execute("SELECT task_id FROM ctl_task").fetchall()
            
            synced = 0
            failed = 0
            backfilled = self.backfill_pending_embeddings()

            for (task_id,) in tasks:
                try:
                    if self.sync_task(task_id):
                        synced += 1
                    else:
                        failed += 1
                except Exception as e:
                    logger.error(f"Failed to sync {task_id}: {e}")
                    failed += 1
            
            stats = {
                'total': len(tasks),
                'synced': synced,
                'failed': failed,
                'embeddings_backfilled': backfilled
            }
            
            logger.info(f"✅ Synced all tasks: {stats}")
            return stats
            
        finally:
            conn.close()
    
    def get_stats(self) -> dict:
        """Получить статистику графа."""
        graph_stats = self.graph.get_stats()
        
        # Подсчитать записи в LanceDB
        lancedb_count = self.store.count()
        
        return {
            'graph': graph_stats,
            'lancedb_records': lancedb_count
        }


def create_bridge_from_env() -> PlanningControllerBridge:
    """
    Создать мост из переменных окружения.
    
    Использует HERMES_HOME для путей по умолчанию.
    """
    import os
    
    hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    
    return PlanningControllerBridge(
        state_db_path=os.path.join(hermes_home, "state.db"),
        ladybug_path=os.path.join(hermes_home, "planning_graph.lbug"),
        lancedb_path=os.path.join(hermes_home, "planning_lancedb")
    )