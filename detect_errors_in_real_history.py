#!/usr/bin/env python3
"""
Run Emotional Error Detection on Real History
==============================================

Processes emotional history from state.db and detects error patterns.

Usage:
    python3 detect_errors_in_real_history.py
"""

import sys
import json
import sqlite3
import tempfile
import os
from datetime import datetime

sys.path.insert(0, '/home/qwen/hermes-autonomous-agent-next')

from gateway.emotional_error_detector import EmotionalErrorDetector


def detect_errors_in_history(history_path: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "emotional_history_from_state.json")):
    """Run error detection on emotional history."""
    
    import os
    history_path = os.path.expanduser(history_path)
    
    print(f"📂 Loading emotional history from: {history_path}")
    
    with open(history_path, 'r', encoding='utf-8') as f:
        history = json.load(f)
    
    print(f"📊 Loaded {len(history)} emotional records")
    
    # Filter out system messages
    SYSTEM_PREFIXES = [
        '[CONTEXT COMPACTION',
        '[ASYNC DELEGATION',
        '[IMPORTANT: Background process',
        '[claim-verify]',
        '[Replying to your previous message:',
    ]
    
    def is_system_message(message: str) -> bool:
        """Check if message is a system message (not real user emotion)."""
        return any(message.startswith(prefix) for prefix in SYSTEM_PREFIXES)
    
    filtered_history = [r for r in history if not is_system_message(r['message_preview'])]
    
    print(f"🔍 Filtered to {len(filtered_history)} real user messages (excluded {len(history) - len(filtered_history)} system messages)")
    
    # Create temporary detector database
    tmp_dir = tempfile.mkdtemp()
    tmp_db = os.path.join(tmp_dir, 'error_detection.db')
    detector = EmotionalErrorDetector(tmp_db)
    
    detected_errors = []
    
    # Group by session
    sessions = {}
    for record in filtered_history:
        session_id = record['session_id']
        if session_id not in sessions:
            sessions[session_id] = []
        sessions[session_id].append(record)
    
    print(f"\n🔍 Analyzing {len(sessions)} sessions...")
    
    for session_id, records in sessions.items():
        print(f"\n  Session: {session_id[:50]}... ({len(records)} messages)")
        
        for i, record in enumerate(records):
            emotion = record['emotion']
            message_preview = record['message_preview']
            
            # Record emotion
            detector.record_emotion(
                session_id=session_id,
                emotion=emotion,
                message_preview=message_preview
            )
            
            # Check for error (after first 2 messages)
            if i >= 2:
                signal = detector.check_for_error(
                    session_id=session_id,
                    current_emotion=emotion,
                    window_size=5
                )
                
                if signal:
                    detected_errors.append({
                        'session_id': session_id,
                        'index': i,
                        'timestamp': record['timestamp'],
                        'pattern': signal.pattern,
                        'severity': signal.severity,
                        'message_hint': signal.message_hint,
                        'recommended_action': signal.recommended_action,
                        'current_emotion': emotion,
                        'message_preview': message_preview
                    })
                    
                    print(f"    🚨 [{i+1}] {signal.pattern} (severity={signal.severity:.1f})")
                    print(f"        Emotion: {emotion['dominant']} ({emotion['intensity']:.1f})")
                    print(f"        Message: {message_preview[:60]}...")
    
    # Save results
    output_path = "/home/qwen/hermes-autonomous-agent-next/real_history_error_detection.json"
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(detected_errors, f, indent=2, ensure_ascii=False)
    
    print(f"\n💾 Results saved to: {output_path}")
    print(f"🚨 Total errors detected: {len(detected_errors)}")
    
    # Statistics
    patterns_count = {}
    for error in detected_errors:
        pattern = error['pattern']
        patterns_count[pattern] = patterns_count.get(pattern, 0) + 1
    
    if patterns_count:
        print(f"\n📊 Detected patterns:")
        for pattern, count in sorted(patterns_count.items(), key=lambda x: -x[1]):
            print(f"   {pattern}: {count}")
    
    # Cleanup
    os.remove(tmp_db)
    os.rmdir(tmp_dir)
    
    return detected_errors


if __name__ == "__main__":
    detect_errors_in_history()