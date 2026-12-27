"""Agent-facing subcommand handlers: memory, acp, tools, insights, monitoring, skills (+trust).

Split out of ``hermes_cli/main.py``. Names that still live in main (``PROJECT_ROOT``, ...)
are imported lazily inside the functions that use them (avoids an import cycle).
"""

import logging
import sys

from pm import install_hint

_logger = logging.getLogger(__name__)


def _cmd_memory_off():
    from hermes_cli.config import load_config, save_config
    config = load_config()
    if not isinstance(config.get("memory"), dict):
        config["memory"] = {}
    config["memory"]["provider"] = ""
    save_config(config)
    print("\n  ✓ Memory provider: built-in only")
    print("  Saved to config.yaml\n")


def _cmd_memory_reset(args):
    from hermes_constants import get_hermes_home, display_hermes_home
    mem_dir = get_hermes_home() / "memories"
    target = getattr(args, "target", "all")
    files_to_reset = []
    if target in {"all", "memory"}:
        files_to_reset.append(("MEMORY.md", "agent notes"))
    if target in {"all", "user"}:
        files_to_reset.append(("USER.md", "user profile"))

    existing = [(f, desc) for f, desc in files_to_reset if (mem_dir / f).exists()]
    if not existing:
        print(f"\n  Nothing to reset — no memory files found in {display_hermes_home()}/memories/\n")
        return

    print("\n  This will permanently erase the following memory files:")
    for f, desc in existing:
        size = (mem_dir / f).stat().st_size
        print(f"    ◆ {f} ({desc}) — {size:,} bytes")

    if not getattr(args, "yes", False):
        try:
            answer = input("\n  Type 'yes' to confirm: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n  Cancelled.\n")
            return
        if answer != "yes":
            print("  Cancelled.\n")
            return

    for f, desc in existing:
        (mem_dir / f).unlink()
        print(f"  ✓ Deleted {f} ({desc})")

    print("\n  Memory reset complete. New sessions will start with a blank slate.")
    print(f"  Files were in: {display_hermes_home()}/memories/\n")


# ── 8c 2b: root-signed trust channel ─────────────────────────────────────────
# The human terminal only displays and decides; the root process (signer tool)
# reads the store (O_NOFOLLOW + owner/type checks) and signs per-entry confirmations;
# this unprivileged process writes only what the signer signed — keyed by entry index
# and body hash, with a file-hash TOCTOU guard, all-or-nothing under the store lock.
# Fixed argv: env variables and config never redirect the signer command (П5).

_SIGNER_VENV_PY = "/usr/lib/hermes/venv/bin/python"
_SIGNER_TOOL = "/usr/lib/hermes/memory-sign-tool.py"


def _run_signer(action: str, target: str, match: str | None, *, batch: bool = False,
                dry_run: bool = False,
                allow_noninteractive: bool = False) -> tuple[bool, str, str]:
    """Signer argv comes from the selected trust-anchor provider (8d phase 2) —
    fixed paths, env/config never redirect them; the password prompt goes to the
    human's tty, machine lines come back on stdout. ``sudo -k`` before and after
    ONLY for the system channel: no cached credentials leak across commands.
    Returns (ok, stdout, refusal_reason)."""
    import subprocess
    from agent.agency_client import AgencyNotConfigured
    from agent.memory_anchor import select_provider
    try:
        provider = select_provider()
        argv = provider.signing_invocation(action, target, match, batch=batch,
                                           dry_run=dry_run,
                                           allow_noninteractive=allow_noninteractive)
    except AgencyNotConfigured:
        return False, "", "agency layer not configured — nothing to sign"
    if argv is None:
        if getattr(provider, "untrusted", False):
            return False, "", ("system anchor slot claimed but UNTRUSTED (wrong owner/mode "
                               "or unreadable) — refusing; restore or remove "
                               "/etc/hermes/memory-trust.pub as admin (see docs/trust.md)")
        if provider.anchor_level() == "system":
            return False, "", ("root signer not installed — follow docs/INSTALL-memory-trust.md"
                               f" (expected {_SIGNER_VENV_PY} + {_SIGNER_TOOL})")
        return False, "", ("signer tool missing — reinstall hermes (see docs/INSTALL-memory-trust.md)")
    system = provider.anchor_level() == "system"
    if system:
        subprocess.run(["sudo", "-k"], capture_output=True, timeout=30, check=False)
    proc = None
    try:
        proc = subprocess.run(argv, stdout=subprocess.PIPE, text=True,
                              encoding="utf-8", errors="replace", timeout=600, check=False)
    except subprocess.TimeoutExpired:
        proc = None
    finally:
        if system:
            subprocess.run(["sudo", "-k"], capture_output=True, timeout=30, check=False)
    if proc is None:
        return False, "", "signer timed out — nothing was written"
    if proc.returncode != 0:
        return False, "", f"signer failed (exit {proc.returncode}) — nothing was written"
    return True, proc.stdout, ""


