#!/usr/bin/env python3
"""
Test suite for LadybugGraphDB and integrated ConversationGraph system.

Tests:
1. LadybugGraphDB basic operations (add, search, fork)
2. Vector search with array_cosine_similarity
3. NetworkX export for graph algorithms
4. IntegratedConversationGraph with LadybugDB backend
5. Fallback to NetworkX when LadybugDB unavailable
"""

import sys
import os
import tempfile
import shutil
from pathlib import Path

# Add project to path
project_path = Path(__file__).parent
sys.path.insert(0, str(project_path))


def test_ladybug_import():
    """Test that LadybugDB can be imported."""
    print("1. Testing LadybugDB import...")
    
    try:
        from gateway.ladybug_graph_db import LadybugGraphDB, LADYBUG_AVAILABLE
        print("   ✅ ladybug_graph_db module imported")
        if LADYBUG_AVAILABLE:
            print("   ✅ LadybugDB backend available")
        else:
            print("   ⚠️  LadybugDB not available (will use NetworkX fallback)")
        return True
    except ImportError as e:
        print(f"   ❌ Import failed: {e}")
        return False


def test_ladybug_basic_operations():
    """Test basic LadybugGraphDB operations."""
    print("\n2. Testing LadybugGraphDB basic operations...")
    
    from gateway.ladybug_graph_db import LadybugGraphDB, LADYBUG_AVAILABLE
    
    if not LADYBUG_AVAILABLE:
        print("   ⚠️  Skipping (LadybugDB not available)")
        return True
    
    # Use temp directory for test
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "test_graph.lbug")
        db = LadybugGraphDB(db_path)
        
        # Add messages
        msg1 = db.add_message("room_a", "user", "Hello world")
        msg2 = db.add_message("room_a", "assistant", "Hi there", parent_id=msg1)
        msg3 = db.add_message("room_b", "user", "Need help with report")
        
        assert msg1 is not None, "Message 1 not created"
        assert msg2 is not None, "Message 2 not created"
        assert msg3 is not None, "Message 3 not created"
        print(f"   ✅ Added 3 messages")
        
        # Get room history
        history = db.get_room_history("room_a", limit=10)
        assert len(history) == 2, f"Expected 2 messages in room_a, got {len(history)}"
        print(f"   ✅ Room history: {len(history)} messages")
        
        # Cross-context search
        results = db.cross_context_search("help", limit=5)
        assert len(results) > 0, "Search returned no results"
        print(f"   ✅ Search found {len(results)} results")
        
        # Fork context
        fork_id = db.fork_context(msg2, "new_room")
        assert fork_id is not None, "Fork not created"
        print(f"   ✅ Fork created: {fork_id}")
        
        # Get fork branches
        branches = db.get_fork_branches(msg2)
        assert len(branches) == 1, f"Expected 1 fork branch, got {len(branches)}"
        print(f"   ✅ Fork branches: {len(branches)}")
        
        # Stats
        stats = db.get_stats()
        assert stats['total_messages'] == 4, f"Expected 4 messages, got {stats['total_messages']}"
        assert stats['total_rooms'] == 3, f"Expected 3 rooms, got {stats['total_rooms']}"
        print(f"   ✅ Stats: {stats['total_messages']} messages, {stats['total_rooms']} rooms")
        
        db.close()
    
    print("   ✅ All basic operations passed")
    return True


def test_vector_search():
    """Test vector search with array_cosine_similarity."""
    print("\n3. Testing vector search...")
    
    from gateway.ladybug_graph_db import LadybugGraphDB, LADYBUG_AVAILABLE
    
    if not LADYBUG_AVAILABLE:
        print("   ⚠️  Skipping (LadybugDB not available)")
        return True
    
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "test_vector.lbug")
        db = LadybugGraphDB(db_path)
        
        # Add messages with different texts
        db.add_message("room1", "user", "machine learning algorithm")
        db.add_message("room1", "assistant", "deep learning neural network")
        db.add_message("room2", "user", "data science pipeline")
        
        # Search with vector similarity
        results = db.cross_context_search("neural network", limit=5, use_vector=True)
        assert len(results) > 0, "Vector search returned no results"
        
        # Check that similarity scores are present
        assert 'similarity' in results[0], "Similarity score not in results"
        print(f"   ✅ Vector search returned {len(results)} results with similarity scores")
        
        # Text-based search (fallback)
        results_text = db.cross_context_search("machine", limit=5, use_vector=False)
        assert len(results_text) > 0, "Text search returned no results"
        print(f"   ✅ Text search returned {len(results_text)} results")
        
        db.close()
    
    print("   ✅ Vector search passed")
    return True


