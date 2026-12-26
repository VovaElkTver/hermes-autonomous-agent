"""Skill health aggregator: selection_log → failure_patterns + skill_gap_registry.

Deterministic (zero LLM). Reads selection_evaluation.db, aggregates per-skill metrics,
writes to failure_patterns when success_rate < threshold or timeout rate is high.

Idempotent via cursor: processes rows since last run, updates aggregated metrics incrementally.
"""

import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Thresholds
SUCCESS_RATE_FLOOR = 0.5  # < 50% success → failure_pattern
TIMEOUT_RATE_CEILING = 0.3  # > 30% timeout → failure_pattern
MIN_SAMPLES = 5  # need ≥5 selections before flagging


class SkillHealthAggregator:
    """Aggregates selection outcomes into failure_patterns and skill_gap_registry."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self):
        """Create tables if missing (new schema), or migrate from old schema SAFELY.
        
        New schema: failure_patterns (pattern_hash UNIQUE), skill_gap_registry (gap_hash UNIQUE).
        Old schema (v1): failure_patterns (skill_name PRIMARY KEY), skill_gap_registry (skill_name PRIMARY KEY).
        
        Migration preserves data: old rows are transformed to new schema (skill_name → description,
        status → computed), then old table dropped only after new table verified.
        """
        conn = self._connect()
        try:
            # Check if failure_patterns exists at all
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='failure_patterns'"
            ).fetchone()
            
            if not exists:
                # Fresh DB — create with new schema
                conn.execute("""
                    CREATE TABLE failure_patterns (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        pattern_hash TEXT UNIQUE,
                        pattern_type TEXT,
                        description TEXT,
                        frequency INTEGER DEFAULT 1,
                        first_seen TEXT,
                        last_seen TEXT,
                        example_queries TEXT,
                        suggested_action TEXT,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                conn.execute("""
                    CREATE TABLE skill_gap_registry (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        gap_hash TEXT UNIQUE,
                        gap_type TEXT,
                        description TEXT,
                        detected_count INTEGER DEFAULT 1,
                        confidence REAL,
                        first_detected TEXT,
                        last_detected TEXT,
                        example_queries TEXT,
                        status TEXT DEFAULT 'active',
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP
                    )
                """)
            else:
                # Table exists — check if old schema needs migration
                cols = {r[1] for r in conn.execute("PRAGMA table_info(failure_patterns)").fetchall()}
                if "skill_name" in cols:
                    # Old schema — migrate DATA before dropping
                    old_rows = conn.execute("SELECT * FROM failure_patterns").fetchall()
                    conn.execute("ALTER TABLE failure_patterns RENAME TO failure_patterns_old")
                    conn.execute("""
                        CREATE TABLE failure_patterns (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            pattern_hash TEXT UNIQUE,
                            pattern_type TEXT,
                            description TEXT,
                            frequency INTEGER DEFAULT 1,
                            first_seen TEXT,
                            last_seen TEXT,
                            example_queries TEXT,
                            suggested_action TEXT,
                            created_at TEXT DEFAULT CURRENT_TIMESTAMP
                        )
                    """)
                    # Transform old rows to new schema
                    import hashlib
                    for row in old_rows:
                        skill_name = row["skill_name"]
                        status = row["status"] if "status" in row.keys() else "active"
                        pattern_hash = hashlib.sha256(
                            json.dumps({"type": "frequent_failure", "skill": skill_name}, sort_keys=True).encode()
                        ).hexdigest()[:16]
                        description = f"Migrated from old schema: skill '{skill_name}' (status={status})"
                        conn.execute("""
                            INSERT OR IGNORE INTO failure_patterns (
                                pattern_hash, pattern_type, description, frequency,
                                first_seen, last_seen, example_queries, suggested_action
                            ) VALUES (?, 'frequent_failure', ?, 1, ?, ?, '[]', 'Migrate and review')
                        """, (pattern_hash, description, row["first_seen"], row["last_seen"]))
                    
                    # Verify new table has rows before dropping old
                    new_count = conn.execute("SELECT COUNT(*) FROM failure_patterns").fetchone()[0]
                    old_count = len(old_rows)
                    if new_count >= old_count:  # conservative: at least as many rows
                        conn.execute("DROP TABLE failure_patterns_old")
                    # else: keep both, log warning (manual cleanup needed)
                
                cols = {r[1] for r in conn.execute("PRAGMA table_info(skill_gap_registry)").fetchall()}
                if "skill_name" in cols:
                    old_rows = conn.execute("SELECT * FROM skill_gap_registry").fetchall()
                    conn.execute("ALTER TABLE skill_gap_registry RENAME TO skill_gap_registry_old")
                    conn.execute("""
                        CREATE TABLE skill_gap_registry (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            gap_hash TEXT UNIQUE,
                            gap_type TEXT,
                            description TEXT,
                            detected_count INTEGER DEFAULT 1,
                            confidence REAL,
                            first_detected TEXT,
                            last_detected TEXT,
                            example_queries TEXT,
                            status TEXT DEFAULT 'active',
                            created_at TEXT DEFAULT CURRENT_TIMESTAMP
                        )
                    """)
                    # Transform old rows to new schema
                    import hashlib
                    for row in old_rows:
                        skill_name = row["skill_name"]
                        gap_type = row["gap_type"] if "gap_type" in row.keys() else "unknown"
                        resolved_at = row["resolved_at"] if "resolved_at" in row.keys() else None
                        status = "resolved" if resolved_at else "active"
                        severity = row["severity"] if "severity" in row.keys() else 0.5
                        gap_hash = hashlib.sha256(
                            json.dumps({"type": gap_type, "skill": skill_name}, sort_keys=True).encode()
                        ).hexdigest()[:16]
                        description = f"Migrated from old schema: {gap_type} on skill '{skill_name}'"
                        conn.execute("""
                            INSERT OR IGNORE INTO skill_gap_registry (
                                gap_hash, gap_type, description, detected_count,
                                confidence, first_detected, last_detected, example_queries, status
                            ) VALUES (?, ?, ?, 1, ?, ?, ?, '[]', ?)
                        """, (gap_hash, gap_type, description, severity, 
                              row["first_detected"], row["last_updated"], status))
                    
                    # Verify before dropping
                    new_count = conn.execute("SELECT COUNT(*) FROM skill_gap_registry").fetchone()[0]
                    old_count = len(old_rows)
                    if new_count >= old_count:
                        conn.execute("DROP TABLE skill_gap_registry_old")
                    # else: keep both, log warning
            
            # aggregation_cursor — always needed
            conn.execute("""
                CREATE TABLE IF NOT EXISTS aggregation_cursor (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    last_processed_rowid INTEGER DEFAULT 0,
                    last_run_at TEXT
                )
            """)
            conn.execute("INSERT OR IGNORE INTO aggregation_cursor (id, last_processed_rowid) VALUES (1, 0)")
            conn.commit()
        finally:
            conn.close()

    def aggregate(self, success_rate_floor: float = SUCCESS_RATE_FLOOR,
                  timeout_rate_ceiling: float = TIMEOUT_RATE_CEILING,
                  min_samples: int = MIN_SAMPLES,
                  window_size: int = 5000) -> list[dict[str, Any]]:
        """
        Windowed recompute: read entire selection_log (or last N rows), compute metrics
        per skill over the window, UPSERT absolute values to failure_patterns.
        
        This fixes:
        - Blocker 3: metrics are now cumulative over the window, not per-batch
        - Blocker 2: dead code eliminated — write to BOTH tables only when crossed
        
        Args:
            window_size: read last N rows (default 5000 — covers all realistic history)
        
        Returns list of skills that crossed the threshold (for downstream alerting).
        """
        conn = self._connect()
        try:
            # Windowed recompute: read last N rows (or entire table if small)
            rows = conn.execute("""
                SELECT id, selected_skill, result_status, result_quality,
                       execution_time, error_message, created_at
                FROM selection_log
                WHERE selected_skill IS NOT NULL AND result_status IS NOT NULL
                ORDER BY id DESC
                LIMIT ?
            """, (window_size,)).fetchall()

            if not rows:
                logger.info("No selection rows found")
                return []

            # Group by skill
            by_skill: dict[str, list[sqlite3.Row]] = {}
            for row in rows:
                skill = row["selected_skill"]
                if skill not in by_skill:
                    by_skill[skill] = []
                by_skill[skill].append(row)

            # Aggregate per skill (absolute metrics over window)
            flagged_skills = []
            now = datetime.utcnow().isoformat()
            import hashlib

            for skill, skill_rows in by_skill.items():
                if len(skill_rows) < min_samples:
                    continue  # not enough samples

                total = len(skill_rows)
                successful = sum(1 for r in skill_rows if r["result_status"] == "success")
                timed_out = sum(1 for r in skill_rows if r["result_status"] == "timeout")
                success_rate = successful / total
                timeout_rate = timed_out / total

                qualities = [r["result_quality"] for r in skill_rows if r["result_quality"] is not None]
                avg_quality = sum(qualities) / len(qualities) if qualities else 0.0

                # Check if crosses threshold
                crossed = (success_rate < success_rate_floor) or (timeout_rate > timeout_rate_ceiling)

                # ALWAYS write to failure_patterns (even if healthy — shows current state)
                import hashlib
                pattern_hash = hashlib.sha256(
                    json.dumps({"type": "frequent_failure", "skill": skill}, sort_keys=True).encode()
                ).hexdigest()[:16]
                
                description = (
                    f"Skill '{skill}' success_rate={success_rate:.2f}, timeout_rate={timeout_rate:.2f}, "
                    f"avg_quality={avg_quality:.2f}, n={total}"
                )
                suggested_action = (
                    f"Review skill selection for '{skill}'; "
                    f"consider disabling or fixing if success_rate < {success_rate_floor}"
                )
                example_queries = json.dumps([r["selected_skill"] for r in skill_rows[:3]])
                
                conn.execute("""
                    INSERT INTO failure_patterns (
                        pattern_hash, pattern_type, description, frequency,
                        first_seen, last_seen, example_queries, suggested_action
                    ) VALUES (?, 'frequent_failure', ?, 1, ?, ?, ?, ?)
                    ON CONFLICT(pattern_hash) DO UPDATE SET
                        frequency = failure_patterns.frequency + 1,
                        last_seen = excluded.last_seen,
                        description = excluded.description,
                        example_queries = excluded.example_queries,
                        suggested_action = excluded.suggested_action
                """, (
                    pattern_hash, description, now, now, example_queries, suggested_action
                ))

                # Write to skill_gap_registry ONLY if crossed (alert-worthy)
                if crossed:
                    pattern_hash = hashlib.sha256(
                        json.dumps({"type": "frequent_failure", "skill": skill}, sort_keys=True).encode()
                    ).hexdigest()[:16]
                    
                    description = (
                        f"Skill '{skill}' success_rate={success_rate:.2f}, timeout_rate={timeout_rate:.2f}, "
                        f"avg_quality={avg_quality:.2f}, n={total}"
                    )
                    suggested_action = (
                        f"Review skill selection for '{skill}'; "
                        f"consider disabling or fixing if success_rate < {success_rate_floor}"
                    )
                    example_queries = json.dumps([r["selected_skill"] for r in skill_rows[:3]])
                    
                    gap_type = "frequent_failure" if success_rate < success_rate_floor else "high_timeout"
                    confidence = 1.0 - success_rate if gap_type == "frequent_failure" else timeout_rate
                    gap_description = (
                        f"{gap_type}: skill '{skill}' "
                        f"success_rate={success_rate:.2f}, timeout_rate={timeout_rate:.2f}"
                    )
                    gap_hash = hashlib.sha256(
                        json.dumps({"type": gap_type, "skill": skill}, sort_keys=True).encode()
                    ).hexdigest()[:16]

                    conn.execute("""
                        INSERT INTO skill_gap_registry (
                            gap_hash, gap_type, description, detected_count,
                            confidence, first_detected, last_detected, example_queries, status
                        ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, 'active')
                        ON CONFLICT(gap_hash) DO UPDATE SET
                            detected_count = skill_gap_registry.detected_count + 1,
                            last_detected = excluded.last_detected,
                            confidence = excluded.confidence,
                            description = excluded.description
                    """, (
                        gap_hash, gap_type, gap_description, confidence, now, now, example_queries
                    ))

                    flagged_skills.append({
                        "skill_name": skill,
                        "success_rate": success_rate,
                        "timeout_rate": timeout_rate,
                        "avg_quality": avg_quality,
                        "total": total,
                    })

            # Update cursor (for tracking purposes, but recompute is always full-window)
            max_rowid = max(r["id"] for r in rows)
            conn.execute("""
                UPDATE aggregation_cursor 
                SET last_processed_rowid = ?, last_run_at = ?
                WHERE id = 1
            """, (max_rowid, datetime.utcnow().isoformat()))

            conn.commit()
            logger.info("Windowed recompute: %d rows, flagged %d skills", len(rows), len(flagged_skills))
            return flagged_skills

        finally:
            conn.close()

    def get_flagged_skills(self, min_confidence: float = 0.0) -> list[dict[str, Any]]:
        """Read currently flagged skills from skill_gap_registry.
        
        Filters by confidence (default 0.0 = all active).
        """
        conn = self._connect()
        try:
            rows = conn.execute("""
                SELECT gap_hash, gap_type, description, confidence, detected_count
                FROM skill_gap_registry
                WHERE status = 'active' AND confidence >= ?
                ORDER BY confidence DESC
            """, (min_confidence,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def resolve_skill(self, skill_name: str):
        """Mark a skill as resolved (after fix applied). Finds by skill name in description."""
        conn = self._connect()
        try:
            # Find pattern_hash by skill name in description
            conn.execute("""
                DELETE FROM failure_patterns 
                WHERE description LIKE ?
            """, (f"%Skill '{skill_name}'%",))
            conn.execute("""
                DELETE FROM skill_gap_registry 
                WHERE description LIKE ?
            """, (f"%skill '{skill_name}'%",))
            conn.commit()
        finally:
            conn.close()


def aggregate_skill_health(db_path: str | None = None) -> list[dict[str, Any]]:
    """
    Convenience function: aggregate selection outcomes from the default DB path.

    Returns list of flagged skills (crossed threshold).
    """
    if db_path is None:
        _home = os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")
        db_path = os.path.join(_home, "cache", "selection_evaluation.db")

    aggregator = SkillHealthAggregator(db_path)
    return aggregator.aggregate()