"""
PlanningStore — semantic search по planning artifacts в LanceDB.

Архитектура разделения слоёв:
- LadybugDB (gateway/planning_graph.py): структура planning
  (Task/Decision/Artifact nodes + BLOCKED_BY/DEPENDS_ON/BELONGS_TO связи)
- LanceDB (этот модуль): семантика — embeddings planning artifacts
  (contract texts, step outputs) для поиска похожего по смыслу

Embeddings генерируются через gateway.dialogue_watcher._embed
(qwen3-vl-embedding-2b-fp8, dim 2048) с fallback на детерминированный
hash-based embedding, если endpoint недоступен — чтобы migration и тесты
работали офлайн.

Хранение — через plugins.agent_session.memory_store.LanceDBMemoryStore
(таблица 'episodes', layer='planning').
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

import numpy as np

logger = logging.getLogger(__name__)

# Гарантируем импорт plugins.agent_session.memory_store из корня проекта
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from plugins.agent_session.memory_store import LanceDBMemoryStore, EMBED_DIM

PLANNING_LAYER = "planning"

# Кэш embedding'ов (текст -> вектор), чтобы не дёргать endpoint на каждом вызове
_EMBED_CACHE: dict[str, list[float]] = {}


def get_embedding(text: str) -> list[float]:
    """
    Получить embedding текста (dim 2048).

    Priority: gateway.dialogue_watcher._embed (real model).
    Fallback: детерминированный hash-based embedding (тесты/офлайн),
    чтобы не ломать migration при недоступном endpoint.
    """
    if not text:
        text = " "

    cached = _EMBED_CACHE.get(text)
    if cached is not None:
        return cached

    embedding: Optional[list[float]] = None
    try:
        from gateway.dialogue_watcher import _embed
        vectors = _embed([text])
        if vectors and len(vectors[0]) == EMBED_DIM:
            embedding = vectors[0]
    except Exception as e:
        logger.debug(f"Embedding endpoint unavailable ({e}); using hash fallback")

    if embedding is None:
        embedding = _hash_embedding(text)

    _EMBED_CACHE[text] = embedding
    return embedding


def _hash_embedding(text: str) -> list[float]:
    """Детерминированный hash-based embedding (fallback, dim 2048)."""
    #sha256-2048 = 64 байт; expand через повторные хэши с солью, чтобы получить 2048 значений
    out: list[float] = []
    counter = 0
    while len(out) < EMBED_DIM:
        digest = hashlib.sha256(f"{counter}:{text}".encode()).digest()
        out.extend(b / 255.0 for b in digest)
        counter += 1
    return out[:EMBED_DIM]


class PlanningStore:
    """Semantic search по planning artifacts в LanceDB."""

    def __init__(self, db_path: Path | str):
        """
        Инициализация planning store.

        Args:
            db_path: Директория LanceDB (например ~/.hermes/planning_lancedb)
        """
        self.db_path = Path(db_path)
        self.store = LanceDBMemoryStore(self.db_path)

    def add_artifact(self,
                     run_id: str,
                     artifact_id: str,
                     kind: str,
                     text: str,
                     metadata: Optional[dict] = None) -> str:
        """
        Сохранить planning artifact с embedding'ом.

        Args:
            run_id: ID задачи/run (используется как session_id для фильтрации)
            artifact_id: Уникальный ID артефакта (revision_id и т.п.)
            kind: Тип ('contract', 'step_output', ...)
            text: Текст артефакта
            metadata: Дополнительные метаданные

        Returns:
            ID записи в LanceDB
        """
        embedding = get_embedding(text)
        record_id = f"planning-{run_id}-{artifact_id}"

        self.store.store(
            id=record_id,
            head_uid=artifact_id,
            n=1,
            layer=PLANNING_LAYER,
            text=text,
            vector=np.asarray(embedding, dtype=np.float32),
            message_uids=[artifact_id],
            session_id=run_id,
            metadata={**(metadata or {}), 'kind': kind, 'run_id': run_id},
        )
        logger.debug(f"Planning artifact stored: {record_id} (kind={kind})")
        return record_id

    def search_similar(self,
                       query: str,
                       limit: int = 5,
                       run_id: Optional[str] = None,
                       threshold: float = 0.7) -> list[dict]:
        """
        Vector search похожих planning artifacts.

        Args:
            query: Поисковый запрос
            limit: Максимум результатов
            run_id: Фильтр по задаче/run (опционально)
            threshold: Минимальный cosine similarity

        Returns:
            Список записей с полем _cosine_similarity
        """
        query_embedding = get_embedding(query)
        results = self.store.search_similar(
            query_vector=np.asarray(query_embedding, dtype=np.float32),
            limit=limit,
            threshold=threshold,
            session_id=run_id,
            layer=PLANNING_LAYER,
        )
        return results

    def count(self) -> int:
        """Количество записей в planning-слое."""
        rows = self.store.table.search().where(f"layer = '{PLANNING_LAYER}'").limit(100000).to_list()
        return len(rows)

    def delete(self, record_id: str) -> None:
        """Удалить запись по ID."""
        self.store.delete(record_id)