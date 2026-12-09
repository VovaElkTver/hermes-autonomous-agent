"""AgentSession Manager — мозг агента."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Any

from .embedding_provider import AsyncEmbeddingProvider
from .identity import AgentIdentity
from .memory_store import EMBED_DIM, LanceDBMemoryStore

logger = logging.getLogger(__name__)

# Dead local default (implementation plan 10.12, F7): only LAN hosts (.99/.100) served the
# embedding model at probe time. Config's endpoint is authoritative; this is a warning, not a
# silent failure trap.
_LEGACY_LOCAL_ENDPOINT = "http://127.0.0.1:8003/v1/embeddings"


def _run_async(coro_factory):
    """Run a coroutine to completion from the current thread.

    Plugin hooks execute in the dispatcher's worker threads (hermes_cli.plugins_dispatch
    .resolve_plugin_command_result), where ``asyncio.run`` is the documented bridge for
    coroutine handlers. Never ``run_coroutine_threadsafe`` back onto a caller's own loop —
    that queue drains only when the caller resumes, a deadlock.
    """
    return asyncio.run(coro_factory())


def _derive_uid(*parts: str) -> str:
    """Deterministic UID from the record's identity parts."""
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


class AgentSession:
    """Мозг агента — управляет всеми областями (AIAgent)."""

    def __init__(
        self,
        identity: AgentIdentity,
        memory_store: LanceDBMemoryStore,
        embedding_provider: AsyncEmbeddingProvider | None = None,
    ):
        self.identity = identity
        self.memory = memory_store
        self.embedding = embedding_provider
        self.agents: dict[str, Any] = {}  # session_id -> AIAgent

    def _store_episode(self, session_id: str, text: str, metadata: dict) -> None:
        """Store one message as a single-item episode with its embedding.

        Best-effort: a message is never lost to an embedding outage — the record is skipped
        and the provider's delayed queue (if configured) keeps the text for a later pass.
        """
        if self.embedding is None:
            logger.warning("AgentSession: no embedding provider; episode not stored (%s)", text[:50])
            return

        uid = _derive_uid(session_id, text)
        row_id = f"episode_{uid}"
        provider = self.embedding
        try:
            vector = _run_async(lambda: provider.get_embedding(text))
        except Exception:
            logger.warning("AgentSession: embedding failed; episode not stored", exc_info=True)
            return

        if vector is None or len(vector) != EMBED_DIM:
            logger.warning(
                "AgentSession: embedding unavailable (dim=%s); episode not stored",
                len(vector) if vector is not None else "None",
            )
            return

        self.memory.store(
            id=row_id,
            head_uid=uid,
            n=1,
            layer="episode",
            text=text,
            vector=vector,
            message_uids=[uid],
            session_id=session_id,
            metadata=metadata,
        )
        logger.debug("Stored episode %s in session %s", row_id, session_id)

    def on_session_start(self, session_id: str, context: dict):
        """Сессия началась — создать область мозга."""
        logger.debug(f"AgentSession: session {session_id} started")

        # Собрать контекст из памяти (best-effort: search requires an embedding vector)
        memory_context: list[dict] = []
        query = context.get("query", "")
        provider = self.embedding
        if provider is not None and query:
            try:
                query_vector = _run_async(lambda: provider.get_embedding(query))
                if query_vector is not None and len(query_vector) == EMBED_DIM:
                    memory_context = self.memory.search_similar(
                        query_vector=query_vector, session_id=session_id)
            except Exception:
                logger.warning("AgentSession: memory context lookup failed", exc_info=True)

        # Создать AIAgent (область мозга)
        self.agents[session_id] = {
            "context": context,
            "memory_context": memory_context,
        }

    def on_message(self, session_id: str, message: str) -> dict:
        """Сообщение в сессии — обработать и обновить контекст."""
        logger.debug(f"AgentSession: message in {session_id}")

        if session_id not in self.agents:
            self.on_session_start(session_id, {})

        # Сохранить в память
        self._store_episode(session_id, message, {"type": "user_message"})

        return self.agents[session_id]

    def on_session_finalize(self, session_id: str):
        """Сессия завершилась — сохранить состояние."""
        logger.debug(f"AgentSession: session {session_id} finalized")

        if session_id in self.agents:
            del self.agents[session_id]


class AgentSessionManager:
    """Менеджер AgentSession — точка входа плагина."""

    def __init__(
        self,
        hermes_home: Path,
        config: dict,
    ):
        self.hermes_home = hermes_home
        self.config = config

        # Инициализировать identity
        self.identity = AgentIdentity(
            name=config.get("name", "agent"),
            role=config.get("role", "assistant"),
        )

        # Инициализировать memory store (LanceDB)
        # W4: embedding config — session_manager reads embedding.endpoint with fallback
        # Note: LanceDBMemoryStore doesn't use embedding_url; embedding is handled separately
        embedding_cfg = config.get("embedding", {})
        embedding_endpoint = embedding_cfg.get("endpoint", _LEGACY_LOCAL_ENDPOINT)
        if embedding_endpoint == _LEGACY_LOCAL_ENDPOINT:
            logger.warning(
                "AgentSession: embedding.endpoint unset — falling back to dead local default %s; "
                "set agent_session.embedding.endpoint in config.yaml", _LEGACY_LOCAL_ENDPOINT,
            )
        self.embedding = AsyncEmbeddingProvider(config)

        self.memory_store = LanceDBMemoryStore(
            db_path=hermes_home / "agent_session_lancedb",
        )

        # Создать AgentSession (мозг)
        self.session = AgentSession(
            identity=self.identity,
            memory_store=self.memory_store,
            embedding_provider=self.embedding,
        )

    def on_session_start(self, **kwargs):
        """Hook: session start."""
        self.session.on_session_start(
            session_id=kwargs.get("session_id", "unknown"),
            context=kwargs,
        )

    def on_message(self, **kwargs):
        """Hook: message received."""
        return self.session.on_message(
            session_id=kwargs.get("session_id", "unknown"),
            message=kwargs.get("message", ""),
        )

    def on_session_finalize(self, **kwargs):
        """Hook: session finalize."""
        self.session.on_session_finalize(
            session_id=kwargs.get("session_id", "unknown"),
        )