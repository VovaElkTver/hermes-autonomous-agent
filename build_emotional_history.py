#!/usr/bin/env python3
"""
Build Emotional History from state.db
======================================

Extracts all user messages from state.db and computes emotional analysis
for each message, building a complete emotional trajectory.

Usage:
    python3 build_emotional_history.py [--limit N] [--session-id ID]
"""

import sys
import sqlite3
import json
import argparse
import os
from datetime import datetime
from pathlib import Path

sys.path.insert(0, '/home/qwen/hermes-autonomous-agent-next')

from gateway.two_process_architecture import FastEmotionDetector


def build_emotional_history(db_path: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "state.db"), 
                            output_path: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "emotional_history_from_state.json"),
                            limit: int | None = None,
                            session_id: str | None = None):
    """Build emotional history from all user messages in state.db."""
    
    import os
    db_path = os.path.expanduser(db_path)
    output_path = os.path.expanduser(output_path)
    
    print(f"📂 Loading state.db from: {db_path}")
    
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    
    # Build query
    query = """
        SELECT session_id, role, content, timestamp, platform_message_id
        FROM messages
        WHERE role = 'user' AND content IS NOT NULL AND length(content) > 0
    """
    params = []
    
    if session_id:
        query += " AND session_id = ?"
        params.append(session_id)
    
    query += " ORDER BY timestamp ASC"
    
    if limit:
        query += " LIMIT ?"
        params.append(limit)
    
    cursor = conn.execute(query, params)
    messages = cursor.fetchall()
    
    print(f"📊 Found {len(messages)} user messages")
    
    # Initialize emotion detector
    detector = FastEmotionDetector()
    
    # Process each message
    emotional_history = []
    
    for i, msg in enumerate(messages):
        content = msg['content']
        timestamp = msg['timestamp']
        session = msg['session_id']
        
        # Convert timestamp to ISO format
        if isinstance(timestamp, (int, float)):
            dt = datetime.fromtimestamp(timestamp)
            timestamp_iso = dt.isoformat()
        else:
            timestamp_iso = str(timestamp)
        
        # Detect emotion
        emotion = detector.detect(content)
        
        # Get tone adjustment
        tone = detector.get_tone_adjustment(emotion['dominant'])
        
        record = {
            'index': i,
            'session_id': session,
            'timestamp': timestamp_iso,
            'message_preview': content[:100],
            'emotion': emotion,
            'tone_adjustment': tone
        }
        
        emotional_history.append(record)
        
        if (i + 1) % 50 == 0:
            print(f"  Processed {i + 1}/{len(messages)} messages...")
    
    conn.close()
    
    # Save to JSON
    print(f"\n💾 Saving to: {output_path}")
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(emotional_history, f, indent=2, ensure_ascii=False)
    
    print(f"✅ Done! {len(emotional_history)} emotional records saved")
    
    # Statistics
    emotions_count = {}
    for record in emotional_history:
        dominant = record['emotion']['dominant']
        emotions_count[dominant] = emotions_count.get(dominant, 0) + 1
    
    print("\n📊 Emotional distribution:")
    for emotion, count in sorted(emotions_count.items(), key=lambda x: -x[1]):
        print(f"   {emotion}: {count} ({count/len(emotional_history)*100:.1f}%)")
    
    return emotional_history


def main():
    parser = argparse.ArgumentParser(description="Build emotional history from state.db")
    parser.add_argument("--db-path", default=os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "state.db"),
                        help="Path to state.db")
    parser.add_argument("--output", default=os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "emotional_history_from_state.json"),
                        help="Output JSON file")
    parser.add_argument("--limit", type=int, default=None,
                        help="Limit number of messages")
    parser.add_argument("--session-id", default=None,
                        help="Filter by session_id")
    
    args = parser.parse_args()
    
    build_emotional_history(
        db_path=args.db_path,
        output_path=args.output,
        limit=args.limit,
        session_id=args.session_id
    )


if __name__ == "__main__":
    main()