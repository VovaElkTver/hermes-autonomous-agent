#!/usr/bin/env python3
"""
planning_cli — CLI для работы с planning графом.

Команды:
    hermes planning sync          # Синхронизировать все задачи из state.db
    hermes planning stats         # Показать статистику графа
    hermes planning search <query>  # Semantic search
    hermes planning deps <task_id>  # Показать зависимости задачи
"""

import argparse
import sys
from pathlib import Path

from gateway.planning_controller_bridge import create_bridge_from_env


def cmd_sync(args):
    """Синхронизировать все задачи."""
    bridge = create_bridge_from_env()
    stats = bridge.sync_all_tasks()
    
    print(f"✅ Synced {stats['synced']}/{stats['total']} tasks")
    if stats['failed'] > 0:
        print(f"⚠️  Failed: {stats['failed']}")
        return 1
    return 0


def cmd_stats(args):
    """Показать статистику."""
    bridge = create_bridge_from_env()
    stats = bridge.get_stats()
    
    print("Planning Graph Statistics:")
    print(f"  Tasks: {stats['graph']['tasks']}")
    print(f"  Decisions: {stats['graph']['decisions']}")
    print(f"  Artifacts: {stats['graph']['artifacts']}")
    print(f"  Sessions: {stats['graph']['sessions']}")
    print(f"  Blocked-by relations: {stats['graph']['blocked_by_rels']}")
    print(f"  Depends-on relations: {stats['graph']['depends_on_rels']}")
    print(f"  Branched-from relations: {stats['graph']['branched_from_rels']}")
    print(f"  LanceDB records: {stats['lancedb_records']}")
    return 0


def cmd_search(args):
    """Semantic search."""
    bridge = create_bridge_from_env()
    results = bridge.search_similar_planning(
        query=args.query,
        task_id=args.task_id,
        limit=args.limit
    )
    
    if not results:
        print("No results found")
        return 0
    
    print(f"Found {len(results)} results:")
    for r in results:
        score = r.get('_cosine_similarity') or r.get('score') or 0.0
        print(f"\n  ID: {r['id']}")
        print(f"  Score: {score:.3f}")
        print(f"  Text: {r['text'][:200]}...")
    
    return 0


def cmd_deps(args):
    """Показать зависимости задачи."""
    bridge = create_bridge_from_env()
    deps = bridge.get_task_dependencies(args.task_id)
    
    if not deps:
        print(f"Task {args.task_id} has no dependencies")
        return 0
    
    print(f"Task {args.task_id} is blocked by:")
    for dep in deps:
        print(f"  - {dep}")
    
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Planning graph CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__
    )
    
    subparsers = parser.add_subparsers(dest='command', help='Command to run')
    
    # sync
    sync_parser = subparsers.add_parser('sync', help='Sync all tasks from state.db')
    sync_parser.set_defaults(func=cmd_sync)
    
    # stats
    stats_parser = subparsers.add_parser('stats', help='Show graph statistics')
    stats_parser.set_defaults(func=cmd_stats)
    
    # search
    search_parser = subparsers.add_parser('search', help='Semantic search')
    search_parser.add_argument('query', help='Search query')
    search_parser.add_argument('--task-id', help='Filter by task ID')
    search_parser.add_argument('--limit', type=int, default=5, help='Max results')
    search_parser.set_defaults(func=cmd_search)
    
    # deps
    deps_parser = subparsers.add_parser('deps', help='Show task dependencies')
    deps_parser.add_argument('task_id', help='Task ID')
    deps_parser.set_defaults(func=cmd_deps)
    
    args = parser.parse_args()
    
    if not args.command:
        parser.print_help()
        return 1
    
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())