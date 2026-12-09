"""AgentSession Manager — мозг агента."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .identity import AgentIdentity
from .memory_store import LanceDBMemoryStore

logger = logging.getLogger(__name__)


class AgentSession:
    """Мозг агента — управляет всеми областями (AIAgent)."""
    
    def __init__(
        self,
        identity: AgentIdentity,
        memory_store: LanceDBMemoryStore,
    ):
        self.identity = identity
        self.memory = memory_store
        self.agents: dict[str, Any] = {}  # session_id -> AIAgent
    
    def on_session_start(self, session_id: str, context: dict):
        """Сессия началась — создать область мозга."""
        logger.debug(f"AgentSession: session {session_id} started")
        
        # Собрать контекст из памяти
        memory_context = self.memory.search_relevant(
            query=context.get("query", ""),
            session_id=session_id,
        )
        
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
        self.memory.store_episode(
            session_id=session_id,
            text=message,
            metadata={"type": "user_message"},
        )
        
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
        embedding_endpoint = embedding_cfg.get("endpoint", "http://127.0.0.1:8003/v1/embeddings")
        
        self.memory_store = LanceDBMemoryStore(
            db_path=hermes_home / "agent_session_lancedb",
        )
        
        # Создать AgentSession (мозг)
        self.session = AgentSession(
            identity=self.identity,
            memory_store=self.memory_store,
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