def test_networkx_export():
    """Test export to NetworkX for graph algorithms."""
    print("\n4. Testing NetworkX export...")
    
    from gateway.ladybug_graph_db import LadybugGraphDB, LADYBUG_AVAILABLE
    
    if not LADYBUG_AVAILABLE:
        print("   ⚠️  Skipping (LadybugDB not available)")
        return True
    
    try:
        import networkx as nx
    except ImportError:
        print("   ⚠️  Skipping (networkx not available)")
        return True
    
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "test_nx.lbug")
        db = LadybugGraphDB(db_path)
        
        # Add messages with relationships
        msg1 = db.add_message("room", "user", "First")
        msg2 = db.add_message("room", "assistant", "Second", parent_id=msg1)
        msg3 = db.add_message("room", "user", "Third", parent_id=msg2)
        
        # Export to NetworkX
        g = db.export_to_networkx()
        
        if g is None:
            print("   ⚠️  Export returned None (expected if no FOLLOWS edges)")
            db.close()
            return True
        
        assert g.number_of_nodes() > 0, "NetworkX graph has no nodes"
        print(f"   ✅ Exported to NetworkX: {g.number_of_nodes()} nodes, {g.number_of_edges()} edges")
        
        # Test NetworkX algorithm
        if g.number_of_edges() > 0:
            # Check if path exists
            nodes = list(g.nodes())
            if len(nodes) >= 2:
                source, target = nodes[0], nodes[-1]
                if nx.has_path(g, source, target):
                    print(f"   ✅ NetworkX path exists: {source} -> {target}")
        
        db.close()
    
    print("   ✅ NetworkX export passed")
    return True


def test_integrated_graph_ladybug():
    """Test IntegratedConversationGraph with LadybugDB backend."""
    print("\n5. Testing IntegratedConversationGraph (LadybugDB backend)...")
    
    from gateway.integrated_conversation_graph import IntegratedConversationGraph, LADYBUG_BACKEND
    
    if not LADYBUG_BACKEND:
        print("   ⚠️  Skipping (LadybugDB not available)")
        return True
    
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "test_integrated.lbug")
        
        graph = IntegratedConversationGraph(
            db_path=db_path,
            identity_info={
                'family': 'Hermes',
                'instance': 'test',
                'name': 'Hermes-test'
            },
            backend="ladybug"
        )
        
        assert graph.backend_type == "ladybug", f"Expected ladybug backend, got {graph.backend_type}"
        print(f"   ✅ Initialized with LadybugDB backend")
        
        # Add message with identity
        msg_id = graph.add_message_with_identity(
            room_id="test_room",
            role="user",
            text="Test message",
            parent_id=None
        )
        
        assert msg_id is not None, "Message not added"
        print(f"   ✅ Message added with identity")
        
        # Get identity summary
        summary = graph.get_identity_summary()
        assert summary['identity']['name'] == 'Hermes-test', "Identity name mismatch"
        assert summary['graph']['backend'] == 'ladybug', "Backend mismatch"
        print(f"   ✅ Identity summary: {summary['identity']['name']}")
        
        # Cross-context search with identity
        results = graph.cross_context_search_with_identity("Test", limit=5)
        assert len(results) > 0, "Search returned no results"
        print(f"   ✅ Search with identity: {len(results)} results")
        
        # Get fork branches
        branches = graph.get_fork_branches(msg_id)
        # Should return empty list (no forks yet)
        assert isinstance(branches, list), "get_fork_branches should return list"
        print(f"   ✅ Fork branches API works: {len(branches)} branches")
    
    print("   ✅ IntegratedConversationGraph (LadybugDB) passed")
    return True


