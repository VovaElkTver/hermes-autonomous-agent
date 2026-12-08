"""
Variant B: Multi-scale topic boundary detection with adaptive thresholds.

This is a SKELETON implementation for Phase 2. Copy to 
plugins/agent_session/hierarchical_memory_b.py and flesh out.

Key differences from Variant A (hierarchical_memory.py):
1. Adaptive threshold (mean - k*σ) instead of fixed 0.3
2. Service message filtering (skip tool calls, logs)
3. Block-based comparison (left vs right block)
4. Gradual drift detection via segment centroids
5. Smoothing of similarity curve

References:
- TextTiling (Hearst, 1994)
- Meeting segmentation (arXiv 2106.12978)
"""

import asyncio
import logging
import re
from typing import Optional

import numpy as np

from .embedding_provider import AsyncEmbeddingProvider
from .memory_store import LanceDBMemoryStore

logger = logging.getLogger(__name__)


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Cosine similarity between two vectors (float32 for fp16 safety)."""
    a_float = a.astype(np.float32)
    b_float = b.astype(np.float32)

    norm_a = np.linalg.norm(a_float)
    norm_b = np.linalg.norm(b_float)

    if norm_a == 0 or norm_b == 0:
        return 0.0

    return float(np.dot(a_float, b_float) / (norm_a * norm_b))


def cosine_distance(a: np.ndarray, b: np.ndarray) -> float:
    """Cosine distance (1 - similarity)."""
    return 1.0 - cosine_similarity(a, b)


class HierarchicalMemoryB:
    """
    Async hierarchical memory with multi-scale topic boundary detection.
    
    Scales:
    - Fine: window-level (6 messages)
    - Medium: block-level (12 messages, EMA smoothing)
    - Coarse: topic-level (segment centroids, drift detection)
    """

    def __init__(self, config: dict, memory_store: LanceDBMemoryStore):
        self.embedding_provider = AsyncEmbeddingProvider(config)
        self.memory_store = memory_store

        # Scale parameters
        self.fine_window_size = config.get("fine_window_size", 6)
        self.medium_block_size = config.get("medium_block_size", 12)
        self.coarse_block_size = config.get("coarse_block_size", 30)
        self.max_chunk_size = config.get("max_chunk_size", 50)

        # Adaptive threshold parameters
        self.threshold_k_sigma = config.get("threshold_k_sigma", 1.0)
        self.threshold_min_history = config.get("threshold_min_history", 5)
        self.similarity_window = config.get("similarity_window", 20)

        # Smoothing parameters
        self.smoothing_window = config.get("smoothing_window", 5)
        self.service_message_patterns = config.get(
            "service_message_patterns",
            [r"^TOOL_CALL:", r"^LOG:", r"^SYSTEM:", r"^ERROR:"]
        )

        # Drift detection parameters
        self.drift_weight = config.get("drift_weight", 0.3)

        # Layer 1: fine-grained sliding window
        self.current_fine_window: list[dict] = []

        # Layer 2: current chunk
        self.current_chunk: list[dict] = []

        # Similarity history for adaptive threshold
        self.similarity_history: list[float] = []

        # Block embedding (EMA of last medium_block_size windows)
        self._last_block_embedding: Optional[np.ndarray] = None

        # Segment centroids for drift detection
        self.segment_centroids: list[np.ndarray] = []

        # Session ID
        self.session_id = config.get("session_id", "default")

    async def add_message(self, message: dict):
        """Add message asynchronously.
        
        Args:
            message: dict with keys: message_uid, content, role, timestamp
        """
        message_uid = message.get("message_uid")
        if not message_uid:
            logger.warning("Message without message_uid, skipping")
            return

        self.current_fine_window.append(message)
        self.current_chunk.append(message)

        # Process fine-grained window if full
        if len(self.current_fine_window) >= self.fine_window_size:
            await self._process_fine_window()

        # Check chunk size limit
        if len(self.current_chunk) >= self.max_chunk_size:
            await self._create_new_chunk(reason="size_limit")

    async def _process_fine_window(self):
        """Process window at fine scale and check boundaries."""
        if not self.current_fine_window:
            return

        # Build window text (filtered for service messages)
        window_messages = [
            self._prepare_for_embedding(m) for m in self.current_fine_window
        ]
        window_text = " ".join(m["content"] for m in window_messages)

        # Get embedding
        embedding = await self.embedding_provider.get_embedding(window_text)

        if embedding is not None:
            # Store fine-grained window record
            head_uid = self.current_fine_window[0]["message_uid"]
            message_uids = [m["message_uid"] for m in self.current_fine_window]

            self.memory_store.store(
                id=f"window_{head_uid}",
                head_uid=head_uid,
                n=len(self.current_fine_window),
                layer="window",
                text=window_text,
                vector=embedding,
                message_uids=message_uids,
                session_id=self.session_id,
                metadata={
                    "size": len(self.current_fine_window),
                    "start_time": self.current_fine_window[0]["timestamp"],
                    "end_time": self.current_fine_window[-1]["timestamp"],
                    "variant": "B"
                }
            )

            # Check adaptive threshold (medium scale)
            if await self._should_trigger_adaptive_threshold(embedding):
                await self._create_new_chunk(reason="adaptive_boundary")

            # Check gradual drift (coarse scale)
            if await self._should_trigger_drift(embedding):
                await self._create_new_chunk(reason="gradual_drift")

            # Update block embedding (EMA)
            self._update_block_embedding(embedding)

        # Clear window
        self.current_fine_window = []

    async def _should_trigger_adaptive_threshold(self, embedding: np.ndarray) -> bool:
        """
        Adaptive threshold: boundary where similarity < mean - k*σ
        over sliding window of similarity history.
        """
        if self._last_block_embedding is None:
            # First block, no comparison yet
            self._last_block_embedding = embedding
            return False

        # Compute similarity with previous block
        sim = cosine_similarity(self._last_block_embedding, embedding)
        self.similarity_history.append(sim)

        # Need minimum history before adaptive threshold
        if len(self.similarity_history) < self.threshold_min_history:
            return False

        # Compute adaptive threshold
        recent_sims = self.similarity_history[-self.similarity_window:]
        mean_sim = np.mean(recent_sims)
        std_sim = np.std(recent_sims)

        threshold = mean_sim - self.threshold_k_sigma * std_sim
        current_sim = recent_sims[-1]

        should_trigger = current_sim < threshold

        if should_trigger:
            logger.debug(
                f"Adaptive boundary triggered: sim={current_sim:.3f} < threshold={threshold:.3f}"
            )

        return should_trigger

    async def _should_trigger_drift(self, embedding: np.ndarray) -> bool:
        """
        Gradual drift detection: accumulated distance to current segment centroid.
        """
        if not self.segment_centroids:
            return False

        current_centroid = self.segment_centroids[-1]
        drift = cosine_distance(current_centroid, embedding)

        # Weight by recent window count (prevent single-window noise)
        recent_weight = min(len(self.current_chunk) / 10.0, 1.0)
        weighted_drift = drift * recent_weight * self.drift_weight

        # Adaptive drift threshold
        drift_threshold = self._get_drift_threshold()

        should_trigger = weighted_drift > drift_threshold

        if should_trigger:
            logger.debug(
                f"Drift boundary triggered: drift={weighted_drift:.3f} > threshold={drift_threshold:.3f}"
            )

        return should_trigger

    def _get_drift_threshold(self) -> float:
        """Adaptive drift threshold based on centroid variance."""
        if len(self.segment_centroids) < 2:
            return 0.5  # default for early chunks

        centroid_distances = [
            cosine_distance(self.segment_centroids[i], self.segment_centroids[i + 1])
            for i in range(len(self.segment_centroids) - 1)
        ]

        mean_drift = np.mean(centroid_distances)
        std_drift = np.std(centroid_distances)

        return mean_drift + 2.0 * std_drift

    def _update_block_embedding(self, window_embedding: np.ndarray):
        """
        EMA smoothing: maintain rolling block embedding.
        """
        alpha = 2.0 / (self.medium_block_size + 1)

        if self._last_block_embedding is None:
            self._last_block_embedding = window_embedding
        else:
            self._last_block_embedding = (
                alpha * window_embedding +
                (1 - alpha) * self._last_block_embedding
            )

    def _prepare_for_embedding(self, message: dict) -> dict:
        """
        Dialogue-specific: filter out agent service messages.
        Keep only user messages + brief agent summaries.
        """
        if message.get("role") == "agent":
            content = message.get("content", "")

            # Skip tool calls, logs, system messages
            for pattern in self.service_message_patterns:
                if re.search(pattern, content):
                    return {"role": "agent", "content": "[agent action]"}

            # Truncate long agent responses to first sentence
            sentences = content.split(".")
            brief_summary = sentences[0][:100] if sentences else content[:100]
            return {"role": "agent", "content": brief_summary}

        # User messages: keep as-is
        return message

    async def _create_new_chunk(self, reason: str):
        """Create new chunk with head UID and update segment centroid."""
        if not self.current_chunk:
            return

        chunk_head_uid = self.current_chunk[0]["message_uid"]
        message_uids = [m["message_uid"] for m in self.current_chunk]

        # Build chunk text (filtered)
        chunk_messages = [self._prepare_for_embedding(m) for m in self.current_chunk]
        chunk_text = " ".join(m["content"] for m in chunk_messages)

        # Get chunk embedding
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
                    "end_time": self.current_chunk[-1]["timestamp"],
                    "reason": reason,
                    "variant": "B"
                }
            )

            # Update segment centroid for drift detection
            self.segment_centroids.append(embedding)

        # Reset similarity history for new segment
        self.similarity_history = []
        self._last_block_embedding = None

        # Clear chunk
        self.current_chunk = []

        logger.info(f"New chunk created: reason={reason}, size={len(message_uids)}")

    async def flush(self):
        """Flush remaining messages."""
        if self.current_fine_window:
            await self._process_fine_window()

        if self.current_chunk:
            await self._create_new_chunk(reason="flush")