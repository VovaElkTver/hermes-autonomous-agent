#!/usr/bin/env python3
"""
Smoke test: ConversationGraph integration in GatewayRunner.

Tests:
1. Import GatewayRunner with ConversationGraphMixin
2. Verify method exists and has correct signature
3. Test graph initialization
4. Test message tracking (mock)
"""

import sys
import asyncio
import os
from unittest.mock import Mock, AsyncMock, patch
from pathlib import Path

# Add project to path
project_path = Path(__file__).parent
sys.path.insert(0, str(project_path))

def test_imports():
    """Test that all imports work."""
    print("1. Testing imports...")
    
    from gateway.run import GatewayRunner
    from gateway.run_conversation_graph import GatewayConversationGraphMixin
    from gateway.integrated_conversation_graph import IntegratedConversationGraph
    
    print("   ✅ All imports successful")
    return True


def test_mixin_integration():
    """Test that mixin is properly integrated into GatewayRunner."""
    print("\n2. Testing mixin integration...")
    
    from gateway.run import GatewayRunner
    
    # Check MRO
    mro = [c.__name__ for c in GatewayRunner.__mro__]
    assert 'GatewayConversationGraphMixin' in mro, "Mixin not in MRO"
    print(f"   ✅ GatewayConversationGraphMixin in MRO at position {mro.index('GatewayConversationGraphMixin')}")
    
    # Check method exists
    assert hasattr(GatewayRunner, '_hm_track_message_in_conversation_graph'), "Method not found"
    print("   ✅ _hm_track_message_in_conversation_graph method exists")
    
    # Check signature
    import inspect
    sig = inspect.signature(GatewayRunner._hm_track_message_in_conversation_graph)
    params = list(sig.parameters.keys())
    assert params == ['self', 'event', 'source', 'is_internal'], f"Unexpected signature: {params}"
    print(f"   ✅ Method signature correct: {sig}")
    
    return True


def test_graph_initialization():
    """Test that graph can be initialized."""
    print("\n3. Testing graph initialization...")
    
    from gateway.integrated_conversation_graph import IntegratedConversationGraph
    
    # Use HERMES_HOME-based test path (canonical, no dev leftovers)
    hermes_home = Path(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"))
    test_db_path = hermes_home / "cache" / "conversation_graph_test.json"
    
    graph = IntegratedConversationGraph(db_path=str(test_db_path))
    
    assert graph is not None, "Graph not initialized"
    print(f"   ✅ Graph initialized: {graph.graph.get_stats()['total_messages']} messages")
    
    return True


def test_message_tracking():
    """Test that messages can be tracked (mock)."""
    print("\n4. Testing message tracking (mock)...")
    
    from gateway.integrated_conversation_graph import IntegratedConversationGraph
    
    hermes_home = Path(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"))
    test_db_path = hermes_home / "cache" / "conversation_graph_test.json"
    graph = IntegratedConversationGraph(db_path=str(test_db_path))
    
    # Add a test message
    msg_id = graph.add_message_with_identity(
        room_id="test_room",
        role="user",
        text="Test message for smoke test",
        parent_id=None
    )
    
    assert msg_id is not None, "Message not added"
    print(f"   ✅ Message added: {msg_id[:16]}...")
    
    # Verify it's in the graph
    room_context = graph.get_room_context_with_identity("test_room")
    messages = room_context.get('recent_messages', [])
    assert len(messages) > 0, "Message not in room context"
    print(f"   ✅ Message found in room context: {len(messages)} messages in room")
    
    return True


def test_cross_context_search():
    """Test cross-context search."""
    print("\n5. Testing cross-context search...")
    
    from gateway.integrated_conversation_graph import IntegratedConversationGraph
    
    hermes_home = Path(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"))
    test_db_path = hermes_home / "cache" / "conversation_graph_test.json"
    graph = IntegratedConversationGraph(db_path=str(test_db_path))
    
    # Search
    results = graph.cross_context_search_with_identity("Test", limit=5)
    
    print(f"   ✅ Search returned {len(results)} results")
    
    return True


def main():
    """Run all tests."""
    print("=" * 60)
    print("ConversationGraph Integration Smoke Test")
    print("=" * 60)
    
    try:
        test_imports()
        test_mixin_integration()
        test_graph_initialization()
        test_message_tracking()
        test_cross_context_search()
        
        print("\n" + "=" * 60)
        print("✅ ALL TESTS PASSED!")
        print("=" * 60)
        return 0
        
    except Exception as e:
        print(f"\n❌ TEST FAILED: {e}")
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())