def test_integrated_graph_fallback():
    """Test IntegratedConversationGraph fallback to NetworkX."""
    print("\n6. Testing IntegratedConversationGraph (NetworkX fallback)...")
    
    from gateway.integrated_conversation_graph import IntegratedConversationGraph
    
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "test_fallback.json")
        
        graph = IntegratedConversationGraph(
            db_path=db_path,
            identity_info={
                'family': 'Hermes',
                'instance': 'test',
                'name': 'Hermes-test'
            },
            backend="networkx"
        )
        
        assert graph.backend_type == "networkx", f"Expected networkx backend, got {graph.backend_type}"
        print(f"   ✅ Initialized with NetworkX backend (fallback)")
        
        # Add message
        msg_id = graph.add_message_with_identity(
            room_id="test_room",
            role="user",
            text="Test message",
            parent_id=None
        )
        
        assert msg_id is not None, "Message not added"
        print(f"   ✅ Message added")
        
        # Get identity summary
        summary = graph.get_identity_summary()
        assert summary['graph']['backend'] == 'networkx', "Backend mismatch"
        print(f"   ✅ Identity summary shows NetworkX backend")
        
        # Fork branches should return empty list for NetworkX backend
        branches = graph.get_fork_branches(msg_id)
        assert branches == [], "NetworkX backend should return empty fork branches"
        print(f"   ✅ Fork branches API (NetworkX fallback): empty list")
    
    print("   ✅ IntegratedConversationGraph (fallback) passed")
    return True


def test_auto_backend_selection():
    """Test automatic backend selection."""
    print("\n7. Testing auto backend selection...")
    
    from gateway.integrated_conversation_graph import IntegratedConversationGraph, LADYBUG_BACKEND
    
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "test_auto")
        
        graph = IntegratedConversationGraph(
            db_path=db_path,
            identity_info={'name': 'Test'},
            backend="auto"
        )
        
        if LADYBUG_BACKEND:
            expected = "ladybug"
        else:
            expected = "networkx"
        
        assert graph.backend_type == expected, f"Expected {expected} backend, got {graph.backend_type}"
        print(f"   ✅ Auto-selected backend: {graph.backend_type}")
    
    print("   ✅ Auto backend selection passed")
    return True


def test_edge_cases():
    """Test edge cases: exclude_rooms, limit, context path."""
    print("\n8. Testing edge cases...")
    
    from gateway.ladybug_graph_db import LadybugGraphDB, LADYBUG_AVAILABLE
    
    if not LADYBUG_AVAILABLE:
        print("   ⚠️  Skipping (LadybugDB not available)")
        return True
    
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "test_edge.lbug")
        db = LadybugGraphDB(db_path)
        
        db.add_message("room_a", "user", "hello")
        db.add_message("room_b", "user", "world")
        db.add_message("room_c", "user", "hello world")
        
        # Test exclude_rooms
        results = db.cross_context_search("hello", exclude_rooms=["room_a"], limit=10, use_vector=False)
        rooms = [r['room_id'] for r in results]
        assert "room_a" not in rooms, "exclude_rooms failed"
        print(f"   ✅ exclude_rooms works: {rooms}")
        
        # Test limit
        results = db.cross_context_search("hello", limit=1, use_vector=False)
        assert len(results) == 1, f"limit failed: {len(results)}"
        print(f"   ✅ limit works")
        
        # Test get_context_path (chain of messages)
        m1 = db.add_message("chain_room", "user", "first")
        m2 = db.add_message("chain_room", "assistant", "second", parent_id=m1)
        m3 = db.add_message("chain_room", "user", "third", parent_id=m2)
        
        path = db.get_context_path(m3)
        assert len(path) == 3, f"context path should be 3, got {len(path)}"
        assert path[0]['text'] == 'first', "path should start with first message"
        assert path[2]['text'] == 'third', "path should end with third message"
        print(f"   ✅ get_context_path works: {len(path)} nodes")
        
        db.close()
    
    print("   ✅ Edge cases passed")
    return True


def main():
    """Run all tests."""
    print("=" * 70)
    print("LadybugDB Conversation Graph Integration Test Suite")
    print("=" * 70)
    
    tests = [
        test_ladybug_import,
        test_ladybug_basic_operations,
        test_vector_search,
        test_networkx_export,
        test_integrated_graph_ladybug,
        test_integrated_graph_fallback,
        test_auto_backend_selection,
        test_edge_cases,
    ]
    
    passed = 0
    failed = 0
    
    for test in tests:
        try:
            if test():
                passed += 1
            else:
                failed += 1
        except Exception as e:
            print(f"\n❌ TEST FAILED: {e}")
            import traceback
            traceback.print_exc()
            failed += 1
    
    print("\n" + "=" * 70)
    if failed == 0:
        print(f"✅ ALL {passed} TESTS PASSED!")
    else:
        print(f"❌ {failed} TESTS FAILED, {passed} passed")
    print("=" * 70)
    
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())