"""
migrate_planning — миграция planning данных из state.db в LadybugDB + LanceDB.

Архитектура после миграции:
- LadybugDB (planning_graph.lbug): структура — Task/Decision/Artifact/Session
  nodes + BLOCKED_BY/BELONGS_TO/PRODUCED_BY/BRANCHED_FROM связи
- LanceDB (planning_lancedb): semantic search по contract/artifact текстам

Фактическая схема state.db (проверено 2026-12-08):
- ctl_task(task_id, owner, project_id, workdir, goal, state,
           contract_version, kanban_ref, created_at, updated_at)
- ctl_contract_revision(task_id, version, change_class, fields,
                        supersedes, agreed_at)
    -> Decision node: id = "<task_id>-v<version>", text = fields (JSON)
- ctl_artifact_revision(artifact_rev_id, task_id, run_id, kind,
                        payload, created_at)
    -> Artifact node: id = artifact_rev_id, text = payload (JSON)
- session_branches(branch_id, parent_session_id, child_session_id,
                   base_message_uid, created_at, created_by_turn,
                   join_strategy, joined_at, status, meta_json)
    -> Session nodes + BRANCHED_FROM

Запуск:
    python gateway/migrate_planning.py \
        --state-db ~/.hermes/state.db \
        --ladybug-db ~/.hermes/planning_graph.lbug \
        --lancedb-path ~/.hermes/planning_lancedb

    (пути по умолчанию: $HERMES_HOME/state.db, $HERMES_HOME/planning_graph.lbug,
     $HERMES_HOME/planning_lancedb)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Гарантируем импорт gateway.* из корня проекта
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from gateway.planning_graph import PlanningGraph
from gateway.planning_store import PlanningStore

_DECISION_TEXT_MAX = 20000   # обрезаем гигантские contract fields для графа
_ARTIFACT_TEXT_MAX = 20000


def _hermes_home() -> str:
    return os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))


def _default_paths() -> tuple[str, str, str]:
    home = _hermes_home()
    return (
        os.path.join(home, "state.db"),
        os.path.join(home, "planning_graph.lbug"),
        os.path.join(home, "planning_lancedb"),
    )


def _contract_text(fields_json: str, version: int, change_class: str,
                   supersedes: Optional[int], agreed_at: Optional[float]) -> str:
    """Собрать текст Decision из полей contract revision."""
    try:
        fields = json.loads(fields_json) if fields_json else {}
    except (json.JSONDecodeError, TypeError):
        fields = {"raw": fields_json}

    doc = {
        "version": version,
        "change_class": change_class,
        "supersedes": supersedes,
        "agreed_at": agreed_at,
        "fields": fields,
    }
    text = json.dumps(doc, ensure_ascii=False)
    return text[:_DECISION_TEXT_MAX]


def _artifact_text(payload_json: str, kind: str, run_id: str) -> str:
    """Собрать текст Artifact из payload."""
    text = payload_json or ""
    if kind:
        text = f"[{kind}] {text}"
    return text[:_ARTIFACT_TEXT_MAX]


def migrate_planning_from_state_db(state_db_path: str,
                                   ladybug_path: str,
                                   lancedb_path: str,
                                   dry_run: bool = False) -> dict[str, Any]:
    """
    Мигрировать planning данные из state.db в LadybugDB + LanceDB.

    Args:
        state_db_path: Путь к state.db
        ladybug_path: Путь к LadybugDB графу
        lancedb_path: Путь к LanceDB директории
        dry_run: если True — только посчитать, ничего не писать

    Returns:
        Статистика миграции
    """
    stats: dict[str, Any] = {
        "tasks": 0,
        "decisions": 0,
        "artifacts": 0,
        "branches": 0,
        "skipped": {"missing_task": 0, "empty_text": 0},
        "dry_run": dry_run,
    }

    conn = sqlite3.connect(state_db_path)
    conn.row_factory = sqlite3.Row

    # --- проверка источника ---
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    required = {"ctl_task", "ctl_contract_revision",
                "ctl_artifact_revision", "session_branches"}
    missing = required - tables
    if missing:
        raise RuntimeError(f"state.db missing tables: {sorted(missing)}")

    if dry_run:
        stats["tasks"] = conn.execute("SELECT count(*) FROM ctl_task").fetchone()[0]
        stats["decisions"] = conn.execute(
            "SELECT count(*) FROM ctl_contract_revision").fetchone()[0]
        stats["artifacts"] = conn.execute(
            "SELECT count(*) FROM ctl_artifact_revision").fetchone()[0]
        stats["branches"] = conn.execute(
            "SELECT count(*) FROM session_branches").fetchone()[0]
        conn.close()
        return stats

    # --- инициализация целевых БД ---
    planning_graph = PlanningGraph(ladybug_path)
    planning_store = PlanningStore(Path(lancedb_path))

    try:
        # 1. ctl_task -> Task nodes
        for row in conn.execute(
                "SELECT task_id, owner, goal, state, created_at FROM ctl_task "
                "ORDER BY created_at"):
            planning_graph.add_task(
                task_id=row["task_id"],
                goal=row["goal"] or "",
                owner=row["owner"] or "",
                state=row["state"] or "pending",
                created_at=row["created_at"],
            )
            stats["tasks"] += 1

        # 2. ctl_contract_revision -> Decision nodes + LanceDB
        #    supersedes-цепочки -> DEPENDS_ON
        for row in conn.execute(
                "SELECT task_id, version, change_class, fields, supersedes, "
                "agreed_at FROM ctl_contract_revision "
                "ORDER BY task_id, version"):
            task_id = row["task_id"]
            version = row["version"]
            decision_id = f"{task_id}-v{version}"
            text = _contract_text(row["fields"], version,
                                  row["change_class"] or "",
                                  row["supersedes"], row["agreed_at"])

            if not text.strip():
                stats["skipped"]["empty_text"] += 1
                continue

            planning_graph.add_decision(decision_id, text, task_id,
                                        created_at=row["agreed_at"])

            # supersedes-цепочка: текущее решение зависит от предыдущего
            if row["supersedes"] is not None:
                prev_id = f"{task_id}-v{row['supersedes']}"
                try:
                    planning_graph.add_decision_dependency(decision_id, prev_id)
                except Exception as e:
                    logger.debug(f"DEPENDS_ON {decision_id}->{prev_id} failed: {e}")

            # LanceDB: semantic search по contract тексту
            planning_store.add_artifact(
                run_id=task_id,
                artifact_id=decision_id,
                kind="contract",
                text=text,
                metadata={"task_id": task_id, "version": version,
                          "change_class": row["change_class"]},
            )
            stats["decisions"] += 1

        # 3. ctl_artifact_revision -> Artifact nodes + LanceDB
        for row in conn.execute(
                "SELECT artifact_rev_id, task_id, run_id, kind, payload, "
                "created_at FROM ctl_artifact_revision ORDER BY created_at"):
            task_id = row["task_id"]
            artifact_id = row["artifact_rev_id"]
            kind = row["kind"] or "unknown"
            text = _artifact_text(row["payload"], kind, row["run_id"] or "")

            if not text.strip():
                stats["skipped"]["empty_text"] += 1
                continue

            planning_graph.add_artifact(artifact_id, kind, text, task_id,
                                        created_at=row["created_at"])

            # LanceDB: semantic search по artifact тексту
            planning_store.add_artifact(
                run_id=task_id,
                artifact_id=artifact_id,
                kind=kind,
                text=text,
                metadata={"task_id": task_id, "run_id": row["run_id"]},
            )
            stats["artifacts"] += 1

        # 4. session_branches -> Session nodes + BRANCHED_FROM
        for row in conn.execute(
                "SELECT branch_id, parent_session_id, child_session_id, "
                "status, created_at FROM session_branches ORDER BY created_at"):
            planning_graph.add_branch(
                branch_id=row["branch_id"],
                parent_session_id=row["parent_session_id"],
                child_session_id=row["child_session_id"],
                status=row["status"] or "open",
                created_at=row["created_at"],
            )
            stats["branches"] += 1

    finally:
        conn.close()
        planning_graph.close()

    logger.info(f"Migration complete: {stats}")
    return stats


def cmd_migrate_planning(args: argparse.Namespace) -> int:
    """CLI-обработчик 'migrate-planning'."""
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")

    state_db = args.state_db or _default_paths()[0]
    ladybug_db = args.ladybug_db or _default_paths()[1]
    lancedb_path = args.lancedb_path or _default_paths()[2]

    for p, label in [(state_db, "state-db"), (ladybug_db, "ladybug-db"),
                     (lancedb_path, "lancedb-path")]:
        expanded = os.path.expanduser(p)
        if label == "state-db" and not os.path.exists(expanded):
            print(f"❌ {label} not found: {expanded}", file=sys.stderr)
            return 2

    print("Migrating planning data:")
    print(f"  state.db:    {os.path.expanduser(state_db)}")
    print(f"  LadybugDB:   {os.path.expanduser(ladybug_db)}")
    print(f"  LanceDB:     {os.path.expanduser(lancedb_path)}")
    if args.dry_run:
        print("  (dry-run: counting only)")

    stats = migrate_planning_from_state_db(
        os.path.expanduser(state_db),
        os.path.expanduser(ladybug_db),
        os.path.expanduser(lancedb_path),
        dry_run=args.dry_run,
    )

    print("\nMigration stats:")
    for key in ("tasks", "decisions", "artifacts", "branches"):
        print(f"  {key}: {stats[key]}")
    if stats["skipped"]["empty_text"]:
        print(f"  skipped (empty text): {stats['skipped']['empty_text']}")
    print("✅ Migration complete!" if not args.dry_run else "✅ Dry-run complete")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="migrate_planning",
        description="Migrate planning data from state.db to LadybugDB + LanceDB")
    parser.add_argument("--state-db", help="Path to state.db "
                        "(default: $HERMES_HOME/state.db)")
    parser.add_argument("--ladybug-db", help="Path to LadybugDB graph "
                        "(default: $HERMES_HOME/planning_graph.lbug)")
    parser.add_argument("--lancedb-path", help="Path to LanceDB directory "
                        "(default: $HERMES_HOME/planning_lancedb)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Count rows only, write nothing")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return cmd_migrate_planning(args)


if __name__ == "__main__":
    sys.exit(main())