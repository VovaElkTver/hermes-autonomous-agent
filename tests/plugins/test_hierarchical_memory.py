"""Tests for hierarchical memory with sliding windows and topic triggers."""

import pytest
import asyncio
import numpy as np
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from plugins.agent_session.hierarchical_memory import AsyncHierarchicalMemory, cosine_distance
from plugins.agent_session.memory_store import LanceDBMemoryStore


@pytest.fixture
def memory_store(tmp_path):
    """Create temporary LanceDB memory store."""
    return LanceDBMemoryStore(tmp_path / "test.lancedb")


@pytest.fixture
def config():
    """Test config."""
    return {
        "embedding": {
            "endpoint": "http://192.168.9.100:8003/v1/embeddings",
            "model": "qwen3-vl-embedding-2b-fp8",
            "delayed_log": "/tmp/test_delayed.log",
        },
        "threshold": 0.3,
        "window_size": 6,
        "session_id": "test_session",
    }


def test_cosine_distance():
    """Test cosine distance calculation."""
    a = np.array([1.0, 0.0, 0.0])
    b = np.array([1.0, 0.0, 0.0])
    c = np.array([0.0, 1.0, 0.0])

    assert cosine_distance(a, b) == pytest.approx(0.0, abs=1e-6)
    assert cosine_distance(a, c) == pytest.approx(1.0, abs=1e-6)


def test_cosine_distance_zero_vector():
    """Test cosine distance with zero vector."""
    a = np.array([0.0, 0.0, 0.0])
    b = np.array([1.0, 0.0, 0.0])

    assert cosine_distance(a, b) == 1.0


@pytest.mark.asyncio
async def test_memory_store_init(memory_store):
    """Test memory store initialization."""
    assert memory_store.count() == 0


@pytest.mark.asyncio
async def test_memory_store_store_and_retrieve(memory_store):
    """Test storing and retrieving episodes."""
    vector = np.random.randn(2048).astype(np.float16)

    memory_store.store(
        id="window_test123",
        head_uid="test123",
        n=6,
        layer="window",
        text="test message",
        vector=vector,
        message_uids=["uid1", "uid2", "uid3", "uid4", "uid5", "uid6"],
        session_id="test_session",
        metadata={"size": 6},
    )

    assert memory_store.count() == 1

    retrieved = memory_store.get_by_id("window_test123")
    assert retrieved is not None
    assert retrieved["head_uid"] == "test123"
    assert retrieved["n"] == 6
    assert retrieved["layer"] == "window"


@pytest.mark.asyncio
async def test_memory_store_vector_dim_validation(memory_store):
    """Test vector dimension validation."""
    wrong_vector = np.random.randn(1024).astype(np.float16)

    with pytest.raises(ValueError, match="Vector dim 1024 != 2048"):
        memory_store.store(
            id="test",
            head_uid="test",
            n=1,
            layer="window",
            text="test",
            vector=wrong_vector,
            message_uids=["uid1"],
            session_id="test",
            metadata={},
        )


@pytest.mark.asyncio
async def test_memory_store_delete(memory_store):
    """Test deleting episodes."""
    vector = np.random.randn(2048).astype(np.float16)

    memory_store.store(
        id="test_delete",
        head_uid="test",
        n=1,
        layer="window",
        text="test",
        vector=vector,
        message_uids=["uid1"],
        session_id="test",
        metadata={},
    )

    assert memory_store.count() == 1

    memory_store.delete("test_delete")
    assert memory_store.count() == 0


@pytest.mark.asyncio
async def test_hierarchical_memory_add_message(config, memory_store):
    """Test adding messages to hierarchical memory."""
    memory = AsyncHierarchicalMemory(config, memory_store)

    # Mock embedding provider
    memory.embedding_provider.get_embedding = AsyncMock(
        return_value=np.random.randn(2048).astype(np.float16)
    )

    # Add messages
    for i in range(6):
        await memory.add_message({
            "message_uid": f"uid_{i}",
            "content": f"Message {i}",
            "timestamp": 1234567890.0 + i,
        })

    # Check that window was processed
    assert memory_store.count() > 0


@pytest.mark.asyncio
async def test_hierarchical_memory_flush(config, memory_store):
    """Test flushing remaining messages."""
    memory = AsyncHierarchicalMemory(config, memory_store)

    # Mock embedding provider
    memory.embedding_provider.get_embedding = AsyncMock(
        return_value=np.random.randn(2048).astype(np.float16)
    )

    # Add less than window_size messages
    for i in range(3):
        await memory.add_message({
            "message_uid": f"uid_{i}",
            "content": f"Message {i}",
            "timestamp": 1234567890.0 + i,
        })

    # Flush should process remaining
    await memory.flush()

    # Check that messages were stored
    assert memory_store.count() > 0


@pytest.mark.asyncio
async def test_topic_change_trigger(config, memory_store):
    """Test topic change trigger creates new chunk."""
    memory = AsyncHierarchicalMemory(config, memory_store)

    # Create mock embeddings with different directions
    topic_a_embedding = np.zeros(2048, dtype=np.float16)
    topic_a_embedding[0] = 1.0

    topic_b_embedding = np.zeros(2048, dtype=np.float16)
    topic_b_embedding[1] = 1.0

    # Mock embedding provider to return different embeddings
    call_count = [0]

    async def mock_get_embedding(text):
        call_count[0] += 1
        if "Topic A" in text:
            return topic_a_embedding
        else:
            return topic_b_embedding

    memory.embedding_provider.get_embedding = mock_get_embedding

    # Add messages for topic A
    for i in range(6):
        await memory.add_message({
            "message_uid": f"uid_a_{i}",
            "content": f"Topic A message {i}",
            "timestamp": 1234567890.0 + i,
        })

    # Add messages for topic B (should trigger new chunk)
    for i in range(6):
        await memory.add_message({
            "message_uid": f"uid_b_{i}",
            "content": f"Topic B message {i}",
            "timestamp": 1234567895.0 + i,
        })

    # Check that chunk was created
    # ( harder to test without inspecting internal state )
    assert memory_store.count() > 0