def _apply_signed_promotions(target: str, signed: list[tuple[int, str, str]],
                             filesha: str) -> str:
    """All-or-nothing relabel under the store lock: refuse when the file hash differs
    from what the signer saw (TOCTOU) or any entry/body hash moved. Hash
    comparisons go through ``hmac.compare_digest`` (8e finding 3). Returns "" on
    success, else the refusal reason."""
    import hashlib
    import hmac
    from agent.memory_provenance import signed_label, split_entry
    from tools.memory_tool_store import MemoryStore
    path = MemoryStore._path_for(target)
    with MemoryStore._file_lock(path):
        raw, read_ok = MemoryStore._read_raw_checked(path)
        if not read_ok:
            return "memory file unreadable"
        if not hmac.compare_digest(
                hashlib.sha256(raw.encode("utf-8")).hexdigest().encode("ascii"),
                filesha.encode("ascii")):
            return "store changed while signing — re-run promote"
        entries = MemoryStore._parse_entries(raw)
        updates: dict[int, str] = {}
        for idx, body_hash, sig in signed:
            if not 0 <= idx < len(entries):
                return f"entry #{idx} vanished while signing — re-run promote"
            _, _, body = split_entry(entries[idx])
            if not hmac.compare_digest(
                    hashlib.sha256(body.encode("utf-8")).hexdigest().encode("ascii"),
                    body_hash.encode("ascii")):
                return f"entry #{idx} changed while signing — re-run promote"
            try:
                label = signed_label(sig)
            except ValueError:
                return "signer produced an invalid signature — nothing written"
            updates[idx] = label + "\n" + body
        for idx, text in updates.items():
            entries[idx] = text
        MemoryStore._write_file(path, entries)
    return ""


def _audit_home_promotions(target: str, signed: list[tuple[int, str, str]]) -> None:
    """8e finding 5: one JSON line per promoted entry appended to
    ``$HERMES_HOME/trust/audit.log`` — ts, persona, origin, entry hash, anchor
    level, call source. Called BEFORE the store write so an unwritable audit
    log refuses the promotion (fail-closed store semantics)."""
    import json
    from datetime import UTC, datetime
    from pathlib import Path
    from agent.memory_provenance import current_persona_id
    from hermes_constants import get_hermes_home
    path = Path(get_hermes_home()) / "trust" / "audit.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).isoformat()
    persona = current_persona_id()
    source = list(sys.argv)
    with path.open("a", encoding="utf-8") as fh:
        for idx, body_hash, _sig in signed:
            fh.write(json.dumps({
                "ts": ts, "persona": persona, "origin": "user_explicit",
                "anchor": "home", "target": target, "entry_index": idx,
                "sha256": body_hash, "source": source,
            }, ensure_ascii=False, sort_keys=True) + "\n")


