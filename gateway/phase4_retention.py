"""Phase-4 retention policy (T5).

Caps sqlite tables and _session_messages deque to prevent unbounded growth.
"""

import os
import sqlite3
import logging
from collections import deque
from typing import Any

logger = logging.getLogger(__name__)

# Retention caps (explicit, not heuristic)
MAX_SESSION_MESSAGES = 100  # per session
MAX_SELECTION_LOG_ROWS = 10000  # selection_log table
MAX_EMOTION_CONTEXT_ROWS = 50000  # emotional_context table
MAX_REFLECTIONS_ROWS = 10000  # emotional_reflections table
MAX_LIFECYCLE_EVENTS_ROWS = 10000  # lifecycle_events table


def cap_session_messages(session_messages: dict[str, list[dict]], max_per_session: int = MAX_SESSION_MESSAGES) -> dict[str, deque]:
    """Convert session_messages dict to capped deques (T5: leak fix).
    
    Args:
        session_messages: session_id -> list of messages
        max_per_session: max messages per session (default 100)
    
    Returns:
        session_id -> deque(maxlen=max_per_session)
    """
    capped = {}
    for session_id, messages in session_messages.items():
        capped[session_id] = deque(messages, maxlen=max_per_session)
    return capped


def enforce_retention(db_path: str, table_name: str, max_rows: int) -> int:
    """Enforce retention on a sqlite table (DELETE oldest rows beyond cap).
    
    Args:
        db_path: Path to sqlite database
        table_name: Table name
        max_rows: Maximum rows to keep
    
    Returns:
        Number of rows deleted (0 if under cap)
    """
    if not os.path.exists(db_path):
        return 0
    
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        
        # Count current rows
        cursor.execute(f"SELECT COUNT(*) FROM {table_name}")
        count = cursor.fetchone()[0]
        
        if count <= max_rows:
            conn.close()
            return 0
        
        # Delete oldest rows (assuming timestamp/created_at column exists)
        # If no timestamp column, delete by rowid (arbitrary but bounded)
        try:
            cursor.execute(f"DELETE FROM {table_name} WHERE rowid NOT IN (SELECT rowid FROM {table_name} ORDER BY created_at DESC LIMIT ?)", (max_rows,))
        except sqlite3.OperationalError:
            # Fallback: no created_at column — delete by rowid
            cursor.execute(f"DELETE FROM {table_name} WHERE rowid NOT IN (SELECT rowid FROM {table_name} ORDER BY rowid DESC LIMIT ?)", (max_rows,))
        
        deleted = count - max_rows
        conn.commit()
        conn.close()
        
        logger.info(f"Retention enforced on {table_name}: deleted {deleted} rows (cap {max_rows})")
        return deleted
    
    except Exception as e:
        logger.warning(f"Failed to enforce retention on {table_name}: {e}")
        return 0


def enforce_all_phase4_retention(hermes_home: str | None = None) -> dict[str, int]:
    """Enforce retention on all phase-4 sqlite databases.
    
    Args:
        hermes_home: HERMES_HOME path (default: env or ~/.hermes)
    
    Returns:
        Dict of table_name -> rows_deleted
    """
    if hermes_home is None:
        hermes_home = os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")
    
    cache_dir = os.path.join(hermes_home, "cache")
    deleted = {}
    
    # layer_separation: selection_evaluation.db (selection_log table)
    sel_db = os.path.join(cache_dir, "selection_evaluation.db")
    deleted["selection_log"] = enforce_retention(sel_db, "selection_log", MAX_SELECTION_LOG_ROWS)
    
    # layer_separation: emotional_context.db (emotional_context table)
    emo_db = os.path.join(cache_dir, "emotional_context.db")
    deleted["emotional_context"] = enforce_retention(emo_db, "emotional_context", MAX_EMOTION_CONTEXT_ROWS)
    
    # selection_strategies: selection_evaluation.db (same as layer_separation, shared)
    # Already handled above (same DB)
    
    # two_process_architecture: emotional_reflections.db (emotional_reflections table)
    ref_db = os.path.join(cache_dir, "emotional_reflections.db")
    deleted["emotional_reflections"] = enforce_retention(ref_db, "emotional_reflections", MAX_REFLECTIONS_ROWS)
    
    # lifecycle_manager: lifecycle.db (lifecycle_events table)
    life_db = os.path.join(cache_dir, "lifecycle.db")
    deleted["lifecycle_events"] = enforce_retention(life_db, "lifecycle_events", MAX_LIFECYCLE_EVENTS_ROWS)
    
    return deleted
