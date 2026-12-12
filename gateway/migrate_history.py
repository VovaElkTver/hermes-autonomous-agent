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

try:  # package context
    from gateway.dialogue_chain import compute_dialogue_chain
except ImportError:  # script context (python gateway/migrate_history.py)
    from dialogue_chain import compute_dialogue_chain


class HistoryMigrator:
    """Мигратор истории из state.db в граф"""
    
    def __init__(self, state_db_path: str, output_graph_path: str,
                 include_inactive: bool = False):
        """
        Args:
            state_db_path: Путь к state.db
            output_graph_path: Путь для сохранения графа
            include_inactive: True — включать также не-канонические строки
                (active=0: слитые компакцией версии/ревизии). По умолчанию
                граф строится только по канонической цепочке active=1.
        """
        self.state_db_path = state_db_path
        self.output_graph_path = output_graph_path
        self.include_inactive = include_inactive
        self.graph = nx.DiGraph()
        
        print(f"📦 Migrating history from: {state_db_path}")
        print(f"📊 Output graph: {output_graph_path}")
        print()
    
    def migrate(self) -> dict[str, Any]:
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
    
    def _load_sessions(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        """Загрузить сессии (schema-устойчиво: отсутствующие колонки → None)."""
        want = ['id', 'source', 'chat_id', 'display_name', 'started_at', 'ended_at']
        try:
            have = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        except sqlite3.Error:
            have = set()
        selected = [c for c in want if c in have]
        if 'id' not in selected:
            return []
        order = " ORDER BY started_at" if 'started_at' in have else ""
        cursor = conn.execute(f"SELECT {', '.join(selected)} FROM sessions{order}")

        sessions = []
        for row in cursor:
            item = {c: None for c in want}
            for i, c in enumerate(selected):
                item[c] = row[i]
            sessions.append(item)

        return sessions
    
    def _load_messages(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        """Загрузить каноническую цепочку сообщений (schema-устойчиво).

        Ядро ``gateway.dialogue_chain``: ключ — ``message_uid``, канон —
        ``active=1`` с дедупом версий, ``prev_message_uid`` — указатель на
        предыдущую запись цепочки. Прямого SELECT с фиксированными колонками
        больше нет: при смене схемы state.db колонки резолвятся через PRAGMA
        с фолбэками (требование owner 2026-12-12).
        """
        records = compute_dialogue_chain(
            conn,
            active_only=not self.include_inactive,
            include_content=True,
            content_limit=500,
            require_content=True,
            extra_columns=["tool_name"],
        )

        messages = []
        for rec in records:
            messages.append({
                'message_uid': rec['message_uid'],
                'prev_message_uid': rec['prev_message_uid'],
                'session_id': rec['session_id'],
                'role': rec['role'],
                'content': rec.get('content'),
                'timestamp': rec['timestamp'],
                'tool_name': rec.get('tool_name'),
                'display_order': rec['display_order'],
            })

        return messages
    
    def _build_graph(self, sessions: list[dict[str, Any]], messages: list[dict[str, Any]]):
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
            
            # Добавляем сообщения: ключ узла — message_uid (ремэп-цель),
            # ребро FOLLOWS строится по prev_message_uid из цепочки.
            for msg in session_messages:
                msg_id = f"msg_{msg['message_uid']}"
                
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
                                  identity='Hermes-rtx5000',  # GAP 2: добавляем identity
                                  message_uid=msg['message_uid'],
                                  prev_message_uid=msg['prev_message_uid'],
                                  display_order=msg['display_order'])
                
                # Связь с комнатой
                self.graph.add_edge(room_node, msg_id, relation='CONTAINS')
                
                # Связь с предыдущим сообщением цепочки (back-pointer)
                prev_uid = msg.get('prev_message_uid')
                if prev_uid:
                    self.graph.add_edge(f"msg_{prev_uid}", msg_id, relation='FOLLOWS')
    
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
    
    def _get_stats(self) -> dict[str, Any]:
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
    _home = os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")
    state_db = os.path.join(_home, "state.db")
    output_graph = os.path.join(_home, "conversation_graph_migrated.json")
    
    migrator = HistoryMigrator(state_db, output_graph)
    migrator.migrate()


if __name__ == "__main__":
    main()