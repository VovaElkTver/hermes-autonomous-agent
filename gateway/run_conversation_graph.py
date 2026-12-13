"""ConversationGraph integration for GatewayRunner.

Adds conversation graph tracking to the gateway inbound pipeline.
Tracks all messages in a graph with identity binding.

Backends:
- LadybugDB (primary): LadybugDB storage + vector search + Cypher queries
- NetworkX (fallback): NetworkX + JSON storage
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from gateway.run import GatewayRunner
    from gateway.platforms.event import MessageEvent
    from gateway.session import SessionSource

logger = logging.getLogger("gateway.run")

# Check LadybugDB availability
try:
    from gateway.ladybug_graph_db import LadybugGraphDB
    LADYBUG_AVAILABLE = True
except ImportError:
    LADYBUG_AVAILABLE = False
    LadybugGraphDB = None


class GatewayConversationGraphMixin:
    """Mixin to integrate ConversationGraph into GatewayRunner."""

    async def _hm_track_message_in_conversation_graph(
        self, event: MessageEvent, source: SessionSource, is_internal: bool
    ) -> None:
        """Track user message in ConversationGraph.

        Called after message admission, before agent run.
        Async fire-and-forget to avoid blocking the inbound pipeline.
        """
        # Operator gate (default OFF): conversation_graph.enabled in
        # $HERMES_HOME/config.yaml, or env override HERMES_CONVERSATION_GRAPH.
        # Read once per runner; missing file/section/key or any read error =
        # disabled, so the fleet stays inert until explicitly enabled AND the
        # agent-session extra (networkx et al) is installed.
        if getattr(self, "_cg_enabled", None) is None:
            self._cg_enabled = self._cg_read_enabled_flag()
        if not self._cg_enabled:
            return

        # Skip internal messages (system events, etc.)
        if is_internal:
            return

        # Skip empty messages
        if not event.text or not event.text.strip():
            return

        try:
            # Lazy import to avoid circular dependencies
            from gateway.integrated_conversation_graph import IntegratedConversationGraph

            # Get or create graph instance (singleton per runner)
            if not hasattr(self, "_conversation_graph"):
                # Use HERMES_HOME from environment
                hermes_home = os.environ.get("HERMES_HOME", str(Path.home() / ".hermes"))
                # Determine backend: LadybugDB if available, else NetworkX
                backend = "auto"  # Will use LadybugDB if available
                graph_path = Path(hermes_home) / "conversation_graph_live.lbug"

                self._conversation_graph = IntegratedConversationGraph(
                    db_path=str(graph_path),
                    backend=backend
                )
                logger.info(
                    "ConversationGraph: initialized with %d messages (backend: %s)",
                    self._conversation_graph.graph.get_stats()['total_messages'],
                    self._conversation_graph.backend_type
                )

            # Get session/room ID
            # _session_key_for_source is provided by GatewayRunner (via mixin inheritance)
            session_id = self._session_key_for_source(source)
            
            # Extract room ID from source (for Matrix rooms, it's the room_id)
            room_id = getattr(source, 'chat_id', None) or session_id

            # Determine role based on source
            if hasattr(source, 'user_id'):
                # External user message
                role = "user"
            else:
                # Internal or agent message
                role = "assistant"

            # Add message to graph (async, non-blocking)
            import asyncio
            
            def add_to_graph_sync():
                self._conversation_graph.add_message_with_identity(
                    room_id=room_id,
                    role=role,
                    text=event.text,
                    parent_id=None,  # Could be extended to track conversation threads
                    msg_uid=event.message_id,
                )
            
            # Run in thread pool to avoid blocking
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, add_to_graph_sync)

            logger.debug(
                "ConversationGraph: tracking message in room %s (session %s)",
                room_id[:20] if len(room_id) > 20 else room_id,
                session_id[:20] if len(session_id) > 20 else session_id,
            )

        except ImportError as e:
            # ConversationGraph not available — skip silently
            logger.debug("ConversationGraph not available: %s", e)
        except Exception as e:
            # Log but don't fail the message pipeline
            logger.warning("ConversationGraph tracking failed: %s", e, exc_info=True)
    @staticmethod
    def _cg_read_enabled_flag() -> bool:
        """Resolve the conversation_graph gate: env override, then config.yaml.

        Env HERMES_CONVERSATION_GRAPH=1/true/yes/on wins (mirrors the
        HERMES_TURN_RECEIPTS pattern). Otherwise reads conversation_graph.
        enabled from $HERMES_HOME/config.yaml (canonical home resolution:
        HERMES_HOME env, fallback ~/.hermes). Any error = False (fail-safe:
        an unreadable config means tracking stays off).
        """
        env_val = os.environ.get("HERMES_CONVERSATION_GRAPH", "").strip().lower()
        if env_val in ("1", "true", "yes", "on"):
            return True
        if env_val in ("0", "false", "no", "off"):
            return False
        try:
            home = os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")
            cfg_path = os.path.join(home, "config.yaml")
            if not os.path.exists(cfg_path):
                return False
            from utils import fast_safe_load  # fork's parser (ruamel-based); no pyyaml dep
            with open(cfg_path, "r", encoding="utf-8-sig") as f:
                cfg = fast_safe_load(f.read()) or {}
            section = cfg.get("conversation_graph") or {}
            return bool(section.get("enabled", False)) if isinstance(section, dict) else False
        except Exception as exc:
            logger.warning("conversation_graph gate read failed (%s): tracking disabled", exc)
            return False
