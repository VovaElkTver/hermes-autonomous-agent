"""Ephemeral-layer prompt manifest (fork task 2).

Digests of the blocks that make up the ephemeral (non-persisted) prompt layer at
API-call time, for post-hoc divergence diagnosis: live turn N vs resume N+1 must
produce identical block digests except for an explicit allowlist (see
``tests/gateway/test_ephemeral_resume_parity.py``). Digests only — block text
NEVER reaches the log or the database.

INERT by default. Two config flags under ``agent``:

``ephemeral_manifest_log`` (step 4)
    Gates the per-API-call debug log and the ``state_meta`` manifest record
    (``hermes_state_manifest.SessionManifestMixin``).
``ephemeral_pin_boot_key`` (step 3)
    Adds the live boot identity (safe-mode state + boot tag) to the session-context
    pin change key (``gateway/run_agent_cache._ephemeral_change_key``). Off: a
    FULL→SAFE restart with unchanged inputs re-serves the pinned FULL boot
    identity. On: the key misses, the prompt re-renders, and the block reflects
    the current boot (the renderer contract at ``gateway/session.py``: read live).

Block producers (source strings embedded in every manifest entry):

``system.base``
    ``agent/system_prompt.py build_system_prompt_parts`` — persisted per session
    (``sessions.system_prompt``) and replayed verbatim
    (``agent/conversation_loop.py``); rebuilt only at capability-epoch /
    refresh-epoch / stale-runtime boundaries.
``system.ephemeral``
    ``gateway/run_turn_runner.py _combined_ephemeral_prompt`` — pinned session
    context + channel prompt + channel overrides.
``system.effective``
    ``agent/turn_context.py build_api_messages`` — base + "\\n\\n" + ephemeral.
``system.prefill``
    ``agent.prefill_messages`` (JSON) — model prefill, not a prompt-cache block.
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)

BLOCK_SOURCES = {
    "system.base": "agent/system_prompt.py:build_system_prompt_parts (persisted, replayed verbatim)",
    "system.ephemeral": "gateway/run_turn_runner.py:_combined_ephemeral_prompt (session-context pin + channel)",
    "system.effective": "agent/turn_context.py:build_api_messages (base + ephemeral concat)",
    "system.prefill": "agent.prefill_messages (model prefill, not a cache block)",
}


@dataclass(frozen=True)
class ManifestEntry:
    """One prompt block's fingerprint. Never carries the block text."""

    name: str
    source: str
    sha256: str


def build_manifest(blocks: Mapping[str, Optional[str]]) -> list[ManifestEntry]:
    """Digest one block per name; ``None`` digests as empty. Pure — no I/O, no logging."""
    return [
        ManifestEntry(
            name=name,
            source=BLOCK_SOURCES.get(name, name),
            sha256=hashlib.sha256((content or "").encode("utf-8")).hexdigest(),
        )
        for name, content in blocks.items()
    ]


def ephemeral_manifest_log_enabled() -> bool:
    try:
        from hermes_cli.config import load_config_readonly

        agent_cfg = (load_config_readonly() or {}).get("agent")
        return bool(agent_cfg.get("ephemeral_manifest_log")) if isinstance(agent_cfg, dict) else False
    except Exception:
        return False


def ephemeral_pin_boot_key_enabled() -> bool:
    try:
        from hermes_cli.config import load_config_readonly

        agent_cfg = (load_config_readonly() or {}).get("agent")
        return bool(agent_cfg.get("ephemeral_pin_boot_key")) if isinstance(agent_cfg, dict) else False
    except Exception:
        return False


def agent_manifest_entries(
    agent: Any, *, base_system: Optional[str] = None, effective_system: Optional[str] = None,
) -> list[ManifestEntry]:
    """Manifest of the agent's live prompt blocks.

    *base_system*/*effective_system* let the caller pass the exact bytes this API
    call sends (``build_api_messages`` overrides may differ from the cached
    prompt); both default to the agent's own state.
    """
    base = base_system if base_system is not None else (getattr(agent, "_cached_system_prompt", None) or "")
    ephemeral = getattr(agent, "ephemeral_system_prompt", None) or ""
    blocks: dict[str, Optional[str]] = {"system.base": base}
    if ephemeral:
        blocks["system.ephemeral"] = ephemeral
    if effective_system is not None:
        blocks["system.effective"] = effective_system
    elif ephemeral:
        blocks["system.effective"] = (base + "\n\n" + ephemeral).strip()
    prefill = getattr(agent, "prefill_messages", None)
    if prefill:
        blocks["system.prefill"] = json.dumps(prefill, ensure_ascii=False, default=str)
    return build_manifest(blocks)


def record_ephemeral_manifest(
    agent: Any, *, base_system: Optional[str] = None, effective_system: Optional[str] = None,
) -> None:
    """Step-4 observability hook: gated per-API-call manifest record. Never raises —
    a diagnostics fault must not break the API path."""
    try:
        if not ephemeral_manifest_log_enabled():
            return
        entries = agent_manifest_entries(agent, base_system=base_system, effective_system=effective_system)
        digests = {e.name: e.sha256 for e in entries}
        logger.debug("ephemeral manifest session=%s %s", getattr(agent, "session_id", "?"), digests)
        db = getattr(agent, "_session_db", None)
        if db is not None:
            session_id = getattr(agent, "session_id", "") or ""
            if session_id and hasattr(db, "log_ephemeral_manifest"):
                db.log_ephemeral_manifest(session_id, json.dumps(digests, separators=(",", ":")))
    except Exception:
        logger.debug("ephemeral manifest record failed", exc_info=True)