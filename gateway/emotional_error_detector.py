"""
Emotional Error Detector
=========================

Detects wrong-turn patterns in decision-making through emotional trajectory analysis.

Instead of just adjusting tone, uses emotional shifts as signals that the agent
made an incorrect decision or went off track.

Patterns detected:
1. Sudden frustration spike (agreement → frustration)
2. Repeated confusion (confusion in consecutive messages)
3. Doubt escalation (doubt intensity increasing)
4. Emotional dead-end (neutral → strong negative)

Usage:
    detector = EmotionalErrorDetector(session_id, window_size=5)
    
    # After each message:
    error_signal = detector.check_for_error(current_emotion)
    if error_signal:
        # Log to controller, trigger re-planning, or escalate
        handle_error_signal(error_signal)
"""

import os
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, asdict
from datetime import datetime
import os
import sqlite3
import json


# System messages that should not be analyzed for emotional errors
SYSTEM_MESSAGE_PREFIXES = [
    '[CONTEXT COMPACTION',
    '[ASYNC DELEGATION',
    '[IMPORTANT: Background process',
    '[claim-verify]',
    '[Replying to your previous message:',
]


def is_system_message(message: str) -> bool:
    """Check if message is a system message (not real user emotion).
    
    System messages (compaction notices, delegation completions, background
    process notifications) should not be analyzed for emotional errors.
    """
    return any(message.startswith(prefix) for prefix in SYSTEM_MESSAGE_PREFIXES)


@dataclass
class ErrorSignal:
    """Signal that agent may have made wrong turn."""
    pattern: str  # 'frustration_spike', 'confusion_loop', 'doubt_escalation', 'dead_end'
    severity: float  # 0.0-1.0
    previous_emotion: str
    current_emotion: str
    message_hint: str  # What to tell the agent/controller
    recommended_action: str  # 'replan', 'clarify', 'escalate', 'retry'


