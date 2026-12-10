"""Test AgentSession plugin."""

import pytest
from pathlib import Path
import tempfile
import shutil

# LanceDBMemoryStore требует lancedb/pyarrow/numpy (опциональные зависимости agent_session);
# в свежих venv-ках (deploy-gate и пр.) модуль пропускается, а не падает.
for _mod in ("numpy", "pyarrow", "lancedb"):
    pytest.importorskip(_mod)


def test_identity_serialization():
    """Test AgentIdentity serialization."""
    from plugins.agent_session.identity import AgentIdentity
    
    identity = AgentIdentity(
        name="test_agent",
        role="assistant",
        values=["helpful", "accurate"],
        goals=["answer questions"],
    )
    
    data = identity.to_dict()
    assert data["name"] == "test_agent"
    assert data["role"] == "assistant"
    assert "helpful" in data["values"]


def test_identity_persistence():
    """Test AgentIdentity save/load."""
    from plugins.agent_session.identity import AgentIdentity
    
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "identity.json"
        
        identity = AgentIdentity(name="test", role="assistant")
        identity.save(path)
        
        loaded = AgentIdentity.load(path)
        assert loaded.name == "test"
        assert loaded.role == "assistant"


def test_memory_store_init():
    """Test LanceDBMemoryStore initialization."""
    from plugins.agent_session.memory_store import LanceDBMemoryStore
    
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "lancedb"
        
        store = LanceDBMemoryStore(db_path=db_path)
        
        assert store.db_path == db_path
        assert store.table is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

