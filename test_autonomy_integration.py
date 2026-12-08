#!/usr/bin/env python3
"""
Phase C Task C1 — End-to-end integration test for the full autonomy flow.

Demonstrates the complete pipeline:
1. Create tasks with dependencies via controller.model
2. Sync to planning graph via PlanningControllerBridge
3. Human goes to sleep (is_sleeping()=True)
4. Forecast predicts approval likelihood
5. Queue adjusts priority (boost reversible, penalize irreversible)
6. Eligible tasks reflect new priorities
7. Task completes → auto-sync to graph
"""

import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

# Add project to path
sys.path.insert(0, str(Path(__file__).parent))

from controller import model, queue as Q, forecast, human_presence, migration
from gateway.planning_controller_bridge import PlanningControllerBridge


# ---------------------------------------------------------------------------
# Schema helpers — mirror the canonical tables needed by the test
# ---------------------------------------------------------------------------
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ctl_task (
    task_id TEXT PRIMARY KEY, owner TEXT, project_id TEXT, workdir TEXT,
    goal TEXT, state TEXT, contract_version INTEGER, kanban_ref TEXT,
    created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS ctl_contract_revision (
    task_id TEXT, version INTEGER, change_class TEXT,
    fields TEXT, supersedes INTEGER, agreed_at REAL
);
CREATE TABLE IF NOT EXISTS ctl_event (
    event_id TEXT PRIMARY KEY, ts REAL, kind TEXT, task_id TEXT,
    origin TEXT, payload TEXT, idempotency_key TEXT
);
CREATE TABLE IF NOT EXISTS ctl_approval (
    approval_id TEXT PRIMARY KEY, task_id TEXT, contract_version INTEGER,
    action_class TEXT, execution_epoch INTEGER, granted_by TEXT,
    created_at REAL, used_at REAL
);
CREATE TABLE IF NOT EXISTS ctl_run (
    run_id TEXT PRIMARY KEY, task_id TEXT, step_id TEXT, attempt INTEGER,
    worker_id TEXT, contract_version INTEGER, execution_epoch INTEGER,
    input_artifacts TEXT, authority TEXT, run_status TEXT,
    started_at REAL, ended_at REAL,
    worker_pid INTEGER, worker_pgid INTEGER
);
CREATE TABLE IF NOT EXISTS ctl_step (
    step_id TEXT PRIMARY KEY, task_id TEXT, kind TEXT, title TEXT,
    status TEXT, checkpoint INTEGER, depends_on TEXT, accept TEXT,
    check_cmd TEXT, brief TEXT
);
CREATE TABLE IF NOT EXISTS ctl_artifact_revision (
    artifact_rev_id TEXT PRIMARY KEY, task_id TEXT, run_id TEXT,
    kind TEXT, payload TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS ctl_budget_counter (
    task_id TEXT, metric TEXT, used REAL, limit_value REAL,
    PRIMARY KEY (task_id, metric)
);
CREATE TABLE IF NOT EXISTS ctl_kv (
    key TEXT PRIMARY KEY, value TEXT
);
"""


def _setup_db(tmpdir: str) -> sqlite3.Connection:
    """Create state.db with base schema + B1 migration (forecast tables)."""
    db_path = Path(tmpdir) / "state.db"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    # Apply B1 migration (creates ctl_forecast + ctl_predictive_branch)
    migration.migrate(db_path)
    return conn


def _add_task_with_contract(
    conn: sqlite3.Connection,
    task_id: str,
    workdir: str,
    goal: str,
    priority: float,
    allowed_actions: list[str] | None = None,
    dependencies: list[str] | None = None,
    state: str = "ready",
    updated_at: float | None = None,
    extra_contract_fields: dict | None = None,
):
    """Insert a task + contract revision with the given fields."""
    now = time.time()
    ua = updated_at or now
    fields = {
        "goal": goal,
        "priority": priority,
        "acceptance": ["test passes"],
        "decisions": [],
        "allowed_actions": allowed_actions or [],
        "approval_required": [],
        "restrictions": [],
        "facts": [],
        "hypotheses": [],
        "proposals": [],
        "open_questions": [],
        "input_artifacts": [],
        "dependencies": dependencies or [],
        "start_conditions": {},
        "budgets": {"tokens": 100000},  # non-zero budgets → +0.1 quality
        "stop_conditions": [],
        "reclassification_rules": [],
        "notify_channel": "",
        "validation_cmd": "",
    }
    # Allow overriding/extending contract fields
    if extra_contract_fields:
        fields.update(extra_contract_fields)
    conn.execute(
        "INSERT INTO ctl_task VALUES (?,?,?,?,?,?,?,?,?,?)",
        (task_id, "agent", "proj", workdir, goal, state, 1, None, now, ua),
    )
    conn.execute(
        "INSERT INTO ctl_contract_revision VALUES (?,?,?,?,?,?)",
        (task_id, 1, "MATERIAL", json.dumps(fields), None, now),
    )
    conn.commit()


def _with_presence(available: bool, fn):
    """Patch human_presence.available() for the duration of fn()."""
    orig = human_presence.available
    human_presence.available = lambda: available
    try:
        return fn()
    finally:
        human_presence.available = orig


# ---------------------------------------------------------------------------
# Main integration test
# ---------------------------------------------------------------------------
def test_full_autonomy_flow():
    """End-to-end integration test of the autonomy pipeline."""
    print("=" * 70)
    print("Phase C Task C1 — End-to-End Autonomy Flow Integration Test")
    print("=" * 70)

    with tempfile.TemporaryDirectory() as tmpdir:
        workdir = str(Path(tmpdir) / "work")
        Path(workdir).mkdir(parents=True, exist_ok=True)

        state_db = str(Path(tmpdir) / "state.db")
        ladybug_db = str(Path(tmpdir) / "planning_graph.lbug")
        lancedb_path = str(Path(tmpdir) / "planning_lancedb")

        # ---- Step 1: Create tasks with dependencies ----
        print("\n1. Creating tasks with dependencies...")
        conn = _setup_db(tmpdir)

        # task-infra: no deps, reversible (read_file only), high quality contract
        # Contract has: acceptance(+0.3), restrictions(+0.2), allowed_actions(+0.2),
        #   validation_cmd(+0.2), budgets(+0.1) = 1.0 quality
        # Score: 0.5*(1-0.6)+0.0*0.6 + (1.0-0.5)*0.3 + 0.15 = 0.2+0.15+0.15 = 0.50
        _add_task_with_contract(
            conn, "task-infra", workdir,
            goal="Set up infrastructure",
            priority=5.0,
            allowed_actions=["read_file", "list_dir"],
            updated_at=1.0,
            extra_contract_fields={
                "restrictions": ["no-destructive"],
                "allowed_actions": ["read_file", "list_dir"],
                "validation_cmd": "pytest tests/ -x",
            },
        )

        # task-deploy: depends on task-infra, irreversible (deploy action)
        # deploy triggers irreversibility; terminal triggers external side effects
        _add_task_with_contract(
            conn, "task-deploy", workdir,
            goal="Deploy to production",
            priority=5.0,
            allowed_actions=["deploy", "terminal"],
            dependencies=["task-infra"],
            updated_at=2.0,
        )

        # task-report: depends on task-infra, reversible, no external effects
        _add_task_with_contract(
            conn, "task-report", workdir,
            goal="Generate status report",
            priority=5.0,
            allowed_actions=["read_file", "write_file"],
            dependencies=["task-infra"],
            updated_at=3.0,
        )

        # task-cleanup: depends on task-deploy, irreversible (delete)
        _add_task_with_contract(
            conn, "task-cleanup", workdir,
            goal="Clean up temp files",
            priority=5.0,
            allowed_actions=["delete", "remove"],
            dependencies=["task-deploy"],
            updated_at=4.0,
        )

        print(f"   Created 4 tasks in scope {workdir}")
        task_ids = ["task-infra", "task-deploy", "task-report", "task-cleanup"]
        for tid in task_ids:
            row = conn.execute(
                "SELECT task_id, state FROM ctl_task WHERE task_id=?", (tid,)
            ).fetchone()
            print(f"   {row['task_id']}: state={row['state']}")

        # ---- Step 2: Sync to planning graph ----
        print("\n2. Syncing to planning graph via PlanningControllerBridge...")
        bridge = PlanningControllerBridge(
            state_db_path=state_db,
            ladybug_path=ladybug_db,
            lancedb_path=lancedb_path,
        )
        stats = bridge.sync_all_tasks()
        print(f"   Sync stats: {stats}")
        assert stats["synced"] == 4, f"Expected 4 synced, got {stats}"

        # Verify dependency edges in graph
        deps_deploy = bridge.get_task_dependencies("task-deploy")
        deps_report = bridge.get_task_dependencies("task-report")
        deps_cleanup = bridge.get_task_dependencies("task-cleanup")
        deps_infra = bridge.get_task_dependencies("task-infra")
        print(f"   task-infra deps:   {deps_infra}")
        print(f"   task-deploy deps:  {deps_deploy}")
        print(f"   task-report deps:  {deps_report}")
        print(f"   task-cleanup deps: {deps_cleanup}")
        assert deps_infra == [], "task-infra should have no deps"
        assert deps_deploy == ["task-infra"], f"Expected ['task-infra'], got {deps_deploy}"
        assert deps_report == ["task-infra"], f"Expected ['task-infra'], got {deps_report}"
        assert deps_cleanup == ["task-deploy"], f"Expected ['task-deploy'], got {deps_cleanup}"

        # Inject bridge into queue for graph-first dep resolution
        Q.set_bridge(bridge)

        # ---- Step 3: Human goes to sleep ----
        print("\n3. Simulating human going to sleep...")
        # Record activity far in the past → sleeping
        human_presence.record_activity(time.time() - 20000)  # > SLEEP_THRESHOLD_S
        sleeping = human_presence.is_sleeping()
        available = human_presence.available()
        print(f"   is_sleeping()={sleeping}, available()={available}")
        assert sleeping is True, "Human should be sleeping"
        assert available is False, "Human should not be available"

        # ---- Step 4: Forecast predicts approval likelihood ----
        print("\n4. Computing approval forecasts...")
        forecasts = {}
        for tid in task_ids:
            fc = forecast.compute_approval_forecast(conn, tid)
            forecasts[tid] = fc
            print(f"   {tid}: score={fc['score']:.3f}, confidence={fc['confidence']:.3f}, "
                  f"reversible={fc['reversible']}")
            for b in fc["basis"]:
                print(f"      - {b}")

        # Verify reversibility classification
        assert forecasts["task-infra"]["reversible"] is True, \
            "task-infra (read_file) should be reversible"
        assert forecasts["task-report"]["reversible"] is True, \
            "task-report (read/write_file) should be reversible"
        assert forecasts["task-deploy"]["reversible"] is False, \
            "task-deploy (deploy) should be irreversible"
        assert forecasts["task-cleanup"]["reversible"] is False, \
            "task-cleanup (delete/remove) should be irreversible"

        # Verify score ordering: high-quality reversible > low-quality irreversible
        assert forecasts["task-infra"]["score"] > forecasts["task-deploy"]["score"], \
            "High-quality reversible should score higher than low-quality irreversible"

        # ---- Step 5: Queue adjusts priority (human absent) ----
        print("\n5. Queue priority adjustment (human absent)...")

        def get_eligible():
            return Q.eligible(conn, workdir)

        # With human absent, B4 adaptive priority kicks in
        eligible_absent = _with_presence(False, get_eligible)
        print(f"   Eligible (human absent): {len(eligible_absent)} tasks")
        for t in eligible_absent:
            print(f"     {t['task_id']}: priority={t['priority']:.1f}")

        # Check that predictive branches were recorded
        branch_rows = conn.execute(
            "SELECT * FROM ctl_predictive_branch"
        ).fetchall()
        print(f"   Predictive branches recorded: {len(branch_rows)}")
        for br in branch_rows:
            conds = json.loads(br["scenario_conditions"])
            print(f"     {br['forecast_id']}: outcome={conds['outcome']}, "
                  f"reversible={conds['reversible']}, "
                  f"base={conds['base_priority']}, adjusted={conds['adjusted_priority']}")

        # Verify boost/defer outcomes
        boost_branches = [
            br for br in branch_rows
            if json.loads(br["scenario_conditions"])["outcome"] == "boost"
        ]
        defer_branches = [
            br for br in branch_rows
            if json.loads(br["scenario_conditions"])["outcome"] == "defer"
        ]
        print(f"   Boost branches: {len(boost_branches)}")
        print(f"   Defer branches: {len(defer_branches)}")

        # At minimum, task-infra (reversible, decent score) should be boosted
        # if its score >= FORECAST_THRESHOLD
        infra_score = forecasts["task-infra"]["score"]
        if infra_score >= Q.FORECAST_THRESHOLD:
            assert len(boost_branches) >= 1, \
                "task-infra (reversible, score>=threshold) should have a boost branch"
            print(f"   ✅ Boost verified for task-infra (score={infra_score:.3f})")

        # ---- Step 6: Verify eligible tasks reflect new priorities ----
        print("\n6. Verifying priority ordering reflects adjustments...")

        # Build priority map from eligible results
        prios_absent = {t["task_id"]: t["priority"] for t in eligible_absent}
        print(f"   Priority map (absent): {prios_absent}")

        # Reversible tasks that were boosted should have priority > 5.0
        for tid in ["task-infra", "task-report"]:
            if tid in prios_absent:
                fc = forecasts[tid]
                if fc["reversible"] and fc["score"] >= Q.FORECAST_THRESHOLD:
                    expected = 5.0 + Q.BOOST_PENALTY
                    assert abs(prios_absent[tid] - expected) < 1e-9, \
                        f"{tid} should be boosted to {expected}, got {prios_absent[tid]}"
                    print(f"   ✅ {tid}: boosted to {prios_absent[tid]:.1f}")
                elif not fc["reversible"] and fc["score"] < Q.FORECAST_THRESHOLD:
                    expected = 5.0 - Q.BOOST_PENALTY
                    assert abs(prios_absent[tid] - expected) < 1e-9, \
                        f"{tid} should be deferred to {expected}, got {prios_absent[tid]}"
                    print(f"   ✅ {tid}: deferred to {prios_absent[tid]:.1f}")

        # Verify ordering: boosted tasks come before unboosted ones
        if len(eligible_absent) >= 2:
            ordered_ids = [t["task_id"] for t in eligible_absent]
            print(f"   Ordering: {ordered_ids}")
            # All boosted tasks should appear before all non-boosted
            prios = [(t["task_id"], t["priority"]) for t in eligible_absent]
            for i in range(len(prios) - 1):
                assert prios[i][1] >= prios[i + 1][1], \
                    f"Priority ordering violated: {prios}"
                print("   ✅ Priority ordering verified (descending)")

        # ---- Step 6b: Verify human-present case has NO adjustments ----
        print("\n6b. Verifying human-present case (no adjustments)...")
        eligible_present = _with_presence(True, get_eligible)
        prios_present = {t["task_id"]: t["priority"] for t in eligible_present}
        print(f"   Priority map (present): {prios_present}")

        # All priorities should be base (5.0) when human is present
        for tid, p in prios_present.items():
            assert abs(p - 5.0) < 1e-9, \
                f"{tid} should be 5.0 when human present, got {p}"
        print("   ✅ All priorities unchanged when human present")

        # ---- Step 7: Task completes → auto-sync to graph ----
        print("\n7. Completing task-infra and syncing to graph...")

        # Transition task-infra to completed
        model.set_task_state(conn, "task-infra", "completed")
        row = conn.execute(
            "SELECT state FROM ctl_task WHERE task_id='task-infra'"
        ).fetchone()
        print(f"   task-infra state: {row['state']}")
        assert row["state"] == "completed"

        # Sync the completed task to the graph
        sync_ok = bridge.sync_task("task-infra")
        print(f"   sync_task('task-infra'): {sync_ok}")
        assert sync_ok is True

        # Verify graph reflects the completion
        graph_stats = bridge.get_stats()
        print(f"   Graph stats after sync: {graph_stats}")
        assert graph_stats["graph"]["tasks"] == 4
        assert graph_stats["graph"]["blocked_by_rels"] == 3

        # Re-check eligible: task-deploy and task-report should now be unblocked
        # (their dep task-infra is completed)
        eligible_after = _with_presence(False, get_eligible)
        eligible_ids_after = {t["task_id"] for t in eligible_after}
        print(f"   Eligible after task-infra completed: {eligible_ids_after}")

        # task-infra is completed, shouldn't appear in ready/running eligible
        assert "task-infra" not in eligible_ids_after, \
            "task-infra (completed) should not appear in eligible"
        # task-deploy depends on task-infra (now completed) → should be eligible
        assert "task-deploy" in eligible_ids_after, \
            "task-deploy should be eligible after task-infra completed"
        # task-report depends on task-infra (now completed) → should be eligible
        assert "task-report" in eligible_ids_after, \
            "task-report should be eligible after task-infra completed"
        # task-cleanup depends on task-deploy (not completed) → still blocked
        assert "task-cleanup" not in eligible_ids_after, \
            "task-cleanup should still be blocked (depends on task-deploy)"

        # Now complete task-deploy and verify task-cleanup unblocks
        print("\n   Completing task-deploy...")
        model.set_task_state(conn, "task-deploy", "completed")
        bridge.sync_task("task-deploy")

        eligible_after_2 = _with_presence(False, get_eligible)
        eligible_ids_after_2 = {t["task_id"] for t in eligible_after_2}
        print(f"   Eligible after task-deploy completed: {eligible_ids_after_2}")

        assert "task-cleanup" in eligible_ids_after_2, \
            "task-cleanup should be eligible after task-deploy completed"
        assert "task-deploy" not in eligible_ids_after_2, \
            "task-deploy (completed) should not appear in eligible"

        print("\n   ✅ Full dependency chain resolution verified")

        # ---- Cleanup ----
        conn.close()
        bridge.graph.close()

        print("\n" + "=" * 70)
        print("✅ Phase C Task C1 — ALL INTEGRATION TESTS PASSED")
        print("=" * 70)


def main():
    test_full_autonomy_flow()


if __name__ == "__main__":
    main()