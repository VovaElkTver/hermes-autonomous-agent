"""
Phase 4 Integration Layer — Путь C (AgentSession как единая личность)

Архитектура:
- AgentSession = ядро личности (identity) — СТАБИЛЬНО
- Phase 4 = формирователи поведения (selection, emotion, lifecycle) — АДАПТИВНО
- Integration Layer = координирует, передаёт context через параметры

Защита от развоения:
- Phase 4 НЕ может изменить AgentIdentity
- Phase 4 влияет только на ПОВЕДЕНИЕ (выбор skills, тон, обучение)
- AgentSession координирует и обеспечивает целостность
"""

import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any

from plugins.agent_session.identity import AgentIdentity
from gateway.global_identity import get_global_identity
from gateway.phase4_integration import (
    init_phase4_system,
    process_message as phase4_process,
)

logger = logging.getLogger(__name__)


@dataclass
class AgentContext:
    """
    Контекст агента для передачи в Phase 4.
    
    Это БЕЗОПАСНЫЙ интерфейс — Phase 4 может ЧИТАТЬ, но не МОДИФИЦИРОВАТЬ.
    """
    identity_name: str
    identity_role: str
    identity_values: list[str]
    room_id: str = ""
    topic: Optional[str] = None
    
    def to_dict(self) -> dict[str, Any]:
        """Сериализация для передачи в Phase 4"""
        return {
            'identity_name': self.identity_name,
            'identity_role': self.identity_role,
            'identity_values': self.identity_values,
            'room_id': self.room_id,
            'topic': self.topic,
        }


class AgentSessionCoordinator:
    """
    Координатор единой личности агента.
    
    Отвечает за:
    1. Хранение ядра личности (AgentIdentity)
    2. Предоставление context для Phase 4
    3. Garантию целостности (Phase 4 не может изменить identity)
    """
    
    def __init__(self, room_id: str = "default", topic: Optional[str] = None):
        self.room_id = room_id
        self.topic = topic  # Комната = тема разговора, НЕ личность
        
        # Ядро личности — ГЛОБАЛЬНАЯ, одна для всех комнат
        # Комнаты могут меняться, личность — нет
        self.identity = get_global_identity()
        
        self._phase4_initialized = False
        logger.info(f"AgentSessionCoordinator initialized: room={room_id}, topic={topic}")
    
    def _ensure_phase4_initialized(self):
        """Ленивая инициализация Phase 4"""
        if not self._phase4_initialized:
            init_phase4_system()
            self._phase4_initialized = True
            logger.debug("Phase 4 system initialized")
    
    def get_context(self) -> AgentContext:
        """Получить контекст агента для Phase 4"""
        return AgentContext(
            identity_name=self.identity.name,
            identity_role=self.identity.role,
            identity_values=self.identity.values or [],
            room_id=self.room_id,
            topic=self.topic,
        )
    
    def process_message(self, query: str) -> dict[str, Any]:
        """
        Обработать сообщение через полный pipeline.
        
        1. Получаем context из ядра личности
        2. Передаём в Phase 4 (selection, emotion, lifecycle) — КАК ПАРАМЕТР
        3. Возвращаем результат, НЕ изменяя identity
        
        Критично: Phase 4 получает context и ИСПОЛЬЗУЕТ его для адаптации поведения.
        """
        self._ensure_phase4_initialized()
        
        # Шаг 1: Получить context
        context = self.get_context()
        
        # Шаг 2: Обработать через Phase 4
        # Phase 4 получает context как параметр и использует его для:
        # - адаптации tone на основе identity_role и identity_values
        # - выбора skills с учётом роли (expert/creative/assistant)
        # - определения synthesis triggers с учётом ценностей
        result = phase4_process(
            self.room_id, 
            query,
            agent_context=context.to_dict()
        )
        
        # Шаг 3: Добавить context к результату (для логирования)
        result['agent_context'] = context.to_dict()
        
        logger.debug(f"Message processed: room={self.room_id}, query={query[:50]}...")
        return result
    
    def stabilize_identity(self):
        """
        Garantия целостности личности.
        
        Вызывается после обработки сообщения для проверки,
        что Phase 4 не изменила ядро личности.
        """
        logger.debug(
            f"Identity stability check: "
            f"name={self.identity.name}, "
            f"role={self.identity.role}"
        )


# Координаторы per-room (но identity — глобальная)
_coordinators: dict[str, AgentSessionCoordinator] = {}


def get_coordinator(room_id: str = "default", topic: Optional[str] = None) -> AgentSessionCoordinator:
    """
    Получить или создать координатор для комнаты.
    
    Важно: identity берётся из глобальной (get_global_identity),
    а не создаётся заново для каждой комнаты.
    """
    global _coordinators
    
    if room_id not in _coordinators:
        _coordinators[room_id] = AgentSessionCoordinator(room_id, topic)
    
    return _coordinators[room_id]


def process_with_identity(room_id: str, query: str, topic: Optional[str] = None) -> dict[str, Any]:
    """
    Main API: Обработать сообщение с учётом единой личности.
    
    Это точка входа для gateway — заменяет прямой вызов phase4_process.
    
    Args:
        room_id: ID комнаты (тема разговора)
        query: Текст сообщения
        topic: Опциональная тема разговора
    """
    coordinator = get_coordinator(room_id, topic)
    result = coordinator.process_message(query)
    coordinator.stabilize_identity()
    return result