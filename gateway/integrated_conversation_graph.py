"""
Интеграция ConversationGraphDB с Global Identity.

Связывает граф диалогов с глобальной идентичностью агента:
- Каждое сообщение знает свою identity
- Cross-context search с учётом identity
- Единая личность во всех ветках графа

Поддерживает два backend'а:
- LadybugGraphDB (primary, LadybugDB storage + vector search)
- ConversationGraphDB (fallback, NetworkX + JSON)
"""

import os
import sys
from typing import Optional, Any

# Добавляем путь проекта
project_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_path not in sys.path:
    sys.path.insert(0, project_path)

from gateway.global_identity import get_identity_info
from gateway.conversation_graph_db import ConversationGraphDB

# LadybugDB backend (primary). Detection reflects the ladybug PACKAGE
# availability (the wrapper module imports cleanly even without it and keeps
# its own LADYBUG_AVAILABLE=False), so backend="auto" falls back to NetworkX
# instead of crashing when the extra is not installed.
try:
    from gateway.ladybug_graph_db import LadybugGraphDB, LADYBUG_AVAILABLE as _LB_PKG_AVAILABLE
    LADYBUG_BACKEND = bool(_LB_PKG_AVAILABLE)
except ImportError:
    LADYBUG_BACKEND = False
    LadybugGraphDB = None


class IntegratedConversationGraph:
    """
    Интегрированный граф диалогов с глобальной идентичностью.
    
    Обеспечивает:
    - Автоматическую привязку identity к каждому сообщению
    - Cross-context recall с фильтрацией по identity
    - Единообразную личность во всех комнатах
    """
    
    def __init__(self, db_path: str | None = None, identity_info: dict[str, str] | None = None,
                 backend: str = "auto"):
        """
        Args:
            db_path: Путь к файлу графа (.lbug для LadybugDB, .json для NetworkX fallback)
            identity_info: Информация об identity (family, instance, name)
            backend: Backend для хранения:
                - "auto": LadybugDB если доступен, иначе NetworkX (по умолчанию)
                - "ladybug": принудительно LadybugDB
                - "networkx": принудительно NetworkX
        """
        # Получаем identity
        if identity_info is None:
            identity_info = get_identity_info()
        
        self.identity = identity_info
        self.identity_name = identity_info.get('name', 'Unknown')
        self.backend = backend
        
        # Инициализируем граф в зависимости от backend'а
        if backend == "auto":
            if LADYBUG_BACKEND:
                self._init_ladybug_backend(db_path)
            else:
                self._init_networkx_backend(db_path)
        elif backend == "ladybug":
            if not LADYBUG_BACKEND:
                raise ImportError("LadybugDB backend requested but ladybug not available")
            self._init_ladybug_backend(db_path)
        else:  # networkx
            self._init_networkx_backend(db_path)
        
        print(f"✅ IntegratedConversationGraph initialized (backend: {self.backend_type})")
        print(f"   Identity: {self.identity_name}")
        print(f"   Family: {identity_info.get('family', 'N/A')}")
        print(f"   Instance: {identity_info.get('instance', 'N/A')}")
        print(f"   Graph: {self.graph.db_path}")
    
    def _init_ladybug_backend(self, db_path: Optional[str]):
        """Инициализировать LadybugDB backend"""
        # LadybugDB использует .lbug extension
        if db_path is None:
            hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
            db_path = os.path.join(hermes_home, "conversation_graph.lbug")
        elif not db_path.endswith('.lbug'):
            # Конвертируем .json -> .lbug если нужно
            db_path = db_path.replace('.json', '.lbug')
        
        self.graph = LadybugGraphDB(db_path)
        self.backend_type = "ladybug"
    
    def _init_networkx_backend(self, db_path: Optional[str]):
        """Инициализировать NetworkX backend (fallback)"""
        if db_path is None:
            hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
            db_path = os.path.join(hermes_home, "conversation_graph.json")
        elif not db_path.endswith('.json'):
            # Конвертируем .lbug -> .json если нужно
            db_path = db_path.replace('.lbug', '.json')
        
        self.graph = ConversationGraphDB(db_path)
        self.backend_type = "networkx"
    
    def add_message_with_identity(self,
                                 room_id: str,
                                 role: str,
                                 text: str,
                                 parent_id: Optional[str] = None,
                                 msg_uid: Optional[str] = None) -> str:
        """
        Добавить сообщение с автоматической привязкой identity.
        
        Args:
            room_id: ID комнаты
            role: Роль (user/assistant/system)
            text: Текст сообщения
            parent_id: ID родительского сообщения
            
        Returns:
            ID созданного сообщения
        """
        # Автоматически добавляем identity
        return self.graph.add_message(
            room_id=room_id,
            role=role,
            text=text,
            parent_id=parent_id,
            identity=self.identity_name,
            msg_uid=msg_uid,
        )
    
    def cross_context_search_with_identity(self,
                                          query: str,
                                          require_same_identity: bool = True,
                                          exclude_rooms: list[str] | None = None,
                                          limit: int = 20) -> list[dict[str, Any]]:
        """
        Поиск по всем контекстам с учётом identity.
        
        Args:
            query: Поисковый запрос
            require_same_identity: Требовать совпадения identity
            exclude_rooms: Исключить эти комнаты
            limit: Максимум результатов
            
        Returns:
            Список найденных сообщений
        """
        exclude_rooms = exclude_rooms or []
        results = self.graph.cross_context_search(
            query=query,
            exclude_rooms=exclude_rooms,
            limit=limit * 2  # Берём с запасом для фильтрации
        )
        
        # Фильтруем по identity если нужно
        if require_same_identity:
            results = [
                msg for msg in results
                if msg.get('identity') == self.identity_name
            ]
        
        return results[:limit]
    
    def get_room_context_with_identity(self, room_id: str) -> dict[str, Any]:
        """
        Получить контекст комнаты с information об identity.
        
        Args:
            room_id: ID комнаты
            
        Returns:
            Контекст комнаты
        """
        history = self.graph.get_room_history(room_id, limit=10)
        
        return {
            'room_id': room_id,
            'identity': self.identity_name,
            'family': self.identity.get('family', 'N/A'),
            'instance': self.identity.get('instance', 'N/A'),
            'recent_messages': history,
            'message_count': len(history)
        }
    
    def get_identity_summary(self) -> dict[str, Any]:
        """
        Получить сводку по identity и графу.

        Returns:
            Сводка identity
        """
        stats = self.graph.get_stats()

        return {
            'identity': {
                'name': self.identity_name,
                'family': self.identity.get('family', 'N/A'),
                'instance': self.identity.get('instance', 'N/A')
            },
            'graph': {
                'total_messages': stats['total_messages'],
                'total_rooms': stats['total_rooms'],
                'rooms': stats['rooms'],
                'db_path': stats['db_path'],
                'backend': self.backend_type
            }
        }
    
    def get_fork_branches(self, msg_id: str) -> list[dict[str, Any]]:
        """
        Получить все ветки форков от сообщения (только LadybugDB backend).

        Args:
            msg_id: ID исходного сообщения

        Returns:
            Список форков
        """
        if self.backend_type == "ladybug" and hasattr(self.graph, 'get_fork_branches'):
            return self.graph.get_fork_branches(msg_id)
        return []


