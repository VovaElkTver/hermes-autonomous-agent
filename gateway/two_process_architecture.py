"""
Gateway Two-Process Emotional Architecture

Implements Kahneman's Two-Process Theory for emotional context:
- System 1: Fast emotions (realtime, keyword-based)
- System 2: Slow reflective analysis (post-hoc, deep analysis)

Version: 1.0
Date: 2026-12-08
"""

import os
import re
import sqlite3
import json
from datetime import datetime
from typing import Dict, List, Optional, Any
from pathlib import Path


# Technical tokens that mark a message as infra/ops chatter. A message
# containing any of them (as a whole word) is treated as neutral: these tokens
# historically produced substring false positives ("когда" contains "да",
# "окно"/"пока" contain "ок", ...).
TECHNICAL_STOP_TOKENS = frozenset({'когда', 'токен', 'invoke', 'пока', 'окно'})

# \w under re.UNICODE already covers Cyrillic; а-яё is kept explicit so the
# boundary class is obvious and does not depend on locale/Unicode version.
_WORD_BOUNDARY = r"(?<![\wа-яё])%s(?![\wа-яё])"

_compiled_pattern_cache: dict[str, re.Pattern] = {}


def _word_boundary_pattern(text: str) -> re.Pattern:
    """Compile ``text`` as a case-insensitive, whole-word (unicode-aware) regex."""
    cached = _compiled_pattern_cache.get(text)
    if cached is None:
        cached = re.compile(
            _WORD_BOUNDARY % re.escape(text), re.IGNORECASE | re.UNICODE
        )
        _compiled_pattern_cache[text] = cached
    return cached


def _contains_stop_token(message: str) -> bool:
    return any(_word_boundary_pattern(token).search(message) for token in TECHNICAL_STOP_TOKENS)


class FastEmotionDetector:
    """
    System 1: Fast emotion detection (realtime).
    
    Uses simple keyword/pattern matching for instant emotion detection.
    Adjusts response tonality but does NOT affect skill selection.
    
    Identity-aware tone adaptation:
    - 'empathetic' role: more supportive language
    - 'expert' role: more precise, less verbose
    - 'creative' role: more expressive language
    """
    
    # Emotion patterns (Russian + English), matched at WORD BOUNDARIES only
    # (see _word_boundary_pattern). Generic English fragments that fire on
    # technical chatter ("try again", "still running") were removed:
    # 'again', 'still', 'yet another'.
    EMOTION_PATTERNS = {
        'frustration': [
            'снова', 'опять', 'не работает', 'очередной', 'чертова',
            'not working', 'another'
        ],
        'agreement': [
            'да', 'согласен', 'ок', 'хорошо', 'понятно',
            'yes', 'agree', 'ok', 'good', 'understood'
        ],
        'doubt': [
            'не уверен', 'сомневаюсь', 'может быть', 'кажется',
            'not sure', 'doubt', 'maybe', 'seems', 'unclear'
        ],
        'satisfaction': [
            'отлично', 'супер', 'прекрасно', 'молодец', 'спасибо',
            'excellent', 'super', 'great', 'wonderful', 'thanks'
        ],
        'confusion': [
            'не понимаю', 'запутался', 'неясно', 'что?',
            'confused', 'unclear', 'what?', 'huh'
        ]
    }
    
    def detect(self, message: str) -> dict[str, Any]:
        """
        Fast emotion detection.

        Patterns match at word boundaries only (case-insensitive, unicode-aware);
        messages containing a technical stop token are classified as neutral.

        Args:
            message: User message

        Returns:
            Dict with emotions, dominant emotion, intensity, timestamp
        """
        emotions = {}
        if not _contains_stop_token(message):
            for emotion, patterns in self.EMOTION_PATTERNS.items():
                count = sum(
                    1 for pattern in patterns
                    if _word_boundary_pattern(pattern).search(message)
                )
                if count > 0:
                    emotions[emotion] = min(count / 2.0, 1.0)

        if not emotions:
            emotions['neutral'] = 1.0
        
        dominant = max(emotions.items(), key=lambda x: x[1])[0]
        intensity = max(emotions.values())
        
        return {
            'emotions': emotions,
            'dominant': dominant,
            'intensity': intensity,
            'timestamp': datetime.now().isoformat()
        }
    
    def get_tone_adjustment(
        self, 
        dominant_emotion: str,
        agent_context: Optional[dict[str, Any]] = None
    ) -> dict[str, str]:
        """
        Get tone adjustment based on dominant emotion and agent identity.
        
        Args:
            dominant_emotion: Dominant emotion name
            agent_context: Optional agent identity (role, values)
            
        Returns:
            Dict with tone, verbosity, and optional identity-based adjustments
        """
        base_tone_map = {
            'frustration': {'tone': 'empathetic', 'verbosity': 'detailed'},
            'agreement': {'tone': 'positive', 'verbosity': 'concise'},
            'doubt': {'tone': 'supportive', 'verbosity': 'detailed'},
            'satisfaction': {'tone': 'positive', 'verbosity': 'concise'},
            'confusion': {'tone': 'clarifying', 'verbosity': 'detailed'},
            'neutral': {'tone': 'standard', 'verbosity': 'standard'}
        }
        
        adjustment = base_tone_map.get(dominant_emotion, base_tone_map['neutral']).copy()
        
        # Identity-based adaptation
        if agent_context:
            role = agent_context.get('identity_role', '')
            values = agent_context.get('identity_values', [])
            
            # Role-based verbosity adjustment
            if role == 'expert':
                # Experts prefer concise, precise responses
                if adjustment['verbosity'] == 'detailed':
                    adjustment['verbosity'] = 'standard'
                    adjustment['precision'] = 'high'
            
            elif role == 'empathetic':
                # Empathetic agents prefer supportive tone
                adjustment['tone'] = 'supportive'
                adjustment['empathy_level'] = 'high'
            
            elif role == 'creative':
                # Creative agents allow more expressive language
                adjustment['expressiveness'] = 'high'
                if adjustment['verbosity'] == 'concise':
                    adjustment['verbosity'] = 'standard'
            
            # Values-based adjustments
            if 'respectful' in values:
                adjustment['formality'] = 'respectful'
            if 'direct' in values:
                adjustment['directness'] = 'high'
            if 'thorough' in values and adjustment['verbosity'] == 'concise':
                adjustment['verbosity'] = 'detailed'
        
        return adjustment


