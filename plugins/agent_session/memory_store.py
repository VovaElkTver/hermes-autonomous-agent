"""LanceDB Memory Store — иерархическая память с UID головы."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

try:  # agent-session extra may be absent — store stays inert until installed
    import lancedb
    import numpy as np
    import pyarrow as pa
except ImportError as _exc:
    lancedb = None
    np = None
    pa = None
    _IMPORT_ERROR = _exc

logger = logging.getLogger(__name__)

EMBED_DIM = 2048



def _json_default_ser(o):
    """ISO for datetime (the contract consumers parse); repr fallback for the rest.

    Root cause of the episode-drop bug is upstream timestamps arriving as real
    datetime objects (hierarchical_memory passes window[0]['timestamp']).
    """
    import datetime as _dtmod
    if isinstance(o, (_dtmod.datetime, _dtmod.date, _dtmod.time)):
        return o.isoformat()
    return str(o)

class LanceDBMemoryStore:
    """Хранилище иерархической памяти через LanceDB.

    Схема: id, head_uid, n, layer, text, vector(fp16, 2048),
    message_uids, children, session_id, metadata.
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.mkdir(parents=True, exist_ok=True)

        if lancedb is None:
            raise RuntimeError(
                "agent_session: lancedb/pyarrow/numpy not installed — "
                'install the agent-session extra (pip install ".[agent-session]")'
            ) from _IMPORT_ERROR

        # Подключиться к LanceDB
        self.db = lancedb.connect(str(self.db_path))

        # Создать таблицу episodes если нет
        self._init_table()

    def _init_table(self):
        """Инициализировать таблицу episodes."""
        schema = pa.schema([
            pa.field("id", pa.string()),            # "<layer>_<head_uid>"
            pa.field("head_uid", pa.string()),      # UID первого сообщения
            pa.field("n", pa.int32()),              # количество сообщений
            pa.field("layer", pa.string()),         # window/chunk/episode/topic
            pa.field("text", pa.string()),
            pa.field("vector", pa.list_(pa.float16(), EMBED_DIM)),  # fp16!
            pa.field("message_uids", pa.list_(pa.string())),  # все UID
            pa.field("children", pa.list_(pa.string())),        # дочерние ID
            pa.field("session_id", pa.string()),
            pa.field("metadata", pa.string()),      # JSON
        ])

        try:
            self.table = self.db.open_table("episodes")
            logger.debug("LanceDB table 'episodes' opened")
        except Exception:
            self.table = self.db.create_table("episodes", schema=schema)
            logger.info("LanceDB table 'episodes' created")

    def store(
        self,
        id: str,
        head_uid: str,
        n: int,
        layer: str,
        text: str,
        vector: np.ndarray,
        message_uids: list[str],
        session_id: str,
        metadata: dict,
        children: Optional[list[str]] = None,
    ) -> None:
        """Сохранить запись с иерархическими метаданными."""
        # Проверить размерность вектора
        if len(vector) != EMBED_DIM:
            raise ValueError(f"Vector dim {len(vector)} != {EMBED_DIM}")

        row = {
            "id": id,
            "head_uid": head_uid,
            "n": n,
            "layer": layer,
            "text": text,
            "vector": np.asarray(vector, dtype=np.float16).tolist(),
            "message_uids": message_uids,
            "children": children or [],
            "session_id": session_id,
                        "metadata": json.dumps(metadata or {}, ensure_ascii=False,
                                    default=_json_default_ser),
        }

        self.table.add([row])
        logger.debug(f"Stored {layer} {id} (n={n}, head={head_uid[:12]})")

    def search_similar(
        self,
        query_vector: np.ndarray,
        limit: int = 5,
        threshold: float = 0.7,
        session_id: Optional[str] = None,
        layer: Optional[str] = None,
    ) -> list[dict]:
        """Поиск похожих записей по вектору запроса.

        LanceDB использует L2 distance по умолчанию, но для embeddings
        вычисляем cosine similarity постфактум для корректного threshold.
        """
        if len(query_vector) != EMBED_DIM:
            raise ValueError(f"Query vector dim {len(query_vector)} != {EMBED_DIM}")

        query = self.table.search(np.asarray(query_vector, dtype=np.float16).tolist())

        if session_id:
            query = query.where(f"session_id = '{session_id}'")

        if layer:
            query = query.where(f"layer = '{layer}'")

        # Берём с запасом для постобработки
        results = query.limit(limit * 3).to_list()

        # Фильтр по cosine similarity (не L2 distance)
        filtered = []
        for r in results:
            vector = np.array(r["vector"], dtype=np.float16)
            similarity = self._cosine_similarity(query_vector, vector)
            if similarity >= threshold:
                r["_cosine_similarity"] = similarity
                filtered.append(r)

        return filtered[:limit]

    @staticmethod
    def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
        """Вычислить cosine similarity между двумя векторами."""
        # Нормализация для fp16 (fix: avoid overflow)
        a_float = a.astype(np.float32)
        b_float = b.astype(np.float32)

        norm_a = np.linalg.norm(a_float)
        norm_b = np.linalg.norm(b_float)

        if norm_a == 0 or norm_b == 0:
            return 0.0

        return float(np.dot(a_float, b_float) / (norm_a * norm_b))

    def get_by_id(self, id: str) -> Optional[dict]:
        """Получить запись по ID."""
        results = self.table.search().where(f"id = '{id}'").limit(1).to_list()
        return results[0] if results else None

    def get_children(self, parent_id: str) -> list[dict]:
        """Получить дочерние записи."""
        parent = self.get_by_id(parent_id)
        if not parent:
            return []

        # children — это list, не JSON string (fix: was trying json.loads)
        children_ids = parent.get("children", [])
        if not children_ids:
            return []

        query = " OR ".join([f"id = '{cid}'" for cid in children_ids])
        return self.table.search().where(f"({query})").to_list()

    def count(self) -> int:
        """Количество записей."""
        return self.table.count_rows()

    def delete(self, id: str) -> None:
        """Удалить запись по ID."""
        self.table.delete(f"id = '{id}'")