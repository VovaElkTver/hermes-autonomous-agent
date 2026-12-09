#!/usr/bin/env python3
"""
Emotional Error Simulation
==========================

Analyzes emotional trajectory from historical data to detect correlation
between emotional shifts and decision errors.

Approach:
1. Load emotional history from emotional_context.db
2. Simulate error detection on historical sequences
3. Identify patterns that correlate with "wrong turns"
4. Report correlation statistics

Usage:
    python3 simulate_emotional_errors.py [--db-path PATH] [--window N]
"""

import sqlite3
import json
import sys
import os
from typing import Dict, List, Any, Optional
from datetime import datetime, timedelta
from collections import defaultdict
import argparse

# Add gateway to path
sys.path.insert(0, '/home/qwen/hermes-autonomous-agent-next')

from gateway.emotional_error_detector import EmotionalErrorDetector, ErrorSignal


class EmotionalErrorSimulator:
    """Simulates error detection on historical emotional data."""
    
    def __init__(self, db_path: str = os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "emotional_context.db")):
        import os
        self.db_path = os.path.expanduser(db_path)
        self._load_history()
    
    def _load_history(self):
        """Load emotional history from database."""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.execute("""
            SELECT session_id, timestamp, dominant_emotion, intensity, emotions, message
            FROM emotional_context
            ORDER BY timestamp ASC
        """)
        
        self.history = []
        for row in cursor.fetchall():
            self.history.append({
                'session_id': row[0],
                'timestamp': row[1],
                'dominant_emotion': row[2],
                'intensity': row[3],
                'emotions': json.loads(row[4]) if row[4] else {},
                'message': row[5]
            })
        
        conn.close()
        print(f"📊 Loaded {len(self.history)} emotional records")
    
    def simulate_error_detection(self, window_size: int = 5) -> Dict[str, Any]:
        """
        Simulate error detection on historical data.
        
        Returns statistics about detected patterns and correlations.
        """
        # Create in-memory detector and initialize schema
        import tempfile
        import os
        tmp_dir = tempfile.mkdtemp()
        tmp_db = os.path.join(tmp_dir, 'simulation.db')
        detector = EmotionalErrorDetector(tmp_db)
        
        stats = {
            'total_analyzed': 0,
            'signals_detected': 0,
            'patterns': defaultdict(int),
            'correlations': defaultdict(list),
            'false_positives': []  # Cases where error detected but emotion stayed positive
        }
        
        # Group by session
        sessions = defaultdict(list)
        for record in self.history:
            sessions[record['session_id']].append(record)
        
        print(f"\n🔍 Analyzing {len(sessions)} sessions...")
        
        for session_id, records in sessions.items():
            print(f"\n  Session: {session_id[:50]}... ({len(records)} messages)")
            
            for i, record in enumerate(records):
                stats['total_analyzed'] += 1
                
                # Record emotion
                detector.record_emotion(
                    session_id=session_id,
                    emotion={
                        'dominant': record['dominant_emotion'],
                        'intensity': record['intensity'],
                        'emotions': record['emotions']
                    },
                    message_preview=record['message'][:100]
                )
                
                # Check for error (only after first few messages)
                if i >= 2:  # Need at least 3 messages for trajectory
                    signal = detector.check_for_error(
                        session_id=session_id,
                        current_emotion={
                            'dominant': record['dominant_emotion'],
                            'intensity': record['intensity'],
                            'emotions': record['emotions']
                        },
                        window_size=window_size
                    )
                    
                    if signal:
                        stats['signals_detected'] += 1
                        stats['patterns'][signal.pattern] += 1
                        
                        # Check if next message confirms error (was user satisfied after?)
                        if i + 1 < len(records):
                            next_record = records[i + 1]
                            next_emotion = next_record['dominant_emotion']
                            
                            # Correlation: if error detected but next emotion is positive
                            # → possible false positive
                            if next_emotion in ['agreement', 'satisfaction'] and next_record['intensity'] > 0.5:
                                stats['false_positives'].append({
                                    'session_id': session_id,
                                    'index': i,
                                    'signal_pattern': signal.pattern,
                                    'signal_severity': signal.severity,
                                    'next_emotion': next_emotion,
                                    'next_intensity': next_record['intensity'],
                                    'error_message': record['message'][:50],
                                    'next_message': next_record['message'][:50]
                                })
        
        return stats
    
    def analyze_patterns(self, stats: Dict[str, Any]):
        """Analyze detected patterns and correlations."""
        print("\n" + "="*70)
        print("EMOTIONAL ERROR SIMULATION RESULTS")
        print("="*70)
        
        print(f"\n📈 Total messages analyzed: {stats['total_analyzed']}")
        print(f"🚨 Error signals detected: {stats['signals_detected']} ({stats['signals_detected']/stats['total_analyzed']*100:.1f}%)")
        
        print(f"\n📊 Detected patterns:")
        for pattern, count in sorted(stats['patterns'].items(), key=lambda x: -x[1]):
            print(f"   {pattern}: {count}")
        
        if stats['false_positives']:
            print(f"\n⚠️  Potential false positives: {len(stats['false_positives'])}")
            print("   (Error detected, but next message shows positive emotion)")
            for fp in stats['false_positives'][:5]:  # Show first 5
                print(f"\n   Session: {fp['session_id'][:40]}...")
                print(f"   Pattern: {fp['signal_pattern']} (severity={fp['signal_severity']:.1f})")
                print(f"   Error msg: {fp['error_message']}")
                print(f"   Next msg: {fp['next_message']} → {fp['next_emotion']} ({fp['next_intensity']:.1f})")
        else:
            print("\n✅ No false positives detected")
            print("   (All detected errors were followed by negative or neutral emotions)")
        
        # Correlation analysis
        print(f"\n🔗 Correlation insights:")
        
        frustration_spikes = stats['patterns'].get('frustration_spike', 0)
        confusion_loops = stats['patterns'].get('confusion_loop', 0)
        doubt_escalations = stats['patterns'].get('doubt_escalation', 0)
        dead_ends = stats['patterns'].get('dead_end', 0)
        
        total_signals = stats['signals_detected']
        if total_signals > 0:
            print(f"   Frustration spikes: {frustration_spikes} ({frustration_spikes/total_signals*100:.1f}%)")
            print(f"   Confusion loops: {confusion_loops} ({confusion_loops/total_signals*100:.1f}%)")
            print(f"   Doubt escalations: {doubt_escalations} ({doubt_escalations/total_signals*100:.1f}%)")
            print(f"   Dead ends: {dead_ends} ({dead_ends/total_signals*100:.1f}%)")
        
        print("\n" + "="*70)


def main():
    parser = argparse.ArgumentParser(description="Simulate emotional error detection on historical data")
    parser.add_argument("--db-path", default=os.path.join(os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes"), "cache", "emotional_context.db"),
                        help="Path to emotional_context.db")
    parser.add_argument("--window", type=int, default=5,
                        help="Window size for trajectory analysis")
    
    args = parser.parse_args()
    
    simulator = EmotionalErrorSimulator(args.db_path)
    stats = simulator.simulate_error_detection(window_size=args.window)
    simulator.analyze_patterns(stats)
    
    # Save results
    output_file = "/home/qwen/hermes-autonomous-agent-next/emotional_error_simulation_results.json"
    with open(output_file, 'w') as f:
        json.dump(stats, f, indent=2, default=str)
    print(f"\n💾 Results saved to: {output_file}")


if __name__ == "__main__":
    main()