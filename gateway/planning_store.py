"""
PlanningStore — semantic search по planning artifacts в LanceDB.

Архитектура разделения слоёв:
- LadybugDB (gateway/planning_graph.py): структура planning
  (Task/Decision/Artifact nodes + BLOCKED_BY/DEPENDS_ON/BELONGS_TO связи)
- LanceDB (этот модуль): семантика — embeddings planning artifacts
  (contract texts, step outputs) для поиска похожего по смыслу

Embeddings генерируются через gateway.dialogue_watcher._embed
(qwen3-vl-embedding-2b-fp8, dim 2048). Вл 25.12: недоступный endpoint =
НУЛЕВОЙ вектор (честная метка «не посчитано»), НЕ hash-мусор — cosine guard
в memory_store исключает нулевые строки из выдачи, а backfill_zero_vectors
досчитывает их при ожившем эндпоинте.

Хранение — через plugins.agent_session.memory_store.LanceDBMemoryStore
(таблица 'episodes', layer='planning').
"""

from __future__ import annotations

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

#: Честная метка «embedding не посчитан»: норма 0 → cosine guard даёт similarity 0,
#: строка выпадает из выдачи, но видима бэкиллу как pending-к-досчёту.
ZERO_EMBEDDING: list[float] = [0.0] * EMBED_DIM

# Кэш embedding'ов (текст -> вектор), чтобы не дёргать endpoint на каждом вызове
_EMBED_CACHE: dict[str, list[float]] = {}


def embed_or_none(text: str) -> Optional[list[float]]:
    """Real dim-2048 embedding, or None when the endpoint is unavailable.

    Честная семантика (Вл 25.12): нет связи — нет вектора; вызывающий код
    решает сам (store пишет ZERO_EMBEDDING и помечает строку к досчёту)."""
    if not text:
        text = " "
    cached = _EMBED_CACHE.get(text)
    if cached is not None:
        return None if not any(cached) else cached
    embedding: Optional[list[float]] = None
    try:
        from gateway.dialogue_watcher import _embed
        vectors = _embed([text])
        if vectors and len(vectors[0]) == EMBED_DIM and any(vectors[0]):
            embedding = list(vectors[0])
    except Exception as e:
        logger.debug(f"Embedding endpoint unavailable ({e}); zero-vector marker")
    if embedding is not None:
        _EMBED_CACHE[text] = embedding
    return embedding


def get_embedding(text: str) -> list[float]:
    """Embedding для записи/поиска: живой вектор или ZERO_EMBEDDING.

    Нулевой вектор — не мусор: cosine guard в memory_store даёт similarity 0
    для нулевых строк (выпадают из любой выдачи с threshold>0), а
    backfill_zero_vectors досчитывает их при ожившем эндпоинте."""
    return embed_or_none(text) or ZERO_EMBEDDING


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

    def backfill_zero_vectors(self, limit: int = 500) -> int:
        """Досчитать строки, записанные с ZERO_EMBEDDING (endpoint был недоступен).

        Идемпотентно: перебирает planning-слой, для каждой нуль-векторной строки
        пробует получить настоящий embedding; при первом же отказе endpoint'а
        останавливается чисто (остальное остаётся pending). id сохраняется
        (delete + store), текст/metadata не меняются. Возвращает число досчитанных."""
        rows = self.store.table.search().where(f"layer = '{PLANNING_LAYER}'").limit(limit).to_list()
        fixed = 0
        for r in rows:
            vec = np.asarray(r["vector"], dtype=np.float32)
            if vec.any():
                continue
            emb = embed_or_none(r["text"])
            if emb is None:
                break                      # endpoint всё ещё вниз — досчёт в следующий раз
            self.store.delete(r["id"])
            self.store.store(
                id=r["id"],
                head_uid=r["head_uid"],
                n=r.get("n", 1),
                layer=PLANNING_LAYER,
                text=r["text"],
                vector=np.asarray(emb, dtype=np.float32),
                message_uids=r["message_uids"],
                session_id=r["session_id"],
                metadata=json.loads(r.get("metadata") or "{}")
                if isinstance(r.get("metadata"), str) else (r.get("metadata") or {}),
            )
            fixed += 1
            logger.info("planning backfill: re-embedded %s", r["id"])
        return fixed

    def count_zero_vectors(self) -> int:
        """Диагностика здоровья провайдера: сколько planning-строк ждут досчёта."""
        rows = self.store.table.search().where(f"layer = '{PLANNING_LAYER}'").limit(100000).to_list()
        return sum(1 for r in rows if not np.asarray(r["vector"], dtype=np.float32).any())