def _trust_promote_via_signer(target: str, match: str | None, *, batch: bool = False,
                              dry_run: bool = False,
                              allow_noninteractive: bool = False) -> tuple[bool, str]:
    """``hermes memory trust promote``: per-entry signed promotion (П4). ``--batch``
    selects every unlabeled entry (each still one confirmation, unless
    ``allow_noninteractive``); ``--dry-run`` previews candidates and writes
    nothing. Home-anchor promotions audit to ``trust/audit.log`` BEFORE the
    store write — an unwritable audit log refuses the promotion (8e finding 5)."""
    ok, out, reason = _run_signer("promote", target, match, batch=batch,
                                  dry_run=dry_run,
                                  allow_noninteractive=allow_noninteractive)
    if not ok:
        return False, reason
    try:
        signed: list[tuple[int, str, str]] = []
        dry: list[tuple[int, str]] = []
        filesha = ""
        for line in out.splitlines():
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "SIGNED" and len(parts) == 4:
                signed.append((int(parts[1]), parts[2], parts[3]))
            elif parts[0] == "DRYRUN" and len(parts) == 3:
                dry.append((int(parts[1]), parts[2]))
            elif parts[0] == "FILESHA256" and len(parts) == 2:
                filesha = parts[1]
    except ValueError:
        return False, "signer output malformed — store unchanged"
    if dry_run:
        if not filesha:
            return False, "signer output incomplete (no FILESHA256) — store unchanged"
        return True, (f"dry-run: {len(dry)} candidate(s) would be promoted; store unchanged"
                      if dry else "dry-run: no candidates match — store unchanged")
    if not signed:
        return True, "signer confirmed nothing to promote — store unchanged"
    if not filesha:
        return False, "signer output incomplete (no FILESHA256) — store unchanged"
    from agent.memory_anchor import select_provider
    provider = select_provider()
    if provider.anchor_level() == "home" and not getattr(provider, "untrusted", False):
        try:
            _audit_home_promotions(target, signed)
        except OSError as exc:
            return False, (f"home audit log unwritable ({exc}) — promotion refused, "
                           "store untouched")
    problem = _apply_signed_promotions(target, signed, filesha)
    if problem:
        return False, problem
    count = f"{len(signed)} entr{'y' if len(signed) == 1 else 'ies'}"
    if provider.anchor_level() == "system":
        return True, f"promoted {count} (root-signed)"
    _logger.warning("memory trust promoted under the HOME anchor (cooperative mode, "
                    "NOT root-backed): %d entr%s", len(signed),
                    "y" if len(signed) == 1 else "ies")
    return True, f"promoted {count} (anchor=home — cooperative mode, NOT root-backed)"


def _trust_revoke_via_signer(target: str, match: str) -> tuple[bool, str]:
    """``hermes memory trust revoke``: append signed-entry hashes to the root-only
    revocation list; the store itself is never written here."""
    ok, out, reason = _run_signer("revoke", target, match)
    if not ok:
        return False, reason
    n = sum(1 for line in out.splitlines() if line.startswith("REVOKED "))
    if not n:
        return True, "signer revoked nothing"
    return True, f"revoked {n} entr{'y' if n == 1 else 'ies'} — they now read as unknown"


