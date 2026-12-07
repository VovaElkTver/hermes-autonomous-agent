"""Async hierarchical memory with sliding windows and topic triggers."""

import asyncio
import json
import logging
from typing import Optional
from datetime import datetime

import numpy as np

from .embedding_provider import AsyncEmbeddingProvider
from .memory_store import LanceDBMemoryStore

logger = logging.getLogger(__name__)


def cosine_distance(a: np.ndarray, b: np.ndarray) -> float:
    """Calculate cosine distance between two vectors."""
    dot_product = np.dot(a, b)
    norm_a = np.linalg.norm(a)
    norm_b = np.linalg.norm(b)

    if norm_a == 0 or norm_b == 0:
        return 1.0

    cosine_similarity = dot_product / (norm_a * norm_b)
    return 1.0 - cosine_similarity


class AsyncHierarchicalMemory:
    """Async hierarchical memory with sliding windows and topic triggers."""

    def __init__(self, config: dict, memory_store: LanceDBMemoryStore):
        self.embedding_provider = AsyncEmbeddingProvider(config)
        self.memory_store = memory_store

        self.window_size = config.get("window_size", 6)
        self.threshold = config.get("threshold", 0.3)
        self.max_chunk_size = config.get("max_chunk_size", 50)  # Fix: limit chunk growth

        # Layer 1: sliding window (cleared after processing)
        self.current_window: list[dict] = []

        # Trigger: compare with chunk start (not last window)
        self.chunk_start_embedding: Optional[np.ndarray] = None

        # Layer 2: chunks
        self.current_chunk: list[dict] = []

        # Session ID
        self.session_id = config.get("session_id", "default")

    async def add_message(self, message: dict):
        """Add message asynchronously.

        Args:
            message: dict with keys: message_uid, content, timestamp
        """
        # Validate message_uid uniqueness
        message_uid = message.get("message_uid")
        if not message_uid:
            logger.warning("Message without message_uid, skipping")
            return

        self.current_window.append(message)
        self.current_chunk.append(message)

        # Layer 1: process window if full
        if len(self.current_window) >= self.window_size:
            await self._process_window()

        # Layer 2: check chunk size limit
        if len(self.current_chunk) >= self.max_chunk_size:
            await self._create_new_chunk()

    async def _process_window(self):
        """Process window with head UID."""
        if not self.current_window:
            return

        # Head UID = UID of first message in window
        head_uid = self.current_window[0]["message_uid"]

        # All UIDs in window
        message_uids = [msg["message_uid"] for msg in self.current_window]

        # Build text
        window_text = " ".join(msg["content"] for msg in self.current_window)

        # Get embedding asynchronously
        embedding = await self.embedding_provider.get_embedding(window_text)

        if embedding is not None:
            # Store with head UID
            self.memory_store.store(
                id=f"window_{head_uid}",
                head_uid=head_uid,
                n=len(self.current_window),
                layer="window",
                text=window_text,
                vector=embedding,
                message_uids=message_uids,
                session_id=self.session_id,
                metadata={
                    "size": len(self.current_window),
                    "start_time": self.current_window[0]["timestamp"],
                    "end_time": self.current_window[-1]["timestamp"]
                }
            )

            # Check trigger
            if await self._should_trigger_new_chunk(embedding):
                await self._create_new_chunk()

        # Clear window after processing (fix: was accumulating)
        self.current_window = []

    async def _should_trigger_new_chunk(self, embedding: np.ndarray) -> bool:
        """Check if should trigger new chunk.

        Compare with chunk start embedding (not last window) to detect
        global topic drift, not local shifts.
        """
        if self.chunk_start_embedding is None:
            self.chunk_start_embedding = embedding
            return False

        distance = cosine_distance(self.chunk_start_embedding, embedding)

        if distance > self.threshold:
            # Topic changed: create new chunk and reset start embedding
            self.chunk_start_embedding = embedding
            return True

        return False

    async def _create_new_chunk(self):
        """Create new chunk with head UID."""
        if not self.current_chunk:
            return

        # Head UID = UID of first message in chunk
        chunk_head_uid = self.current_chunk[0]["message_uid"]

        # All UIDs in chunk
        message_uids = [msg["message_uid"] for msg in self.current_chunk]

        # Build text
        chunk_text = " ".join(msg["content"] for msg in self.current_chunk)

        # Get embedding asynchronously
        embedding = await self.embedding_provider.get_embedding(chunk_text)

        if embedding is not None:
            self.memory_store.store(
                id=f"chunk_{chunk_head_uid}",
                head_uid=chunk_head_uid,
                n=len(self.current_chunk),
                layer="chunk",
                text=chunk_text,
                vector=embedding,
                message_uids=message_uids,
                session_id=self.session_id,
                metadata={
                    "size": len(self.current_chunk),
                    "start_time": self.current_chunk[0]["timestamp"],
                    "end_time": self.current_chunk[-1]["timestamp"]
                }
            )

        # Clear chunk and reset start embedding
        self.current_chunk = []
        self.chunk_start_embedding = None

    async def flush(self):
        """Flush remaining messages."""
        if self.current_window:
            await self._process_window()

        if self.current_chunk:
            await self._create_new_chunk()