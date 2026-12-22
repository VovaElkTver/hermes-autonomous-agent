#!/usr/bin/env python3
"""A/B tool-selection eval: HERMES_INT_DESC_MODE=hybrid|short.

Catalog is taken from the live server module (list_tools), so the only
difference between runs is the description block (review 17.12 point 3).
Metrics: tool-choice accuracy, fields-correct share, read_resource count.
"""
import asyncio
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))  # repo root: fleet registry
from hermes_cli.fleet_endpoints import FLEET_ENDPOINTS

MODE = os.getenv("HERMES_INT_DESC_MODE", "hybrid")
BASE = os.getenv("EVAL_BASE", FLEET_ENDPOINTS["llm_main"])
MODEL = os.getenv("EVAL_MODEL", "Inferact/Qwen3.8-27B-NVFP4")


def _key():
    k = os.getenv("EVAL_KEY") or os.getenv("OFFICE_AGENT_API_KEY")
    return k or "sk-missing"


def _catalog():
    import internals_server as srv
    tools = asyncio.run(srv.mcp.list_tools())
    out = [{"type": "function", "function": {
        "name": t.name, "description": t.description,
        "parameters": t.input_schema}} for t in tools]
    out.append({"type": "function", "function": {
        "name": "read_resource",
        "description": "Read a contract resource by URI.",
        "parameters": {"type": "object", "properties": {"uri": {"type": "string"}},
                       "required": ["uri"]}}})
    return srv.INSTRUCTIONS, out


def _chat(tools, instructions, intent):
    req = json.dumps({
        "model": MODEL, "temperature": 0,
        "messages": [{"role": "system", "content": instructions},
                     {"role": "user", "content": intent}],
        "tools": tools}).encode()
    r = urllib.request.urlopen(urllib.request.Request(
        BASE + "/chat/completions", req,
        {"Content-Type": "application/json",
         "Authorization": "***" + _key()}), timeout=90)
    return json.loads(r.read())


def main():
    instructions, tools = _catalog()
    scen = json.loads((HERE / "scenarios_selection.json").read_text())
    rows = []
    reads = 0
    for s in scen:
        try:
            resp = _chat(tools, instructions, s["intent"])
            msg = resp["choices"][0]["message"]
            calls = msg.get("tool_calls") or []
            name = calls[0]["function"]["name"] if calls else None
            args = json.loads(calls[0]["function"]["arguments"] or "{}") if calls else {}
            reads += sum(1 for c in calls
                         if c["function"]["name"] in ("read_resource", "list_resources"))
            fields_ok = all(args.get(f) not in (None, "", []) for f in s["fields"])
            usage = resp.get("usage") or {}
            rows.append({"id": s["id"], "expected": s["tool"], "got": name,
                         "choice_ok": name == s["tool"], "fields_ok": fields_ok,
                         "args_keys": sorted(args),
                         "tokens": usage.get("total_tokens"),
                         "tools": [c["function"]["name"] for c in calls]})
        except Exception as e:  # transport errors count as misses
            rows.append({"id": s["id"], "expected": s["tool"], "got": None,
                         "choice_ok": False, "fields_ok": False,
                         "error_type": type(e).__name__})
    choice = sum(1 for r in rows if r["choice_ok"])
    fields = sum(1 for r in rows if r["choice_ok"] and r["fields_ok"])
    ok_tok = [r["tokens"] for r in rows if r["choice_ok"] and r.get("tokens")]
    bad_tok = [r["tokens"] for r in rows if not r["choice_ok"] and r.get("tokens")]
    summary = {"mode": MODE, "n": len(rows), "choice_ok": choice,
               "fields_ok": fields, "read_resource_calls": reads,
               "mean_tokens_ok": round(sum(ok_tok) / len(ok_tok), 1) if ok_tok else None,
               "mean_tokens_bad": round(sum(bad_tok) / len(bad_tok), 1) if bad_tok else None,
               "tool_calls": sum(len(r.get("tools") or []) for r in rows)}
    out = HERE / f"results-selection-{MODE}-{time.strftime('%Y%m%dT%H%M%SZ')}.jsonl"
    with out.open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        fh.write(json.dumps(summary, ensure_ascii=False) + "\n")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()