class ReflectiveEmotionAnalyzer:
    """
    System 2: Slow reflective emotion analysis (post-hoc).
    
    Analyzes emotional timeline, detects trends, generates narratives,
    and extracts insights after session completion.
    """
    
    def __init__(self, db_path: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "emotional_reflections.db")):
        """
        Initialize reflective analyzer.
        
        Args:
            db_path: Path to reflections database
        """
        self.db_path = db_path
        self._init_db()
    
    def _init_db(self):
        """Initialize database schema"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # Emotional reflections table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS emotional_reflections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                message_count INTEGER,
                emotion_timeline TEXT,
                narrative TEXT,
                insights TEXT,
                satisfaction_score REAL,
                frustration_peak REAL,
                resolution_quality REAL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Emotional patterns table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS emotional_patterns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pattern_hash TEXT UNIQUE,
                pattern_type TEXT,
                description TEXT,
                frequency INTEGER DEFAULT 1,
                avg_satisfaction REAL,
                avg_frustration REAL,
                first_seen TEXT,
                last_seen TEXT,
                examples TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Indexes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ref_session ON emotional_reflections(session_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ref_timestamp ON emotional_reflections(timestamp)")
        
        conn.commit()
        conn.close()
    
    def analyze_session(
        self,
        session_id: str,
        messages: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """
        Analyze emotional timeline for a session.
        
        Args:
            session_id: Session ID
            messages: List of messages with emotion data
            
        Returns:
            Reflection dict with narrative, insights, scores
        """
        if not messages:
            return {
                'session_id': session_id,
                'message_count': 0,
                'narrative': 'No messages to analyze',
                'insights': [],
                'satisfaction_score': 0.0,
                'frustration_peak': 0.0,
                'resolution_quality': 0.0
            }
        
        # Extract emotion timeline
        timeline = []
        for msg in messages:
            if 'emotion' in msg:
                timeline.append({
                    'timestamp': msg.get('timestamp'),
                    'dominant': msg['emotion'].get('dominant', 'neutral'),
                    'intensity': msg['emotion'].get('intensity', 0.0)
                })
        
        # Analyze evolution
        evolution = self._analyze_evolution(timeline)
        
        # Generate narrative
        narrative = self._generate_narrative(evolution, timeline)
        
        # Extract insights
        insights = self._extract_insights(evolution, timeline)
        
        # Calculate scores
        satisfaction_score = self._calculate_satisfaction(timeline)
        frustration_peak = self._calculate_frustration_peak(timeline)
        resolution_quality = self._calculate_resolution_quality(timeline)
        
        reflection = {
            'session_id': session_id,
            'message_count': len(messages),
            'emotion_timeline': timeline,
            'narrative': narrative,
            'insights': insights,
            'satisfaction_score': satisfaction_score,
            'frustration_peak': frustration_peak,
            'resolution_quality': resolution_quality
        }
        
        # Log reflection
        self._log_reflection(reflection)
        
        return reflection
    
    def _analyze_evolution(self, timeline: list[dict]) -> dict[str, Any]:
        """
        Analyze emotional evolution and detect trends.
        
        Args:
            timeline: Emotion timeline
            
        Returns:
            Evolution analysis with trend and turning points
        """
        if len(timeline) < 2:
            return {'trend': 'stable', 'turning_points': []}
        
        # Detect trend
        first_emotion = timeline[0]['dominant']
        last_emotion = timeline[-1]['dominant']
        
        if first_emotion == last_emotion:
            trend = 'stable'
        elif first_emotion == 'frustration' and last_emotion == 'satisfaction':
            trend = 'improving'
        elif first_emotion == 'satisfaction' and last_emotion == 'frustration':
            trend = 'deteriorating'
        else:
            trend = 'variable'
        
        # Detect turning points
        turning_points = []
        for i in range(1, len(timeline)):
            if timeline[i]['dominant'] != timeline[i-1]['dominant']:
                turning_points.append({
                    'index': i,
                    'from': timeline[i-1]['dominant'],
                    'to': timeline[i]['dominant'],
                    'timestamp': timeline[i]['timestamp']
                })
        
        return {
            'trend': trend,
            'turning_points': turning_points,
            'first_emotion': first_emotion,
            'last_emotion': last_emotion
        }
    
    def _generate_narrative(self, evolution: dict, timeline: list[dict]) -> str:
        """
        Generate narrative from emotional evolution.
        
        Args:
            evolution: Evolution analysis
            timeline: Emotion timeline
            
        Returns:
            Narrative string
        """
        trend = evolution['trend']
        first = evolution.get('first_emotion', 'neutral')
        last = evolution.get('last_emotion', 'neutral')
        
        if trend == 'stable':
            return f"Сессия прошла стабильно, доминирующая эмоция: {first}"
        elif trend == 'improving':
            return f"Сессия начиналась с {first}, но закончилась {last} — улучшение"
        elif trend == 'deteriorating':
            return f"Сессия начиналась с {first}, но закончилась {last} — ухудшение"
        else:
            return f"Эмоции менялись в течение сессии ({first} → {last})"
    
    def _extract_insights(self, evolution: dict, timeline: list[dict]) -> list[str]:
        """
        Extract insights from emotional analysis.
        
        Args:
            evolution: Evolution analysis
            timeline: Emotion timeline
            
        Returns:
            List of insight strings
        """
        insights = []
        
        trend = evolution['trend']
        turning_points = evolution.get('turning_points', [])
        
        if trend == 'improving':
            insights.append("Пользователь остался доволен результатом")
        
        if trend == 'deteriorating':
            insights.append("Проблемы не решены, пользователь разочарован")
        
        if len(turning_points) > 3:
            insights.append("Много перемен настроения — сложная сессия")
        
        # Check for unresolved frustration
        frustration_count = sum(1 for t in timeline if t['dominant'] == 'frustration')
        if frustration_count > len(timeline) * 0.5:
            insights.append("Большая часть сессии прошла во фрустрации")
        
        return insights
    
    def _calculate_satisfaction(self, timeline: list[dict]) -> float:
        """Calculate satisfaction score"""
        if not timeline:
            return 0.0
        
        satisfaction_msgs = sum(1 for t in timeline if t['dominant'] == 'satisfaction')
        return satisfaction_msgs / len(timeline)
    
    def _calculate_frustration_peak(self, timeline: list[dict]) -> float:
        """Calculate peak frustration"""
        if not timeline:
            return 0.0
        
        frustration_intensities = [
            t['intensity'] for t in timeline
            if t['dominant'] == 'frustration'
        ]
        
        return max(frustration_intensities) if frustration_intensities else 0.0
    
    def _calculate_resolution_quality(self, timeline: list[dict]) -> float:
        """Calculate resolution quality based on final emotions"""
        if not timeline:
            return 0.0
        
        # If session ends with satisfaction, high quality
        final_emotion = timeline[-1]['dominant']
        
        if final_emotion == 'satisfaction':
            return 1.0
        elif final_emotion == 'agreement':
            return 0.7
        elif final_emotion == 'neutral':
            return 0.5
        else:
            return 0.2
    
    def _log_reflection(self, reflection: dict[str, Any]):
        """Log reflection to database"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO emotional_reflections
            (session_id, timestamp, message_count, emotion_timeline, narrative,
             insights, satisfaction_score, frustration_peak, resolution_quality)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            reflection['session_id'],
            datetime.now().isoformat(),
            reflection['message_count'],
            json.dumps(reflection['emotion_timeline']),
            reflection['narrative'],
            json.dumps(reflection['insights']),
            reflection['satisfaction_score'],
            reflection['frustration_peak'],
            reflection['resolution_quality']
        ))
        
        conn.commit()
        conn.close()
    
    def get_session_reflection(self, session_id: str) -> Optional[dict[str, Any]]:
        """
        Get reflection for a session.
        
        Args:
            session_id: Session ID
            
        Returns:
            Reflection dict or None
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT session_id, timestamp, message_count, narrative, insights,
                   satisfaction_score, frustration_peak, resolution_quality
            FROM emotional_reflections
            WHERE session_id = ?
            ORDER BY timestamp DESC
            LIMIT 1
        """, (session_id,))
        
        row = cursor.fetchone()
        conn.close()
        
        if not row:
            return None
        
        return {
            'session_id': row[0],
            'timestamp': row[1],
            'message_count': row[2],
            'narrative': row[3],
            'insights': json.loads(row[4]) if row[4] else [],
            'satisfaction_score': row[5],
            'frustration_peak': row[6],
            'resolution_quality': row[7]
        }


