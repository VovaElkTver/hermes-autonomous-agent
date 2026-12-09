"""
Test that AgentSession integration actually uses identity context.

Tests three dimensions:
1. Emotional tone adaptation based on identity_role and identity_values
2. Skill selection influenced by agent role preferences
3. Synthesis trigger thresholds adjusted by identity
"""

import sys
from pathlib import Path

# T7: tree-relative path (образец: test_phase4_integration.py:17)
_repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_repo_root))

from gateway.phase4_integration import init_phase4_system, process_message
from gateway.selection_strategies import init_selection_system, select_skill
from gateway.two_process_architecture import init_two_process_system, process_message_with_two_process
from gateway.lifecycle_manager import init_lifecycle_system, check_synthesis_needed


def test_emotional_tone_adaptation():
    """Test that tone adapts based on identity_role"""
    print("\n=== TEST 1: Emotional Tone Adaptation ===")
    
    # Initialize two-process system
    init_two_process_system("/tmp/test_emotions.db")
    
    message = "не работает, опять та же проблема"  # frustration
    expected_frustration = 'frustration'
    
    # Test 1a: No identity context (baseline)
    result_baseline = process_message_with_two_process("test_session", message)
    print("\nBaseline (no identity):")
    print(f"  Emotion: {result_baseline['emotion']['dominant']}")
    print(f"  Tone: {result_baseline['tone_adjustment']['tone']}")
    print(f"  Verbosity: {result_baseline['tone_adjustment']['verbosity']}")
    
    assert result_baseline['emotion']['dominant'] == expected_frustration
    
    # Test 1b: Expert role — should reduce verbosity
    expert_context = {
        'identity_name': 'ExpertBot',
        'identity_role': 'expert',
        'identity_values': ['precise', 'technical'],
        'session_id': 'test_expert'
    }
    result_expert = process_message_with_two_process(
        "test_session", 
        message,
        agent_context=expert_context
    )
    print("\nExpert role:")
    print(f"  Emotion: {result_expert['emotion']['dominant']}")
    print(f"  Tone: {result_expert['tone_adjustment']['tone']}")
    print(f"  Verbosity: {result_expert['tone_adjustment']['verbosity']}")
    print(f"  Precision: {result_expert['tone_adjustment'].get('precision', 'N/A')}")
    
    assert result_expert['tone_adjustment']['verbosity'] == 'standard'  # Reduced from 'detailed'
    assert result_expert['tone_adjustment'].get('precision') == 'high'
    
    # Test 1c: Empathetic role — should increase supportiveness
    empathetic_context = {
        'identity_name': 'SupportBot',
        'identity_role': 'empathetic',
        'identity_values': ['kind', 'supportive'],
        'session_id': 'test_empathetic'
    }
    result_empathetic = process_message_with_two_process(
        "test_session", 
        message,
        agent_context=empathetic_context
    )
    print("\nEmpathetic role:")
    print(f"  Emotion: {result_empathetic['emotion']['dominant']}")
    print(f"  Tone: {result_empathetic['tone_adjustment']['tone']}")
    print(f"  Empathy level: {result_empathetic['tone_adjustment'].get('empathy_level', 'N/A')}")
    
    assert result_empathetic['tone_adjustment']['tone'] == 'supportive'
    assert result_empathetic['tone_adjustment'].get('empathy_level') == 'high'
    
    # Test 1d: Values-based adjustment
    direct_context = {
        'identity_name': 'DirectBot',
        'identity_role': 'assistant',
        'identity_values': ['direct', 'respectful'],
        'session_id': 'test_direct'
    }
    result_direct = process_message_with_two_process(
        "test_session", 
        message,
        agent_context=direct_context
    )
    print("\nValues ['direct', 'respectful']:")
    print(f"  Directness: {result_direct['tone_adjustment'].get('directness', 'N/A')}")
    print(f"  Formality: {result_direct['tone_adjustment'].get('formality', 'N/A')}")
    
    assert result_direct['tone_adjustment'].get('directness') == 'high'
    assert result_direct['tone_adjustment'].get('formality') == 'respectful'
    
    print("✓ Emotional tone adaptation test PASSED")
    return True


