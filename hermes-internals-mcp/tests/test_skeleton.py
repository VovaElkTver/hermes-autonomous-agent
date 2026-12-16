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
import internals_server as srv  # noqa: E402


def test_skeleton_catalog_shape():
    tools = asyncio.run(srv.mcp.list_tools())
    names = {t.name for t in tools}
    assert names == {"queue_list", "queue_emit", "schedule_intent", "memory_recall"}
    resources = asyncio.run(srv.mcp.list_resources())
    uris = {str(r.uri) for r in resources}
    assert uris == {"internals://queue-contract", "internals://schedule-contract",
                    "internals://memory-intents"}
    assert srv.INSTRUCTIONS


def test_stub_tools_answer_not_wired_with_contract():
    import json
    out = json.loads(asyncio.run(srv.queue_list()))
    assert out["status"] == "not_wired" and out["tool"] == "queue_list"
    assert out["contract"]