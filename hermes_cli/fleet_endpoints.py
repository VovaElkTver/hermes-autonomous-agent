"""Fleet endpoint registry — the single source of truth for fleet service URLs.

Every hardcoded ``http://192.168.x.y:<port>`` default scattered across the fork
 funnelled here (Vovak 2026-12-22). Resolution order in :func:`fleet_endpoint`:

1. call-site environment variable (preserves existing per-site overrides, e.g.
   ``EMBED_URL``);
2. ``fleet.<name>`` in the live merged config (the operator-editable place;
   materialised into config.yaml by the defaults-backfill so it shows up on
   disk after ``hermes update``);
3. the built-in default below (what a fresh install gets).

Dependency discipline: this module must stay import-light (stdlib only) —
it is imported at module level by loaders that must not drag the config stack
(``hermes_cli.config`` is imported lazily inside the resolver).
"""

from __future__ import annotations

import os

FLEET_ENDPOINTS: dict[str, str] = {
    # Main inference (Inferact Qwen3.8 NVFP4 behind gpu-gate).
    "llm_main": "http://192.168.9.100:8001/v1",
    # Flash-Next + orca (gpu-gate).
    "flash_next": "http://192.168.9.100:8002/v1",
    # GLM endpoint (MoA default per directive 11.12).
    "glm": "http://192.168.9.100:8012/v1",
    # Embeddings service (.100:8003; legacy node .99 died 20.12).
    "embeddings": "http://192.168.9.100:8003/v1/embeddings",
}

#: Known-stale hosts a migration may rewrite in operator configs. Kept here so
#: future node moves extend one table instead of spawning more hardcodes.
STALE_HOST_REMAPS: tuple[tuple[str, str], ...] = (
    ("192.168.9.99", "192.168.9.100"),
)


def fleet_endpoint(name: str, env_var: str | None = None) -> str:
    """Resolve a fleet endpoint: env override → live config ``fleet.<name>`` → built-in.

    Never raises: an unreadable config falls through to the built-in default,
    an unknown *name* falls through to ``""`` (caller treats as unset).
    """
    if env_var:
        value = os.environ.get(env_var, "").strip()
        if value:
            return value
    try:
        from hermes_cli.config import load_config_readonly

        configured = ((load_config_readonly().get("fleet") or {}).get(name) or "")
        configured = str(configured).strip()
        if configured:
            return configured
    except Exception:
        pass  # health: resolver must never break an importer
    return FLEET_ENDPOINTS.get(name, "")