def _cmd_memory_trust(args):
    """``hermes memory trust list|promote|revoke`` — the human review channel (task 8b
    P1/P3, hardened 8c 2b, audited 8e). Promotion and revocation run the signer per
    entry; this process only writes what the signer signed. Non-interactive
    promote is refused unless ``--allow-home-noninteractive`` (default OFF) and the
    anchor is home — the system channel stays interactive regardless (8e finding 5)."""
    from agent.memory_provenance import list_unreviewed
    from hermes_cli.main import _require_tty
    tsub = getattr(args, "trust_command", None)
    target = getattr(args, "target", "memory")
    if tsub == "list":
        # Anchor state first: a human must see which anchor backs this store
        # before deciding to trust a promotion (8d phase 2).
        from agent.memory_anchor import select_provider
        from agent.memory_provenance import current_persona_id
        provider = select_provider()
        level = provider.anchor_level()
        if getattr(provider, "untrusted", False):
            level += " — UNTRUSTED (fail-closed; repair or remove the system anchor slot)"
        print(f"\n  anchor: {level} (persona {current_persona_id()})")
        rows = list_unreviewed(target)
        if not rows:
            print(f"\n  No unlabeled {target} entries — nothing awaiting review.\n")
            return
        print(f"\n  Unlabeled {target} entries:")
        for row in rows:
            print(f"    [{row['index']}] {row['body']}")
        from agent.memory_provenance import enabled as _prov_enabled
        if _prov_enabled():
            print("\n  Note: unlabeled entries are treated as UNTRUSTED while memory")
            print("  provenance is enabled (task 9b B) — promote only after review.\n")
        print("\n  Promote with: hermes memory trust promote --target "
              f"{target} --match \"<body substring>\"\n")
        return
    if tsub == "revoke":
        _require_tty("memory trust revoke")
        match = getattr(args, "match", None)
        if not match:
            print("\n  --match is required: the body substring to review.\n", file=sys.stderr)
            sys.exit(1)
        ok, msg = _trust_revoke_via_signer(target, match)
        if ok:
            print(f"\n  ✓ {msg}\n")
        else:
            print(f"\n  Refused: {msg}\n", file=sys.stderr)
            sys.exit(1)
        return
    if tsub == "promote":
        match = getattr(args, "match", None)
        batch = bool(getattr(args, "batch", False))
        dry_run = bool(getattr(args, "dry_run", False))
        allow_nonint = bool(getattr(args, "allow_home_noninteractive", False))
        interactive = sys.stdin.isatty()
        noninteractive_ok = False
        if not interactive and allow_nonint:
            from agent.memory_anchor import select_provider
            try:
                provider = select_provider()
                noninteractive_ok = (provider.anchor_level() == "home"
                                     and not getattr(provider, "untrusted", False))
            except Exception:  # health: allow BLE001 -- selection failure must refuse, not crash
                noninteractive_ok = False
        if not interactive and not noninteractive_ok:
            print("\n  Refused: 'hermes memory trust promote' requires an interactive terminal.\n"
                  "  For the HOME anchor only, --allow-home-noninteractive opts into\n"
                  "  non-interactive promotion (audited to trust/audit.log).\n",
                  file=sys.stderr)
            sys.exit(1)
        if not match and not batch:
            print("\n  --match is required (or --batch for all unlabeled entries).\n",
                  file=sys.stderr)
            sys.exit(1)
        ok, msg = _trust_promote_via_signer(
            target, match, batch=batch, dry_run=dry_run,
            allow_noninteractive=noninteractive_ok)
        if ok:
            print(f"\n  ✓ {msg}\n")
        else:
            print(f"\n  Refused: {msg}\n", file=sys.stderr)
            sys.exit(1)
        return
    print("\n  Usage: hermes memory trust list|promote|revoke ...\n", file=sys.stderr)
    sys.exit(1)


_MEMORY_COMMANDS = {
    "off": lambda args: _cmd_memory_off(),
    "reset": _cmd_memory_reset,
    "trust": _cmd_memory_trust,
    "consolidate": lambda args: _cmd_memory_consolidate(args),
}


def cmd_memory(args):
    handler = _MEMORY_COMMANDS.get(getattr(args, "memory_command", None))
    if handler is not None:
        handler(args)
        return
    from hermes_cli.memory_setup import memory_command
    memory_command(args)


# (args attribute, acp flag) — forwarded in this order.
_ACP_FLAGS = (
    ("acp_version", "--version"),
    ("check", "--check"),
    ("setup", "--setup"),
    ("setup_browser", "--setup-browser"),
    ("assume_yes", "--yes"))


def cmd_acp(args):
    """Launch Hermes Agent as an ACP server."""
    import os
    # The gateway-backed ACP server forwards launch flags from their documented env equivalents
    # (main() already exported --yolo / --safe-mode / --ignore-user-config).
    for attr, name in (("accept_hooks", "HERMES_ACCEPT_HOOKS"), ("ignore_rules", "HERMES_IGNORE_RULES")):
        if getattr(args, attr, False):
            os.environ[name] = "1"
    # -m / --provider: the route a --safe-mode / --ignore-user-config session freezes (it reads no
    # profile default), carried like the TUI launcher's.
    for attr, name in (("model", "HERMES_MODEL"), ("provider", "HERMES_INFERENCE_PROVIDER")):
        if getattr(args, attr, None):
            os.environ[name] = getattr(args, attr)
    try:
        from acp_adapter.entry import main as acp_main
        acp_main([flag for attr, flag in _ACP_FLAGS if getattr(args, attr, False)])
    except ImportError as e:
        print("The ACP server can't start: its protocol packages are missing from this install.", file=sys.stderr)
        print("From the Hermes environment, run: "
              f"{install_hint('acp')}", file=sys.stderr)
        print("Then restart Hermes.", file=sys.stderr)
        print(f"Details: {e}", file=sys.stderr)
        sys.exit(1)


