"""
Phase 4i bootstrap: emotional-system initialization for the gateway.

Kept in a tiny module with only stdlib imports at module level so that
``gateway.run`` does not pull the emotional subsystem's dependencies at import
time, and so the initialization itself can be tested in isolation.

The initialization is best-effort: a gateway whose filesystem or emotional DB
is broken must still start and serve. Any failure is logged with a traceback
and swallowed.
"""

import logging
import os

logger = logging.getLogger(__name__)


def init_phase4_emotional_layer() -> None:
    """Initialize the Phase 4i emotional system integration.

    Canonical DB location: ``$HERMES_HOME/cache/emotional_context.db`` (matches
    phase4_integration.py and layer_separation.py — single DB for both usages).

    Never raises: filesystem/DB/import failures are logged via
    ``logger.error(..., exc_info=True)`` so gateway startup does not depend on
    the emotional layer's success.
    """
    try:
        # Late imports keep this module light and make the imports themselves
        # part of the fault-tolerant path.
        from gateway.emotional_integration import init_emotional_system
        from gateway.phase4_integration import init_phase4_system

        hermes_home = (
            os.environ.get("HERMES_HOME", "").strip() or os.path.expanduser("~/.hermes")
        )
        cache_dir = os.path.join(hermes_home, "cache")
        os.makedirs(cache_dir, exist_ok=True)
        emotional_db_path = os.path.join(cache_dir, "emotional_context.db")
        init_emotional_system(emotional_db_path)
        logger.info("Emotional system initialized")

        # Phase 4: Initialize all subsystems (selection, lifecycle, layers, two-process)
        init_phase4_system()
        logger.info("Phase 4 system initialized (selection, lifecycle, layers, two-process)")
    except Exception:
        logger.error(
            "Phase 4i emotional system initialization failed; continuing without it",
            exc_info=True,
        )
