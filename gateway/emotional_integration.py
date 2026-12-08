"""
Gateway Emotional System Integration

Интеграция эмоциональной системы в gateway Hermes Agent.
Обеспечивает детекцию эмоций и адаптацию tonality в реальном времени.

Version: 1.0
Date: 2026-12-08
"""

import sqlite3
import json
from datetime import datetime
from typing import Dict, List, Optional


class GatewayEmotionalIntegration:
    """
    Интеграция эмоциональной системы с gateway.
    
    Функциональность:
    - Детекция эмоций в сообщениях
    - Aдаптация tonality ответов
    - Логирование эмоционального контекста
    - Alerting при высоких эмоциях
    """
    
    # Emotion patterns для детекции
    EMOTION_PATTERNS = {
        'frustration': ['снова', 'опять', 'не работает', 'очередной', 'чертова'],
        'agreement': ['да', 'согласен', 'ок', 'хорошо', 'понятно'],
        'doubt': ['не уверен', 'сомневаюсь', 'может быть', 'кажется'],
        'satisfaction': ['отлично', 'супер', 'прекрасно', 'молодец', 'спасибо'],
        'confusion': ['не понимаю', 'запутался', 'неясно', 'что?']
    }
    
    # Tone adjustments
    TONE_MAP = {
        'frustration': {'tone': 'empathetic', 'verbosity': 'detailed'},
        'agreement': {'tone': 'positive', 'verbosity': 'concise'},
        'doubt': {'tone': 'supportive', 'verbosity': 'detailed'},
        'satisfaction': {'tone': 'positive', 'verbosity': 'concise'},
        'confusion': {'tone': 'clarifying', 'verbosity': 'detailed'},
        'neutral': {'tone': 'standard', 'verbosity': 'standard'}
    }
    
    def __init__(self, db_path: str):
        """
        Инициализация интеграции.
        
        Args:
            db_path: путь к emotional_context.db
        """
        self.db_path = db_path
        self._init_db()
    
    def _init_db(self):
        """Инициализация базы данных"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # Таблица эмоционального контекста
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS emotional_context (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                message TEXT NOT NULL,
                emotions TEXT NOT NULL,
                dominant_emotion TEXT NOT NULL,
                intensity REAL NOT NULL,
                tone_adjustment TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Индексы
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_session ON emotional_context(session_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_timestamp ON emotional_context(timestamp)")
        
        conn.commit()
        conn.close()
    
    def detect_emotion(self, message: str) -> Dict:
        """
        Быстрая детекция эмоции в сообщении.
        
        Args:
            message: текст сообщения
            
        Returns:
            Dict с результатами детекции
        """
        message_lower = message.lower()
        
        emotions = {}
        for emotion, patterns in self.EMOTION_PATTERNS.items():
            count = sum(1 for pattern in patterns if pattern in message_lower)
            if count > 0:
                emotions[emotion] = min(count / 2.0, 1.0)
        
        if not emotions:
            emotions['neutral'] = 1.0
        
        dominant = max(emotions.items(), key=lambda x: x[1])[0]
        
        return {
            'emotions': emotions,
            'dominant': dominant,
            'intensity': max(emotions.values()),
            'timestamp': datetime.now().isoformat()
        }
    
    def get_tone_adjustment(self, emotion: str) -> Dict:
        """
        Получить adjustment для tonality.
        
        Args:
            emotion: доминирующая эмоция
            
        Returns:
            Dict с tone и verbosity
        """
        return self.TONE_MAP.get(emotion, self.TONE_MAP['neutral'])
    
    def process_message(self, session_id: str, message: str) -> Dict:
        """
        Обработать сообщение с эмоциональным анализом.
        
        Args:
            session_id: ID сессии
            message: текст сообщения
            
        Returns:
            Dict с emotion и tone_adjustment
        """
        # Детекция эмоции
        emotion = self.detect_emotion(message)
        
        # Tone adjustment
        tone_adjustment = self.get_tone_adjustment(emotion['dominant'])
        
        # Логирование
        self._log_emotion(session_id, message, emotion, tone_adjustment)
        
        return {
            'emotion': emotion,
            'tone_adjustment': tone_adjustment
        }
    
    def _log_emotion(self, session_id: str, message: str, emotion: Dict, tone_adjustment: Dict):
        """Логирование эмоционального контекста"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        cursor.execute("""
            INSERT INTO emotional_context 
            (session_id, timestamp, message, emotions, dominant_emotion, intensity, tone_adjustment)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            session_id,
            emotion['timestamp'],
            message,
            json.dumps(emotion['emotions']),
            emotion['dominant'],
            emotion['intensity'],
            json.dumps(tone_adjustment)
        ))
        
        conn.commit()
        conn.close()
    
    def get_session_summary(self, session_id: str) -> Dict:
        """
        Получить summary по сессии.
        
        Args:
            session_id: ID сессии
            
        Returns:
            Dict с emotion distribution
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT dominant_emotion, COUNT(*) as count, AVG(intensity) as avg_intensity
            FROM emotional_context
            WHERE session_id = ?
            GROUP BY dominant_emotion
        """, (session_id,))
        
        distribution = []
        for dominant, count, avg_intensity in cursor.fetchall():
            distribution.append({
                'emotion': dominant,
                'count': count,
                'avg_intensity': avg_intensity
            })
        
        conn.close()
        
        return {
            'session_id': session_id,
            'emotion_distribution': distribution,
            'total_messages': sum(d['count'] for d in distribution)
        }
    
    def check_alerts(self, session_id: str) -> List[Dict]:
        """
        Проверить алерты для сессии.
        
        Args:
            session_id: ID сессии
            
        Returns:
            List алертов
        """
        alerts = []
        
        # Алерт: высокая фрустрация
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        cursor.execute("""
            SELECT COUNT(*) FROM emotional_context
            WHERE session_id = ? 
            AND dominant_emotion = 'frustration'
            AND intensity >= 0.8
        """, (session_id,))
        
        frustration_count = cursor.fetchone()[0]
        
        if frustration_count >= 3:
            alerts.append({
                'type': 'high_frustration',
                'severity': 'high',
                'session_id': session_id,
                'message': f'Сессия {session_id}: {frustration_count} сообщений с высокой фрустрацией',
                'timestamp': datetime.now().isoformat()
            })
        
        conn.close()
        
        return alerts


# Global instance для gateway
_emotional_integration: Optional[GatewayEmotionalIntegration] = None


def init_emotional_system(db_path: str):
    """
    Инициализировать эмоциональную систему.
    
    Вызывается при старте gateway.
    
    Args:
        db_path: путь к emotional_context.db
    """
    global _emotional_integration
    _emotional_integration = GatewayEmotionalIntegration(db_path)


def process_inbound_message(session_id: str, message: str) -> Dict:
    """
    Обработать входящее сообщение.
    
    Вызывается из gateway при получении сообщения.
    
    Args:
        session_id: ID сессии
        message: текст сообщения
        
    Returns:
        Dict с emotion и tone_adjustment
    """
    if _emotional_integration is None:
        # Система не инициализирована
        return {
            'emotion': {'dominant': 'neutral', 'intensity': 0.0},
            'tone_adjustment': {'tone': 'standard', 'verbosity': 'standard'}
        }
    
    return _emotional_integration.process_message(session_id, message)


def check_session_alerts(session_id: str) -> List[Dict]:
    """
    Проверить алерты для сессии.
    
    Args:
        session_id: ID сессии
        
    Returns:
        List алертов
    """
    if _emotional_integration is None:
        return []
    
    return _emotional_integration.check_alerts(session_id)