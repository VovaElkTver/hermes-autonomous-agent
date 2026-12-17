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
                     "memory_store_intent", "plan_create", "run_agent"}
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

    import internals_core
    import tasks_kernel
    monkeypatch.setattr(tasks_kernel, "create_batch", fake_batch)
    out = json.loads(asyncio.run(srv.plan_create("t", "b", "chat-x")))
    assert out["status"] == "ok" and out["ids"] == ["tid-1"]
    assert captured["chat_id"] == "chat-x"
    assert captured["items"] == [{"title": "t", "body": "b"}]


def test_run_agent_delegates_and_worker_cutoff(monkeypatch):
    import json
    captured = {}

    def fake_enqueue(args, **_):
        captured.update(args)
        return json.dumps({"ok": True, "task_id": "ct-1", "state": "draft"})

    import internals_core
    import plugins.controller.agent_tools as at
    monkeypatch.setattr(at, "ctl_enqueue", fake_enqueue)
    monkeypatch.delenv("HERMES_INT_ROLE", raising=False)
    out = json.loads(asyncio.run(srv.run_agent("g", "/tmp", "true")))
    assert out["status"] == "ok" and out["row"]["state"] == "draft"
    assert captured["goal"] == "g" and captured["validation_cmd"] == "true"
    monkeypatch.setenv("HERMES_INT_ROLE", "worker")
    out2 = json.loads(asyncio.run(srv.run_agent("g", "/tmp", "true")))
    assert out2["status"] == "error" and out2["error_type"] == "DepthCutoff"


def test_queue_list_live_readonly():
    import json
    out = json.loads(asyncio.run(srv.queue_list(limit=3)))
    assert out["status"] in ("ok", "error")
    if out["status"] == "ok":
        assert isinstance(out["tasks"], list)
        assert all(set(t) == {"title", "state", "updated_at"} for t in out["tasks"])
    else:
        assert out["contract"]

def test_line_contracts_field_level():
    """Ресурсы-контракты несут поля строк, а не абстракции (Вл 17.12)."""
    q = srv._RES_CONTRACTS["internals://queue-contract"]
    s = srv._RES_CONTRACTS["internals://schedule-contract"]
    m = srv._RES_CONTRACTS["internals://memory-intents"]
    for field in ("title", "body", "chat_id", "event_id", "wait_human",
                  "ready", "done"):
        assert field in q, field
    for field in ("when_iso", "goal", "due_at", "max_repeats", "recipient"):
        assert field in s, field
    for field in ("invalid_at", "min_score_ru", "embedding"):
        assert field in m, field
    assert "wait_human" in srv._QUEUE_EMIT_DOC
    assert "ctl_followup" in srv._SCHEDULE_INTENT_DOC
    assert "tk_task" in srv._PLAN_CREATE_DOC
