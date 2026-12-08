#!/usr/bin/env python3
"""
Phase 4 Integration Test Suite

Tests all Phase 4 components:
1. Selection System
2. Lifecycle Management
3. Layer Separation
4. Two-Process Architecture
5. Unified Integration

Usage:
    python test_phase4_integration.py
"""

import sys
import os
sys.path.insert(0, '/home/qwen/hermes-autonomous-agent-next')

from gateway.selection_strategies import SelectionStrategies, init_selection_system, select_skill
from gateway.lifecycle_manager import LifecycleManager, init_lifecycle_system, check_synthesis_needed
from gateway.layer_separation import SeparatedLayerIntegration, init_layer_separation
from gateway.two_process_architecture import (
    FastEmotionDetector, ReflectiveEmotionAnalyzer,
    TwoProcessArchitecture, init_two_process_system
)
from gateway.phase4_integration import Phase4Integration, init_phase4_system

import tempfile
import shutil


def test_selection_system():
    """Test selection strategies"""
    print("\n" + "="*60)
    print("TEST: Selection System")
    print("="*60)
    
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = f"{tmpdir}/test_selection.db"
        system = SelectionStrategies(db_path)
        
        available_skills = ['terminal', 'read_file', 'write_file', 'web_search', 'skill_view']
        
        # Test Strategy A: Random
        result_a = system.select_random("test query", available_skills)
        print(f"Strategy A (Random): {result_a['skill']} (confidence: {result_a['confidence']})")
        assert result_a['skill'] in available_skills
        
        # Test Strategy B: Category
        result_b = system.select_by_category("выполни terminal команду", available_skills)
        print(f"Strategy B (Category): {result_b['skill']} (category: {result_b.get('category')})")
        assert result_b['skill'] is not None
        
        # Test Strategy D: Hierarchical
        result_d = system.select_hierarchical("напиши код для анализа", available_skills)
        print(f"Strategy D (Hierarchical): {result_d['skill']} (domain: {result_d.get('domain')})")
        assert result_d['skill'] is not None
        
        # Test unified API
        init_selection_system(db_path)
        result = select_skill("тестовый запрос", available_skills, 'D_hierarchical')
        print(f"Unified API: {result['skill']} (strategy: {result['strategy']})")
        assert result['skill'] is not None
        
        print("✓ Selection system tests passed")


def test_lifecycle_manager():
    """Test lifecycle management"""
    print("\n" + "="*60)
    print("TEST: Lifecycle Management")
    print("="*60)
    
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = f"{tmpdir}/test_lifecycle.db"
        manager = LifecycleManager(db_path)
        
        # Test logging selection
        selection_id = manager.log_selection(
            query="тестовый запрос",
            selected_skill="terminal",
            strategy="D_hierarchical",
            confidence=0.8,
            session_id="test_session"
        )
        print(f"Logged selection ID: {selection_id}")
        assert selection_id > 0
        
        # Test logging result
        manager.log_result(
            selection_id=selection_id,
            status="failed",
            error_message="command not found",
            execution_time=1.5
        )
        print("Logged failed result")
        
        # Test synthesis check
        result = manager.should_trigger_synthesis(
            query="нужна архитектура системы для анализа",
            context="复杂任务"
        )
        print(f"Synthesis check: should_synthesize={result['should_synthesize']}, "
              f"complexity={result['complexity_score']:.2f}")
        assert result['should_synthesize'] == True
        
        # Test failure statistics
        stats = manager.get_failure_statistics()
        print(f"Failure statistics: {stats['total_failures']} total failures")
        
        print("✓ Lifecycle management tests passed")


def test_layer_separation():
    """Test layer separation"""
    print("\n" + "="*60)
    print("TEST: Layer Separation")
    print("="*60)
    
    with tempfile.TemporaryDirectory() as tmpdir:
        selection_db = f"{tmpdir}/test_selection.db"
        emotion_db = f"{tmpdir}/test_emotion.db"
        
        integration = SeparatedLayerIntegration(selection_db, emotion_db)
        
        # Test logging selection
        selection_id = integration.log_selection(
            query="тестовый запрос",
            selected_skill="terminal",
            strategy="D_hierarchical",
            confidence=0.9,
            session_id="test_session"
        )
        print(f"Logged selection ID: {selection_id}")
        assert selection_id > 0
        
        # Test logging emotional context
        emotional_signals = {
            'tone': 'negative',
            'frustration': 0.8,
            'agreement': 0.1,
            'doubt': 0.2,
            'confidence': 0.7
        }
        
        emotion_id = integration.log_emotional_context(
            query="снова не работает",
            signals=emotional_signals,
            session_id="test_session"
        )
        print(f"Logged emotional context ID: {emotion_id}")
        assert emotion_id > 0
        
        # Test stability calculation
        stability = integration._calculate_stability(emotional_signals)
        print(f"Stability score: {stability:.2f}")
        
        # Test warning system
        warnings = integration.should_warn(0.9, emotional_signals)
        print(f"Warnings: {warnings}")
        
        # Test session summary
        summary = integration.get_session_summary("test_session")
        print(f"Session summary: {summary['selections']} selections, "
              f"{summary['emotional_logs']} emotional logs")
        
        print("✓ Layer separation tests passed")


