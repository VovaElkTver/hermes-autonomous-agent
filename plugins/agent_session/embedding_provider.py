"""Async embedding provider with queue and delayed log."""

import asyncio
import json
import logging
from pathlib import Path
from typing import Optional
from datetime import datetime

import numpy as np
import requests

logger = logging.getLogger(__name__)


class AsyncEmbeddingProvider:
    """Async embedding provider with fallback and delayed queue."""

    def __init__(self, config: dict):
        self.endpoint = config.get("embedding", {}).get("endpoint")
        self.model = config.get("embedding", {}).get("model")
        self.fallback = config.get("embedding", {}).get("fallback_to_main_model", True)
        self.delayed_log_path = Path(
            config.get("embedding", {}).get("delayed_log", "~/.hermes-dev/agent_session_delayed.log")
        ).expanduser()

        # Queue for delayed embeddings
        self.delayed_queue: asyncio.Queue = asyncio.Queue()
        self.delayed_task: Optional[asyncio.Task] = None
        self.endpoint_healthy = False

    async def get_embedding(self, text: str) -> Optional[np.ndarray]:
        """Get embedding asynchronously with fallback."""
        # Try specialized endpoint first
        if self.endpoint:
            try:
                embedding = await self._embed_via_endpoint(text)
                self.endpoint_healthy = True

                # Process delayed queue if not empty
                if not self.delayed_queue.empty():
                    asyncio.create_task(self._process_delayed_queue())

                return embedding
            except Exception as e:
                logger.warning(f"Embedding endpoint failed: {e}")
                self.endpoint_healthy = False

        # Fallback to delayed queue
        if self.fallback:
            await self._queue_delayed_embedding(text)
            return None

        return None

    async def _embed_via_endpoint(self, text: str) -> np.ndarray:
        """Get embedding via endpoint (async)."""
        loop = asyncio.get_event_loop()

        def sync_embed():
            response = requests.post(
                self.endpoint,
                json={"model": self.model, "input": [text]},
                timeout=10,
            )
            response.raise_for_status()
            return np.array(response.json()["data"][0]["embedding"], dtype=np.float16)

        return await loop.run_in_executor(None, sync_embed)

    async def _queue_delayed_embedding(self, text: str):
        """Queue delayed embedding."""
        await self.delayed_queue.put(text)

        # Log to file (append)
        self._log_delayed(text)

        # Start processor if not running
        if self.delayed_task is None or self.delayed_task.done():
            self.delayed_task = asyncio.create_task(self._process_delayed_queue())

    def _log_delayed(self, text: str):
        """Log delayed embedding to file."""
        try:
            self.delayed_log_path.parent.mkdir(parents=True, exist_ok=True)

            entry = {
                "timestamp": datetime.now().isoformat(),
                "text": text,
                "status": "delayed",
                "reason": "endpoint_unavailable"
            }

            with open(self.delayed_log_path, "a") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

        except Exception as e:
            logger.error(f"Failed to log delayed embedding: {e}")

    async def _process_delayed_queue(self):
        """Process delayed embeddings queue."""
        logger.info(f"Processing delayed queue: {self.delayed_queue.qsize()} items")

        while not self.delayed_queue.empty():
            text = await self.delayed_queue.get()

            # Try to get embedding
            try:
                embedding = await self._embed_via_endpoint(text)

                if embedding is not None:
                    # TODO: save to LanceDB
                    logger.info(f"Delayed embedding processed: {text[:50]}...")

            except Exception as e:
                logger.error(f"Failed to process delayed embedding: {e}")

            self.delayed_queue.task_done()

        logger.info("Delayed queue processed")