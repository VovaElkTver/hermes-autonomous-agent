"""
LadybugGraphDB — Conversation Graph Database на LadybugDB.

Primary storage для графа диалогов:
- LadybugDB = primary storage (хранение, Cypher queries)
- NetworkX = для алгоритмов (выгрузка подграфа через get_as_networkx)

Схема:
- Message node: id, room_id, role, text, timestamp, identity
- FOLLOWS rel: Message -> Message
- FORKED_FROM rel: Message -> Message

Поддержка:
- Cross-context search (текстовый поиск CONTAINS)
- History per room (история комнаты)
- Fork support (создание новых веток)
- Export to NetworkX для алгоритмов

Примечание: vector search намеренно НЕ используется — LadybugDB extensions
(INSTALL vector) не работают (IO exception), array_cosine_similarity недоступна.
Semantic search вынесен в LanceDB-слой (gateway/planning_store.py).
"""

import os
import sys
import uuid
import time
import logging
from typing import Optional, Any

logger = logging.getLogger(__name__)

# LadybugDB import (re-checkable — a boot-time transient import failure must
# not latch 'unavailable' for the process life; see ladybug_available())
try:
    import ladybug as lb
    LADYBUG_AVAILABLE = True
except Exception:
    LADYBUG_AVAILABLE = False
    lb = None


def ladybug_available(retry: bool = True) -> bool:
    """Re-checkable ladybug availability.

    A boot-time import failure (transient, e.g. native-lib load race) must not
    latch 'unavailable' for the process life: re-attempt the import on a
    negative result so the graph source self-heals once the import works. A
    successful import latches True (fast path, no re-attempt). Python's import
    machinery is GIL-safe, so the re-attempt needs no extra lock.
    """
    global LADYBUG_AVAILABLE, lb
    if LADYBUG_AVAILABLE:
        return True
    if not retry:
        return False
    try:
        import ladybug as _lb
        lb = _lb
        LADYBUG_AVAILABLE = True
        return True
    except Exception:
        return False

# NetworkX for algorithms (optional)
try:
    import networkx as nx
    NX_AVAILABLE = True
except ImportError:
    NX_AVAILABLE = False
    nx = None


