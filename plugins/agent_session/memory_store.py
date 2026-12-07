"""LanceDB Memory Store — эмбеддинги для cross-session context."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import lancedb
import numpy as np
import pyarrow as pa
import requests

logger = logging.getLogger(__name__)


class LanceDBMemoryStore:
    """Хранилище эмбеддингов через LanceDB."""
    
    def __init__(
        self,
        db_path: Path,
        embedding_url: str,
        embedding_model: str = "qwen3-vl-embedding-2b-fp8",
    ):
        self.db_path = db_path
        self.embedding_url = embedding_url
        self.embedding_model = embedding_model
        
        # Подключиться к LanceDB
        self.db = lancedb.connect(str(db_path))
        
        # Создать таблицу episodes если нет
        self._init_table()
    
    def _init_table(self):
        """Инициализировать таблицу episodes."""
        try:
            self.table = self.db.open_table("episodes")
            logger.debug("LanceDB table 'episodes' opened")
        except Exception:
            # Создать новую таблицу с pyarrow schema
            schema = pa.schema([
                pa.field("id", pa.string()),
                pa.field("session_id", pa.string()),
                pa.field("text", pa.string()),
                pa.field("vector", pa.list_(pa.float32(), 2048)),
                pa.field("timestamp", pa.string()),
                pa.field("metadata", pa.string()),
            ])
            self.table = self.db.create_table("episodes", schema=schema)
            logger.info("LanceDB table 'episodes' created")
    
    def _embed(self, text: str) -> np.ndarray:
        """Получить эмбеддинг через API."""
        try:
            response = requests.post(
                self.embedding_url,
                json={
                    "model": self.embedding_model,
                    "input": [text],
                },
                timeout=10,
            )
            response.raise_for_status()
            
            embedding = response.json()["data"][0]["embedding"]
            return np.array(embedding, dtype=np.float16)  # fp16
        
        except Exception as e:
            logger.error(f"Embedding failed: {e}")
            return np.zeros(2048, dtype=np.float16)
    
    def store_episode(
        self,
        session_id: str,
        text: str,
        metadata: dict | None = None,
    ):
        """Сохранить эпизод в память."""
        import uuid
        from datetime import datetime
        
        episode_id = str(uuid.uuid4())
        timestamp = datetime.now().isoformat()
        
        # Получить эмбеддинг
        vector = self._embed(text)
        
        # Сохранить в LanceDB
        self.table.add({
            "id": episode_id,
            "session_id": session_id,
            "text": text,
            "vector": vector,
            "timestamp": timestamp,
            "metadata": json.dumps(metadata or {}),
        })
        
        logger.debug(f"Episode {episode_id} stored in LanceDB")
    
    def search_relevant(
        self,
        query: str,
        session_id: str | None = None,
        limit: int = 10,
        threshold: float = 0.7,
    ) -> list[dict]:
        """Найти релевантные эпизоды."""
        # Получить эмбеддинг запроса
        query_vector = self._embed(query)
        
        # Поиск в LanceDB
        results = self.table.search(query_vector).limit(limit).to_list()
        
        # Фильтровать по threshold
        relevant = [
            r for r in results
            if r.get("_distance", 1.0) < (1.0 - threshold)
        ]
        
        return relevant

