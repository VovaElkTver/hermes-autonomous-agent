#!/usr/bin/env python3
"""Cross-referenced provenance for agent-written files.

No single mechanism is enough: the mark must live in the file itself AND in a
central registry that points back, so a later session/agent can reconstruct
who changed what and why — even for uncommitted home scripts.

Mechanisms (all keyed by one ref id):
  1. In-file header (last touch):
       .py/.sh:  # provenance: ref=... agent=... session=... gen=... date=... why="..."
       .md:      <!-- provenance: ref=... ... -->   (HTML comment: invisible when rendered)
  2. Append-only registry ``$HERMES_HOME/provenance.jsonl`` — one JSON object
     per change, with prev_ref chaining the history of a file.
  3. Git trailer on commits: ``Agent: <identity.id>`` + ``Provenance: <ref>``.

Defaults resolve from the instance itself, never from a hardcoded home:
  agent   --agent > $HERMES_AGENT_ID > identity.id in $HERMES_HOME/config.yaml
  gen     --gen > $HERMES_GENERATION > identity.generation in config.yaml
  session --session > $HERMES_SESSION_ID > "unknown"
  registry $HERMES_PROVENANCE_REGISTRY > $HERMES_HOME/provenance.jsonl
  ($HERMES_HOME via hermes_constants.get_hermes_home(), env fallback.)

Usage:
    provenance_stamp.py <file> --why "short reason" [--agent] [--session] [--gen]
    provenance_stamp.py <file> --why "..." --no-registry   # header only
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

PY_RE = re.compile(r"^# provenance:.*$", re.MULTILINE)
MD_RE = re.compile(r"^<!-- provenance:.* -->$", re.MULTILINE)
REF_RE = re.compile(r"ref=(\S+)")


def resolve_hermes_home() -> Path:
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from hermes_constants import get_hermes_home

        return get_hermes_home()
    except Exception:
        raw = os.environ.get("HERMES_HOME", "").strip()
        return Path(raw).expanduser() if raw else Path.home() / ".hermes"


def _identity_from_config(home: Path) -> tuple[str | None, int | None]:
    """Read identity.id / identity.generation from config.yaml (no yaml dep)."""
    cfg = home / "config.yaml"
    try:
        lines = cfg.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None, None
    in_identity = False
    agent_id: str | None = None
    gen: int | None = None
    for line in lines:
        if re.match(r"^identity:\s*$", line):
            in_identity = True
            continue
        if in_identity:
            if line and not line[0].isspace():
                break
            m = re.match(r"^\s+id:\s*(\S+)\s*$", line)
            if m:
                agent_id = m.group(1)
            m = re.match(r"^\s+generation:\s*(\d+)\s*$", line)
            if m:
                gen = int(m.group(1))
    return agent_id, gen


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="minutes")


def _make_ref(path: Path, agent: str, date: str, why: str) -> str:
    digest = hashlib.sha256(f"{path}|{date}|{why}".encode()).hexdigest()[:6]
    return f"prov-{date[:10]}T{date[11:16].replace(':', '')}-{agent}-{digest}"


def _fields(ref: str, agent: str, session: str, gen: int, date: str, why: str) -> str:
    return (f"ref={ref} agent={agent} session={session} gen={gen} "
            f"date={date} why=\"{why.replace(chr(34), chr(39))}\"")


def _stamp_py_sh(path: Path, fields: str) -> str | None:
    text = path.read_text(encoding="utf-8")
    prev = None
    m = PY_RE.search(text)
    if m:
        prev = (REF_RE.search(m.group(0)) or [None, None])[1]
        text = PY_RE.sub(f"# provenance: {fields}", text, count=1)
    else:
        lines = text.splitlines(keepends=True)
        idx = 1 if lines and lines[0].startswith("#!") else 0
        lines.insert(idx, f"# provenance: {fields}\n")
        text = "".join(lines)
    path.write_text(text, encoding="utf-8")
    return prev


def _stamp_md(path: Path, fields: str) -> str | None:
    text = path.read_text(encoding="utf-8")
    prev = None
    m = MD_RE.search(text)
    if m:
        prev = (REF_RE.search(m.group(0)) or [None, None])[1]
        text = MD_RE.sub(f"<!-- provenance: {fields} -->", text, count=1)
    else:
        lines = text.splitlines(keepends=True)
        idx = 0
        if lines and lines[0].strip() == "---":
            for i in range(1, len(lines)):
                if lines[i].strip() == "---":
                    idx = i + 1
                    break
        lines.insert(idx, f"<!-- provenance: {fields} -->\n")
        text = "".join(lines)
    path.write_text(text, encoding="utf-8")
    return prev


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("file", type=Path)
    ap.add_argument("--why", required=True)
    ap.add_argument("--agent", default=None)
    ap.add_argument("--session", default=None)
    ap.add_argument("--gen", type=int, default=None)
    ap.add_argument("--no-registry", action="store_true")
    args = ap.parse_args(argv)
    if args.file.suffix not in (".py", ".sh", ".md"):
        print(f"refusing: only .py/.sh/.md supported ({args.file})", file=sys.stderr)
        return 2
    if not args.file.exists():
        print(f"refusing: no such file ({args.file})", file=sys.stderr)
        return 2

    home = resolve_hermes_home()
    cfg_id, cfg_gen = _identity_from_config(home)
    agent = args.agent or os.environ.get("HERMES_AGENT_ID") or cfg_id or "unknown"
    session = args.session or os.environ.get("HERMES_SESSION_ID", "unknown")
    gen = args.gen if args.gen is not None else (
        int(os.environ["HERMES_GENERATION"]) if os.environ.get("HERMES_GENERATION") else (cfg_gen or 0))

    date = _now()
    ref = _make_ref(args.file, agent, date, args.why)
    fields = _fields(ref, agent, session, gen, date, args.why)
    prev = _stamp_md(args.file, fields) if args.file.suffix == ".md" else _stamp_py_sh(args.file, fields)

    if not args.no_registry:
        reg = Path(os.environ.get("HERMES_PROVENANCE_REGISTRY", str(home / "provenance.jsonl")))
        entry = {"ref": ref, "prev_ref": prev, "file": str(args.file),
                 "agent": agent, "session": session, "gen": gen,
                 "date": date, "why": args.why}
        with reg.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        print(f"stamped {args.file} ref={ref} prev={prev}")
    else:
        print(f"stamped {args.file} ref={ref} (no registry)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