class LadybugGraphDB:
    """
    Граф диалогов на LadybugDB.

    LadybugDB как primary storage (чистый граф, без embeddings).
    NetworkX для графовых алгоритмов (через export).
    """

    def __init__(self, db_path: str | None = None):
        """
        Инициализация LadybugDB графа.

        Args:
            db_path: Путь к .lbug файлу (по умолчанию $HERMES_HOME/conversation_graph.lbug)
        """
        if not ladybug_available(retry=True):
            raise ImportError("ladybug not installed. Install: pip install ladybug>=0.23.1")

        if db_path is None:
            hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
            db_path = os.path.join(hermes_home, "conversation_graph.lbug")

        # Создаём директорию если нужно
        os.makedirs(os.path.dirname(db_path), exist_ok=True)

        self.db_path = db_path

        # Инициализируем LadybugDB
        self.db = lb.Database(db_path)
        self.conn = lb.Connection(self.db)

        # Создаём схему
        self._init_schema()

        logger.info(f"✅ LadybugGraphDB initialized: {db_path}")

    def _init_schema(self):
        """Инициализация схемы LadybugDB"""
        # Message node table (без embedding — vector extensions LadybugDB не работают)
        self.conn.execute("""
            CREATE NODE TABLE IF NOT EXISTS Message(
                id STRING PRIMARY KEY,
                room_id STRING,
                role STRING,
                text STRING,
                timestamp INT64,
                identity STRING
            )
        """)
        
        # FOLLOWS relationship (Message -> Message)
        self.conn.execute("""
            CREATE REL TABLE IF NOT EXISTS FOLLOWS(
                FROM Message TO Message
            )
        """)
        
        # FORKED_FROM relationship (Message -> Message)
        self.conn.execute("""
            CREATE REL TABLE IF NOT EXISTS FORKED_FROM(
                FROM Message TO Message
            )
        """)
    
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
        # Deterministic writer-side key: callers with a stable message id
        # (MessageEvent.message_id, state.db uid) pass msg_uid so re-delivery
        # is idempotent (MERGE on id), not a duplicate node. Fallback: uuid4.
        msg_id = f"msg_{msg_uid}" if msg_uid else f"msg_{uuid.uuid4().hex[:12]}"
        timestamp = int(time.time())
        if identity is None:
            # Writer-side identity label: this node's canonical short name
            # (identity.id), not a hardcoded foreign node (Вл 13.12 lineage).
            from hermes_cli.identity import node_identity
            identity = node_identity()

        # Upsert Message node (MERGE on id keeps re-adds idempotent)
        self.conn.execute(
            "MERGE (m:Message {id: $id}) "
            "SET m.room_id = $room_id, m.role = $role, m.text = $text, "
            "m.timestamp = $timestamp, m.identity = $identity",
            {
                "id": msg_id,
                "room_id": room_id,
                "role": role,
                "text": text,
                "timestamp": timestamp,
                "identity": identity
            }
        )
        
        # Добавляем связь FOLLOWS если есть родитель (MERGE = no duplicate edges)
        if parent_id:
            self.conn.execute(
                "MATCH (parent:Message {id: $parent_id}) "
                "MATCH (child:Message {id: $child_id}) "
                "MERGE (parent)-[:FOLLOWS]->(child)",
                {"parent_id": parent_id, "child_id": msg_id}
            )
        
        logger.info(f"✅ Message added: {msg_id} (room={room_id}, role={role})")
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
        result = self.conn.execute(
            "MATCH (m:Message {room_id: $room_id}) "
            "RETURN m.id AS id, m.role AS role, m.text AS text, "
            "m.timestamp AS timestamp, m.identity AS identity "
            "ORDER BY m.timestamp DESC LIMIT $limit",
            {"room_id": room_id, "limit": limit}
        )
        
        messages = []
        for row in result:
            messages.append({
                'id': row[0],
                'role': row[1],
                'text': row[2],
                'timestamp': row[3],
                'identity': row[4]
            })
        
        return messages
    
    def cross_context_search(self,
                           query: str,
                           exclude_rooms: list[str] | None = None,
                           limit: int = 20,
                           use_vector: bool = False) -> list[dict[str, Any]]:
        """
        Поиск по всем контекстам (cross-context recall).

        Только текстовый поиск (CONTAINS). Vector search удалён: LadybugDB
        extensions не работают (INSTALL vector → IO exception),
        array_cosine_similarity недоступна. Параметр use_vector оставлен
        для совместимости вызывающего кода и игнорируется.

        Args:
            query: Поисковый запрос
            exclude_rooms: Исключить эти комнаты
            limit: Максимум результатов
            use_vector: (deprecated, игнорируется)

        Returns:
            Список релевантных сообщений
        """
        if use_vector:
            logger.debug("cross_context_search(use_vector=True): vector search is not "
                         "supported in LadybugGraphDB; using text search")

        if exclude_rooms is None:
            exclude_rooms = []

        # Text-based search
        exclusion = ""
        params = {"query": query, "limit": limit}

        if exclude_rooms:
            exclusion = "AND NOT m.room_id IN $exclude_rooms"
            params["exclude_rooms"] = exclude_rooms

        result = self.conn.execute(
            f"MATCH (m:Message) "
            f"WHERE m.text CONTAINS $query {exclusion} "
            f"RETURN m.id AS id, m.room_id AS room_id, m.role AS role, "
            f"m.text AS text, m.timestamp AS timestamp, m.identity AS identity "
            f"ORDER BY m.timestamp DESC LIMIT $limit",
            params
        )

        results = []
        for row in result:
            results.append({
                'id': row[0],
                'room_id': row[1],
                'role': row[2],
                'text': row[3],
                'timestamp': row[4],
                'identity': row[5]
            })

        return results
    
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

        # Создаём узел форка
        self.conn.execute(
            "CREATE (:Message {id: $fork_id, room_id: $new_room_id, role: 'system', "
            "text: $text, timestamp: $timestamp, identity: 'Hermes-rtx5000'})",
            {
                "fork_id": fork_id,
                "new_room_id": new_room_id,
                "text": f"Forked context from {from_msg_id}",
                "timestamp": timestamp
            }
        )
        
        # Создаём связь FORKED_FROM
        self.conn.execute(
            "MATCH (parent:Message {id: $parent_id}) "
            "MATCH (fork:Message {id: $fork_id}) "
            "CREATE (parent)-[:FORKED_FROM]->(fork)",
            {"parent_id": from_msg_id, "fork_id": fork_id}
        )
        
        logger.info(f"✅ Context forked: {fork_id} (from={from_msg_id}, new_room={new_room_id})")
        return fork_id
    
    def get_fork_branches(self, msg_id: str) -> list[dict[str, Any]]:
        """
        Получить все ветки форков от сообщения.
        
        Args:
            msg_id: ID исходного сообщения
            
        Returns:
            Список форков
        """
        result = self.conn.execute(
            "MATCH (parent:Message {id: $msg_id})-[:FORKED_FROM]->(fork:Message) "
            "RETURN fork.id AS id, fork.room_id AS room_id, fork.timestamp AS timestamp",
            {"msg_id": msg_id}
        )
        
        branches = []
        for row in result:
            branches.append({
                'id': row[0],
                'room_id': row[1],
                'timestamp': row[2]
            })
        
        return branches
    
    def get_context_path(self, msg_id: str) -> list[dict[str, Any]]:
        """
        Получить путь от корня до сообщения (самый длинный путь).

        Args:
            msg_id: ID сообщения

        Returns:
            Путь от корня к сообщению
        """
        # Using Cypher variable-length path; pick the longest path.
        # NOTE: LadybugDB does not support list comprehension over nodes()
        # ("Variable n is not in scope"), so we extract node fields from the
        # node structs returned by nodes(path) in Python.
        result = self.conn.execute(
            "MATCH path = (root:Message)-[:FOLLOWS*0..]->(target:Message {id: $msg_id}) "
            "WITH path ORDER BY length(path) DESC LIMIT 1 "
            "RETURN nodes(path) AS path_nodes",
            {"msg_id": msg_id}
        )

        rows = list(result)
        if not rows:
            return []

        path_nodes = rows[0][0] or []
        path = []
        for node in path_nodes:
            if isinstance(node, dict):
                path.append({
                    'id': node.get('id'),
                    'role': node.get('role'),
                    'text': node.get('text')
                })
            else:
                # Node returned as list of values (id, role, text order)
                path.append({
                    'id': node[0] if len(node) > 0 else None,
                    'role': node[1] if len(node) > 1 else None,
                    'text': node[2] if len(node) > 2 else None
                })

        return path
    
    def get_all_rooms(self) -> list[str]:
        """Получить список всех комнат"""
        result = self.conn.execute(
            "MATCH (m:Message) RETURN DISTINCT m.room_id AS room_id ORDER BY room_id"
        )
        
        return [row[0] for row in result if row[0]]
    
    def get_stats(self) -> dict[str, Any]:
        """Получить статистику графа"""
        rooms = self.get_all_rooms()
        
        # Count messages
        result = self.conn.execute("MATCH (m:Message) RETURN count(m)")
        total_messages = next(iter(result))[0]
        
        return {
            'total_messages': total_messages,
            'total_rooms': len(rooms),
            'rooms': rooms,
            'db_path': self.db_path
        }
    
    def export_to_networkx(self) -> Optional['nx.DiGraph']:
        """
        Экспортировать граф в NetworkX для алгоритмов.
        
        Returns:
            NetworkX DiGraph или None если networkx не доступен
        """
        if not NX_AVAILABLE:
            logger.warning("networkx not available, cannot export")
            return None
        
        # Export all Message nodes and FOLLOWS edges
        result = self.conn.execute(
            "MATCH (a:Message)-[r:FOLLOWS]->(b:Message) RETURN a, r, b"
        )
        
        try:
            g = result.get_as_networkx()
            return g
        except Exception as e:
            logger.error(f"Failed to export to NetworkX: {e}")
            return None
    
    def close(self):
        """Закрыть соединение с LadybugDB"""
        if self.conn:
            del self.conn
        if self.db:
            del self.db