def test_two_process_architecture():
    """Test two-process architecture"""
    print("\n" + "="*60)
    print("TEST: Two-Process Architecture")
    print("="*60)
    
    with tempfile.TemporaryDirectory() as tmpdir:
        reflections_db = f"{tmpdir}/test_reflections.db"
        
        # Test System 1: Fast emotions
        fast = FastEmotionDetector()
        
        test_messages = [
            ("снова не работает этот terminal", "frustration"),
            ("да, согласен, делай так", "agreement"),
            ("не уверен, может быть другой подход?", "doubt"),
            ("отлично справился!", "satisfaction"),
            ("не понимаю что происходит", "confusion")
        ]
        
        print("System 1 (Fast Emotions):")
        for message, expected_emotion in test_messages:
            result = fast.detect(message)
            print(f"  '{message}' → {result['dominant']} (intensity: {result['intensity']:.2f})")
        
        # Test System 2: Reflective analysis
        analyzer = ReflectiveEmotionAnalyzer(reflections_db)
        
        # Simulate session messages
        session_messages = [
            {'timestamp': '2026-12-08T10:00:00', 'emotion': {'dominant': 'frustration', 'intensity': 0.8}},
            {'timestamp': '2026-12-08T10:01:00', 'emotion': {'dominant': 'frustration', 'intensity': 0.9}},
            {'timestamp': '2026-12-08T10:02:00', 'emotion': {'dominant': 'satisfaction', 'intensity': 0.7}}
        ]
        
        reflection = analyzer.analyze_session("test_session_123", session_messages)
        print(f"\nSystem 2 (Reflective Analysis):")
        print(f"  Narrative: {reflection['narrative']}")
        print(f"  Insights: {reflection['insights']}")
        print(f"  Satisfaction: {reflection['satisfaction_score']:.2f}")
        print(f"  Resolution quality: {reflection['resolution_quality']:.2f}")
        
        # Test unified two-process system
        init_two_process_system(reflections_db)
        
        two_process = TwoProcessArchitecture(reflections_db)
        
        # Process real-time message
        result = two_process.process_message_realtime("session_456", "снова не работает")
        print(f"\nUnified System - Real-time: {result['emotion']['dominant']}")
        
        # Analyze session post-hoc
        reflection = two_process.analyze_session_post_hoc("session_456")
        print(f"Unified System - Post-hoc: {reflection['narrative']}")
        
        print("✓ Two-process architecture tests passed")


def test_phase4_integration():
    """Test unified Phase 4 integration"""
    print("\n" + "="*60)
    print("TEST: Phase 4 Unified Integration")
    print("="*60)
    
    with tempfile.TemporaryDirectory() as tmpdir:
        # Initialize Phase 4 system
        phase4 = init_phase4_system(tmpdir, 'D_hierarchical')
        
        # Test message processing
        result = phase4.process_inbound_message(
            session_id="integration_test_session",
            message="выполни terminal команду для анализа",
            context="пользователь хочет выполнить задачу"
        )
        
        print(f"Message processing result:")
        print(f"  Emotion: {result['emotion']['dominant'] if result['emotion'] else 'N/A'}")
        print(f"  Tone: {result['tone_adjustment']['tone'] if result['tone_adjustment'] else 'N/A'}")
        print(f"  Selection: {result['selection']['skill'] if result['selection'] else 'N/A'}")
        print(f"  Warnings: {result['warnings']}")
        print(f"  Synthesis needed: {result['synthesis_needed']}")
        
        assert result['emotion'] is not None
        assert result['selection'] is not None
        
        # Test session analysis
        reflection = phase4.analyze_session("integration_test_session")
        print(f"\nSession analysis:")
        print(f"  Narrative: {reflection.get('narrative', 'N/A')}")
        print(f"  Layer summary: {reflection.get('layer_summary', 'N/A')}")
        
        # Test statistics
        stats = phase4.get_statistics()
        print(f"\nStatistics:")
        print(f"  Selection stats: {stats.get('selection', {})}")
        print(f"  Lifecycle stats: {stats.get('lifecycle', {})}")
        
        print("✓ Phase 4 integration tests passed")


def test_database_creation():
    """Test that databases are created correctly"""
    print("\n" + "="*60)
    print("TEST: Database Creation")
    print("="*60)
    
    with tempfile.TemporaryDirectory() as tmpdir:
        phase4 = init_phase4_system(tmpdir)
        
        # Check that all databases were created
        expected_dbs = [
            'selection_evaluation.db',
            'emotional_context.db',
            'lifecycle_management.db',
            'emotional_reflections.db'
        ]
        
        for db_name in expected_dbs:
            db_path = f"{tmpdir}/{db_name}"
            exists = os.path.exists(db_path)
            print(f"  {db_name}: {'✓' if exists else '✗'}")
            assert exists, f"Database {db_name} was not created"
        
        print("✓ All databases created successfully")


def main():
    """Run all tests"""
    print("\n" + "="*70)
    print(" "*15 + "PHASE 4 INTEGRATION TEST SUITE")
    print("="*70)
    
    try:
        test_selection_system()
        test_lifecycle_manager()
        test_layer_separation()
        test_two_process_architecture()
        test_phase4_integration()
        test_database_creation()
        
        print("\n" + "="*70)
        print(" "*20 + "✅ ALL TESTS PASSED")
        print("="*70)
        print("\nPhase 4 components are ready for production integration!")
        print("\nNext steps:")
        print("  1. Integrate with gateway/run.py")
        print("  2. Add to gateway/run_inbound.py message processing")
        print("  3. Configure database paths in production")
        print("  4. Monitor logs for warnings and synthesis triggers")
        
        return 0
        
    except Exception as e:
        print("\n" + "="*70)
        print(f" ❌ TEST FAILED: {e}")
        print("="*70)
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