def cmd_tools(args):
    from hermes_cli.main import _require_tty
    action = getattr(args, "tools_action", None)
    if action in {"list", "disable", "enable"}:
        from hermes_cli.tools_config import tools_disable_enable_command
        tools_disable_enable_command(args)
    elif action == "post-setup":
        from hermes_cli.tools_config import run_post_setup_command
        sys.exit(run_post_setup_command(args))
    else:
        _require_tty("tools")
        from hermes_cli.tools_config import tools_command
        tools_command(args)


def cmd_insights(args):
    db = None
    try:
        from hermes_state import SessionDB
        from agent.insights import InsightsEngine
        from hermes_cli.config import get_hermes_home
        path = get_hermes_home() / "state.db"
        if not path.exists():
            from agent.i18n import t
            print(f"  {t('cli.insights.no_session_data')}")
            return
        db = SessionDB(db_path=path, read_only=True)
        engine = InsightsEngine(db)
        report = engine.generate(days=args.days, source=args.source)
        print(engine.format_terminal(report))
    except Exception as e:
        # Interactive /insights delegates here, so keep main's localized error line.
        from agent.i18n import t
        print(t("gateway.insights.error", error=str(e)))
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:
                pass


def _dict_or_empty(value) -> dict:
    return value if isinstance(value, dict) else {}


def cmd_monitoring(args):
    """Gateway monitoring status: health & diagnostics export posture."""
    from hermes_cli.config import load_config
    action = getattr(args, "monitoring_action", None) or "status"
    mon = _dict_or_empty(load_config().get("monitoring"))

    if action == "status":
        from agent.monitoring import otlp_exporter
        gh = _dict_or_empty(mon.get("gateway_health_export"))
        otlp = _dict_or_empty(_dict_or_empty(mon.get("export")).get("otlp"))

        print("Gateway monitoring")
        print(f"  Health export:  {'enabled' if gh.get('enabled') else 'disabled'} "
              f"(monitoring.gateway_health_export.enabled)")
        if gh.get("enabled"):
            print(f"    Metrics:            {'on' if gh.get('metrics_enabled', True) else 'off'} "
                  f"(interval {gh.get('export_interval_seconds', 60)}s)")
            print(f"    Diagnostic events:  {'on' if gh.get('diagnostic_events_enabled', True) else 'off'}")
            print(f"    Warning/error logs: {'on' if gh.get('warning_error_events_enabled', True) else 'off'} "
                  f"(interval {gh.get('logs_export_interval_seconds', 5)}s)")
            print("    Content safety:     always on "
                  "(rendered messages are never exported; not configurable)")
        endpoint = otlp.get("endpoint") or ""
        if otlp.get("enabled") and endpoint:
            print(f"  OTLP endpoint:  {endpoint}")
        else:
            print("  OTLP endpoint:  not configured (monitoring.export.otlp)")
        print(f"  OTel SDK:       {'installed' if otlp_exporter.is_available() else 'not installed'} "
              f"(optional extra: hermes-agent[otlp])")
        print("\n  Scope: gateway service health + redacted diagnostics only.")
        print("  No prompts, messages, tool args/results, usage analytics, or traces.")
        return

    print(f"Unknown monitoring action: {action}", file=sys.stderr)
    sys.exit(2)


def cmd_skills(args):
    from hermes_cli.main import _require_tty
    action = getattr(args, "skills_action", None)
    if action == "config":
        _require_tty("skills config")
        from hermes_cli.skills_config import skills_command as skills_config_command
        skills_config_command(args)
    elif action in ("trust", "untrust"):
        _cmd_skills_trust(args)
    else:
        from hermes_cli.skills_hub import skills_command
        return skills_command(args)


