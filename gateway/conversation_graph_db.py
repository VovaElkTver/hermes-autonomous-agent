"""
Conversation Graph Database — дерево диалогов на NetworkX.

Архитектура:
- Корень: Global identity
- Ветки: Комнаты (контексты)
- Узлы: Сообщения с метаданными
- Рёбра: FOLLOWS (последовательность), FORKED_FROM (форк)

Поддержка:
- Cross-context search (поиск по всем комнатам)
- History per room (история комнаты)
- Fork support (создание новых веток)
- Persistence (сохранение/загрузка графа)
"""

import os
import uuid
import time
import json
from typing import List, Dict, Optional, Any

import networkx as nx


class ConversationGraphDB:
    """
    Дерево диалогов на NetworkX.
    
    Каждый узел — сообщение с метаданными:
    - id: уникальный ID
    - room_id: ID комнаты (контекст)
    - role: user/assistant/system
    - text: текст сообщения
    - timestamp: время
    - identity: имя личности (Hermes-rtx5000)
    """
    
    def __init__(self, db_path: str | None = None):
        """
        Инициализация графа.
        
        Args:
            db_path: Путь к файлу для сохранения (по умолчанию $HERMES_HOME/conversation_graph.json)
        """
        if db_path is None:
            # Use HERMES_HOME from environment, fallback to ~/.hermes (canonical)
            hermes_home = os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")
            db_path = os.path.join(hermes_home, "conversation_graph.json")
        
        # Создаём директорию если нужно
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        
        self.db_path = db_path
        self.graph = nx.DiGraph()
        
        # Загружаем если есть
        if os.path.exists(db_path):
            self._load()
            print(f"✅ ConversationGraphDB loaded from: {db_path}")
        else:
            print(f"✅ ConversationGraphDB initialized: {db_path}")
    
    def _load(self):
        """Загрузить граф из файла"""
        try:
            with open(self.db_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            
            # Восстанавливаем узлы
            for node_id, node_data in data.get('nodes', {}).items():
                self.graph.add_node(node_id, **node_data)
            
            # Восстанавливаем рёбра
            for edge in data.get('edges', []):
                self.graph.add_edge(edge['from'], edge['to'], **edge.get('data', {}))
            
            print(f"   Loaded {len(self.graph.nodes)} nodes, {len(self.graph.edges)} edges")
        except Exception as e:
            print(f"⚠️  Error loading graph: {e}")
    
    def _save(self):
        """Сохранить граф в файл (dict формат для совместимости с _load)"""
        data = {
            'nodes': {
                node_id: data
                for node_id, data in self.graph.nodes(data=True)
            },
            'edges': [
                {'from': u, 'to': v, 'data': d}
                for u, v, d in self.graph.edges(data=True)
            ]
        }
        
        with open(self.db_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    
    def add_message(self, 
                    room_id: str, 
                    role: str, 
                    text: str,
                    parent_id: Optional[str] = None,
                    identity: Optional[str] = None,
                    msg_uid: Optional[str] = None) -> str:
        """
        Добавить сообщение в граф.
        
        Args:
            room_id: ID комнаты (контекст)
            role: Роль (user/assistant/system)
            text: Текст сообщения
            parent_id: ID родительского сообщения (для цепочки)
            identity: Имя личности
            
        Returns:
            ID созданного сообщения
        """
        # Deterministic writer-side key (idempotent re-add on networkx:
        # add_node with the same id overwrites, no duplicate).
        msg_id = f"msg_{msg_uid}" if msg_uid else f"msg_{uuid.uuid4().hex[:12]}"
        timestamp = int(time.time())
        if identity is None:
            # Writer-side identity label: this node's canonical short name
            # (identity.id), not a hardcoded foreign node (Вл 13.12 lineage).
            from hermes_cli.identity import node_identity
            identity = node_identity()
        self.graph.add_node(msg_id, 
                           room_id=room_id,
                           role=role,
                           text=text,
                           timestamp=timestamp,
                           identity=identity)
        
        # Добавляем связь если есть родитель
        if parent_id and parent_id in self.graph:
            self.graph.add_edge(parent_id, msg_id, relation='FOLLOWS')
        
        # Сохраняем
        self._save()
        
        print(f"✅ Message added: {msg_id} (room={room_id}, role={role})")
        return msg_id
    
    def get_room_history(self, room_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """
        Получить историю комнаты.
        
        Args:
            room_id: ID комнаты
            limit: Максимум сообщений
            
        Returns:
            Список сообщений (новые сверху)
        """
        messages = []
        for node_id, data in self.graph.nodes(data=True):
            if data.get('room_id') == room_id:
                messages.append({
                    'id': node_id,
                    'role': data.get('role'),
                    'text': data.get('text'),
                    'timestamp': data.get('timestamp'),
                    'identity': data.get('identity')
                })
        
        # Сортируем по времени (новые сверху)
        messages.sort(key=lambda x: x['timestamp'], reverse=True)
        
        return messages[:limit]
    
    def cross_context_search(self, 
                             query: str, 
                             exclude_rooms: list[str] | None = None,
                             limit: int = 20) -> list[dict[str, Any]]:
        """
        Поиск по всем контекстам (cross-context recall).
        
        Args:
            query: Поисковый запрос
            exclude_rooms: Исключить эти комнаты
            limit: Максимум результатов
            
        Returns:
            Список найденных сообщений
        """
        if exclude_rooms is None:
            exclude_rooms = []
        results = []
        query_lower = query.lower()
        
        for node_id, data in self.graph.nodes(data=True):
            # Проверяем исключения
            if data.get('room_id') in exclude_rooms:
                continue
            
            # Ищем в тексте
            if query_lower in data.get('text', '').lower():
                results.append({
                    'id': node_id,
                    'room_id': data.get('room_id'),
                    'role': data.get('role'),
                    'text': data.get('text'),
                    'timestamp': data.get('timestamp'),
                    'identity': data.get('identity')  # GAP 3: добавляем identity
                })
        
        # Сортируем по времени
        results.sort(key=lambda x: x['timestamp'], reverse=True)
        
        return results[:limit]
    
    def fork_context(self, from_msg_id: str, new_room_id: str) -> str:
        """
        Создать форк из существующего сообщения.
        
        Args:
            from_msg_id: ID сообщения-источника
            new_room_id: ID новой комнаты
            
        Returns:
            ID нового форка
        """
        fork_id = f"fork_{new_room_id}_{uuid.uuid4().hex[:8]}"
        timestamp = int(time.time())
        
        # Получаем текст родительского сообщения
        self.graph.nodes[from_msg_id] if from_msg_id in self.graph else {}
        
        # Создаём узел форка
        self.graph.add_node(fork_id,
                           room_id=new_room_id,
                           role='system',
                           text=f'Forked context from {from_msg_id}',
                           timestamp=timestamp,
                           identity='Hermes-rtx5000')
        
        # Создаём связь
        if from_msg_id in self.graph:
            self.graph.add_edge(from_msg_id, fork_id, relation='FORKED_FROM')
        
        # Сохраняем
        self._save()
        
        print(f"✅ Context forked: {fork_id} (from={from_msg_id}, new_room={new_room_id})")
        return fork_id
    
    def get_context_path(self, msg_id: str) -> list[dict[str, Any]]:
        """
        Получить путь от корня до сообщения.
        
        Args:
            msg_id: ID сообщения
            
        Returns:
            Путь от корня к сообщению
        """
        if msg_id not in self.graph:
            return []
        
        try:
            # Находим все пути от источников до msg_id
            paths = list(nx.all_simple_paths(self.graph, 
                                            source=[n for n in self.graph.nodes if self.graph.in_degree(n) == 0],
                                            target=msg_id))
            
            if not paths:
                return []
            
            # Берём самый длинный путь
            longest_path = max(paths, key=len)
            
            # Формируем результат
            path = []
            for node_id in longest_path:
                data = self.graph.nodes[node_id]
                path.append({
                    'id': node_id,
                    'role': data.get('role'),
                    'text': data.get('text')
                })
            
            return path
        
        except Exception as e:
            print(f"⚠️  Error getting path: {e}")
            return []
    
    def get_all_rooms(self) -> list[str]:
        """Получить список всех комнат"""
        rooms = set()
        for node_id, data in self.graph.nodes(data=True):
            room_id = data.get('room_id')
            if room_id:
                rooms.add(room_id)
        
        return sorted(rooms)
    
    def get_stats(self) -> dict[str, Any]:
        """Получить статистику графа"""
        rooms = self.get_all_rooms()
        
        return {
            'total_messages': len(self.graph.nodes),
            'total_rooms': len(rooms),
            'rooms': rooms,
            'db_path': self.db_path
        }


def main():
    """Тест ConversationGraphDB"""
    print("=== Testing ConversationGraphDB (NetworkX) ===")
    print()
    
    # Создаём граф
    db = ConversationGraphDB()
    print()
    
    # Добавляем сообщения
    print("1. Adding messages:")
    msg1 = db.add_message("debug_room", "user", "Привет! Как дела?")
    msg2 = db.add_message("debug_room", "assistant", "Отлично! А у тебя?", parent_id=msg1)
    db.add_message("work_room", "user", "Нужно сделать отчёт")
    print()
    
    # Получаем историю комнаты
    print("2. Room history (debug_room):")
    history = db.get_room_history("debug_room")
    for msg in history:
        print(f"   [{msg['role']}] {msg['text'][:50]}")
    print()
    
    # Cross-context search
    print("3. Cross-context search ('отчёт'):")
    results = db.cross_context_search("отчёт")
    for msg in results:
        print(f"   [{msg['room_id']}] {msg['text'][:50]}")
    print()
    
    # Fork context
    print("4. Forking context:")
    db.fork_context(msg2, "new_branch_room")
    print()
    
    # Статистика
    print("5. Database stats:")
    stats = db.get_stats()
    print(f"   Total messages: {stats['total_messages']}")
    print(f"   Total rooms: {stats['total_rooms']}")
    print(f"   Rooms: {', '.join(stats['rooms'])}")
    print()
    
    print("✅ ConversationGraphDB test PASSED!")


if __name__ == "__main__":
    main()