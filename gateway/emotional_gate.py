"""Phase-4 emotional system gating (T1).

Reads ``emotional_system.enabled`` from config.yaml with env override
``HERMES_EMOTIONAL_SYSTEM_ENABLED``. Fail-safe: any read error → OFF.
"""

import os
import logging
from typing import Any

logger = logging.getLogger(__name__)


def is_emotional_system_enabled() -> bool:
    """Check if Phase-4 emotional system is enabled.

    Priority:
    1. Env override: ``HERMES_EMOTIONAL_SYSTEM_ENABLED`` (truthy: "1", "true", "yes", "on")
    2. Config: ``emotional_system.enabled`` from config.yaml (default: False)
    3. Fail-safe: any exception → False

    Returns:
        True if enabled, False otherwise (default OFF).
    """
    # 1. Env override
    env_val = os.environ.get("HERMES_EMOTIONAL_SYSTEM_ENABLED", "").strip().lower()
    if env_val in ("1", "true", "yes", "on"):
        return True
    if env_val in ("0", "false", "no", "off"):
        return False

    # 2. Config read (fail-safe)
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly()
        emotional_cfg = cfg.get("emotional_system", {})
        if not isinstance(emotional_cfg, dict):
            logger.warning("emotional_system config is not a dict, defaulting to OFF")
            return False
        enabled = emotional_cfg.get("enabled", False)
        # Accept bool or string truthy
        if isinstance(enabled, bool):
            return enabled
        if isinstance(enabled, str):
            return enabled.strip().lower() in ("1", "true", "yes", "on")
        return False
    except Exception as e:
        logger.warning(f"Failed to read emotional_system config, defaulting to OFF: {e}")
        return False
