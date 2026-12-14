"""claim-basis smoke: evidence→claim→invalidate cycle on a tmp HERMES_HOME."""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path


def _load_plugin(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    if "plugins" not in sys.modules:
        pkg = types.ModuleType("plugins")
        pkg.__path__ = [str(Path(__file__).resolve().parents[2] / "plugins")]
        sys.modules["plugins"] = pkg
    src = Path(__file__).resolve().parents[2] / "plugins" / "claim-basis" / "__init__.py"
    modname = "plugins.claim_basis_test"
    if modname in sys.modules:
        del sys.modules[modname]
    spec = importlib.util.spec_from_file_location(modname, src)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


class _Ctx:
    def __init__(self):
        self.tools = {}

    def register_tool(self, name, toolset, schema, handler, emoji):
        self.tools[name] = handler


def test_evidence_claim_invalidate_cycle(monkeypatch, tmp_path):
    mod = _load_plugin(monkeypatch, tmp_path)
    ctx = _Ctx()
    mod.register(ctx)
    assert set(ctx.tools) == {"evidence_auto", "claim_record", "claim_check", "claim_invalidate"}

    # evidence_auto: provenance from live docker when present, else unverified
    ev = json.loads(ctx.tools["evidence_auto"]({"summary": "probe"}))
    assert ev["status"] in ("active", "unverified")
    assert ev["evidence_id"].startswith("ev-")
    eid = ev["evidence_id"]

    # claim requires basis
    assert "ОШИБКА" in ctx.tools["claim_record"]({"summary": "x"})
    cl = json.loads(ctx.tools["claim_record"]({"basis": [eid], "summary": "decision"}))
    assert cl["status"] == "confirmed"

    # invalidate marks the direct claim under_review
    inv = json.loads(ctx.tools["claim_invalidate"]({"evidence_id": eid}))
    assert cl["claim_id"] in inv["affected_claims"]
    check = json.loads(ctx.tools["claim_check"]({}))
    assert check["flagged"][0]["status"] == "under_review"


def test_claim_record_rejects_missing_evidence(monkeypatch, tmp_path):
    mod = _load_plugin(monkeypatch, tmp_path)
    ctx = _Ctx()
    mod.register(ctx)
    out = ctx.tools["claim_record"]({"basis": ["ev-nope"], "summary": "x"})
    assert "ОШИБКА" in out and "ev-nope" in out