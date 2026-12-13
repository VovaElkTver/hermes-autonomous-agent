"""
Gateway Skill Lifecycle Management

Manages the lifecycle of skills: selection evaluation, failure detection,
and synthesis triggers.

Version: 1.0
Date: 2026-12-08
"""

import os
import sqlite3
import json
from datetime import datetime
from typing import Dict, List, Optional, Any
from pathlib import Path


class LifecycleManager:
    """
    Skill lifecycle management system.
    
    Responsibilities:
    - Log selection evaluations
    - Detect failure patterns
    - Trigger skill synthesis when needed
    - Track skill gaps
    """
    
    # Complexity stems for synthesis detection (Russian + English)
    COMPLEXITY_STEMS = {
        'архитект': 1.0, 'archit': 1.0,
        'оптимиз': 1.0, 'optim': 1.0,
        'исслед': 1.0, 'research': 1.0,
        'анализ': 1.0, 'analyz': 1.0,
        'систем': 0.5, 'system': 0.5,
        'механизм': 0.5, 'mechan': 0.5,
        'интеграц': 0.8, 'integrat': 0.8,
        'реализац': 0.8, 'implement': 0.8
    }
    
    # Gap detection phrases
    GAP_PHRASES = [
        'нет скилла', 'no skill', 'не хватает', 'missing skill',
        'нужен новый', 'need new', 'отсутствует', 'absent',
        'не могу найти', 'cannot find', 'не существует', 'does not exist'
    ]
    
    # Novel domains that might need new skills
    NOVEL_DOMAINS = [
        'lancedb', 'embedding', 'vector', 'ml', 'ai',
        'rag', 'retrieval', 'knowledge graph', 'ontology'
    ]
    
    def __init__(self, db_path: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "lifecycle_management.db")):
        """
        Initialize lifecycle manager.
        
        Args:
            db_path: Path to lifecycle database
        """
        self.db_path = db_path
        self._init_db()
    
    def _init_db(self):
        """Initialize database schema"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # Selection log (extended from selection_strategies)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS selection_evaluation (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                session_id TEXT,
                query TEXT NOT NULL,
                selected_skill TEXT NOT NULL,
                strategy TEXT NOT NULL,
                confidence REAL,
                result_status TEXT,
                error_message TEXT,
                execution_time REAL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Failure patterns
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS failure_patterns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pattern_hash TEXT UNIQUE,
                skill_name TEXT,
                error_type TEXT,
                description TEXT,
                frequency INTEGER DEFAULT 1,
                first_seen TEXT,
                last_seen TEXT,
                example_queries TEXT,
                suggested_action TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Synthesis triggers
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS synthesis_triggers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                trigger_type TEXT NOT NULL,
                query TEXT NOT NULL,
                complexity_score REAL,
                gap_detected BOOLEAN,
                confidence REAL,
                skill_spec TEXT,
                status TEXT DEFAULT 'pending',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Skill gaps
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS skill_gaps (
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
        
        # Indexes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_timestamp ON selection_evaluation(timestamp)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_skill ON selection_evaluation(selected_skill)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_status ON selection_evaluation(result_status)")
        
        conn.commit()
        conn.close()
    
    def log_selection(
        self,
        query: str,
        selected_skill: str,
        strategy: str,
        confidence: float,
        session_id: str | None = None
    ) -> int:
        """
        Log a skill selection.
        
        Args:
            query: User query
            selected_skill: Selected skill name
            strategy: Selection strategy used
            confidence: Selection confidence (0.0-1.0)
            session_id: Optional session ID
            
        Returns:
            Selection log ID
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO selection_evaluation
            (timestamp, session_id, query, selected_skill, strategy, confidence)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            datetime.now().isoformat(),
            session_id,
            query,
            selected_skill,
            strategy,
            confidence
        ))
        
        conn.commit()
        selection_id = cursor.lastrowid
        conn.close()
        
        return selection_id
    
    def log_result(
        self,
        selection_id: int,
        status: str,
        error_message: str | None = None,
        execution_time: float | None = None
    ):
        """
        Log selection result.
        
        Args:
            selection_id: Selection ID
            status: Result status (success/failed/partial)
            error_message: Error message if failed
            execution_time: Execution time in seconds
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        cursor.execute("""
            UPDATE selection_evaluation
            SET result_status = ?, error_message = ?, execution_time = ?
            WHERE id = ?
        """, (status, error_message, execution_time, selection_id))
        
        conn.commit()
        conn.close()
        
        # Check for failure patterns if failed
        if status == 'failed' and error_message:
            self._detect_failure_pattern(
                selection_id,
                error_message
            )
    
    def record_failure_pattern(self, skill: str, error_message: str, query: str = "") -> None:
        """Record a failure pattern by explicit (skill, error) — no selection_evaluation
        lookup. Cross-stack writers (run_turn outcome path) hold SelectionStrategies
        selection ids, which do not exist in this stack's selection_evaluation table;
        this entry point records the pattern without that dependency.
        """
        if not error_message:
            return
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        # Create pattern hash
        import hashlib
        pattern_key = f"{skill}:{error_message[:50]}"
        pattern_hash = hashlib.md5(pattern_key.encode()).hexdigest()

        # Check if pattern exists
        cursor.execute("""
            SELECT id, frequency FROM failure_patterns WHERE pattern_hash = ?
        """, (pattern_hash,))

        existing = cursor.fetchone()

        if existing:
            # Update frequency
            pattern_id, freq = existing
            cursor.execute("""
                UPDATE failure_patterns
                SET frequency = ?, last_seen = ?
                WHERE id = ?
            """, (freq + 1, datetime.now().isoformat(), pattern_id))
        else:
            # Create new pattern
            cursor.execute("""
                INSERT INTO failure_patterns
                (pattern_hash, skill_name, error_type, description, frequency,
                 first_seen, last_seen, example_queries, suggested_action)
                VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)
            """, (
                pattern_hash,
                skill,
                'error',
                error_message[:100],
                datetime.now().isoformat(),
                datetime.now().isoformat(),
                json.dumps([query]),
                'Review skill implementation or create alternative'
            ))

        conn.commit()
        conn.close()

        # Check if we should trigger synthesis
        if existing and existing[1] >= 3:
            self._trigger_synthesis_from_failure(pattern_hash, skill, error_message)

    def _detect_failure_pattern(self, selection_id: int, error_message: str):
        """
        Detect if this failure matches a known pattern.
        
        Args:
            selection_id: Selection ID
            error_message: Error message
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # Get selection details
        cursor.execute("""
            SELECT query, selected_skill FROM selection_evaluation WHERE id = ?
        """, (selection_id,))
        
        row = cursor.fetchone()
        if not row:
            conn.close()
            return
        
        query, skill = row
        conn.close()
        self.record_failure_pattern(skill, error_message, query)
    
    def _trigger_synthesis_from_failure(self, pattern_hash: str, skill: str, error: str):
        """Trigger synthesis due to repeated failures"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # Get example queries
        cursor.execute("""
            SELECT example_queries FROM failure_patterns WHERE pattern_hash = ?
        """, (pattern_hash,))
        
        row = cursor.fetchone()
        queries = json.loads(row[0]) if row and row[0] else []
        
        cursor.execute("""
            INSERT INTO synthesis_triggers
            (timestamp, trigger_type, query, complexity_score, gap_detected,
             confidence, skill_spec, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            datetime.now().isoformat(),
            'repeated_failure',
            queries[0] if queries else f"Failed: {skill}",
            0.0,
            False,
            0.9,
            json.dumps({
                'skill_name': f"{skill}_improved",
                'reason': f"Repeated failures in {skill}",
                'error_pattern': error[:100]
            }),
            'pending'
        ))
        
        conn.commit()
        conn.close()
    
    def should_trigger_synthesis(
        self,
        query: str,
        context: str | None = None,
        failure_history: list[dict] | None = None,
        agent_context: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        """
        Check if synthesis should be triggered, with identity awareness.
        
        Identity influences:
        - role='expert': lower threshold for triggering synthesis
        - role='assistant': higher threshold (only for clear needs)
        - values=['thorough','analytical']: prefer triggering synthesis early
        - values=['simple','minimalist']: higher threshold
        
        Args:
            query: User query
            context: Optional context
            failure_history: List of previous failures
            agent_context: Optional agent identity (name, role, values)
            
        Returns:
            Dict with should_synthesize flag and details
        """
        query_lower = query.lower()
        
        # Check complexity
        complexity_score = sum(
            weight for stem, weight in self.COMPLEXITY_STEMS.items()
            if stem in query_lower
        )
        
        # Check for explicit gap
        gap_detected = any(phrase in query_lower for phrase in self.GAP_PHRASES)
        
        # Check for novel domains
        novel_domain = any(domain in query_lower for domain in self.NOVEL_DOMAINS)
        
        # Check failure history
        recent_failures = 0
        if failure_history:
            recent_failures = sum(1 for f in failure_history if f.get('status') == 'failed')
        
        # Identity-based threshold adjustment
        complexity_threshold = 1.0  # Default
        failure_threshold = 3       # Default
        
        if agent_context:
            role = agent_context.get('identity_role', '')
            values = agent_context.get('identity_values', [])
            
            # Role-based threshold
            if role == 'expert':
                # Experts proactively synthesize when they see complexity
                complexity_threshold = 0.7
            elif role == 'assistant':
                # Assistants are more conservative
                complexity_threshold = 1.2
            elif role == 'analyst':
                # Analysts trigger for research-like queries
                complexity_threshold = 0.8
            
            # Values-based threshold
            if 'thorough' in values or 'analytical' in values:
                # Thorough agents trigger synthesis earlier
                complexity_threshold -= 0.2
                failure_threshold = 2
            
            if 'minimalist' in values or 'simple' in values:
                # Minimalist agents only trigger for clear needs
                complexity_threshold += 0.3
                failure_threshold = 4
        
        # Decision logic
        should_synthesize = (
            complexity_score >= complexity_threshold or
            gap_detected or
            novel_domain or
            recent_failures >= failure_threshold
        )
        
        confidence = 0.0
        if complexity_score >= complexity_threshold:
            confidence += 0.4
        if gap_detected:
            confidence += 0.3
        if novel_domain:
            confidence += 0.2
        if recent_failures >= failure_threshold:
            confidence += 0.3
        
        confidence = min(confidence, 1.0)
        
        result = {
            'should_synthesize': should_synthesize,
            'complexity_score': complexity_score,
            'complexity_threshold': complexity_threshold,
            'gap_detected': gap_detected,
            'novel_domain': novel_domain,
            'recent_failures': recent_failures,
            'confidence': confidence,
            'identity_aware': bool(agent_context)
        }
        
        # Log trigger if needed
        if should_synthesize:
            self._log_synthesis_trigger(query, result)
        
        return result
    
    def _log_synthesis_trigger(self, query: str, result: dict[str, Any]):
        """Log synthesis trigger"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # Generate skill spec
        skill_spec = self._generate_skill_spec(query, result)
        
        cursor.execute("""
            INSERT INTO synthesis_triggers
            (timestamp, trigger_type, query, complexity_score, gap_detected,
             confidence, skill_spec, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            datetime.now().isoformat(),
            'complexity_or_gap',
            query,
            result['complexity_score'],
            result['gap_detected'],
            result['confidence'],
            json.dumps(skill_spec),
            'pending'
        ))
        
        conn.commit()
        conn.close()
    
    def _generate_skill_spec(self, query: str, result: dict[str, Any]) -> dict[str, Any]:
        """Generate skill specification"""
        return {
            'name': f"synthesized_skill_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
            'trigger_query': query,
            'complexity': result['complexity_score'],
            'gap_type': 'explicit' if result['gap_detected'] else 'implicit',
            'confidence': result['confidence'],
            'timestamp': datetime.now().isoformat()
        }
    
    def get_failure_statistics(self) -> dict[str, Any]:
        """Get failure statistics"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # Total failures
        cursor.execute("""
            SELECT COUNT(*) FROM selection_evaluation WHERE result_status = 'failed'
        """)
        total_failures = cursor.fetchone()[0]
        
        # By skill
        cursor.execute("""
            SELECT selected_skill, COUNT(*) as count
            FROM selection_evaluation
            WHERE result_status = 'failed'
            GROUP BY selected_skill
            ORDER BY count DESC
            LIMIT 10
        """)
        
        by_skill = {row[0]: row[1] for row in cursor.fetchall()}
        
        # Repeated patterns
        cursor.execute("""
            SELECT COUNT(*) FROM failure_patterns WHERE frequency >= 3
        """)
        repeated_patterns = cursor.fetchone()[0]
        
        conn.close()
        
        return {
            'total_failures': total_failures,
            'failures_by_skill': by_skill,
            'repeated_patterns': repeated_patterns
        }
    
    def get_pending_synthesis_triggers(self) -> list[dict[str, Any]]:
        """Get pending synthesis triggers"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT id, timestamp, trigger_type, query, confidence, skill_spec
            FROM synthesis_triggers
            WHERE status = 'pending'
            ORDER BY confidence DESC
            LIMIT 20
        """)
        
        triggers = []
        for row in cursor.fetchall():
            triggers.append({
                'id': row[0],
                'timestamp': row[1],
                'trigger_type': row[2],
                'query': row[3],
                'confidence': row[4],
                'skill_spec': json.loads(row[5]) if row[5] else None
            })
        
        conn.close()
        return triggers


# Global instance
_lifecycle_manager: Optional[LifecycleManager] = None


def init_lifecycle_system(db_path: str | None = None):
    """
    Initialize lifecycle management system.
    
    Args:
        db_path: Optional database path
    """
    global _lifecycle_manager
    if db_path is None:
        db_path = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "lifecycle_management.db")
    _lifecycle_manager = LifecycleManager(db_path)


def get_lifecycle_manager() -> Optional["LifecycleManager"]:
    """Singleton accessor; initializes with the default lifecycle DB on first use."""
    global _lifecycle_manager
    if _lifecycle_manager is None:
        init_lifecycle_system()
    return _lifecycle_manager


def log_selection_and_check(query: str, selected_skill: str, strategy: str,
                          confidence: float, session_id: str | None = None) -> int:
    """
    Log selection and check if synthesis needed.
    
    Args:
        query: User query
        selected_skill: Selected skill
        strategy: Strategy used
        confidence: Confidence score
        session_id: Optional session ID
        
    Returns:
        Selection ID
    """
    if _lifecycle_manager is None:
        return -1
    
    selection_id = _lifecycle_manager.log_selection(
        query, selected_skill, strategy, confidence, session_id
    )
    
    return selection_id


def check_synthesis_needed(
    query: str, 
    context: str | None = None,
    agent_context: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    """Check if synthesis is needed for query (identity-aware)"""
    if _lifecycle_manager is None:
        return {'should_synthesize': False, 'confidence': 0.0}
    
    return _lifecycle_manager.should_trigger_synthesis(
        query, 
        context,
        agent_context=agent_context
    )


def get_lifecycle_statistics() -> dict[str, Any]:
    """Get lifecycle statistics"""
    if _lifecycle_manager is None:
        return {'total_failures': 0, 'failures_by_skill': {}, 'repeated_patterns': 0}
    
    return _lifecycle_manager.get_failure_statistics()
