#!/usr/bin/env python3
"""
Emotional Error Detector — Simulation with Synthetic Data
==========================================================

Tests error detection on synthetic emotional trajectories with known error patterns.

Simulates 5 scenarios:
1. Success path: agreement → neutral → agreement (no errors)
2. Frustration spike: agreement → frustration (error detected)
3. Confusion loop: confusion → confusion → confusion (error detected)
4. Doubt escalation: doubt 0.3 → 0.6 → 0.9 (error detected)
5. Dead end: neutral 0.2 → frustration 0.9 (error detected)

Usage:
    python3 simulate_synthetic_emotional_errors.py
"""

import sys
import tempfile
import os
from datetime import datetime, timedelta

sys.path.insert(0, '/home/qwen/hermes-autonomous-agent-next')

from gateway.emotional_error_detector import EmotionalErrorDetector


def create_emotion(dominant: str, intensity: float, emotions_dict: dict = None) -> dict:
    """Create emotion dict with standard structure."""
    return {
        'dominant': dominant,
        'intensity': intensity,
        'emotions': emotions_dict or {dominant: intensity},
        'timestamp': datetime.utcnow().isoformat()
    }


def test_scenario(name: str, messages: list, expected_error: bool, expected_pattern: str = None):
    """Test one scenario."""
    print(f"\n{'='*70}")
    print(f"SCENARIO: {name}")
    print(f"{'='*70}")
    
    # Create temporary detector
    tmp_dir = tempfile.mkdtemp()
    tmp_db = os.path.join(tmp_dir, 'test.db')
    detector = EmotionalErrorDetector(tmp_db)
    
    detected_signals = []
    
    for i, (emotion, message) in enumerate(messages):
        print(f"\n[{i+1}] {message}")
        print(f"    Emotion: {emotion['dominant']} ({emotion['intensity']:.1f})")
        
        # Record emotion
        detector.record_emotion(
            session_id='test-session',
            emotion=emotion,
            message_preview=message
        )
        
        # Check for error (after first 2 messages)
        if i >= 2:
            signal = detector.check_for_error(
                session_id='test-session',
                current_emotion=emotion,
                window_size=5
            )
            
            if signal:
                detected_signals.append(signal)
                print(f"    🚨 ERROR DETECTED: {signal.pattern} (severity={signal.severity:.1f})")
                print(f"       Hint: {signal.message_hint}")
                print(f"       Action: {signal.recommended_action}")
    
    # Verify results
    print(f"\n📊 RESULTS:")
    print(f"   Expected error: {expected_error}")
    print(f"   Detected errors: {len(detected_signals)}")
    
    if expected_error and len(detected_signals) > 0:
        if expected_pattern:
            matched = any(s.pattern == expected_pattern for s in detected_signals)
            print(f"   Expected pattern '{expected_pattern}': {'✅ MATCH' if matched else '❌ NO MATCH'}")
        else:
            print(f"   ✅ Error detected as expected")
    elif not expected_error and len(detected_signals) == 0:
        print(f"   ✅ No error detected as expected")
    else:
        print(f"   ❌ MISMATCH")
    
    # Cleanup
    os.remove(tmp_db)
    os.rmdir(tmp_dir)


def main():
    print("="*70)
    print("EMOTIONAL ERROR DETECTOR — SYNTHETIC SIMULATION")
    print("="*70)
    
    # Scenario 1: Success path (no errors)
    test_scenario(
        "Success path: agreement → neutral → agreement",
        [
            (create_emotion('agreement', 0.7), "Да, давай сделаем это"),
            (create_emotion('neutral', 0.5), "Хорошо, слушаю"),
            (create_emotion('agreement', 0.8), "Отлично, продолжай"),
        ],
        expected_error=False
    )
    
    # Scenario 2: Frustration spike
    test_scenario(
        "Frustration spike: agreement → frustration",
        [
            (create_emotion('agreement', 0.6), "Ок, делай как я сказал"),
            (create_emotion('neutral', 0.4), "Жду результат"),
            (create_emotion('frustration', 0.8, {'frustration': 0.6, 'doubt': 0.3}), 
             "Нет, это не то! Я же просил другое"),
        ],
        expected_error=True,
        expected_pattern='frustration_spike'
    )
    
    # Scenario 3: Confusion loop
    test_scenario(
        "Confusion loop: repeated confusion",
        [
            (create_emotion('confusion', 0.5), "Не понимаю, что происходит"),
            (create_emotion('confusion', 0.6, {'confusion': 0.6, 'doubt': 0.3}), 
             "Снова неясно, объясни проще"),
            (create_emotion('confusion', 0.7, {'confusion': 0.7}), 
             "Всё ещё не понимаю"),
        ],
        expected_error=True,
        expected_pattern='confusion_loop'
    )
    
    # Scenario 4: Doubt escalation
    test_scenario(
        "Doubt escalation: increasing doubt intensity",
        [
            (create_emotion('doubt', 0.3), "Не уверен в этом решении"),
            (create_emotion('doubt', 0.6, {'doubt': 0.6}), 
             "Сомневаюсь, может не стоит?"),
            (create_emotion('doubt', 0.9, {'doubt': 0.9}), 
             "Я совсем не уверен, это ошибка"),
        ],
        expected_error=True,
        expected_pattern='doubt_escalation'
    )
    
    # Scenario 5: Dead end
    test_scenario(
        "Dead end: neutral → strong frustration",
        [
            (create_emotion('neutral', 0.2), "Ну, ладно"),
            (create_emotion('neutral', 0.3), "Хорошо"),
            (create_emotion('frustration', 0.9, {'frustration': 0.9}), 
             "Всё правильно! Это полная ерунда"),
        ],
        expected_error=True,
        expected_pattern='dead_end'
    )
    
    print("\n" + "="*70)
    print("SIMULATION COMPLETE")
    print("="*70)


if __name__ == "__main__":
    main()