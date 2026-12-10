"""AgentSession hooks для интеграции с gateway."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def register_session_hooks(gateway_runner, agent_session_manager):
    """Зарегистрировать hooks для AgentSession."""
    
    def on_session_start_hook(**kwargs):
        """Hook: session start."""
        try:
            agent_session_manager.on_session_start(**kwargs)
        except Exception as e:
            logger.error(f"AgentSession on_session_start failed: {e}")
    
    def on_message_hook(**kwargs):
        """Hook: message received."""
        try:
            return agent_session_manager.on_message(**kwargs)
        except Exception as e:
            logger.error(f"AgentSession on_message failed: {e}")
            return None
    
    def on_session_finalize_hook(**kwargs):
        """Hook: session finalize."""
        try:
            agent_session_manager.on_session_finalize(**kwargs)
        except Exception as e:
            logger.error(f"AgentSession on_session_finalize failed: {e}")
    
    # Зарегистрировать hooks
    gateway_runner.register_hook("on_session_start", on_session_start_hook)
    gateway_runner.register_hook("on_message", on_message_hook)
    gateway_runner.register_hook("on_session_finalize", on_session_finalize_hook)
    
    logger.info("AgentSession hooks registered")