def _cmd_skills_trust(args):
    """``hermes skills trust|untrust [path]`` — manage ``skills.trusted_project_dirs``.

    With no path, operates on the project root enclosing the current directory
    (nearest ancestor with ``.git``).
    """
    from pathlib import Path
    from agent.skill_utils import (
        PROJECT_SKILLS_SUBDIRS,
        _candidate_project_skills_dirs,
        find_project_root,
        iter_skill_index_files)
    from hermes_cli.config import load_config, save_config
    action = args.skills_action
    raw_path = getattr(args, "path", None)
    if raw_path:
        root = Path(raw_path).expanduser().resolve()
        if not root.is_dir():
            print(f"Not a directory: {root}")
            return
    else:
        root = find_project_root()
        if root is None:
            print(
                "Not inside a git checkout. Run from a project directory or "
                "pass the project root path explicitly.")
            return

    config = load_config()
    skills_cfg = config.setdefault("skills", {})
    trusted = skills_cfg.get("trusted_project_dirs") or []
    if not isinstance(trusted, list):
        trusted = [trusted]
    trusted = [str(t) for t in trusted]
    root_str = str(root)

    def _same(t: str) -> bool:
        return str(Path(t).expanduser().resolve()) == root_str

    if action == "untrust":
        kept = [t for t in trusted if not _same(t)]
        if len(kept) == len(trusted):
            print(f"{root} was not trusted.")
            return
        skills_cfg["trusted_project_dirs"] = kept
        save_config(config)
        print(f"Untrusted: {root}")
        print("Project skills from this repo will no longer load.")
        return

    if any(_same(t) for t in trusted):
        print(f"Already trusted: {root}")
    else:
        trusted.append(root_str)
        skills_cfg["trusted_project_dirs"] = trusted
        save_config(config)
        print(f"Trusted: {root}")

    # Show what this unlocks
    count = sum(
        sum(1 for _ in iter_skill_index_files(d, "SKILL.md"))
        for d in _candidate_project_skills_dirs(root))
    if count:
        print(
            f"{count} project skill(s) will load in sessions started inside "
            "this repo (they take precedence over same-named profile skills).")
    else:
        subdirs = " or ".join(PROJECT_SKILLS_SUBDIRS)
        print(f"No project skills found yet — add them under {subdirs}.")


def _cmd_memory_consolidate(args):
    """B2: Run memory consolidation cycle (dedup + decay)."""
    import sys
    
    # Check if consolidation is enabled in config
    from hermes_cli.config import load_config
    config = load_config()
    consolidation_cfg = config.get("memory", {}).get("consolidation", {})
    
    if not consolidation_cfg.get("enabled", False):
        print("  Memory consolidation is disabled in config.")
        print("  Enable with: memory.consolidation.enabled: true")
        return
    
    # Get DB path
    from hermes_constants import get_hermes_home
    db_path = get_hermes_home() / "memory.sqlite"
    
    if not db_path.exists():
        print(f"  No memory.sqlite found at {db_path}")
        return
    
    # Build config from args + defaults
    from agent.memory_consolidation import run_consolidation
    consolidation_config = {
        "dedup_threshold": getattr(args, "dedup_threshold", None) or consolidation_cfg.get("dedup_threshold", 0.95),
        "decay_days": getattr(args, "decay_days", None) or consolidation_cfg.get("decay_days", 60),
        "max_facts": consolidation_cfg.get("max_facts_per_pass", 1000),
    }
    
    dry_run = getattr(args, "dry_run", False)
    
    print(f"  Memory consolidation: {db_path}")
    print(f"  Config: dedup_threshold={consolidation_config['dedup_threshold']}, "
          f"decay_days={consolidation_config['decay_days']}")
    
    if dry_run:
        print("  DRY-RUN: no changes will be applied")
        print("  (Dry-run preview not yet implemented — running without changes)")
        return
    
    try:
        summary = run_consolidation(db_path, consolidation_config)
        print("\n  ✓ Consolidation complete:")
        print(f"    Duplicates found: {summary['duplicates_found']}")
        print(f"    Duplicates invalidated: {summary['duplicates_invalidated']}")
        print(f"    Facts expiring: {summary['facts_expiring']}")
        print(f"    Facts expired: {summary['facts_expired']}")
        print(f"\n  Timestamp: {summary['timestamp']}")
    except Exception as e:
        print(f"  ✗ Consolidation failed: {e}", file=sys.stderr)
        sys.exit(1)

