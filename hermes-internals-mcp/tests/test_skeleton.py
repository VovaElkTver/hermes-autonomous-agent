"""Skeleton contract test for hermes-internals-mcp: catalog shape is reviewable
and testable before exposition (док-07 §8.1). No internals are wired — the
test pins the skeleton surface: 4 stub tools, 3 contract resources, instructions.
"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

mcp = pytest.importorskip("mcp", reason="mcp package optional (reltime-mcp parity)")
import internals_server as srv


def test_skeleton_catalog_shape():
    tools = asyncio.run(srv.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {"queue_list", "queue_emit", "schedule_intent", "memory_recall",
                     "memory_store_intent"}
    resources = asyncio.run(srv.mcp.list_resources())
    uris = {str(r.uri) for r in resources}
    assert uris == {"internals://queue-contract", "internals://schedule-contract",
                    "internals://memory-intents"}
    assert srv.INSTRUCTIONS


def test_schedule_intent_still_stub_with_contract():
    import json
    out = json.loads(asyncio.run(srv.schedule_intent("2026-12-17T09:00", "wake", "goal")))
    assert out["status"] == "not_wired" and out["tool"] == "schedule_intent"
    assert out["contract"]


def test_queue_list_live_readonly():
    import json
    out = json.loads(asyncio.run(srv.queue_list(limit=3)))
    assert out["status"] in ("ok", "error")
    if out["status"] == "ok":
        assert isinstance(out["tasks"], list)
        assert all(set(t) == {"title", "state", "updated_at"} for t in out["tasks"])
    else:
        assert out["contract"]