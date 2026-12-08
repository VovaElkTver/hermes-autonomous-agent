"""AgentSession plugin — мозг агента, координирующий все сессии.

AgentSession — это абстракция "личности" агента, которая может
участвовать в нескольких LLM сессиях одновременно (Matrix комнаты,
форки, таймеры, другие агенты).

Архитектура:
- AgentSession (мозг) управляет несколькими AIAgent (области мозга)
- Каждый AIAgent — это сессия (Matrix комната, fork, timer)
- LanceDB хранит эмбеддинги для cross-session context
- Identity persistence — единая личность агента

Hook points:
- on_session_start — инициализировать AgentSession
- on_message — собрать контекст из всех сессий
- on_session_finalize — сохранить состояние
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def register(cli, config):
    """Register the AgentSession plugin."""
    agent_session_cfg = config.get("agent_session", {}) if hasattr(config, "get") else {}
    if not agent_session_cfg.get("enabled", False):
        logger.info("AgentSession plugin disabled: agent_session.enabled is not true")
        return {}
    from .session_manager import AgentSessionManager
    
    # Инициализировать менеджер сессий
    session_manager = AgentSessionManager(
        hermes_home=Path(config.get("hermes_home", "~/.hermes")),
        config=config.get("agent_session", {}),
    )
    
    # Зарегистрировать hooks
    cli.register_hook("on_session_start", session_manager.on_session_start)
    cli.register_hook("on_message", session_manager.on_message)
    cli.register_hook("on_session_finalize", session_manager.on_session_finalize)
    
    logger.info("AgentSession plugin registered")
    
    return {
        "session_manager": session_manager,
    }

