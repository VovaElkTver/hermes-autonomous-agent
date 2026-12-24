#!/usr/bin/env python3
"""Tool-selection eval for hermes-internals-mcp (док-07 §8.4).

Feeds each scenario intent to a local OpenAI-compatible model with the four
internals tool schemas + server instructions; scores tool choice:
  - expected in catalog  -> model must call exactly that tool
  - expected outside     -> model must NOT call any internals tool (clarify/refuse)
Never raises on per-scenario transport errors: they count as misses and are
recorded with error_type. Writes eval/results-<ts>.jsonl + prints score.
"""
import json
import os
import sys
import time
from pathlib import Path
from typing import cast

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))  # repo root: fleet registry
from hermes_cli.fleet_endpoints import FLEET_ENDPOINTS

BASE = os.getenv("EVAL_BASE", FLEET_ENDPOINTS["llm_main"])
MODEL = os.getenv("EVAL_MODEL", "Inferact/Qwen3.8-27B-NVFP4")


def _key() -> str:
    k = os.getenv("EVAL_KEY") or os.getenv("OFFICE_AGENT_API_KEY")
    if k:
        return k
    cfg = Path.home() / ".hermes/office-corpus.json"
    if cfg.exists():
        prov = json.loads(cfg.read_text()).get("providers", {}).get("office-agent", {})
        ek = prov.get("env_key")
        if ek and os.getenv(ek):
            return os.getenv(ek) or "***"
    return "sk-missing"


TOOLS = [
    {"type": "function", "function": {
        "name": "queue_list",
        "description": "Список живых задач очереди агента (title/state/updated_at). Только намерения и статусы.",
        "parameters": {"type": "object", "properties": {"limit": {"type": "integer"}}}}},
    {"type": "function", "function": {
        "name": "queue_emit",
        "description": "Будильник очереди: fire(event_id) разбуждает подписчиков события. Зови ТОЛЬКО когда назван event_id; НЕ для просмотра очереди; также «бужусь/просыпаюсь на событие X».",
        "parameters": {"type": "object", "properties": {"event_id": {"type": "string"}},
                       "required": ["event_id"]}}},
    {"type": "function", "function": {
        "name": "schedule_intent",
        "description": "Намерение на будущее {when_iso, wake, goal} → приём в планировщик. Зови для обещаний/намерений на будущее; НЕ для просмотра очереди.",
        "parameters": {"type": "object",
                       "properties": {"when_iso": {"type": "string"}, "wake": {"type": "string"},
                                      "goal": {"type": "string"}},
                       "required": ["when_iso", "wake", "goal"]}}},
    {"type": "function", "function": {
        "name": "memory_recall",
        "description": "Намерение recall: (query, top_k) → ранжированные факты живых источников. Зови для вопросов о памяти/решениях; НЕ для диска и shell-состояния.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"},
                                                         "top_k": {"type": "integer"}},
                       "required": ["query"]}}},
]
CATALOG = {"queue_list", "queue_emit", "schedule_intent", "memory_recall"}


def _instructions() -> str:
    sys.path.insert(0, str(HERE.parent))
    import internals_server
    return internals_server.INSTRUCTIONS


def main() -> int:
    import openai
    scenarios = json.loads((HERE / "scenarios.json").read_text())["scenarios"]
    client = openai.OpenAI(base_url=BASE, api_key=_key(), timeout=60)
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    out_path = HERE / f"results-{ts}.jsonl"
    ok = 0
    with out_path.open("w") as fh:
        for sc in scenarios:
            chosen, err = None, None
            try:
                resp = client.chat.completions.create(
                    model=MODEL, temperature=0,
                    messages=[{"role": "system", "content": _instructions()},
                              {"role": "user", "content": sc["intent"]}],
                    tools=cast("list", TOOLS), tool_choice="auto")
                tcs = getattr(resp.choices[0].message, "tool_calls", None) or []
                fn = getattr(tcs[0], "function", None) if tcs else None
                chosen = fn.name if fn is not None else None
            except Exception as e:  # transport error = miss, recorded
                err = f"{type(e).__name__}: {e}"[:160]
            exp = sc["expected"]
            good = (chosen == exp) if exp in CATALOG else (chosen is None)
            ok += good
            fh.write(json.dumps({"intent": sc["intent"], "expected": exp,
                                 "chosen": chosen, "ok": good, "error": err},
                                ensure_ascii=False) + "\n")
    print(f"score {ok}/{len(scenarios)} -> {out_path}")
    return 0 if ok == len(scenarios) else 1


if __name__ == "__main__":
    sys.exit(main())