def main():
    """Тест LadybugGraphDB"""
    print("=== Testing LadybugGraphDB ===")
    print()
    
    # Создаём граф
    db = LadybugGraphDB()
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
        print(f"   [{msg['room_id']}] {msg['text'][:50]} (sim={msg.get('similarity', 'N/A')})")
    print()
    
    # Fork context
    print("4. Forking context:")
    db.fork_context(msg2, "new_branch_room")
    print()
    
    # Get fork branches
    print("5. Fork branches from msg2:")
    branches = db.get_fork_branches(msg2)
    for branch in branches:
        print(f"   Fork: {branch['id']} -> room {branch['room_id']}")
    print()
    
    # Статистика
    print("6. Database stats:")
    stats = db.get_stats()
    print(f"   Total messages: {stats['total_messages']}")
    print(f"   Total rooms: {stats['total_rooms']}")
    print(f"   Rooms: {', '.join(stats['rooms'])}")
    print()
    
    # Export to NetworkX
    print("7. Export to NetworkX:")
    g = db.export_to_networkx()
    if g:
        print(f"   Nodes: {g.number_of_nodes()}")
        print(f"   Edges: {g.number_of_edges()}")
    print()
    
    # Close
    db.close()
    
    print("✅ LadybugGraphDB test PASSED!")


if __name__ == "__main__":
    main()
