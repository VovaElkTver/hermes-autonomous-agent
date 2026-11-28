"""EGM bridge — prompt compiler + artifact verifier for Goldfish reviews.

Protocol corpus (personas, standards, stage table) is NEVER copied here: it is
read at run time from the pinned clone (egm_root, default
~/projects/elephant-goldfish-model). Children spawn through the normal
delegate_task tool — this plugin adds no delegation privileges and never
spawns by itself; it only emits ready-to-run task payloads and later verifies
their artifacts (artifact-first: missing report is never a passing review).

Verified pitfall encoded here (28.11): parallel children writing into ONE
shared outdir hit the write-permission session lock; every report path is
therefore persona-scoped (<outdir>/<persona>/report.md) and the orchestrator
`mv`s to canonical flat names after egm_check passes.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

TOOLSET = "egm"

_PERSONA_RE = re.compile(r"^name:\s*([A-Za-z0-9_-]+)\s*$", re.MULTILINE)
_COUNT_RES = {
    "Blocker": re.compile(r"[Bb]lockers?\D{0,12}(\d+)"),
    "Major": re.compile(r"[Mm]ajors?\D{0,12}(\d+)"),
    "Nit": re.compile(r"[Nn]its?\D{0,12}(\d+)"),
}


def _root(args: dict) -> Path:
    raw = str(args.get("egm_root") or os.environ.get("HERMES_EGM_ROOT")
              or "~/projects/elephant-goldfish-model")
    root = Path(raw).expanduser()
    if not (root / "agents").is_dir():
        raise FileNotFoundError(
            f"EGM clone not found at {root} (pin it: git clone "
            "https://github.com/google/elephant-goldfish-model)")
    return root


def _root_sha(root: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=10,
                              check=False).stdout.strip()
    except Exception:
        return "unpinned"


def _personas(root: Path) -> dict[str, str]:
    out = {}
    for p in sorted((root / "agents").glob("*.md")):
        try:
            m = _PERSONA_RE.search(p.read_text(encoding="utf-8")[:800])
        except OSError:
            continue
        if m:
            out[m.group(1)] = str(p)
    return out


def _standards(root: Path) -> dict[str, str]:
    d = root / "resources" / "document_standards"
    return {p.stem: str(p) for p in sorted(d.glob("*.md"))} if d.is_dir() else {}


# ── tool handlers ─────────────────────────────────────────────────────────────

def handle_personas(args: dict, **_kw) -> str:
    root = _root(args)
    return json.dumps({"egm_root": str(root), "sha": _root_sha(root),
                       "personas": sorted(_personas(root)),
                       "standards": sorted(_standards(root))}, ensure_ascii=False)


def _report_key(report_path: str) -> str:
    """Persona key = last directory component, host-agnostic.

    Windows children receive backslash report paths; PurePath().parts resolves
    by the HOST os, so on linux nodes a win path stays one opaque component and
    the bug hides. Split on BOTH separators explicitly (win bug 29.11)."""
    return re.split(r"[/\\]+", report_path.rstrip("/\\"))[-2]


def handle_prepare(args: dict, **_kw) -> str:
    root = _root(args)
    target = str(Path(str(args.get("target") or "")).expanduser())
    if not target or not Path(target).is_file():
        return json.dumps({"error": f"target file missing: {target!r}"})
    repo = str(Path(str(args.get("repo") or os.getcwd())).expanduser())
    outdir = str(Path(str(args.get("outdir") or
                         f"~/.hermes/cache/scratch/egm-{os.getpid()}")).expanduser())
    personas = _personas(root)
    wanted = [str(w).removeprefix("egm-") if str(w).startswith("egm-") else str(w)
              for w in (args.get("reviewers") or ["egm-design"])]
    wanted = [w if w in personas else f"egm-{w}" for w in wanted]
    std = str(args.get("standard") or "none")
    std_path = _standards(root).get(std, "none — apply the persona's own criteria"
                                    if std == "none" else f"MISSING:{std}")
    unknown = [w for w in wanted if w not in personas]
    if unknown:
        return json.dumps({"error": f"unknown reviewers {unknown}",
                           "available": sorted(personas)})
    language = str(args.get("language") or "язык целевого документа")
    tasks = []
    for name in wanted:
        short = name.removeprefix("egm-")
        # Native join end-to-end: f-string "/" here produced mixed-separator paths
        # that broke both egm_check keys and win test assertions (win bug 29.11).
        report = str(Path(outdir) / short / "report.md")
        goal = (f"Goldfish REVIEW as persona '{name}' of target document. "
                f"Write the complete report, then reply with: report path, "
                f"counts (Blocker/Major/Nit), one line per Blocker/Major.")
        ctx = (
            "First read the persona file and adopt it fully (fresh reviewer, "
            f"no conversation history): {personas[name]}\n"
            f"Mode: REVIEW. Target (read-only!): {target}\n"
            f"Standard: {std if std_path != 'none' else 'none'}"
            + (f" (read it: {std_path})" if str(std_path).endswith(".md") else "") + "\n"
            f"GoldfishContext: code claims must be resolved against the live repo "
            f"working dir {repo}; cite file:line for every Blocker/Major.\n"
            f"Write your complete report to EXACTLY {report} (create the directory; "
            "it is your ONLY allowed write — persona is strictly read-only toward "
            "target/repo). Report language: " + language + ".\n"
            "End the report with a '## Counts' line: Blockers: N, Majors: N, Nits: N")
        tasks.append({"goal": goal, "context": ctx, "_report": report})
    return json.dumps({
        "egm_root": str(root), "sha": _root_sha(root), "outdir": outdir,
        "delegate_tasks": [{k: v for k, v in t.items() if k != "_report"} for t in tasks],
        "expected_reports": {_report_key(t["_report"]): t["_report"] for t in tasks},
        "orchestrator_notes": [
            "Spawn ALL tasks in ONE delegate_task call (parallel children).",
            "Children need explicit user permission for subagents on this fork — "
            "ask once, briefly, then dispatch.",
            "After all children return: run egm_check(outdir, reviewers) BEFORE "
            "reading/consolidating; missing or empty report => 'Failed Reviewers', "
            "never a pass.",
            "On write-lock rejection into shared dirs: keep persona subdir, "
            "consolidate by reading subdir files; mv to canonical names only when "
            "the lease holder is gone.",
        ]}, ensure_ascii=False)


def handle_check(args: dict, **_kw) -> str:
    outdir = str(Path(str(args.get("outdir") or "")).expanduser())
    reviewers = [str(r).removeprefix("egm-") for r in (args.get("reviewers") or [])]
    if not outdir or not reviewers:
        return json.dumps({"error": "outdir and reviewers required"})
    matrix, failed = {}, []
    for name in reviewers:
        report = Path(outdir) / name / "report.md"
        flat = Path(outdir) / f"critic_{name}.md"
        found = report if report.is_file() else (flat if flat.is_file() else None)
        if found is None:
            failed.append(f"{name}: not run (no report at {report})")
            matrix[name] = None
            continue
        if found.stat().st_size == 0:
            failed.append(f"{name}: empty report at {found}")
            matrix[name] = {"path": str(found), "bytes": 0}
            continue
        text = found.read_text(encoding="utf-8", errors="replace")
        counts = {k: (int(m.group(1)) if (m := rx.search(text)) else None)
                  for k, rx in _COUNT_RES.items()}
        if not text.lstrip().startswith("#"):
            failed.append(f"{name}: report has no heading — likely truncated")
        matrix[name] = {"path": str(found), "bytes": found.stat().st_size, **counts}
    return json.dumps({"outdir": outdir, "matrix": matrix,
                       "failed_reviewers": failed,
                       "ok": not failed and all(v for v in matrix.values())},
                      ensure_ascii=False)


TOOLS = [
    ("egm_personas", {
        "name": "egm_personas",
        "description": "List EGM reviewer personas and document standards available in the pinned clone (with its git sha).",
        "parameters": {"type": "object", "properties": {
            "egm_root": {"type": "string", "description": "Override clone path (default ~/projects/elephant-goldfish-model)."}}},
    }, handle_personas, "🐟"),
    ("egm_prepare", {
        "name": "egm_prepare",
        "description": "Compile ready-to-run delegate_task entries for a Goldfish review of a document: persona/standard paths read from the pinned clone at run time, persona-scoped report paths (lease-safe). Does NOT spawn children — you call delegate_task with the returned payload.",
        "parameters": {"type": "object", "properties": {
            "target": {"type": "string", "description": "Absolute path of the document under review."},
            "repo": {"type": "string", "description": "Live repo working dir reviewers must resolve code claims against."},
            "outdir": {"type": "string", "description": "Artifacts dir; reports land at <outdir>/<persona>/report.md."},
            "reviewers": {"type": "array", "items": {"type": "string"}, "description": "Persona names from egm_personas (default: design-critic)."},
            "standard": {"type": "string", "description": "document_standards stem or 'none'."},
            "language": {"type": "string", "description": "Report language (default: language of the document)."}},
            "required": ["target"]},
    }, handle_prepare, "🐟"),
    ("egm_check", {
        "name": "egm_check",
        "description": "Verify Goldfish artifacts by read-back: every expected report must exist, be non-empty, headed, and carry Blocker/Major/Nit counts. Missing report => Failed Reviewer, never a pass.",
        "parameters": {"type": "object", "properties": {
            "outdir": {"type": "string"},
            "reviewers": {"type": "array", "items": {"type": "string"}}},
            "required": ["outdir", "reviewers"]},
    }, handle_check, "🐟"),
]


def register(ctx) -> None:
    for name, schema, handler, emoji in TOOLS:
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema,
                          handler=handler, emoji=emoji)
