"""Tests for hierarchical memory with sliding windows and topic triggers."""

import pytest
import asyncio

# Опциональные зависимости agent_session (hierarchical memory): в свежих venv-ках
# модуль пропускается, а не падает на импорте.
for _mod in ("numpy", "pyarrow", "lancedb"):
    pytest.importorskip(_mod)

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
        "max_chunk_size": 50,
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

    # Check that window was processed and cleared
    assert len(memory.current_window) == 0  # Window cleared after processing
    assert memory_store.count() > 0


@pytest.mark.asyncio
async def test_hierarchical_memory_window_not_accumulating(config, memory_store):
    """Test that window doesn't accumulate messages (fix for bug #1)."""
    memory = AsyncHierarchicalMemory(config, memory_store)

    # Mock embedding provider
    async def mock_get_embedding(text):
        return np.random.randn(2048).astype(np.float16)

    memory.embedding_provider.get_embedding = mock_get_embedding

    # Add 12 messages (2 windows)
    for i in range(12):
        await memory.add_message({
            "message_uid": f"uid_{i}",
            "content": f"Message {i}",
            "timestamp": 1234567890.0 + i,
        })

    # Get all windows
    results = memory_store.table.search().limit(100).to_list()
    windows = [r for r in results if r["layer"] == "window"]

    # Check that windows have correct n (not accumulating)
    for w in windows:
        assert w["n"] == 6, f"Window n={w['n']}, expected 6 (not accumulating)"


@pytest.mark.asyncio
async def test_hierarchical_memory_no_head_uid_collision(config, memory_store):
    """Test that head_uid collisions are avoided (fix for bug #2)."""
    memory = AsyncHierarchicalMemory(config, memory_store)

    # Mock embedding provider
    memory.embedding_provider.get_embedding = AsyncMock(
        return_value=np.random.randn(2048).astype(np.float16)
    )

    # Add 12 messages (2 windows with different heads)
    for i in range(12):
        await memory.add_message({
            "message_uid": f"uid_{i}",
            "content": f"Message {i}",
            "timestamp": 1234567890.0 + i,
        })

    # Get all window IDs
    results = memory_store.table.search().limit(100).to_list()
    window_ids = [r["id"] for r in results if r["layer"] == "window"]

    # Check uniqueness
    assert len(window_ids) == len(set(window_ids)), f"Head UID collision: {window_ids}"


@pytest.mark.asyncio
async def test_hierarchical_memory_chunk_size_limit(config, memory_store):
    """Test that chunk size is limited (fix for bug #3)."""
    config["max_chunk_size"] = 10
    memory = AsyncHierarchicalMemory(config, memory_store)

    # Mock embedding provider
    memory.embedding_provider.get_embedding = AsyncMock(
        return_value=np.random.randn(2048).astype(np.float16)
    )

    # Add 25 messages (should create 3 chunks: 10+10+5)
    for i in range(25):
        await memory.add_message({
            "message_uid": f"uid_{i}",
            "content": f"Message {i}",
            "timestamp": 1234567890.0 + i,
        })

    # Flush remaining
    await memory.flush()

    # Get chunks
    results = memory_store.table.search().limit(100).to_list()
    chunks = [r for r in results if r["layer"] == "chunk"]

    # Check that no chunk exceeds max_chunk_size
    for chunk in chunks:
        assert chunk["n"] <= 10, f"Chunk n={chunk['n']}, expected <= 10"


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
    async def mock_get_embedding(text):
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
    assert memory_store.count() > 0


@pytest.mark.asyncio
async def test_memory_store_cosine_similarity_search(memory_store):
    """Test that search_similar uses cosine similarity, not L2 distance (fix for bug #4)."""
    # Store two similar vectors
    vec1 = np.random.randn(2048).astype(np.float16)
    vec1 = vec1 / np.linalg.norm(vec1)  # Normalize

    vec2 = vec1 + np.random.randn(2048).astype(np.float16) * 0.1  # Similar
    vec2 = vec2 / np.linalg.norm(vec2)

    memory_store.store(
        id="test1",
        head_uid="test1",
        n=1,
        layer="window",
        text="test1",
        vector=vec1,
        message_uids=["uid1"],
        session_id="test",
        metadata={},
    )

    memory_store.store(
        id="test2",
        head_uid="test2",
        n=1,
        layer="window",
        text="test2",
        vector=vec2,
        message_uids=["uid2"],
        session_id="test",
        metadata={},
    )

    # Search with vec1 should find both (they're similar)
    results = memory_store.search_similar(vec1, limit=10, threshold=0.5)

    assert len(results) >= 1
    # Check that _cosine_similarity is present
    for r in results:
        assert "_cosine_similarity" in r


@pytest.mark.asyncio
async def test_memory_store_get_children_list(memory_store):
    """Test that get_children reads list field, not JSON string (fix for bug #5)."""
    vector = np.random.randn(2048).astype(np.float16)

    # Store parent with children
    memory_store.store(
        id="parent",
        head_uid="parent",
        n=1,
        layer="chunk",
        text="parent",
        vector=vector,
        message_uids=["uid_parent"],
        session_id="test",
        metadata={},
        children=["child1", "child2"],
    )

    # Store children
    for child_id in ["child1", "child2"]:
        memory_store.store(
            id=child_id,
            head_uid=child_id,
            n=1,
            layer="window",
            text=child_id,
            vector=vector,
            message_uids=[f"uid_{child_id}"],
            session_id="test",
            metadata={},
        )

    # Get children
    children = memory_store.get_children("parent")

    assert len(children) == 2
    assert {c["id"] for c in children} == {"child1", "child2"}


@pytest.mark.asyncio
async def test_message_without_uid_skipped(config, memory_store):
    """Test that messages without message_uid are skipped (fix for bug #9)."""
    memory = AsyncHierarchicalMemory(config, memory_store)

    # Mock embedding provider
    memory.embedding_provider.get_embedding = AsyncMock(
        return_value=np.random.randn(2048).astype(np.float16)
    )

    # Add message without UID
    await memory.add_message({
        "content": "Message without UID",
        "timestamp": 1234567890.0,
    })

    # Add valid message
    await memory.add_message({
        "message_uid": "uid_valid",
        "content": "Valid message",
        "timestamp": 1234567891.0,
    })

    # Only valid message should be in window
    assert len(memory.current_window) == 1
    assert memory.current_window[0]["message_uid"] == "uid_valid"