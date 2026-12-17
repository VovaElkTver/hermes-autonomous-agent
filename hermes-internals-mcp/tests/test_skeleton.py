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
                     "memory_store_intent", "plan_create"}
    resources = asyncio.run(srv.mcp.list_resources())
    uris = {str(r.uri) for r in resources}
    assert uris == {"internals://queue-contract", "internals://schedule-contract",
                    "internals://memory-intents"}
    assert srv.INSTRUCTIONS


def test_schedule_intent_delegates_to_controller_surface(monkeypatch):
    import importlib
    import json
    import internals_core
    at = importlib.import_module("plugins.controller.agent_tools")
    captured = {}

    def fake_ctl(args, **kw):
        captured.update(args)
        return json.dumps({"ok": True, "row": {"id": "fu-1"}})

    monkeypatch.setattr(at, "_ctl_followup", fake_ctl)
    out = json.loads(asyncio.run(srv.schedule_intent("2026-12-17T09:00", "wake-x", "goal-y")))
    assert out["status"] == "ok" and out["row"]["id"] == "fu-1"
    assert captured["op"] == "add" and captured["kind"] == "reminder"
    assert captured["text"] == "goal-y" and captured["max_repeats"] == 1
    assert captured["provenance"]["wake"] == "wake-x"


def test_plan_create_delegates_to_tasks_kernel(monkeypatch):
    import json
    captured = {}

    def fake_batch(chat_id, items, deliver_target="", db_path=None):
        captured["chat_id"] = chat_id
        captured["items"] = items
        return ["tid-1"]

    import internals_core  # noqa: F401 — puts fork root on sys.path
    import tasks_kernel
    monkeypatch.setattr(tasks_kernel, "create_batch", fake_batch)
    out = json.loads(asyncio.run(srv.plan_create("t", "b", "chat-x")))
    assert out["status"] == "ok" and out["ids"] == ["tid-1"]
    assert captured["chat_id"] == "chat-x"
    assert captured["items"] == [{"title": "t", "body": "b"}]


def test_queue_list_live_readonly():
    import json
    out = json.loads(asyncio.run(srv.queue_list(limit=3)))
    assert out["status"] in ("ok", "error")
    if out["status"] == "ok":
        assert isinstance(out["tasks"], list)
        assert all(set(t) == {"title", "state", "updated_at"} for t in out["tasks"])
    else:
        assert out["contract"]