def main():
    """Тест IntegratedConversationGraph"""
    print("=== Testing IntegratedConversationGraph ===")
    print()
    
    # Создаём интегрированный граф
    graph = IntegratedConversationGraph(
        db_path=os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "integrated_graph_test.json"),
        identity_info={
            'family': 'Hermes',
            'instance': 'rtx5000',
            'name': 'Hermes-rtx5000'
        }
    )
    print()
    
    # Добавляем сообщения
    print("1. Adding messages with identity:")
    msg1 = graph.add_message_with_identity("debug_room", "user", "Привет!")
    msg2 = graph.add_message_with_identity("debug_room", "assistant", "Привет! Чем помочь?")
    msg3 = graph.add_message_with_identity("work_room", "user", "Нужна помощь с отчётом")
    print(f"   ids: {msg1}, {msg2}, {msg3}")
    print()
    
    # Cross-context search
    print("2. Cross-context search with identity:")
    results = graph.cross_context_search_with_identity("отчёт")
    for msg in results:
        print(f"   [{msg['room_id']}] {msg['text'][:50]} (identity: {msg.get('identity', 'N/A')})")
    print()
    
    # Identity summary
    print("3. Identity summary:")
    summary = graph.get_identity_summary()
    print(f"   Identity: {summary['identity']['name']}")
    print(f"   Family: {summary['identity']['family']}")
    print(f"   Messages: {summary['graph']['total_messages']}")
    print(f"   Rooms: {summary['graph']['total_rooms']}")
    print()
    
    print("✅ IntegratedConversationGraph test PASSED!")


if __name__ == "__main__":
    main()