def test_skill_selection_with_identity():
    """Test that skill selection uses identity role preferences"""
    print("\n=== TEST 2: Skill Selection with Identity ===")
    
    # Initialize selection system
    init_selection_system("/tmp/test_selection.db")
    
    query = "нужно исправить код в файле"
    available_skills = ['terminal', 'read_file', 'write_file', 'web_search']
    
    # Test 2a: Expert role — prefers technical skills (ops, file)
    expert_context = {
        'identity_name': 'CodeExpert',
        'identity_role': 'expert',
        'identity_values': ['precise', 'efficient'],
        'session_id': 'test_expert'
    }
    result_expert = select_skill(
        query, 
        available_skills, 
        strategy='E_context_aware',
        agent_context=expert_context
    )
    print("\nExpert role (prefers ops, file):")
    print(f"  Selected: {result_expert['skill']}")
    print(f"  Category: {result_expert.get('category', 'N/A')}")
    print(f"  Confidence: {result_expert['confidence']}")
    print(f"  Identity-aligned: {result_expert.get('identity_aligned', False)}")
    print(f"  Identity-driven switch: {result_expert.get('identity_driven', False)}")
    
    assert result_expert.get('identity_context') == True
    # Expert should have higher confidence if skill is in preferred category
    
    # Test 2b: Creative role — prefers content skills (file, web)
    creative_context = {
        'identity_name': 'CreativeBot',
        'identity_role': 'creative',
        'identity_values': ['expressive', 'original'],
        'session_id': 'test_creative'
    }
    result_creative = select_skill(
        query, 
        available_skills, 
        strategy='E_context_aware',
        agent_context=creative_context
    )
    print("\nCreative role (prefers file, web):")
    print(f"  Selected: {result_creative['skill']}")
    print(f"  Category: {result_creative.get('category', 'N/A')}")
    print(f"  Confidence: {result_creative['confidence']}")
    
    assert result_creative.get('identity_context') == True
    
    # Test 2c: No identity context (baseline)
    result_baseline = select_skill(
        query, 
        available_skills, 
        strategy='E_context_aware'
    )
    print("\nBaseline (no identity):")
    print(f"  Selected: {result_baseline['skill']}")
    print(f"  Confidence: {result_baseline['confidence']}")
    print(f"  Identity context: {result_baseline.get('identity_context', False)}")
    
    assert result_baseline.get('identity_context') == False
    
    print("✓ Skill selection with identity test PASSED")
    return True


def test_synthesis_triggers_with_identity():
    """Test that synthesis thresholds adjust based on identity"""
    print("\n=== TEST 3: Synthesis Triggers with Identity ===")
    
    # Initialize lifecycle manager
    init_lifecycle_system("/tmp/test_lifecycle.db")
    
    # Query with moderate complexity (around threshold 1.0)
    query = "оптимизировать систему"  # complexity ≈ 1.0 (оптимиз=1.0 + систем=0.5 = 1.5)
    
    # Test 3a: Baseline (default threshold = 1.0)
    result_baseline = check_synthesis_needed(query)
    print("\nBaseline (default threshold 1.0):")
    print(f"  Should synthesize: {result_baseline['should_synthesize']}")
    print(f"  Complexity: {result_baseline['complexity_score']}")
    print(f"  Identity aware: {result_baseline.get('identity_aware', False)}")
    
    # Test 3b: Expert role — lower threshold (0.7)
    expert_context = {
        'identity_name': 'ExpertBot',
        'identity_role': 'expert',
        'identity_values': ['proactive'],
        'session_id': 'test_expert'
    }
    result_expert = check_synthesis_needed(query, agent_context=expert_context)
    print("\nExpert role (threshold 0.7):")
    print(f"  Should synthesize: {result_expert['should_synthesize']}")
    print(f"  Complexity: {result_expert['complexity_score']}")
    print(f"  Threshold: {result_expert['complexity_threshold']}")
    print(f"  Identity aware: {result_expert.get('identity_aware', False)}")
    
    assert result_expert['complexity_threshold'] == 0.7
    assert result_expert.get('identity_aware') == True
    
    # Test 3c: Assistant role — higher threshold (1.2)
    assistant_context = {
        'identity_name': 'AssistantBot',
        'identity_role': 'assistant',
        'identity_values': ['cautious'],
        'session_id': 'test_assistant'
    }
    result_assistant = check_synthesis_needed(query, agent_context=assistant_context)
    print("\nAssistant role (threshold 1.2):")
    print(f"  Should synthesize: {result_assistant['should_synthesize']}")
    print(f"  Complexity: {result_assistant['complexity_score']}")
    print(f"  Threshold: {result_assistant['complexity_threshold']}")
    
    assert result_assistant['complexity_threshold'] == 1.2
    
    # Test 3d: Values-based adjustment (thorough)
    thorough_context = {
        'identity_name': 'ThoroughBot',
        'identity_role': 'assistant',
        'identity_values': ['thorough', 'analytical'],
        'session_id': 'test_thorough'
    }
    result_thorough = check_synthesis_needed(query, agent_context=thorough_context)
    print("\nValues ['thorough', 'analytical'] (threshold 1.2 - 0.2 = 1.0):")
    print(f"  Should synthesize: {result_thorough['should_synthesize']}")
    print(f"  Complexity: {result_thorough['complexity_score']}")
    print(f"  Threshold: {result_thorough['complexity_threshold']}")
    
    # Thorough agents have threshold 1.2 (assistant) - 0.2 = 1.0
    assert result_thorough['complexity_threshold'] == 1.0
    
    print("✓ Synthesis triggers with identity test PASSED")
    return True


