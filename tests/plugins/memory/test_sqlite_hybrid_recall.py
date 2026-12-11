"""Provider-side contract for the hybrid recall hook seam (A7 brief 3b).

The seam (``SqliteMemoryProvider.recall_hook``) is installed core-side by
MemoryManager; these tests pin the provider half: default None = built-in
vector+FTS path absolutely unchanged, hook rows replace it, hook None/
exception degrade back to it (insurance, not degradation semantics).
"""

import logging

import pytest

from plugins.memory.sqlite import SqliteMemoryProvider


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    p = SqliteMemoryProvider()
    p._conn = object()  # worker liveness guard only; _search is stubbed here
    return p


def _stub_search(p, monkeypatch, rows, calls):
    def fake_search(query, limit, scope=None):
        calls.append((query, limit))
        return rows

    monkeypatch.setattr(p, "_search", fake_search)


def test_default_hook_none_uses_builtin_search(provider, monkeypatch):
    p = provider
    assert p.recall_hook is None
    calls = []
    _stub_search(p, monkeypatch,
                 [{"id": "f1", "text": "fact", "kind": "fact", "score": 0.1}], calls)
    p._prefetch_worker("hello context")
    assert calls == [("hello context", 5)]  # recall_top_k default
    assert p._prefetch_cache["hello context"] == (
        "## Recalled from local memory\n- (fact) fact")
    assert p._last_recall_count == 1


def test_hook_rows_replace_builtin_search(provider, monkeypatch):
    p = provider
    p.recall_hook = lambda q, top_k: [
        {"id": "e1", "text": "episode", "kind": "episode", "score": 0.02},
        {"id": "m1", "text": "graph link", "kind": "graph", "score": 0.015},
    ]

    def _must_not_run(*a, **k):
        raise AssertionError("built-in _search must not run when the hook returns rows")

    monkeypatch.setattr(p, "_search", _must_not_run)
    p._prefetch_worker("q")
    assert p._prefetch_cache["q"] == (
        "## Recalled from local memory\n- (episode) episode\n- (graph) graph link")
    assert p._last_recall_count == 2


def test_hook_none_falls_back_to_builtin(provider, monkeypatch):
    p = provider
    p.recall_hook = lambda q, top_k: None
    calls = []
    _stub_search(p, monkeypatch,
                 [{"id": "f1", "text": "fact", "kind": "fact", "score": 0.1}], calls)
    p._prefetch_worker("q")
    assert calls == [("q", 5)]
    assert "f1" in p._prefetch_cache["q"] or "fact" in p._prefetch_cache["q"]


def test_hook_exception_falls_back_to_builtin(provider, monkeypatch, caplog):
    p = provider

    def broken_hook(q, top_k):
        raise RuntimeError("hook exploded")

    p.recall_hook = broken_hook
    calls = []
    _stub_search(p, monkeypatch,
                 [{"id": "f1", "text": "fact", "kind": "fact", "score": 0.1}], calls)
    with caplog.at_level(logging.WARNING, logger="plugins.memory.sqlite"):
        p._prefetch_worker("q")
    assert calls == [("q", 5)]
    assert "recall hook failed" in caplog.text


def test_hook_receives_configured_top_k(provider, monkeypatch):
    p = provider
    p._config = {"recall_top_k": 3}
    seen = {}

    def hook(q, top_k):
        seen["top_k"] = top_k  # None = fallback, contract of the seam

    p.recall_hook = hook
    calls = []
    _stub_search(p, monkeypatch, [], calls)
    p._prefetch_worker("q")
    assert seen["top_k"] == 3
    assert calls == [("q", 3)]