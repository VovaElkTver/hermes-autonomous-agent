#!/usr/bin/env python3
"""Test planning controller bridge integration (B4).

Tests:
1. Config defaults has planning section
2. should_initialize_planning_bridge checks config correctly
3. initialize_planning_bridge creates bridge when enabled
"""

import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent))


def test_config_defaults():
    """Test that planning config section exists in defaults."""
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    
    assert 'planning' in DEFAULT_CONFIG, "Missing planning section in DEFAULT_CONFIG"
    planning_cfg = DEFAULT_CONFIG['planning']
    assert 'enabled' in planning_cfg, "Missing 'enabled' key"
    assert 'auto_sync' in planning_cfg, "Missing 'auto_sync' key"
    assert 'forecast_model' in planning_cfg, "Missing 'forecast_model' key"
    assert planning_cfg['enabled'] is False, "planning.enabled should default to False"
    
    print("✅ test_config_defaults passed")


def test_should_initialize_bridge():
    """Test the gate function."""
    from gateway.run_planning_integration import should_initialize_planning_bridge, PLANNING_AVAILABLE
    
    # Mock runner with no bridge
    runner = Mock()
    runner.planning_bridge = None
    
    # Test with planning disabled (default)
    with patch('gateway.run_planning_integration._load_planning_config') as mock_cfg:
        mock_cfg.return_value = {'enabled': False}
        result = should_initialize_planning_bridge(runner)
        assert result is False, "Should not initialize when disabled"
    
    # Test with planning enabled
    # Note: If PLANNING_AVAILABLE is False (ladybug not installed), this returns False
    with patch('gateway.run_planning_integration._load_planning_config') as mock_cfg:
        mock_cfg.return_value = {'enabled': True}
        result = should_initialize_planning_bridge(runner)
        if PLANNING_AVAILABLE:
            assert result is True, "Should initialize when enabled and available"
        else:
            assert result is False, "Should not initialize when ladybug not available"
    
    # Test with bridge already initialized
    runner.planning_bridge = Mock()
    with patch('gateway.run_planning_integration._load_planning_config') as mock_cfg:
        mock_cfg.return_value = {'enabled': True}
        result = should_initialize_planning_bridge(runner)
        assert result is False, "Should not re-initialize existing bridge"
    
    print("✅ test_should_initialize_bridge passed")


def test_initialize_bridge():
    """Test bridge initialization."""
    import asyncio
    import os
    from gateway.run_planning_integration import initialize_planning_bridge, PLANNING_AVAILABLE
    
    async def run_test():
        runner = Mock()
        
        # Test with planning disabled (should return without error)
        # Note: Mock auto-creates attributes, so we check it wasn't explicitly set
        with patch('gateway.run_planning_integration._load_planning_config') as mock_cfg:
            mock_cfg.return_value = {'enabled': False}
            # Remove any existing planning_bridge attribute from Mock
            if hasattr(runner, 'planning_bridge'):
                del runner.planning_bridge
            await initialize_planning_bridge(runner)
            # Should NOT have planning_bridge set (disabled)
            assert not hasattr(runner, 'planning_bridge'), "Should not initialize bridge when disabled"
        
        # Test with planning enabled
        # If LadybugDB is not available, initialization should raise RuntimeError
        # If it is available, it should create the bridge
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch('gateway.run_planning_integration._load_planning_config') as mock_cfg:
                mock_cfg.return_value = {'enabled': True, 'auto_sync': False}
                # Mock HERMES_HOME
                with patch.dict(os.environ, {'HERMES_HOME': tmpdir}):
                    if PLANNING_AVAILABLE:
                        # LadybugDB available - should succeed
                        await initialize_planning_bridge(runner)
                        assert hasattr(runner, 'planning_bridge')
                        assert runner.planning_bridge is not None
                    else:
                        # LadybugDB not available - should raise RuntimeError
                        try:
                            await initialize_planning_bridge(runner)
                            assert False, "Should have raised RuntimeError"
                        except RuntimeError as e:
                            error_msg = str(e).lower()
                            assert "not available" in error_msg or "ladybug" in error_msg
        
        print("✅ test_initialize_bridge passed")
    
    asyncio.run(run_test())


def main():
    """Run all tests."""
    print("=" * 70)
    print("Planning Controller Integration Tests (B4)")
    print("=" * 70)
    
    test_config_defaults()
    test_should_initialize_bridge()
    test_initialize_bridge()
    
    print("\n" + "=" * 70)
    print("✅ All tests passed")
    print("=" * 70)


if __name__ == "__main__":
    main()
