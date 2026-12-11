"""MemoryManager wires the hybrid recall hook core-side (A7 brief 3b).

The sqlite plugin cannot import agent.recall_hybrid (not published plugin API
— boundary lint), so the wiring lives in the manager: add_provider installs
the gate-wired hook onto any provider exposing the public ``recall_hook``
seam. Default-off contract: the wired hook returns None until
agent.hybrid_recall.enabled is flipped (config read per call, no restart).
"""

import pytest

from agent.memory_manager import MemoryManager


class _SeamProvider:
    """Duck-typed stand-in exposing the provider's public recall_hook seam."""

    name = "sqlite"

    def __init__(self):
        self.recall_hook = None

    def get_tool_schemas(self):
        return []


class _SeamlessProvider:
    """A provider without the seam must be left untouched."""

    name = "sqlite"

    def get_tool_schemas(self):
        return []


def test_add_provider_wires_hook(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    calls = []
    monkeypatch.setattr(
        "agent.memory_manager.hybrid_recall_rows",
        lambda provider, query, top_k: calls.append((provider, query, top_k)) or [],
    )
    mgr = MemoryManager()
    p = _SeamProvider()
    mgr.add_provider(p)
    assert p.recall_hook is not None
    p.recall_hook("query from the current context", 5)
    assert calls == [(p, "query from the current context", 5)]


def test_add_provider_leaves_seamless_providers_untouched(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    mgr = MemoryManager()
    p = _SeamlessProvider()
    mgr.add_provider(p)
    assert not hasattr(p, "recall_hook")


def test_wired_hook_is_gate_off_by_default(tmp_path, monkeypatch):
    """Реальный конфиг (default seed): enabled=False -> hook returns None,
    t.e. поведение recall не меняется, пока флаг не задвинут."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    mgr = MemoryManager()
    p = _SeamProvider()
    mgr.add_provider(p)
    assert p.recall_hook("какой-то контекстный запрос", 5) is None