class TwoProcessArchitecture:
    """
    Unified Two-Process Architecture.
    
    Combines System 1 (fast) and System 2 (reflective) into
    a cohesive emotional processing system.
    """
    
    def __init__(
        self,
        reflections_db: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "emotional_reflections.db")
    ):
        """
        Initialize two-process architecture.
        
        Args:
            reflections_db: Path to reflections database
        """
        self.fast_detector = FastEmotionDetector()
        self.reflective_analyzer = ReflectiveEmotionAnalyzer(reflections_db)
        self._session_messages = {}  # session_id -> list of messages
    
    def process_message_realtime(
        self, 
        session_id: str, 
        message: str,
        agent_context: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        """
        Process message with System 1 (fast emotions), identity-aware.
        
        Args:
            session_id: Session ID
            message: User message
            agent_context: Optional agent identity (name, role, values)
            
        Returns:
            Emotion detection result with tone adjustment adapted to identity
        """
        # Fast emotion detection
        emotion = self.fast_detector.detect(message)
        
        # Get tone adjustment — now identity-aware
        tone_adjustment = self.fast_detector.get_tone_adjustment(
            emotion['dominant'],
            agent_context=agent_context
        )
        
        # Store for later reflective analysis
        if session_id not in self._session_messages:
            self._session_messages[session_id] = []
        
        self._session_messages[session_id].append({
            'timestamp': emotion['timestamp'],
            'message': message,
            'emotion': emotion
        })
        
        return {
            'emotion': emotion,
            'tone_adjustment': tone_adjustment
        }
    
    def analyze_session_post_hoc(self, session_id: str) -> dict[str, Any]:
        """
        Analyze session with System 2 (reflective analysis).
        
        Args:
            session_id: Session ID
            
        Returns:
            Reflection analysis
        """
        messages = self._session_messages.get(session_id, [])
        
        reflection = self.reflective_analyzer.analyze_session(session_id, messages)
        
        # Clean up stored messages
        if session_id in self._session_messages:
            del self._session_messages[session_id]
        
        return reflection
    
    def get_session_reflection(self, session_id: str) -> Optional[dict[str, Any]]:
        """Get stored reflection for session"""
        return self.reflective_analyzer.get_session_reflection(session_id)


# Global instance
_two_process_system: Optional[TwoProcessArchitecture] = None


def init_two_process_system(reflections_db: str | None = None):
    """
    Initialize two-process emotional system.
    
    Args:
        reflections_db: Optional reflections database path
    """
    global _two_process_system
    
    if reflections_db is None:
        reflections_db = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "emotional_reflections.db")
    
    _two_process_system = TwoProcessArchitecture(reflections_db)


