"""
Gateway Layer Separation Architecture

Separates selection (stable) and emotional (unstable) layers
into independent systems with separate databases.

Version: 1.0
Date: 2026-12-08
"""

import os
import sqlite3
import json
from datetime import datetime
from typing import Dict, List, Optional, Any
from pathlib import Path


class SeparatedLayerIntegration:
    """
    Separated layer architecture integration.
    
    Principles:
    - Selection layer (stable): logs to selection_evaluation.db
    - Emotional layer (unstable): logs to emotional_context.db
    - Emotions do NOT block selection, only WARN on high-confidence contradictions
    - Stability score for evaluating emotional signal reliability
    """
    
    def __init__(
        self,
        selection_db: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "selection_evaluation.db"),
        emotion_db: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "emotional_context.db")
    ):
        """
        Initialize separated layer integration.
        
        Args:
            selection_db: Path to selection database
            emotion_db: Path to emotional context database
        """
        self.selection_db = selection_db
        self.emotion_db = emotion_db
        self._init_databases()
    
    def _init_databases(self):
        """Initialize both databases"""
        # Selection database
        conn = sqlite3.connect(self.selection_db)
        cursor = conn.cursor()
        
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS selection_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                session_id TEXT,
                query TEXT NOT NULL,
                selected_skill TEXT NOT NULL,
                strategy TEXT NOT NULL,
                confidence REAL,
                result_status TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_sel_timestamp ON selection_log(timestamp)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_sel_session ON selection_log(session_id)")
        
        conn.commit()
        conn.close()
        
        # Emotional database
        conn = sqlite3.connect(self.emotion_db)
        cursor = conn.cursor()
        
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS emotional_context_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                session_id TEXT,
                query TEXT NOT NULL,
                tone TEXT,
                frustration REAL,
                agreement REAL,
                doubt REAL,
                confidence REAL,
                stability_score REAL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_emo_timestamp ON emotional_context_log(timestamp)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_emo_session ON emotional_context_log(session_id)")
        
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
        Log selection to selection database (stable layer).
        
        Args:
            query: User query
            selected_skill: Selected skill
            strategy: Selection strategy
            confidence: Selection confidence
            session_id: Optional session ID
            
        Returns:
            Selection log ID
        """
        conn = sqlite3.connect(self.selection_db)
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO selection_log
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
    
    def log_emotional_context(
        self,
        query: str,
        signals: dict[str, Any],
        session_id: str | None = None
    ) -> int:
        """
        Log emotional context to emotional database (unstable layer).
        
        Args:
            query: User query
            signals: Emotional signals dict
            session_id: Optional session ID
            
        Returns:
            Emotional log ID
        """
        stability = self._calculate_stability(signals)
        
        conn = sqlite3.connect(self.emotion_db)
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO emotional_context_log
            (timestamp, session_id, query, tone, frustration, agreement, doubt,
             confidence, stability_score)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            datetime.now().isoformat(),
            session_id,
            query,
            signals.get('tone', 'neutral'),
            signals.get('frustration', 0.0),
            signals.get('agreement', 0.0),
            signals.get('doubt', 0.0),
            signals.get('confidence', 0.5),
            stability
        ))
        
        conn.commit()
        emotion_id = cursor.lastrowid
        conn.close()
        
        return emotion_id
    
    def _calculate_stability(self, signals: dict[str, Any]) -> float:
        """
        Calculate stability score for emotional signals.
        
        Logic:
        - Unstable if all signals are high (>0.7) or all low (<0.3)
        - Mixed signals = stable
        
        Args:
            signals: Emotional signals
            
        Returns:
            Stability score (0.0-1.0)
        """
        frustration = signals.get('frustration', 0.0)
        agreement = signals.get('agreement', 0.0)
        doubt = signals.get('doubt', 0.0)
        
        # Count high and low signals
        high_signals = sum(1 for s in [frustration, agreement, doubt] if s > 0.7)
        low_signals = sum(1 for s in [frustration, agreement, doubt] if s < 0.3)
        
        if high_signals >= 2 or low_signals >= 2:
            return 0.3  # Unstable
        elif high_signals == 1 or low_signals == 1:
            return 0.6  # Medium
        else:
            return 0.9  # Stable
    
    def should_warn(
        self,
        selection_confidence: float,
        emotional_signals: dict[str, Any]
    ) -> Optional[list[str]]:
        """
        Check if warning should be issued (non-blocking).
        
        Principles:
        - Only warn on high confidence (>0.8) selection + high emotion (>0.8)
        - Do NOT warn on unstable signals (stability < 0.5)
        - Do NOT block, only log for post-hoc analysis
        
        Args:
            selection_confidence: Selection confidence
            emotional_signals: Emotional signals
            
        Returns:
            List of warnings or None
        """
        stability = self._calculate_stability(emotional_signals)
        
        # Don't warn on unstable signals
        if stability < 0.5:
            return None
        
        warnings = []
        
        # Only warn on high confidence contradictions
        if selection_confidence > 0.8:
            if emotional_signals.get('frustration', 0.0) > 0.8:
                warnings.append("High frustration despite high confidence")
            
            if emotional_signals.get('doubt', 0.0) > 0.8:
                warnings.append("High doubt despite high confidence")
        
        return warnings if warnings else None
    
    def get_session_summary(self, session_id: str) -> dict[str, Any]:
        """
        Get summary for a session from both databases.
        
        Args:
            session_id: Session ID
            
        Returns:
            Session summary with selection and emotional data
        """
        # Selection data
        conn = sqlite3.connect(self.selection_db)
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT COUNT(*) as total,
                   AVG(confidence) as avg_confidence
            FROM selection_log
            WHERE session_id = ?
        """, (session_id,))
        
        sel_row = cursor.fetchone()
        conn.close()
        
        # Emotional data
        conn = sqlite3.connect(self.emotion_db)
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT COUNT(*) as total,
                   AVG(stability_score) as avg_stability
            FROM emotional_context_log
            WHERE session_id = ?
        """, (session_id,))
        
        emo_row = cursor.fetchone()
        conn.close()
        
        return {
            'session_id': session_id,
            'selections': sel_row[0],
            'avg_selection_confidence': sel_row[1] or 0.0,
            'emotional_logs': emo_row[0],
            'avg_stability': emo_row[1] or 0.0
        }


# Global instance
_layer_integration: Optional[SeparatedLayerIntegration] = None


def init_layer_separation(
    selection_db: str | None = None,
    emotion_db: str | None = None
):
    """
    Initialize layer separation system.
    
    Args:
        selection_db: Optional selection database path
        emotion_db: Optional emotional database path
    """
    global _layer_integration
    
    if selection_db is None:
        selection_db = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "selection_evaluation.db")
    if emotion_db is None:
        emotion_db = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "emotional_context.db")
    
    _layer_integration = SeparatedLayerIntegration(selection_db, emotion_db)


def log_selection_with_layers(
    query: str,
    selected_skill: str,
    strategy: str,
    confidence: float,
    emotional_signals: dict[str, Any] | None = None,
    session_id: str | None = None
) -> dict[str, Any]:
    """
    Log selection and emotional context with separated layers.
    
    Args:
        query: User query
        selected_skill: Selected skill
        strategy: Strategy used
        confidence: Confidence score
        emotional_signals: Optional emotional signals
        session_id: Optional session ID
        
    Returns:
        Result with selection_id, emotion_id, and warnings
    """
    if _layer_integration is None:
        return {
            'selection_id': -1,
            'emotion_id': -1,
            'warnings': None
        }
    
    # Log selection (stable layer)
    selection_id = _layer_integration.log_selection(
        query, selected_skill, strategy, confidence, session_id
    )
    
    emotion_id = -1
    warnings = None
    
    # Log emotional context (unstable layer) if provided
    if emotional_signals:
        emotion_id = _layer_integration.log_emotional_context(
            query, emotional_signals, session_id
        )
        
        # Check warnings (non-blocking)
        warnings = _layer_integration.should_warn(confidence, emotional_signals)
    
    return {
        'selection_id': selection_id,
        'emotion_id': emotion_id,
        'warnings': warnings
    }


def get_layer_session_summary(session_id: str) -> dict[str, Any]:
    """Get session summary from separated layers"""
    if _layer_integration is None:
        return {'session_id': session_id, 'selections': 0, 'emotional_logs': 0}
    
    return _layer_integration.get_session_summary(session_id)
