"""
Gateway Skill Selection System

Implements multiple selection strategies (A-E) for skill selection.
Integrates with lifecycle management and emotional context.

Version: 1.0
Date: 2026-12-08
"""

import os
import sqlite3
import json
import random
from datetime import datetime
from typing import Dict, List, Optional, Any
from pathlib import Path


class SelectionStrategies:
    """
    Multiple skill selection strategies.
    
    Strategy A: Random Baseline (control)
    Strategy B: Category Matching (simple)
    Strategy C: Naive Semantic (placeholder)
    Strategy D: Hierarchical (Level 3→2→1)
    Strategy E: Context-aware Hierarchical
    """
    
    # Skill categories mapping
    SKILL_CATEGORIES = {
        'terminal': 'ops',
        'execute_code': 'ops',
        'read_file': 'file',
        'write_file': 'file',
        'patch': 'file',
        'search_files': 'file',
        'web_search': 'web',
        'web_extract': 'web',
        'vision_analyze': 'media',
        'text_to_speech': 'media',
        'browser_exec': 'web',
        'skill_view': 'meta',
        'skill_manage': 'meta'
    }
    
    def __init__(self, db_path: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "selection_evaluation.db")):
        """
        Initialize selection strategies.
        
        Args:
            db_path: Path to selection evaluation database
        """
        self.db_path = db_path
        self._init_db()
    
    def _init_db(self):
        """Initialize database schema"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # Selection log table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS selection_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                session_id TEXT,
                query TEXT NOT NULL,
                context TEXT,
                selected_skill TEXT NOT NULL,
                selection_strategy TEXT NOT NULL,
                selection_confidence REAL,
                alternatives TEXT,
                result_status TEXT,
                result_quality REAL,
                execution_time REAL,
                error_message TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Failure patterns table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS failure_patterns (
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
        
        # Skill gap registry
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS skill_gap_registry (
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
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_timestamp ON selection_log(timestamp)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_session ON selection_log(session_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_skill ON selection_log(selected_skill)")
        
        conn.commit()
        conn.close()
    
    # === STRATEGY A: Random Baseline ===
    def select_random(self, query: str, available_skills: list[str]) -> dict[str, Any]:
        """
        Random selection (baseline control).
        
        Args:
            query: User query
            available_skills: List of available skills
            
        Returns:
            Selection result with strategy info
        """
        if not available_skills:
            return {'skill': None, 'confidence': 0.0, 'strategy': 'A_random', 'alternatives': []}
        
        selected = random.choice(available_skills)
        confidence = 0.1  # Low confidence for random
        
        return {
            'skill': selected,
            'confidence': confidence,
            'strategy': 'A_random',
            'alternatives': [s for s in available_skills if s != selected][:3]
        }
    
    # === STRATEGY B: Category Matching ===
    def select_by_category(self, query: str, available_skills: list[str]) -> dict[str, Any]:
        """
        Category-based matching.
        
        Args:
            query: User query
            available_skills: List of available skills
            
        Returns:
            Selection result with strategy info
        """
        query_lower = query.lower()
        
        # Extract category from query
        category_keywords = {
            'terminal': ['terminal', 'command', 'shell', 'bash', 'execute'],
            'file': ['file', 'read', 'write', 'edit', 'patch', 'document'],
            'web': ['web', 'search', 'extract', 'browse', 'url'],
            'media': ['image', 'video', 'audio', 'voice', 'analyze'],
            'meta': ['skill', 'system', 'config', 'setup']
        }
        
        detected_category = 'general'
        for category, keywords in category_keywords.items():
            if any(kw in query_lower for kw in keywords):
                detected_category = category
                break
        
        # Filter skills by category
        matching_skills = [
            skill for skill in available_skills
            if self.SKILL_CATEGORIES.get(skill) == detected_category
        ]
        
        if matching_skills:
            selected = matching_skills[0]
            confidence = 0.7
        else:
            # Fallback to first available
            selected = available_skills[0] if available_skills else None
            confidence = 0.3
        
        return {
            'skill': selected,
            'confidence': confidence,
            'strategy': 'B_category',
            'category': detected_category,
            'alternatives': matching_skills[1:3] if len(matching_skills) > 1 else []
        }
    
    # === STRATEGY C: Naive Semantic (placeholder) ===
    def select_semantic(self, query: str, available_skills: list[str]) -> dict[str, Any]:
        """
        Semantic matching using embeddings (placeholder).
        
        Args:
            query: User query
            available_skills: List of available skills
            
        Returns:
            Selection result with strategy info
        """
        # Placeholder: falls back to category matching
        # TODO: Implement actual embedding-based similarity
        result = self.select_by_category(query, available_skills)
        result['strategy'] = 'C_semantic'
        return result
    
    # === STRATEGY D: Hierarchical ===
    def select_hierarchical(self, query: str, available_skills: list[str]) -> dict[str, Any]:
        """
        Hierarchical selection: domain → category → specific skill.
        
        Args:
            query: User query
            available_skills: List of available skills
            
        Returns:
            Selection result with strategy info
        """
        query_lower = query.lower()
        
        # Level 3: Domain detection
        domains = {
            'coding': ['code', 'script', 'program', 'function', 'debug'],
            'research': ['research', 'analysis', 'study', 'investigate'],
            'ops': ['terminal', 'command', 'system', 'deploy'],
            'content': ['write', 'create', 'document', 'draft'],
            'web': ['web', 'browse', 'url', 'search']
        }
        
        detected_domain = None
        for domain, keywords in domains.items():
            if any(kw in query_lower for kw in keywords):
                detected_domain = domain
                break
        
        # Level 2: Category filtering
        domain_to_category = {
            'coding': 'ops',
            'research': 'web',
            'ops': 'ops',
            'content': 'file',
            'web': 'web'
        }
        
        target_category = domain_to_category.get(detected_domain, 'general')
        
        # Level 1: Specific skill
        matching_skills = [
            skill for skill in available_skills
            if self.SKILL_CATEGORIES.get(skill) == target_category
        ]
        
        if matching_skills:
            selected = matching_skills[0]
            confidence = 0.8
        else:
            selected = available_skills[0] if available_skills else None
            confidence = 0.4
        
        return {
            'skill': selected,
            'confidence': confidence,
            'strategy': 'D_hierarchical',
            'domain': detected_domain,
            'category': target_category,
            'alternatives': matching_skills[1:3] if len(matching_skills) > 1 else []
        }
    
    # === STRATEGY E: Context-aware Hierarchical ===
    def select_context_aware(
        self, 
        query: str, 
        context: str, 
        available_skills: list[str],
        agent_context: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        """
        Context-aware hierarchical selection with identity adaptation.
        
        Identity influences:
        - role='expert': boost confidence for technical skills
        - role='creative': boost confidence for content skills
        - values=['helpful','accurate']: prefer file operations over terminal
        - role='analyst': boost confidence for research/web skills
        
        Args:
            query: User query
            context: Conversation context
            available_skills: List of available skills
            agent_context: Optional agent identity (name, role, values)
            
        Returns:
            Selection result with strategy info and identity influence
        """
        # Start with hierarchical selection
        result = self.select_hierarchical(query, available_skills)
        
        # Adjust confidence based on context
        context_lower = context.lower() if context else ""
        
        # Boost confidence if context reinforces the selection
        if result['skill']:
            skill_name = result['skill'].replace('_', ' ')
            if skill_name in context_lower:
                result['confidence'] = min(result['confidence'] + 0.1, 1.0)
        
        # Identity-based skill selection adjustment
        if agent_context:
            role = agent_context.get('identity_role', '')
            values = agent_context.get('identity_values', [])
            selected_skill = result['skill']
            selected_category = self.SKILL_CATEGORIES.get(selected_skill, 'general')
            
            # Role-based category preferences
            role_preferences = {
                'expert': {'ops', 'file'},        # Technical work
                'creative': {'file', 'web'},       # Content creation
                'analyst': {'web', 'file'},        # Research
                'assistant': {'file', 'web'},      # General assistance
            }
            
            preferred_categories = role_preferences.get(role, set())
            if preferred_categories and selected_category in preferred_categories:
                # Selected skill matches role preference
                result['confidence'] = min(result['confidence'] + 0.1, 1.0)
                result['identity_aligned'] = True
            
            # Values-based adjustment
            if 'accurate' in values and selected_category == 'file':
                # Accuracy-oriented agents prefer file operations
                result['confidence'] = min(result['confidence'] + 0.05, 1.0)
            
            if 'helpful' in values and selected_category == 'ops':
                # Helpful agents are comfortable with terminal
                result['confidence'] = min(result['confidence'] + 0.05, 1.0)
            
            # Re-select if identity strongly suggests different category
            if preferred_categories and selected_category not in preferred_categories:
                # Try to find a skill in a preferred category
                alt_skills = [
                    s for s in available_skills 
                    if self.SKILL_CATEGORIES.get(s) in preferred_categories
                ]
                if alt_skills:
                    # Switch to first alternative in preferred category
                    result['skill'] = alt_skills[0]
                    result['category'] = self.SKILL_CATEGORIES.get(alt_skills[0])
                    result['confidence'] = 0.7  # Medium confidence for identity-driven switch
                    result['identity_driven'] = True
        
        result['strategy'] = 'E_context_aware'
        result['identity_context'] = bool(agent_context)
        return result
    
    # === UNIFIED SELECTION API ===
    def select_skill(
        self,
        query: str,
        available_skills: list[str],
        strategy: str = 'D_hierarchical',
        context: str | None = None,
        session_id: str | None = None,
        agent_context: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        """
        Unified skill selection API with identity context.
        
        Args:
            query: User query
            available_skills: List of available skills
            strategy: Selection strategy to use
            context: Optional conversation context
            session_id: Optional session ID
            agent_context: Optional agent identity (name, role, values)
            
        Returns:
            Selection result
        """
        # Dispatch to appropriate strategy
        if strategy == 'A_random':
            result = self.select_random(query, available_skills)
        elif strategy == 'B_category':
            result = self.select_by_category(query, available_skills)
        elif strategy == 'C_semantic':
            result = self.select_semantic(query, available_skills)
        elif strategy == 'D_hierarchical':
            result = self.select_hierarchical(query, available_skills)
        elif strategy == 'E_context_aware':
            result = self.select_context_aware(
                query, 
                context or "", 
                available_skills,
                agent_context=agent_context
            )
        else:
            # Default to hierarchical
            result = self.select_hierarchical(query, available_skills)
        
        # Log selection; expose the row id so the finished turn can write its
        # outcome back via log_result (closes the selection -> outcome loop).
        selection_id = self._log_selection(
            query=query,
            context=context,
            result=result,
            session_id=session_id
        )
        if selection_id is not None:
            result['selection_id'] = selection_id
        
        return result
    
    def _log_selection(
        self,
        query: str,
        context: str,
        result: dict[str, Any],
        session_id: str | None = None
    ) -> int | None:
        """Log selection to database. Returns the selection_log row id (for outcome write-back)."""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO selection_log 
            (timestamp, session_id, query, context, selected_skill,
             selection_strategy, selection_confidence, alternatives)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            datetime.now().isoformat(),
            session_id,
            query,
            context,
            result['skill'],
            result['strategy'],
            result['confidence'],
            json.dumps(result.get('alternatives', []))
        ))
        
        conn.commit()
        selection_id = cursor.lastrowid
        conn.close()
        return selection_id
    
    def log_result(
        self,
        selection_id: int,
        status: str,
        quality: float | None = None,
        execution_time: float | None = None,
        error_message: str | None = None
    ):
        """
        Log selection result.
        
        Args:
            selection_id: Selection log ID
            status: Result status (success/error/timeout)
            quality: Quality score (0.0-1.0)
            execution_time: Execution time in seconds
            error_message: Error message if failed
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        cursor.execute("""
            UPDATE selection_log
            SET result_status = ?, result_quality = ?, 
                execution_time = ?, error_message = ?
            WHERE id = ?
        """, (status, quality, execution_time, error_message, selection_id))
        
        conn.commit()
        conn.close()
    
    def get_statistics(self) -> dict[str, Any]:
        """Get selection statistics"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # Total selections
        cursor.execute("SELECT COUNT(*) FROM selection_log")
        total = cursor.fetchone()[0]
        
        # By strategy
        cursor.execute("""
            SELECT selection_strategy, COUNT(*) as count,
                   AVG(selection_confidence) as avg_confidence
            FROM selection_log
            GROUP BY selection_strategy
        """)
        
        strategy_stats = {
            row[0]: {'count': row[1], 'avg_confidence': row[2]}
            for row in cursor.fetchall()
        }
        
        # Success rate
        cursor.execute("""
            SELECT 
                SUM(CASE WHEN result_status = 'success' THEN 1 ELSE 0 END) as success_count,
                COUNT(*) as total
            FROM selection_log
            WHERE result_status IS NOT NULL
        """)
        
        success_row = cursor.fetchone()
        success_rate = (success_row[0] / success_row[1]) if success_row[1] > 0 else 0.0
        
        conn.close()
        
        return {
            'total_selections': total,
            'strategy_stats': strategy_stats,
            'success_rate': success_rate
        }


# Global instance
_selection_system: Optional[SelectionStrategies] = None


def init_selection_system(db_path: str | None = None):
    """
    Initialize selection system.
    
    Args:
        db_path: Optional database path
    """
    global _selection_system
    if db_path is None:
        db_path = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "selection_evaluation.db")
    _selection_system = SelectionStrategies(db_path)


def select_skill(
    query: str,
    available_skills: list[str],
    strategy: str = 'D_hierarchical',
    context: str | None = None,
    session_id: str | None = None,
    agent_context: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    """
    Select skill using configured strategy.
    
    Args:
        query: User query
        available_skills: List of available skills
        strategy: Selection strategy
        context: Optional context
        session_id: Optional session ID
        agent_context: Optional agent identity (name, role, values)
        
    Returns:
        Selection result
    """
    if _selection_system is None:
        # Fallback: simple category matching
        fallback = SelectionStrategies()
        return fallback.select_by_category(query, available_skills)
    
    return _selection_system.select_skill(
        query, 
        available_skills, 
        strategy, 
        context, 
        session_id,
        agent_context=agent_context
    )


def get_selection_statistics() -> dict[str, Any]:
    """Get selection statistics"""
    if _selection_system is None:
        return {'total_selections': 0, 'strategy_stats': {}, 'success_rate': 0.0}
    
    return _selection_system.get_statistics()


def log_result(
    selection_id: int,
    status: str,
    quality: float | None = None,
    execution_time: float | None = None,
    error_message: str | None = None
) -> bool:
    """Write the execution outcome of a logged selection back to selection_evaluation.db.

    Closes the selection -> outcome loop: ``select_skill`` logs the row, the turn
    result lands here so the curator can learn which selections actually worked.

    Returns:
        False when the selection system was never initialized (no row to update).
    """
    if _selection_system is None:
        return False
    
    _selection_system.log_result(
        selection_id,
        status,
        quality=quality,
        execution_time=execution_time,
        error_message=error_message
    )
    return True