def process_message_with_two_process(
    session_id: str, 
    message: str,
    agent_context: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    """
    Process message using two-process architecture.
    
    Args:
        session_id: Session ID
        message: User message
        agent_context: Optional agent identity (name, role, values)
        
    Returns:
        Emotion and tone adjustment (identity-adapted)
    """
    if _two_process_system is None:
        return {
            'emotion': {'dominant': 'neutral', 'intensity': 0.0},
            'tone_adjustment': {'tone': 'standard', 'verbosity': 'standard'}
        }
    
    return _two_process_system.process_message_realtime(
        session_id, 
        message,
        agent_context=agent_context
    )


def analyze_session_with_two_process(session_id: str) -> dict[str, Any]:
    """
    Analyze session using reflective analysis.
    
    Args:
        session_id: Session ID
        
    Returns:
        Reflection analysis
    """
    if _two_process_system is None:
        return {
            'session_id': session_id,
            'message_count': 0,
            'narrative': 'System not initialized',
            'insights': []
        }
    
    return _two_process_system.analyze_session_post_hoc(session_id)


def get_session_reflection_from_two_process(session_id: str) -> Optional[dict[str, Any]]:
    """Get session reflection from two-process system"""
    if _two_process_system is None:
        return None
    
    return _two_process_system.get_session_reflection(session_id)