def test_full_pipeline_with_identity():
    """Test complete Phase 4 pipeline with agent context"""
    print("\n=== TEST 4: Full Pipeline with Agent Context ===")
    
    import os
    # Create cache directory for Phase 4 databases
    cache_dir = "/tmp/test_phase4_cache"
    os.makedirs(cache_dir, exist_ok=True)
    
    # Initialize all systems
    phase4 = init_phase4_system(cache_dir, selection_strategy='E_context_aware')
    
    session_id = "integration_test"
    message = "нужно написать документацию для системы"
    
    # Test with expert identity
    expert_context = {
        'identity_name': 'TechWriter',
        'identity_role': 'expert',
        'identity_values': ['precise', 'thorough'],
        'session_id': session_id
    }
    
    result = phase4.process_inbound_message(
        session_id, 
        message,
        agent_context=expert_context
    )
    
    print("\nFull pipeline with expert identity:")
    print(f"  Session: {result['session_id']}")
    print(f"  Emotion: {result['emotion']['dominant']}")
    print(f"  Tone: {result['tone_adjustment']['tone']}")
    print(f"  Verbosity: {result['tone_adjustment']['verbosity']}")
    print(f"  Selected skill: {result['selection']['skill']}")
    print(f"  Selection confidence: {result['selection']['confidence']}")
    print(f"  Identity-driven: {result['selection'].get('identity_driven', False)}")
    print(f"  Synthesis needed: {result['synthesis_needed']}")
    
    # Verify all components received identity context
    assert result['emotion'] is not None
    assert result['tone_adjustment'] is not None
    assert result['selection'] is not None
    assert result['selection'].get('identity_context') == True
    
    print("✓ Full pipeline with identity test PASSED")
    return True


def main():
    """Run all tests"""
    print("=" * 70)
    print("AgentSession Integration Test — Identity Context Usage")
    print("=" * 70)
    
    tests = [
        test_emotional_tone_adaptation,
        test_skill_selection_with_identity,
        test_synthesis_triggers_with_identity,
        test_full_pipeline_with_identity,
    ]
    
    results = []
    for test in tests:
        try:
            result = test()
            results.append((test.__name__, True, result))
        except Exception as e:
            print(f"\n✗ {test.__name__} FAILED: {e}")
            import traceback
            traceback.print_exc()
            results.append((test.__name__, False, str(e)))
    
    print("\n" + "=" * 70)
    print("TEST SUMMARY")
    print("=" * 70)
    
    for test_name, passed, details in results:
        status = "✓ PASS" if passed else "✗ FAIL"
        print(f"{status}: {test_name}")
        if not passed:
            print(f"  Details: {details}")
    
    all_passed = all(passed for _, passed, _ in results)
    
    print("\n" + "=" * 70)
    if all_passed:
        print("✓ ALL TESTS PASSED — Identity context influences Phase 4 behavior")
    else:
        print("✗ SOME TESTS FAILED — Check implementation")
    print("=" * 70)
    
    return all_passed


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)