"""
Миграция истории из state.db в граф диалогов.

Создаёт параллельный граф из:
- sessions (комнаты/сессии)
- messages (сообщения)

Граф сохраняется в отдельный файл: $HERMES_HOME/conversation_graph_migrated.json
"""

import os
import sys
import sqlite3
import json
from datetime import datetime
from typing import Dict, List, Any

# Добавляем путь для networkx
local_path = os.path.expanduser("~/.local/lib/python3.12/site-packages")
if local_path not in sys.path:
    sys.path.insert(0, local_path)

import networkx as nx


class HistoryMigrator:
    """Мигратор истории из state.db в граф"""
    
    def __init__(self, state_db_path: str, output_graph_path: str):
        """
        Args:
            state_db_path: Путь к state.db
            output_graph_path: Путь для сохранения графа
        """
        self.state_db_path = state_db_path
        self.output_graph_path = output_graph_path
        self.graph = nx.DiGraph()
        
        print(f"📦 Migrating history from: {state_db_path}")
        print(f"📊 Output graph: {output_graph_path}")
        print()
    
    def migrate(self) -> Dict[str, Any]:
        """Выполнить миграцию"""
        conn = sqlite3.connect(self.state_db_path)
        conn.row_factory = sqlite3.Row
        
        try:
            # 1. Загружаем сессии (комнаты)
            print("1. Loading sessions (rooms)...")
            sessions = self._load_sessions(conn)
            print(f"   Found {len(sessions)} sessions")
            
            # 2. Загружаем сообщения
            print("2. Loading messages...")
            messages = self._load_messages(conn)
            print(f"   Found {len(messages)} messages")
            
            # 3. Строим граф
            print("3. Building graph...")
            self._build_graph(sessions, messages)
            print(f"   Graph: {len(self.graph.nodes)} nodes, {len(self.graph.edges)} edges")
            
            # 4. Сохраняем
            print("4. Saving graph...")
            self._save_graph()
            print(f"   Saved to: {self.output_graph_path}")
            
            # 5. Статистика
            stats = self._get_stats()
            print()
            print("✅ Migration complete!")
            print(f"   Total messages: {stats['total_messages']}")
            print(f"   Total rooms: {stats['total_rooms']}")
            print(f"   Rooms: {', '.join(stats['rooms'][:10])}{'...' if len(stats['rooms']) > 10 else ''}")
            
            return stats
        
        finally:
            conn.close()
    
    def _load_sessions(self, conn: sqlite3.Connection) -> List[Dict[str, Any]]:
        """Загрузить сессии"""
        cursor = conn.execute("""
            SELECT id, source, chat_id, display_name, started_at, ended_at
            FROM sessions
            ORDER BY started_at
        """)
        
        sessions = []
        for row in cursor:
            sessions.append({
                'id': row['id'],
                'source': row['source'],
                'chat_id': row['chat_id'],
                'display_name': row['display_name'],
                'started_at': row['started_at'],
                'ended_at': row['ended_at']
            })
        
        return sessions
    
    def _load_messages(self, conn: sqlite3.Connection) -> List[Dict[str, Any]]:
        """Загрузить сообщения"""
        cursor = conn.execute("""
            SELECT id, session_id, role, content, timestamp, tool_name
            FROM messages
            WHERE content IS NOT NULL AND content != ''
            ORDER BY timestamp
        """)
        
        messages = []
        for row in cursor:
            messages.append({
                'id': row['id'],
                'session_id': row['session_id'],
                'role': row['role'],
                'content': row['content'][:500],  # Обрезаем для графа
                'timestamp': row['timestamp'],
                'tool_name': row['tool_name']
            })
        
        return messages
    
    def _build_graph(self, sessions: List[Dict[str, Any]], messages: List[Dict[str, Any]]):
        """Построить граф"""
        # Создаём узлы для сессий (комнат)
        for session in sessions:
            room_id = session['chat_id'] or session['id']
            self.graph.add_node(f"room_{room_id}",
                              type='room',
                              session_id=session['id'],
                              source=session['source'],
                              display_name=session['display_name'],
                              started_at=session['started_at'])
        
        # Создаём узлы для сообщений
        # Группируем по session_id для создания связей
        messages_by_session = {}
        for msg in messages:
            session_id = msg['session_id']
            if session_id not in messages_by_session:
                messages_by_session[session_id] = []
            messages_by_session[session_id].append(msg)
        
        # Добавляем сообщения и связи
        for session_id, session_messages in messages_by_session.items():
            # Находим соответствующую комнату
            room_node = None
            for node_id, data in self.graph.nodes(data=True):
                if data.get('session_id') == session_id:
                    room_node = node_id
                    break
            
            if not room_node:
                continue
            
            # Добавляем сообщения
            prev_msg_id = None
            for msg in session_messages:
                msg_id = f"msg_{msg['id']}"
                
                # GAP 5: Маппинг tool → assistant
                role = msg['role']
                if role == 'tool':
                    role = 'assistant'
                
                # GAP 6: Добавляем room_id из комнаты
                room_data = self.graph.nodes[room_node]
                room_id = room_data.get('display_name') or room_node
                
                self.graph.add_node(msg_id,
                                  type='message',
                                  session_id=session_id,
                                  room_id=room_id,  # GAP 6: добавляем room_id
                                  role=role,
                                  text=msg['content'],  # GAP 4: используем text не content
                                  content=msg['content'],  # Оставляем для совместимости
                                  timestamp=msg['timestamp'],
                                  tool_name=msg['tool_name'],
                                  identity='Hermes-rtx5000')  # GAP 2: добавляем identity
                
                # Связь с комнатой
                self.graph.add_edge(room_node, msg_id, relation='CONTAINS')
                
                # Связь с предыдущим сообщением
                if prev_msg_id:
                    self.graph.add_edge(prev_msg_id, msg_id, relation='FOLLOWS')
                
                prev_msg_id = msg_id
    
    def _save_graph(self):
        """Сохранить граф (dict формат для совместимости с _load)"""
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
        
        os.makedirs(os.path.dirname(self.output_graph_path), exist_ok=True)
        
        with open(self.output_graph_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    
    def _get_stats(self) -> Dict[str, Any]:
        """Получить статистику"""
        rooms = []
        messages_count = 0
        
        for node_id, data in self.graph.nodes(data=True):
            if data.get('type') == 'room':
                rooms.append(data.get('display_name') or node_id)
            elif data.get('type') == 'message':
                messages_count += 1
        
        return {
            'total_messages': messages_count,
            'total_rooms': len(rooms),
            'rooms': rooms
        }


def main():
    """Главная функция"""
    state_db = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "state.db")
    output_graph = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "conversation_graph_migrated.json")
    
    migrator = HistoryMigrator(state_db, output_graph)
    migrator.migrate()


if __name__ == "__main__":
    main()