class EmotionalErrorDetector:
    """
    Tracks emotional trajectory to detect wrong-turn patterns.
    
    Stores last N emotions per session and analyzes transitions.
    """
    
    def __init__(self, db_path: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "emotional_errors.db")):
        self.db_path = self._expand_path(db_path)
        self._init_db()
    
    def _expand_path(self, path: str) -> str:
        import os
        return os.path.expanduser(path)
    
    def _init_db(self):
        """Initialize error tracking database."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS emotional_trajectory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                dominant_emotion TEXT NOT NULL,
                intensity REAL NOT NULL,
                emotions_json TEXT NOT NULL,
                message_preview TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS error_signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                pattern TEXT NOT NULL,
                severity REAL NOT NULL,
                previous_emotion TEXT,
                current_emotion TEXT,
                message_hint TEXT,
                recommended_action TEXT,
                acknowledged INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_trajectory_session 
            ON emotional_trajectory(session_id, timestamp DESC)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signals_session 
            ON error_signals(session_id, timestamp DESC)
        """)
        conn.commit()
        conn.close()
    
    def record_emotion(
        self,
        session_id: str,
        emotion: dict[str, Any],
        message_preview: str = ""
    ) -> bool:
        """Record emotional state for trajectory analysis.
        
        Returns False if message is a system message (not recorded),
        True if successfully recorded.
        """
        # Skip system messages
        if is_system_message(message_preview):
            return False
        
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO emotional_trajectory 
            (session_id, timestamp, dominant_emotion, intensity, emotions_json, message_preview)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            session_id,
            datetime.utcnow().isoformat(),
            emotion.get('dominant', 'neutral'),
            emotion.get('intensity', 0.0),
            json.dumps(emotion.get('emotions', {})),
            message_preview[:100]  # Truncate
        ))
        conn.commit()
        conn.close()
        return True
    
    def check_for_error(
        self,
        session_id: str,
        current_emotion: dict[str, Any],
        window_size: int = 5
    ) -> Optional[ErrorSignal]:
        """
        Check if current emotional state indicates wrong turn.
        
        Returns ErrorSignal if pattern detected, None otherwise.
        """
        conn = sqlite3.connect(self.db_path)
        
        # Get recent trajectory
        cursor = conn.execute("""
            SELECT dominant_emotion, intensity, emotions_json, timestamp
            FROM emotional_trajectory
            WHERE session_id = ?
            ORDER BY timestamp DESC
            LIMIT ?
        """, (session_id, window_size))
        
        trajectory = cursor.fetchall()
        conn.close()
        
        if len(trajectory) < 2:
            return None  # Not enough history
        
        current_dominant = current_emotion.get('dominant', 'neutral')
        current_intensity = current_emotion.get('intensity', 0.0)
        
        # Check patterns
        signals = []
        
        # Pattern 1: Frustration spike (was positive/neutral, now frustrated)
        if current_dominant == 'frustration' and current_intensity > 0.6:
            for prev_emotion, prev_intensity, _, _ in trajectory[1:3]:  # Last 2 messages
                if prev_emotion in ['agreement', 'satisfaction', 'neutral']:
                    signals.append(ErrorSignal(
                        pattern='frustration_spike',
                        severity=current_intensity,
                        previous_emotion=prev_emotion,
                        current_emotion='frustration',
                        message_hint=f"User was {prev_emotion}, now frustrated. Your last action may have been wrong.",
                        recommended_action='replan'
                    ))
                    break
        
        # Pattern 2: Confusion loop (confusion in last 3 messages)
        confusion_count = sum(1 for em, _, _, _ in trajectory[:3] if em == 'confusion')
        if confusion_count >= 2:
            signals.append(ErrorSignal(
                pattern='confusion_loop',
                severity=min(confusion_count / 3.0, 1.0),
                previous_emotion='confusion',
                current_emotion='confusion',
                message_hint="User confused multiple times. Your explanations may be unclear or wrong approach.",
                recommended_action='clarify'
            ))
        
        # Pattern 3: Doubt escalation (doubt intensity increasing)
        if current_dominant == 'doubt':
            doubt_intensities = []
            for em, intens, _, _ in trajectory[:3]:
                if em == 'doubt':
                    doubt_intensities.append(intens)
            
            if len(doubt_intensities) >= 2 and doubt_intensities[0] > doubt_intensities[1]:
                signals.append(ErrorSignal(
                    pattern='doubt_escalation',
                    severity=current_intensity,
                    previous_emotion='doubt',
                    current_emotion='doubt',
                    message_hint=f"Doubt increasing ({doubt_intensities[1]:.1f} → {doubt_intensities[0]:.1f}). User losing confidence in your approach.",
                    recommended_action='replan'
                ))
        
        # Pattern 4: Dead end (neutral → strong negative)
        if current_dominant in ['frustration', 'doubt'] and current_intensity > 0.7:
            prev_emotion, prev_intensity, _, _ = trajectory[0]
            if prev_emotion == 'neutral' and prev_intensity < 0.3:
                signals.append(ErrorSignal(
                    pattern='dead_end',
                    severity=current_intensity,
                    previous_emotion='neutral',
                    current_emotion=current_dominant,
                    message_hint=f"Sudden {current_dominant} after neutral. Critical wrong turn detected.",
                    recommended_action='escalate'
                ))
        
        # Log signal if detected
        if signals:
            signal = signals[0]  # Take highest severity
            self._log_signal(session_id, signal)
            return signal
        
        return None
    
    def _log_signal(self, session_id: str, signal: ErrorSignal):
        """Log error signal to database."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("""
            INSERT INTO error_signals
            (session_id, timestamp, pattern, severity, previous_emotion, current_emotion, message_hint, recommended_action)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            session_id,
            datetime.utcnow().isoformat(),
            signal.pattern,
            signal.severity,
            signal.previous_emotion,
            signal.current_emotion,
            signal.message_hint,
            signal.recommended_action
        ))
        conn.commit()
        conn.close()
    
    def get_recent_signals(self, session_id: str, limit: int = 10) -> list[dict[str, Any]]:
        """Get recent error signals for a session."""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.execute("""
            SELECT pattern, severity, previous_emotion, current_emotion, message_hint, recommended_action, timestamp
            FROM error_signals
            WHERE session_id = ?
            ORDER BY timestamp DESC
            LIMIT ?
        """, (session_id, limit))
        
        signals = []
        for row in cursor.fetchall():
            signals.append({
                'pattern': row[0],
                'severity': row[1],
                'previous_emotion': row[2],
                'current_emotion': row[3],
                'message_hint': row[4],
                'recommended_action': row[5],
                'timestamp': row[6]
            })
        
        conn.close()
        return signals


def integrate_with_controller(signal: ErrorSignal, controller_db_path: str):
    """
    Integrate error signal with controller queue.
    
    If severity high, can:
    - Boost priority of next task
    - Trigger re-planning
    - Send alert to human
    """
    import sqlite3
    
    if signal.severity < 0.7:
        return  # Low severity, just log
    
    conn = sqlite3.connect(controller_db_path)
    
    # Example: insert into controller alerts
    # (adjust to actual controller schema)
    try:
        conn.execute("""
            INSERT INTO ctl_alerts (timestamp, kind, severity, message)
            VALUES (?, ?, ?, ?)
        """, (
            datetime.utcnow().isoformat(),
            'emotional_error',
            signal.severity,
            f"{signal.pattern}: {signal.message_hint}"
        ))
        conn.commit()
    except sqlite3.OperationalError:
        # Table doesn't exist, skip
        pass
    finally:
        conn.close()