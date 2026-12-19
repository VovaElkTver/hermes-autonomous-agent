"""Agent memory init — the built-in MEMORY.md/USER.md store + external providers.

Moved out of the ``agent_init`` facade (file-size ratchet): the facade imports this
sibling, so ``agent.agent_init._init_memory`` keeps resolving exactly as before.
"""
from __future__ import annotations

from contextlib import suppress

from agent.agent_runtime_helpers import _ra


def _init_memory(agent, _agent_cfg, skip_memory, platform, memory_manager=None):
    # Persistent memory (MEMORY.md + USER.md) — loaded from disk
    agent._memory_store = None
    agent._memory_enabled = False
    agent._user_profile_enabled = False
    agent._memory_nudge_interval = 10
    agent._turns_since_memory = 0
    agent._iters_since_skill = 0
    from agent.safe_worker_policy import safe_worker_enabled

    if safe_worker_enabled():
        agent._memory_manager = None
        return
    # skip_memory skips the external *provider*; enabled_toolsets=["memory"] still gets the
    # built-in store so the memory tool never sees store=None.
    # Flush/background agents can still pass enabled_toolsets=["memory"] so the built-in file store exists
    # and the memory tool does not fail with store=None (#65429). A toolset on disabled_toolsets is not a
    # request: a caller that denylists memory while its default toolset still names it must not get
    # MEMORY.md loaded by an enabled-only check. (Scheduled agents now run with skip_memory=False and take the
    # normal path here.)
    _memory_toolset_requested = (
        "memory" in (agent.enabled_toolsets or [])
        and "memory" not in (agent.disabled_toolsets or [])
    )
    if not skip_memory or _memory_toolset_requested:
        # Memory is optional — don't break agent init
        with suppress(Exception):
            from tools.memory_tool import (
                MemoryStore, get_builtin_memory_config, get_builtin_memory_store_flags,
            )
            mem_config = get_builtin_memory_config(_agent_cfg)
            agent._memory_enabled, agent._user_profile_enabled = get_builtin_memory_store_flags(
                _agent_cfg
            )
            # A fork that holds the provider only for the checkpoint gate (memory_agent_context="subagent",
            # skip_memory=False) keeps MEMORY.md/USER.md out of its prompt, as skip_memory=True did; a
            # requested memory toolset still gets the store, exactly as with the gate off.
            if getattr(agent, "memory_agent_context", None) == "subagent" and not _memory_toolset_requested:
                agent._memory_enabled = agent._user_profile_enabled = False
            agent._memory_nudge_interval = int(mem_config.get("nudge_interval", 10))
            if agent._memory_enabled or agent._user_profile_enabled:
                # task 8b: provenance hook only when memory_provenance.enabled; None ⇒ legacy path.
                from agent.memory_provenance import store_provenance_hook
                agent._memory_store = MemoryStore(
                    memory_char_limit=mem_config.get("memory_char_limit", 2200),
                    user_char_limit=mem_config.get("user_char_limit", 1375),
                    memory_enabled=agent._memory_enabled,
                    user_profile_enabled=agent._user_profile_enabled,
                    topic_gate=bool(mem_config.get("topic_gate", False)),
                    topic_registry=mem_config.get("topic_registry"),
                    provenance=store_provenance_hook(agent),
                )
                agent._memory_store.load_from_disk()

    # External memory provider plugin (one at a time, alongside built-in): memory.provider.
    agent._memory_manager = None
    if memory_manager is not None and not skip_memory:
        # A caller that rebuilds the agent per turn (gateway api_server) hands back the session's
        # already-initialized manager: providers keep their prefetch/retain state across turns instead
        # of being re-initialized (#120116). No initialize_all — the providers are already bound.
        agent._memory_manager = memory_manager
    elif not skip_memory:
        # Late-import from the facade: tests patch these names on agent.agent_init (patch seam).
        from agent.agent_init import _memory_provider_init_kwargs, is_core_memory_provider, resolve_memory_provider
        try:
            _mem_provider_name = mem_config.get("provider", "") if mem_config else ""
            if not is_core_memory_provider(_mem_provider_name):
                from agent.memory_manager import MemoryManager as _MemoryManager
                agent._memory_manager = _MemoryManager()
                _mp = resolve_memory_provider(_mem_provider_name, say=agent._emit_startup_warning)
                if _mp is not None:
                    agent._memory_manager.add_provider(_mp)
                if agent._memory_manager.providers and agent._memory_manager.initialize_for_agent(
                        say=agent._emit_startup_warning, **_memory_provider_init_kwargs(agent, platform)):
                    _ra().logger.info("Memory provider '%s' activated", _mem_provider_name)
                else:
                    _ra().logger.debug("Memory provider '%s' not found or not available", _mem_provider_name)
                    agent._memory_manager = None
        except Exception as _mpe:
            _ra().logger.warning("Memory provider plugin init failed: %s", _mpe)
            agent._memory_manager = None

    from agent.memory_manager_tools import inject_memory_provider_tools
    inject_memory_provider_tools(agent)