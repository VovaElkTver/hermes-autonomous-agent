#!/usr/bin/env python3
"""Миграция сообщений из state.db в LanceDB (иерархическая память)."""

import sqlite3
import sys
import os
from pathlib import Path

# Добавить путь к плагинам
sys.path.insert(0, str(Path(__file__).parent))

from plugins.agent_session.memory_store import LanceDBMemoryStore
from plugins.agent_session.embedding_provider import AsyncEmbeddingProvider

import asyncio
import numpy as np


def get_messages_from_state_db(state_db_path: str, session_id: str | None = None) -> list[dict]:
    """Получить сообщения из state.db."""
    conn = sqlite3.connect(state_db_path)
    conn.row_factory = sqlite3.Row

    if session_id:
        query = """
            SELECT id, session_id, role, content, timestamp, message_uid
            FROM messages
            WHERE session_id = ? AND content IS NOT NULL
            ORDER BY timestamp
        """
        rows = conn.execute(query, (session_id,)).fetchall()
    else:
        query = """
            SELECT id, session_id, role, content, timestamp, message_uid
            FROM messages
            WHERE content IS NOT NULL
            ORDER BY session_id, timestamp
        """
        rows = conn.execute(query).fetchall()

    conn.close()

    return [dict(row) for row in rows]


async def migrate_to_lancedb(
    state_db_path: str,
    lancedb_path: str,
    embedding_endpoint: str,
    embedding_model: str,
    session_id: str | None = None,
    window_size: int = 6,
    batch_size: int = 100,
):
    """Мигрировать сообщения из state.db в LanceDB."""
    print(f"Getting messages from {state_db_path}...")
    messages = get_messages_from_state_db(state_db_path, session_id)
    print(f"Found {len(messages)} messages")

    if not messages:
        print("No messages to migrate")
        return

    # Инициализировать LanceDB
    memory_store = LanceDBMemoryStore(Path(lancedb_path))
    print(f"LanceDB initialized at {lancedb_path}")

    # Инициализировать embedding provider
    config = {
        "embedding": {
            "endpoint": embedding_endpoint,
            "model": embedding_model,
        }
    }
    embedding_provider = AsyncEmbeddingProvider(config)

    # Сгруппировать по session_id
    sessions: dict[str, list[dict]] = {}
    for msg in messages:
        sid = msg["session_id"]
        if sid not in sessions:
            sessions[sid] = []
        sessions[sid].append(msg)

    print(f"Found {len(sessions)} sessions")

    # Мигрировать каждую сессию
    total_windows = 0
    for session_id, session_messages in sessions.items():
        print(f"\nMigrating session {session_id} ({len(session_messages)} messages)...")

        # Обработать окнами
        current_window = []
        for i, msg in enumerate(session_messages):
            current_window.append(msg)

            if len(current_window) >= window_size:
                # Создать окно
                head_uid = current_window[0]["message_uid"]
                message_uids = [m["message_uid"] for m in current_window]
                text = " ".join(m["content"] for m in current_window if m["content"])

                # Получить эмбеддинг
                try:
                    vector = await embedding_provider.get_embedding(text)
                    if vector is not None:
                        memory_store.store(
                            id=f"window_{head_uid}",
                            head_uid=head_uid,
                            n=len(current_window),
                            layer="window",
                            text=text,
                            vector=vector,
                            message_uids=message_uids,
                            session_id=session_id,
                            metadata={
                                "size": len(current_window),
                                "start_time": current_window[0]["timestamp"],
                                "end_time": current_window[-1]["timestamp"],
                            },
                        )
                        total_windows += 1

                        if total_windows % batch_size == 0:
                            print(f"  Migrated {total_windows} windows...")
                except Exception as e:
                    print(f"  Error embedding window: {e}")

                # Сдвинуть окно
                current_window = current_window[-window_size:]

        # Обработать остаток
        if current_window:
            head_uid = current_window[0]["message_uid"]
            message_uids = [m["message_uid"] for m in current_window]
            text = " ".join(m["content"] for m in current_window if m["content"])

            try:
                vector = await embedding_provider.get_embedding(text)
                if vector is not None:
                    memory_store.store(
                        id=f"window_{head_uid}",
                        head_uid=head_uid,
                        n=len(current_window),
                        layer="window",
                        text=text,
                        vector=vector,
                        message_uids=message_uids,
                        session_id=session_id,
                        metadata={
                            "size": len(current_window),
                            "start_time": current_window[0]["timestamp"],
                            "end_time": current_window[-1]["timestamp"],
                        },
                    )
                    total_windows += 1
            except Exception as e:
                print(f"  Error embedding final window: {e}")

    print(f"\nMigration complete: {total_windows} windows stored")
    print(f"LanceDB path: {lancedb_path}")
    print(f"Total records: {memory_store.count()}")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Migrate state.db to LanceDB")
    parser.add_argument("--state-db", default=os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "state.db"), help="Path to state.db")
    parser.add_argument("--lancedb", default=os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "agent_session_lancedb"), help="Path to LanceDB")
    parser.add_argument("--embedding-url", default="http://192.168.9.100:8003/v1/embeddings", help="Embedding endpoint")
    parser.add_argument("--embedding-model", default="qwen3-vl-embedding-2b-fp8", help="Embedding model")
    parser.add_argument("--session-id", help="Migrate only this session")
    parser.add_argument("--window-size", type=int, default=6, help="Window size")
    parser.add_argument("--batch-size", type=int, default=100, help="Print progress every N windows")

    args = parser.parse_args()

    asyncio.run(
        migrate_to_lancedb(
            state_db_path=args.state_db,
            lancedb_path=args.lancedb,
            embedding_endpoint=args.embedding_url,
            embedding_model=args.embedding_model,
            session_id=args.session_id,
            window_size=args.window_size,
            batch_size=args.batch_size,
        )
    )