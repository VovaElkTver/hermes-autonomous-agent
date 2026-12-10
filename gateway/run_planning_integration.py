"""Planning controller integration for GatewayRunner.

Initializes PlanningControllerBridge when planning.enabled = true in config.yaml.
Syncs controller tasks (state.db) to LadybugDB graph and LanceDB semantic search store.

The bridge enables:
- Task dependency tracking (BLOCKED_BY edges)
- Contract revision graph (DEPENDS_ON edges between Decision nodes)
- Planning artifact semantic search via LanceDB
- Forecasting capabilities (optional, when forecast_model is set)

Usage:
    Automatically initialized by GatewayRunner when planning.enabled = true.
    Access via runner.planning_bridge after initialization.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gateway.run import GatewayRunner

logger = logging.getLogger("gateway.planning")

# Check if LadybugDB is available and usable
PLANNING_AVAILABLE = False
PlanningControllerBridge = None
try:
    from gateway.planning_controller_bridge import PlanningControllerBridge
    # Verify ladybug is actually installed (not just the bridge module)
    try:
        import ladybug
        PLANNING_AVAILABLE = True
    except ImportError:
        pass
except ImportError:
    pass


def _load_planning_config() -> dict:
    """Read planning config section from config.yaml.
    
    Returns:
        Dict with planning config (enabled, auto_sync, forecast_model).
        Empty dict if config is unavailable or malformed.
    """
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly().get("planning")
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def should_initialize_planning_bridge(runner: GatewayRunner) -> bool:
    """Check if planning bridge should be initialized.
    
    Conditions:
    - planning.enabled = true in config.yaml
    - PlanningControllerBridge is importable (LadybugDB available)
    - Bridge not already initialized
    
    Returns:
        True if planning bridge should be initialized.
    """
    if not PLANNING_AVAILABLE:
        return False
    
    if getattr(runner, "planning_bridge", None) is not None:
        return False
    
    config = _load_planning_config()
    return bool(config.get("enabled", False))


async def initialize_planning_bridge(runner: GatewayRunner) -> None:
    """Initialize PlanningControllerBridge for this gateway runner.
    
    Creates bridge with paths:
    - state.db: controller tasks (already exists)
    - LadybugDB: planning graph (~/.hermes/planning_graph.lbug)
    - LanceDB: planning artifacts (~/.hermes/planning_lancedb)
    
    Runs initial sync if auto_sync = true (default).
    
    Raises:
        RuntimeError: If bridge initialization fails.
    """
    config = _load_planning_config()
    if not config.get("enabled", False):
        logger.debug("Planning bridge disabled (planning.enabled = false)")
        return
    
    if not PLANNING_AVAILABLE:
        raise RuntimeError("PlanningControllerBridge not available (LadybugDB missing)")
    
    try:
        # Determine paths via get_hermes_home() (profile-scoped; HX001/HX002)
        from hermes_constants import get_hermes_home
        hermes_home = str(get_hermes_home())
        state_db_path = os.path.join(hermes_home, "state.db")
        ladybug_path = os.path.join(hermes_home, "planning_graph.lbug")
        lancedb_path = os.path.join(hermes_home, "planning_lancedb")
        
        # Initialize bridge
        bridge = PlanningControllerBridge(
            state_db_path=state_db_path,
            ladybug_path=ladybug_path,
            lancedb_path=lancedb_path
        )
        
        # Store on runner for access by other components
        runner.planning_bridge = bridge
        
        logger.info("✅ PlanningControllerBridge initialized for gateway")
        
        # Run initial sync if auto_sync enabled
        if config.get("auto_sync", True):
            logger.info("Running initial planning graph sync...")
            stats = bridge.sync_all_tasks()
            logger.info(
                "Initial sync complete: %d/%d tasks synced, %d failed",
                stats["synced"], stats["total"], stats["failed"]
            )
        
        # Log forecast model if configured
        forecast_model = config.get("forecast_model", "")
        if forecast_model:
            logger.info("Planning forecast model configured: %s", forecast_model)
    
    except Exception as exc:
        logger.error("Failed to initialize planning bridge: %s", exc, exc_info=True)
        raise RuntimeError(f"Planning bridge initialization failed: {exc}") from exc