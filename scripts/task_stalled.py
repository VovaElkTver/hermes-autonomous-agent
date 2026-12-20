#!/usr/bin/env python3
"""List tasks_kernel tasks without progress — the watchdog's observability face.

Usage: task_stalled.py [--db PATH] [--json]

Read-only: reports every open task with its idle age (now - last_progress_at),
state and last recorded event. The watchdog itself (tasks_kernel.watchdog)
rides the hermes_events ticker behind tasks_kernel.watchdog.enabled (default
off); this script never transitions anything.

Exit codes: 0 = report printed, 2 = bad usage, 1 = error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    ap = argparse.ArgumentParser(description="List tasks_kernel tasks without progress")
    ap.add_argument("--db", default=None,
                    help="state.db path (default: HERMES_STATE_DB or ~/.hermes/state.db)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args()

    from tasks_kernel import watchdog

    rows = watchdog.report(db_path=args.db)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("нет открытых задач")
        return 0
    print(f"{'idle':>10}  {'state':<10} {'chat':<22} seq  title")
    for r in rows:
        held = " [held]" if r["held"] else ""
        print(f"{watchdog._human_age(r['idle_s']):>10}  {r['state']:<10} "
              f"{r['chat_id'][:22]:<22} {r['seq']:<4} {r['title'][:60]}{held}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # health: allow BLE001 -- operator CLI boundary: the error prints to stderr and exit=1 makes it visible; nothing is swallowed
        print(f"task_stalled error: {exc}", file=sys.stderr)
        sys.exit(1)