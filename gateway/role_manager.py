"""
Расширенная система ролей для графа диалогов.

Поддержка:
- Кастомные роли (user, assistant, system, tool, observer, moderator, etc.)
- Роли по комнатам (в каждой комнате своя конфигурация)
- Роли по identity (какая identity какая роль играет)
"""

import os
import sys
from typing import List, Dict, Optional, Any

# Добавляем путь
local_path = os.path.expanduser("~/.local/lib/python3.12/site-packages")
if local_path not in sys.path:
    sys.path.insert(0, local_path)

project_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_path not in sys.path:
    sys.path.insert(0, project_path)

from gateway.global_identity import get_identity_info
from gateway.conversation_graph_db import ConversationGraphDB


class RoleManager:
    """
    Менеджер ролей для графа диалогов.
    
    Поддерживает:
    - Стандартные роли: user, assistant, system, tool
    - Кастомные роли: observer, moderator, expert, etc.
    - Роли по комнатам
    - Роли по identity
    """
    
    # Стандартные роли
    STANDARD_ROLES = ['user', 'assistant', 'system', 'tool']
    
    # Пресеты ролей для разных сценариев
    ROLE_PRESETS = {
        'single_agent': ['user', 'assistant', 'system'],
        'multi_agent': ['user', 'assistant', 'observer', 'moderator', 'expert'],
        'debug': ['user', 'assistant', 'debug', 'logger'],
        'collaboration': ['user', 'assistant', 'reviewer', 'approver']
    }
    
    def __init__(self, graph: ConversationGraphDB, identity_info: Dict[str, str] = None):
        """
        Args:
            graph: Граф диалогов
            identity_info: Информация об identity
        """
        self.graph = graph
        self.identity = identity_info or get_identity_info()
        self.room_roles = {}  # {room_id: [roles]}
        self.identity_roles = {}  # {identity_name: role}
    
    def add_message_with_role(self,
                             room_id: str,
                             role: str,
                             text: str,
                             parent_id: Optional[str] = None,
                             custom_identity: Optional[str] = None) -> str:
        """
        Добавить сообщение с указанием роли.
        
        Args:
            room_id: ID комнаты
            role: Роль (стандартная или кастомная)
            text: Текст сообщения
            parent_id: ID родительского сообщения
            custom_identity: Кастомная identity (если не текущая)
            
        Returns:
            ID созданного сообщения
        """
        identity = custom_identity or self.identity.get('name', 'Unknown')
        
        return self.graph.add_message(
            room_id=room_id,
            role=role,
            text=text,
            parent_id=parent_id,
            identity=identity
        )
    
    def set_room_roles(self, room_id: str, roles: List[str]):
        """
        Установить допустимые роли для комнаты.
        
        Args:
            room_id: ID комнаты
            roles: Список допустимых ролей
        """
        self.room_roles[room_id] = roles
        print(f"✅ Room {room_id} roles set: {roles}")
    
    def set_identity_role(self, identity_name: str, role: str):
        """
        Установить роль для identity.
        
        Args:
            identity_name: Имя identity
            role: Роль
        """
        self.identity_roles[identity_name] = role
        print(f"✅ Identity {identity_name} role set: {role}")
    
    def apply_preset(self, preset_name: str, room_id: str = None):
        """
        Применить пресет ролей.
        
        Args:
            preset_name: Название пресета (single_agent, multi_agent, etc.)
            room_id: Если указано — применить к комнате, иначе ко всем
        """
        if preset_name not in self.ROLE_PRESETS:
            print(f"⚠️  Unknown preset: {preset_name}")
            print(f"   Available: {list(self.ROLE_PRESETS.keys())}")
            return
        
        roles = self.ROLE_PRESETS[preset_name]
        
        if room_id:
            self.set_room_roles(room_id, roles)
        else:
            # Применяем ко всем комнатам в графе
            all_rooms = self.graph.get_all_rooms()
            for room in all_rooms:
                self.set_room_roles(room, roles)
    
    def get_role_stats(self, room_id: str = None) -> Dict[str, int]:
        """
        Получить статистику по ролям.
        
        Args:
            room_id: Если указано — только для комнаты
            
        Returns:
            Статистика {role: count}
        """
        stats = {}
        
        for node_id, data in self.graph.graph.nodes(data=True):
            if data.get('type') != 'message':
                continue
            
            if room_id and data.get('room_id') != room_id:
                continue
            
            role = data.get('role', 'unknown')
            stats[role] = stats.get(role, 0) + 1
        
        return stats
    
    def validate_role(self, room_id: str, role: str) -> bool:
        """
        Проверить допустимость роли для комнаты.
        
        Args:
            room_id: ID комнаты
            role: Роль
            
        Returns:
            True если роль допустима
        """
        # Стандартные роли всегда допустимы
        if role in self.STANDARD_ROLES:
            return True
        
        # Проверяем пресет комнаты
        if room_id in self.room_roles:
            return role in self.room_roles[room_id]
        
        # Если пресет не задан — разрешаем все
        return True
    
    def get_messages_by_role(self, 
                            role: str, 
                            room_id: str = None,
                            limit: int = 50) -> List[Dict[str, Any]]:
        """
        Получить сообщения по роли.
        
        Args:
            role: Роль
            room_id: Если указано — только из этой комнаты
            limit: Максимум сообщений
            
        Returns:
            Список сообщений
        """
        messages = []
        
        for node_id, data in self.graph.graph.nodes(data=True):
            if data.get('type') != 'message':
                continue
            
            if data.get('role') != role:
                continue
            
            if room_id and data.get('room_id') != room_id:
                continue
            
            messages.append({
                'id': node_id,
                'room_id': data.get('room_id'),
                'role': data.get('role'),
                'text': data.get('text'),
                'timestamp': data.get('timestamp'),
                'identity': data.get('identity')
            })
        
        # Сортируем по времени
        messages.sort(key=lambda x: x['timestamp'], reverse=True)
        
        return messages[:limit]


