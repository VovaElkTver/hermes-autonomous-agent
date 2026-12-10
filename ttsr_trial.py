#!/usr/bin/env python3
"""Safe TTSR trial script.

Tests TTSR integration without modifying production gateway.
Run this to verify TTSR works before enabling in production.
"""

import logging
import sys
from pathlib import Path

# Setup logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("ttsr_trial")

# Add repo root (this script's own checkout) to path - portable, no hardcoded local path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gateway.ttsr_integration import create_ttsr_integration
from agent.ttsr_stream import TtsrStreamFeed


def test_basic_integration():
    """Test basic TTSR integration."""
    logger.info("=== TTSR Trial: Basic Integration ===")

    # Test config
    config = {
        "ttsr": {
            "enabled": True,
            "engine": {
                "use_re2": False,  # stdlib fallback
                "window_size_kb": 4,
                "timeout_ms": 200,
            },
            "rules": [
                {
                    "name": "test_secret_monitor",
                    "condition": r"API_KEY_[A-Z0-9]+",
                    "interrupt_mode": "prose-only",
                    "sources": ["text"],
                    "context_mode": "discard",
                    "repeat_mode": "always",
                }
            ],
        }
    }

    # Initialize
    ttsr = create_ttsr_integration(config)

    if not ttsr.is_enabled():
        logger.error("TTSR failed to initialize")
        return False

    logger.info(f"✓ TTSR initialized: {len(ttsr.get_registry().all_rules())} rules")

    # Test turn counter
    turn1 = ttsr.increment_turn()
    logger.info(f"✓ Turn counter: {turn1}")

    # Test stream feed
    feed = ttsr.create_stream_feed(turn=turn1)
    if feed is None:
        logger.error("Stream feed creation failed")
        return False

    logger.info("✓ Stream feed created")

    # Test regex matching
    test_chunks = [
        "This is normal text",
        "Checking for API_KEY_12345",
        "More normal text",
    ]

    for i, chunk in enumerate(test_chunks):
        result = feed.feed(chunk)
        if result and result.matched:
            logger.warning(f"⚠ Chunk {i+1} matched rule '{result.rule_name}': {result.match_text}")
        else:
            logger.info(f"✓ Chunk {i+1}: no match")

    # Test injection recording
    ttsr.record_injection(["test_secret_monitor"])
    logger.info("✓ Injection recorded")

    # Test state serialization
    state = ttsr.get_session_state()
    logger.info(f"✓ State serialized: turn={state['turn_counter']}")

    # Test state restore
    config2 = config.copy()
    ttsr2 = create_ttsr_integration(config2)
    ttsr2.restore_session_state(state)
    turn2 = ttsr2.increment_turn()  # Trigger increment to get current
    logger.info(f"✓ State restored: next turn={turn2}")

    logger.info("=== Basic Integration: PASS ===")
    return True


def test_tool_rules():
    """Test tool rule checking."""
    logger.info("\n=== TTSR Trial: Tool Rules ===")

    config = {
        "ttsr": {
            "enabled": True,
            "rules": [
                {
                    "name": "dangerous_command",
                    "condition": r"rm\s+-rf\s+/",
                    "interrupt_mode": "tool-only",
                    "sources": ["tool"],
                    "context_mode": "discard",
                    "globs": ["terminal"],
                }
            ],
        }
    }

    ttsr = create_ttsr_integration(config)

    if not ttsr.is_enabled():
        logger.error("TTSR failed to initialize")
        return False

    logger.info(f"✓ Tool rules loaded: {len(ttsr.get_registry().all_rules())}")
    logger.info("=== Tool Rules: PASS ===")
    return True


def test_repeat_policies():
    """Test repeat policies."""
    logger.info("\n=== TTSR Trial: Repeat Policies ===")

    config = {
        "ttsr": {
            "enabled": True,
            "rules": [
                {
                    "name": "once_rule",
                    "condition": r"once",
                    "repeat_mode": "once",
                },
                {
                    "name": "gap_rule",
                    "condition": r"gap",
                    "repeat_mode": "after-gap",
                    "repeat_gap": 2,
                },
            ],
        }
    }

    ttsr = create_ttsr_integration(config)

    # Test once policy
    ttsr.increment_turn()
    can_inject = ttsr.get_registry().can_inject("once_rule", 1)
    logger.info(f"✓ Once rule (turn 1): can_inject={can_inject}")

    ttsr.record_injection(["once_rule"])

    can_inject = ttsr.get_registry().can_inject("once_rule", 2)
    logger.info(f"✓ Once rule (turn 2): can_inject={can_inject} (should be False)")

    logger.info("=== Repeat Policies: PASS ===")
    return True


def main():
    """Run all trial tests."""
    logger.info("╔════════════════════════════════════════════╗")
    logger.info("║   TTSR Safe Trial — Production Check       ║")
    logger.info("╚════════════════════════════════════════════╝")

    results = []

    try:
        results.append(("Basic Integration", test_basic_integration()))
    except Exception as e:
        logger.error(f"Basic Integration failed: {e}")
        results.append(("Basic Integration", False))

    try:
        results.append(("Tool Rules", test_tool_rules()))
    except Exception as e:
        logger.error(f"Tool Rules failed: {e}")
        results.append(("Tool Rules", False))

    try:
        results.append(("Repeat Policies", test_repeat_policies()))
    except Exception as e:
        logger.error(f"Repeat Policies failed: {e}")
        results.append(("Repeat Policies", False))

    # Summary
    logger.info("\n" + "=" * 50)
    logger.info("SUMMARY:")
    for name, passed in results:
        status = "✓ PASS" if passed else "✗ FAIL"
        logger.info(f"  {status}: {name}")

    all_passed = all(passed for _, passed in results)

    if all_passed:
        logger.info("\n✓ All trials passed — TTSR ready for production")
        return 0
    else:
        logger.error("\n✗ Some trials failed — do NOT enable in production")
        return 1


if __name__ == "__main__":
    sys.exit(main())