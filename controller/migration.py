"""Phase B Task B1 — Migration: forecast + predictive branch tables.

Creates ctl_forecast and ctl_predictive_branch in state.db following the
canonical SCHEMA_SQL pattern (hermes_state_common). These tables support
predictive analytics and forecasting capabilities in the controller layer.

Tables:
- ctl_forecast: Stores forecast records with predictions, confidence, and metadata
- ctl_predictive_branch: Tracks predictive branching paths for scenario analysis

Migration is idempotent — safe to run multiple times.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path


MIGRATION_SQL = """
-- Forecast records: predictions with confidence intervals and metadata
CREATE TABLE IF NOT EXISTS ctl_forecast (
  forecast_id TEXT PRIMARY KEY,
  task_id TEXT,
  scope TEXT NOT NULL,
  metric TEXT NOT NULL,
  forecast_value REAL NOT NULL,
  confidence_lower REAL,
  confidence_upper REAL,
  confidence_level REAL DEFAULT 0.95,
  forecast_time REAL NOT NULL,
  horizon REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  metadata TEXT,
  FOREIGN KEY (task_id) REFERENCES ctl_task(task_id)
);

CREATE INDEX IF NOT EXISTS idx_forecast_task ON ctl_forecast(task_id);
CREATE INDEX IF NOT EXISTS idx_forecast_scope_metric ON ctl_forecast(scope, metric);
CREATE INDEX IF NOT EXISTS idx_forecast_time ON ctl_forecast(forecast_time);

-- Predictive branches: scenario analysis and branching predictions
CREATE TABLE IF NOT EXISTS ctl_predictive_branch (
  branch_id TEXT PRIMARY KEY,
  forecast_id TEXT NOT NULL,
  parent_branch_id TEXT,
  branch_label TEXT NOT NULL,
  probability REAL NOT NULL,
  expected_value REAL,
  scenario_conditions TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  metadata TEXT,
  FOREIGN KEY (forecast_id) REFERENCES ctl_forecast(forecast_id),
  FOREIGN KEY (parent_branch_id) REFERENCES ctl_predictive_branch(branch_id)
);

CREATE INDEX IF NOT EXISTS idx_branch_forecast ON ctl_predictive_branch(forecast_id);
CREATE INDEX IF NOT EXISTS idx_branch_parent ON ctl_predictive_branch(parent_branch_id);
CREATE INDEX IF NOT EXISTS idx_branch_status ON ctl_predictive_branch(status);
"""


def migrate(state_db_path: Path) -> None:
    """Apply Phase B forecast tables migration to state.db.

    Idempotent: uses IF NOT EXISTS for all table and index creation.
    """
    conn = sqlite3.connect(str(state_db_path))
    try:
        conn.executescript(MIGRATION_SQL)
        conn.commit()
    finally:
        conn.close()


def verify_migration(state_db_path: Path) -> dict:
    """Verify that the migration was applied successfully.

    Returns dict with:
    - tables_exist: dict mapping table_name -> bool
    - indexes_exist: dict mapping index_name -> bool
    """
    conn = sqlite3.connect(str(state_db_path))
    try:
        result = {"tables_exist": {}, "indexes_exist": {}}
        
        # Check tables
        for table in ["ctl_forecast", "ctl_predictive_branch"]:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table,)
            )
            result["tables_exist"][table] = cursor.fetchone() is not None
        
        # Check indexes
        expected_indexes = [
            "idx_forecast_task",
            "idx_forecast_scope_metric",
            "idx_forecast_time",
            "idx_branch_forecast",
            "idx_branch_parent",
            "idx_branch_status",
        ]
        for idx in expected_indexes:
            cursor = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name=?",
                (idx,)
            )
            result["indexes_exist"][idx] = cursor.fetchone() is not None
        
        return result
    finally:
        conn.close()


if __name__ == "__main__":
    # CLI entry point for testing the migration
    import sys
    from hermes_constants import get_hermes_home
    
    db_path = get_hermes_home() / "state.db"
    print(f"Applying migration to: {db_path}")
    migrate(db_path)
    
    print("Verifying migration...")
    result = verify_migration(db_path)
    
    print("\nMigration Status:")
    print(f"Tables: {result['tables_exist']}")
    print(f"Indexes: {result['indexes_exist']}")
    
    all_good = all(result["tables_exist"].values()) and all(result["indexes_exist"].values())
    sys.exit(0 if all_good else 1)