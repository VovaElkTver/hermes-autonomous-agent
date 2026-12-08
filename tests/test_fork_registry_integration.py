"""
Integration test for ForkRegistry.

Tests full lifecycle: fork → register → topics → merge.
"""

import pytest
import tempfile
import os
import sys
import json
from datetime import datetime

# Добавляем путь к проекту
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from gateway.fork_registry import ForkRegistry, ForkStatus


@pytest.fixture
def registry():
    """Create a temporary ForkRegistry for testing."""
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        temp_path = f.name
    
    reg = ForkRegistry(registry_path=temp_path)
    yield reg
    
    # Cleanup
    if os.path.exists(temp_path):
        os.unlink(temp_path)


def test_fork_lifecycle(registry):
    """Test complete fork lifecycle: create → register → topics → merge."""
    # 1. Register fork
    fork_id = registry.register_fork(
        fork_id='test_fork_001',
        from_msg_id='msg_123',
        source_room='rtx5000',
        fork_room='debug_branch',
        initiator='@vovak:mx.elk.mobi',
        metadata={'title': 'Test Fork', 'blocking': False}
    )
    
    assert fork_id == 'test_fork_001'
    assert registry.get_fork_status(fork_id)['status'] == 'active'
    
    # 2. Add participant
    registry.add_participant(fork_id, '@observer:mx.elk.mobi', role='participant')
    assert len(registry.get_fork_status(fork_id)['participants']) == 2
    
    # 3. Add topics
    registry.add_topic(fork_id, topic='Architecture Discussion')
    registry.add_topic(fork_id, topic='Role System')
    assert len(registry.get_fork_status(fork_id)['topics']) == 2
    
    # 4. Record decisions
    registry.record_decision(
        fork_id,
        decision='Use NetworkX for graph',
        rationale='Better performance and features',
        decided_by='@vovak:mx.elk.mobi'
    )
    assert len(registry.get_fork_status(fork_id)['decisions']) == 1
    
    # 5. Merge fork
    registry.merge_fork(
        fork_id,
        merge_summary='Test completed successfully',
        merged_to_room='rtx5000'
    )
    
    status = registry.get_fork_status(fork_id)
    assert status['status'] == 'merged'
    assert status['merge_summary'] == 'Test completed successfully'
    assert status['merged_to_room'] == 'rtx5000'
    assert 'merged_at' in status


def test_fork_cleanup(registry):
    """Test cleanup of old forks."""
    # Create old fork (simulate by directly modifying registry)
    registry.register_fork(
        fork_id='old_fork',
        from_msg_id='msg_old',
        source_room='rtx5000',
        fork_room='old_branch',
        initiator='@test:mx.elk.mobi'
    )
    
    # Manually set old timestamp
    registry.forks['old_fork']['merged_at'] = '2020-01-01T00:00:00'
    registry.forks['old_fork']['status'] = 'merged'
    
    # Create new fork
    registry.register_fork(
        fork_id='new_fork',
        from_msg_id='msg_new',
        source_room='rtx5000',
        fork_room='new_branch',
        initiator='@test:mx.elk.mobi'
    )
    
    # Cleanup old forks (0 days = remove all completed)
    removed = registry.cleanup_old_forks(max_age_days=0)
    
    assert removed == 1
    assert 'old_fork' not in registry.forks
    assert 'new_fork' in registry.forks


def test_registry_summary(registry):
    """Test registry summary statistics."""
    # Create multiple forks
    registry.register_fork(
        fork_id='fork_1',
        from_msg_id='msg_1',
        source_room='rtx5000',
        fork_room='branch_1',
        initiator='@test:mx.elk.mobi'
    )
    
    registry.register_fork(
        fork_id='fork_2',
        from_msg_id='msg_2',
        source_room='rtx5000',
        fork_room='branch_2',
        initiator='@test:mx.elk.mobi'
    )
    
    # Merge one
    registry.merge_fork('fork_1', 'Completed', 'rtx5000')
    
    # Check summary
    summary = registry.get_registry_summary()
    assert summary['total_forks'] == 2
    assert summary['status_counts']['active'] == 1
    assert summary['status_counts']['merged'] == 1
    assert summary['active_forks'] == 1


if __name__ == '__main__':
    # Simple manual test without pytest
    print("=== Manual ForkRegistry Integration Test ===\n")
    
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        temp_path = f.name
    
    try:
        registry = ForkRegistry(registry_path=temp_path)
        
        # Test lifecycle
        print("1. Testing fork lifecycle...")
        fork_id = registry.register_fork(
            fork_id='manual_test',
            from_msg_id='msg_123',
            source_room='rtx5000',
            fork_room='test_branch',
            initiator='@test:mx.elk.mobi'
        )
        print(f"   ✅ Fork registered: {fork_id}")
        
        registry.add_topic(fork_id, 'Test Topic')
        print(f"   ✅ Topic added")
        
        registry.merge_fork(fork_id, 'Test merge', 'rtx5000')
        print(f"   ✅ Fork merged")
        
        status = registry.get_fork_status(fork_id)
        assert status['status'] == 'merged'
        print(f"   ✅ Status verified: {status['status']}")
        
        # Test cleanup
        print("\n2. Testing cleanup...")
        removed = registry.cleanup_old_forks(max_age_days=0)
        print(f"   ✅ Cleaned up {removed} old forks")
        
        # Test summary
        print("\n3. Testing summary...")
        summary = registry.get_registry_summary()
        print(f"   ✅ Summary: {summary}")
        
        print("\n✅ All manual tests PASSED!")
        
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)