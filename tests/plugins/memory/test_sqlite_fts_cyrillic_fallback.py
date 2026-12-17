"""Cyrillic recall fallback: FTS index tokenizer is ascii-only, so non-ascii
queries must still return facts via the substring LIKE fallback (owner-visible
defect: memory_recall returned [] for Russian queries)."""

import pytest

from plugins.memory.sqlite import SqliteMemoryProvider


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    p = SqliteMemoryProvider()
    p.initialize("test-cyrillic")
    # force the FTS path: no network in tests
    monkeypatch.setattr(p, "_embed", lambda q: (_ for _ in ()).throw(RuntimeError("no embed")))
    return p


def test_cyrillic_query_hits_via_like_fallback(provider):
    provider.handle_tool_call("sqlite_memory",
                              {"action": "add", "text": "диск в ноль ночью ENOSPC самозащита",
                               "kind": "event"})
    out = provider.handle_tool_call("sqlite_memory",
                                    {"action": "search", "text": "диск", "limit": 3})
    import json
    results = json.loads(out)["results"]
    assert results, "cyrillic query must not return empty"
    assert "диск" in results[0]["text"]


def test_ascii_query_still_uses_fts_path(provider):
    provider.handle_tool_call("sqlite_memory",
                              {"action": "add", "text": "disk peak snapshot alert mechanism",
                               "kind": "fact"})
    out = provider.handle_tool_call("sqlite_memory",
                                    {"action": "search", "text": "disk peak", "limit": 3})
    import json
    results = json.loads(out)["results"]
    assert results and "disk" in results[0]["text"]