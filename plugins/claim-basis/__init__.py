"""claim-basis — граф обоснований: evidence → claim → invalidation.

Механика:
  1. evidence_auto — фиксирует замер как артефакт с AUTO-provenance из живой
     системы (docker inspect); возвращает evidence_id.
  2. claim_record — фиксирует решение со ссылкой на evidence_id.
  3. claim_check — сверяет активные claims с текущим состоянием среды; помечает
     stale/under_review при расхождении.
  4. claim_invalidate — при опровержении evidence помечает прямые claims
     under_review (граф двухслойный: claim→evidence; каскада потомков нет —
     claims не цитируют claims) и возвращает список затронутых claims.

Хранилище: JSON-файл в HERMES_HOME/state/claim-basis/ (append-only, без БД).
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

TOOLSET = "claim_basis"
_write_lock = threading.Lock()
_CTX: Any = None


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or "~/.hermes").expanduser()


def _store_dir() -> Path:
    d = _hermes_home() / "state" / "claim-basis"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load() -> dict:
    p = _store_dir() / "graph.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"evidence": {}, "claims": {}}


def _save(graph: dict) -> None:
    p = _store_dir() / "graph.json"
    with _write_lock:
        # Atomic write (omp-review-v2 claim-basis Q2a): a crash mid-write must
        # not leave a truncated graph.json that bricks all four tools on every
        # _load. tmp+os.replace is atomic on POSIX. NOTE (Q2c): the fork's
        # plugin-state convention is plugin_db (WAL sqlite); the JSON store is
        # an accepted deviation for v0.1 — migration is backlog.
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)


def _ts() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _uid() -> str:
    return uuid.uuid4().hex[:8]


# ── tools ────────────────────────────────────────────────────────────────────

def handle_claim_record(args: dict, **_kw) -> str:
    """Record a decision/claim linked to evidence."""
    basis = args.get("basis", [])
    if not basis:
        return "ОШИБКА: claim требует basis — список evidence_id. Без basis решение не фиксируется."
    graph = _load()
    missing = [b for b in basis if b not in graph["evidence"]]
    if missing:
        return f"ОШИБКА: evidence_id не найдены: {missing}"
    # basis-status guard (omp-review claim-basis Q2d): a claim on non-active
    # basis must not report `confirmed` — that is the tool's whole point.
    stale = [b for b in basis if graph["evidence"][b]["status"] != "active"]
    cid = f"cl-{_uid()}"
    status = "under_review" if stale else "confirmed"
    graph["claims"][cid] = {
        "ts": _ts(),
        "status": status,
        "basis": basis,
        "summary": args.get("summary", ""),
    }
    _save(graph)
    out = {"claim_id": cid, "status": status, "basis": basis}
    if stale:
        out["reason"] = f"basis не active: {stale} — claim записан как under_review"
    return json.dumps(out)


def handle_claim_check(_args: dict, **_kw) -> str:
    """Check active claims against current state; mark stale/under_review.

    Also re-reports claims already under_review (fork review 14.12: the old
    version skipped them, so claim_check answered 'все актуальны' right after
    claim_invalidate — the flag it exists to surface was invisible)."""
    graph = _load()
    results = []
    for cid, cl in graph["claims"].items():
        if cl["status"] == "confirmed":
            for eid in cl["basis"]:
                ev = graph["evidence"].get(eid)
                if ev is None or ev["status"] != "active":
                    cl["status"] = "under_review"
                    results.append({"claim_id": cid, "status": "under_review",
                                    "reason": f"basis {eid} не active"})
                    break
        elif cl["status"] == "under_review":
            results.append({"claim_id": cid, "status": "under_review",
                            "reason": "previously flagged"})
    _save(graph)
    if not results:
        return "Все claims актуальны — расхождений нет."
    return json.dumps({"flagged": results})


def handle_claim_invalidate(args: dict, **_kw) -> str:
    """Invalidate evidence and mark its direct claims under_review.

    Honest scope (owner-fork review 14.12): the graph is two-layer
    (claim → evidence ids only; claims never cite claims), so there is no
    descendant cascade to walk — the original recursive loop compared basis
    entries (ev-*) against affected claim ids (cl-*) and could never fire.
    Kept as direct marking; a claim→claim layer would need a schema change.
    """
    eid = args.get("evidence_id", "")
    graph = _load()
    if eid not in graph["evidence"]:
        return f"ОШИБКА: evidence {eid} не найден."
    graph["evidence"][eid]["status"] = "invalidated"
    affected = []
    for cid, cl in graph["claims"].items():
        if eid in cl["basis"]:
            cl["status"] = "under_review"
            affected.append(cid)
    _save(graph)
    return json.dumps({"invalidated_evidence": eid, "affected_claims": affected})


def handle_evidence_auto(args: dict, **_kw) -> str:
    """Record evidence with AUTO-captured provenance from the live system.

    Two capture modes (both recorded at call time, so the agent cannot
    mis-remember the result):
      * ``container`` — docker inspect (image/mounts), for inference containers;
      * ``command`` — a shell command (e.g. ``curl -s :8102/health``, ``test -e``,
        ``systemctl is-active``, ``git rev-parse``): its rc and output tail are
        stored as provenance; rc==0 → status active, else unverified.
    With neither, the entry is recorded unverified (provenance=absent).
    """
    import subprocess
    container = str(args.get("container") or "").strip()
    command = str(args.get("command") or "").strip()
    summary = args.get("summary", "")
    params = args.get("params", {})

    provenance: dict = {"source": "absent"}
    if container:
        provenance["container"] = container
        try:
            out = subprocess.check_output(
                ["docker", "inspect", container,
                 "--format", "Image={{.Config.Image}} Mounts={{range .Mounts}}{{.Source}};{{end}}"],
                stderr=subprocess.DEVNULL, timeout=10
            ).decode().strip()
            provenance["source"] = "auto-captured"
            for line in out.split("\n"):
                if line.startswith("Image="):
                    provenance["image"] = line.split("=", 1)[1]
                elif line.startswith("Mounts="):
                    # Q2e: host mount paths, NOT a model name — honest key, split
                    # on the explicit delimiter (the old format concatenated
                    # sources without separator and mislabelled them "model").
                    provenance["mounts"] = [m for m in line.split("=", 1)[1].split(";") if m]
        except Exception:
            provenance["source"] = "absent"
    elif command:
        provenance["command"] = command
        try:
            r = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=15)
            provenance["exit_code"] = r.returncode
            provenance["stdout_tail"] = (r.stdout or "")[-400:]
            provenance["stderr_tail"] = (r.stderr or "")[-200:]
            provenance["source"] = "auto-captured" if r.returncode == 0 else "command-failed"
        except Exception as exc:
            provenance["error"] = str(exc)[:200]
            provenance["source"] = "command-failed"

    graph = _load()
    eid = f"ev-{_uid()}"
    graph["evidence"][eid] = {
        "ts": _ts(),
        "status": "active" if provenance["source"] == "auto-captured" else "unverified",
        "provenance": provenance,
        "params": params,
        "summary": summary,
    }
    _save(graph)
    return json.dumps({"evidence_id": eid, "provenance": provenance,
                       "status": graph["evidence"][eid]["status"]})


TOOLS = [
    ("evidence_auto", {
        "type": "object",
        "description": (
            "Record evidence (доказательство/замер) for the claim-basis graph and return an evidence_id. "
            "AUTO-captures provenance: pass `container` (docker inspect: image/mounts) or `command` "
            "(shell read-back: curl -s :8102/health, test -e FILE, systemctl is-active UNIT, git rev-parse) "
            "— the command's exit code and output tail are stored; rc==0 → status active, else unverified. "
            "Use before claim_record to back a decision with evidence; without container/command the "
            "entry is recorded unverified."
        ),
        "properties": {
            "container": {"type": "string", "description": "Optional docker container name to inspect for provenance."},
            "command": {"type": "string", "description": "Optional shell command whose exit code/output are captured as provenance (e.g. 'curl -s http://127.0.0.1:8102/health')."},
            "summary": {"type": "string", "description": "What was measured/checked (что проверено)."},
            "params": {"type": "object", "description": "Optional facts: tok/s, ttft, ports, paths, counts."},
        },
    }, handle_evidence_auto, "📸"),
    ("claim_record", {
        "type": "object",
        "description": (
            "Record a claim — a decision or утверждение — linked to evidence_id(s) in the claim-basis "
            "evidence graph; returns claim_id and status (confirmed if all basis evidence is active, "
            "else under_review). Use after evidence_auto; summary must state what was decided/claimed."
        ),
        "properties": {
            "basis": {
                "type": "array",
                "items": {"type": "string"},
                "description": "List of evidence IDs this claim is based on (from evidence_auto).",
            },
            "summary": {"type": "string", "description": "What was decided/claimed (утверждение/решение)."},
        },
        "required": ["basis", "summary"],
    }, handle_claim_record, "📌"),
    ("claim_check", {
        "type": "object",
        "description": (
            "Verify the claim-basis graph: check all confirmed claims against their evidence status "
            "(проверка утверждений/claims), mark stale ones under_review and report already flagged "
            "claims. Use as a read-back before a final report or when facts may have changed."
        ),
        "properties": {},
    }, handle_claim_check, "🔍"),
    ("claim_invalidate", {
        "type": "object",
        "description": (
            "Invalidate an evidence_id (опровергнуть доказательство): marks it invalidated and moves all "
            "claims based on it to under_review; returns the affected claim ids."
        ),
        "properties": {
            "evidence_id": {"type": "string", "description": "Evidence ID that was overturned."},
        },
        "required": ["evidence_id"],
    }, handle_claim_invalidate, "⛔"),
]


def register(ctx) -> None:
    global _CTX
    _CTX = ctx
    for name, schema, handler, emoji in TOOLS:
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema,
                          handler=handler, emoji=emoji)
    log.info("claim-basis: registered %d tools, store=%s", len(TOOLS), _store_dir())