"""AgentSession integration for GatewayRunner.

Adds hierarchical memory tracking to the gateway inbound pipeline.
Supports A/B testing via HierarchicalMemoryFactory.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from gateway.run import GatewayRunner
    from gateway.platforms.event import MessageEvent
    from gateway.session import SessionSource

logger = logging.getLogger("gateway.run")


class GatewayAgentSessionMixin:
    """Mixin to integrate AgentSession into GatewayRunner."""

    async def _hm_track_message_in_agent_session(
        self, event: MessageEvent, source: SessionSource, is_internal: bool
    ) -> None:
        """Track user message in AgentSession hierarchical memory.

        Called after message admission, before agent run.
        Async fire-and-forget to avoid blocking the inbound pipeline.
        """
        # Skip internal messages (system events, etc.)
        if is_internal:
            return

        # Skip empty messages
        if not event.text or not event.text.strip():
            return

        try:
            # Lazy import to avoid circular dependencies
            from plugins.agent_session.hierarchical_memory_factory import HierarchicalMemoryFactory
            from plugins.agent_session.memory_store import LanceDBMemoryStore
            from pathlib import Path

            # Load config
            from hermes_cli.config import load_config
            config = load_config()

            agent_session_config = config.get("agent_session", {})
            if not agent_session_config.get("enabled", False):
                return  # AgentSession not enabled

            # Get variant from config (default: A)
            variant = agent_session_config.get("variant", "A")

            # Get or create memory store (per-session)
            session_id = self._session_key_for_source(source)

            # Check if we already have a memory instance for this session
            if not hasattr(self, "_agent_session_memories"):
                self._agent_session_memories = {}

            if session_id not in self._agent_session_memories:
                # Create new memory store
                lancedb_path = Path(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")) / "agent_session_lancedb"
                memory_store = LanceDBMemoryStore(lancedb_path)

                # Create hierarchical memory instance via factory
                # Pass FULL config (not just agent_session section) so embedding provider
                # can find top-level embedding.endpoint
                memory = HierarchicalMemoryFactory.create(
                    config,  # Full config, not scoped section
                    memory_store,
                    variant=variant
                )
                memory.session_id = session_id

                self._agent_session_memories[session_id] = memory

                logger.info(
                    "AgentSession: created memory instance for session %s (variant %s)",
                    session_id,
                    variant,
                )
            else:
                memory = self._agent_session_memories[session_id]

            # Extract message UID from event metadata
            message_uid = getattr(event, "message_uid", None)
            if not message_uid:
                # Generate a temporary UID if not present
                import hashlib
                import time
                hash_input = f"{event.text}:{time.time()}".encode()
                message_uid = hashlib.sha256(hash_input).hexdigest()[:16]

            # Prepare message for embedding
            message_data = {
                "message_uid": message_uid,
                "content": event.text,
                "timestamp": getattr(event, "timestamp", None) or __import__("time").time(),
            }

            # Add to hierarchical memory (async, non-blocking)
            import asyncio
            asyncio.create_task(memory.add_message(message_data))

            logger.debug(
                "AgentSession: tracking message %s in session %s",
                message_uid[:16],
                session_id,
            )

        except ImportError as e:
            # AgentSession not available — skip silently
            logger.debug("AgentSession not available: %s", e)
        except Exception as e:
            # Log but don't fail the message pipeline
            logger.warning("AgentSession tracking failed: %s", e, exc_info=True)