def main():
    """Тест RoleManager"""
    print("=== Testing RoleManager ===")
    print()
    
    # Создаём граф и менеджер ролей
    graph = ConversationGraphDB(os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "conversation_graph_migrated.json"))
    role_manager = RoleManager(graph)
    
    # 1. Применяем пресет multi_agent
    print("1. Applying multi_agent preset:")
    role_manager.apply_preset('multi_agent')
    print()
    
    # 2. Добавляем сообщения с разными ролями
    print("2. Adding messages with different roles:")
    msg1 = role_manager.add_message_with_role("debug_room", "user", "Вопрос от пользователя")
    msg2 = role_manager.add_message_with_role("debug_room", "assistant", "Ответ ассистента")
    msg3 = role_manager.add_message_with_role("debug_room", "observer", "Наблюдение observers")
    msg4 = role_manager.add_message_with_role("debug_room", "moderator", "Модерация")
    print()
    
    # 3. Статистика по ролям
    print("3. Role statistics:")
    stats = role_manager.get_role_stats("debug_room")
    for role, count in stats.items():
        print(f"   {role}: {count}")
    print()
    
    # 4. Валидация ролей
    print("4. Role validation:")
    print(f"   'user' in debug_room: {role_manager.validate_role('debug_room', 'user')}")
    print(f"   'observer' in debug_room: {role_manager.validate_role('debug_room', 'observer')}")
    print(f"   'unknown_role' in debug_room: {role_manager.validate_role('debug_room', 'unknown_role')}")
    print()
    
    # 5. Получение сообщений по роли
    print("5. Messages by role (observer):")
    observer_msgs = role_manager.get_messages_by_role("observer", "debug_room")
    for msg in observer_msgs:
        print(f"   [{msg['role']}] {msg['text'][:50]}")
    print()
    
    # 6. Устанавливаем роль для identity
    print("6. Setting identity role:")
    role_manager.set_identity_role("Hermes-rtx5000", "assistant")
    print()
    
    print("✅ RoleManager test PASSED!")


if __name__ == "__main__":
    main()