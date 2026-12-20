"""``hermes memory`` subcommand parser."""

from __future__ import annotations

from typing import Callable

from hermes_cli.subcommands._shared import add_yes_flag


def build_memory_parser(subparsers, *, cmd_memory: Callable) -> None:
    """Attach the ``memory`` subcommand to ``subparsers``."""
    memory_parser = subparsers.add_parser(
        "memory", help="Configure external memory provider",
        description="Set up and manage external memory provider plugins.\n\n"
            "Bundled providers: retaindb, byterover.\n"
            "Catalog providers (e.g. honcho, hindsight, supermemory,\n"
            "mem0, openviking, holographic): hermes plugins install <name>.\n\n"
            "Only one external provider can be active at a time.\n"
            "Built-in memory (MEMORY.md/USER.md) is always active.")
    memory_sub = memory_parser.add_subparsers(dest="memory_command")
    _setup_parser = memory_sub.add_parser(
        "setup", help="Interactive provider selection and configuration")
    _setup_parser.add_argument(
        "provider", nargs="?", default=None,
        help="Provider to configure directly (e.g. honcho), skipping the picker")
    memory_sub.add_parser("status", help="Show current memory provider config")
    memory_sub.add_parser("off", help="Disable external provider (built-in only)")
    _consolidate_parser = memory_sub.add_parser(
        "consolidate", help="Run memory consolidation cycle (dedup + decay)")
    _consolidate_parser.add_argument(
        "--dry-run", action="store_true",
        help="Preview changes without applying them")
    _consolidate_parser.add_argument(
        "--dedup-threshold", type=float, default=None,
        help="Cosine similarity threshold for dedup (default: 0.95)")
    _consolidate_parser.add_argument(
        "--decay-days", type=int, default=None,
        help="Days after which facts expire (default: 60)")
    _reset_parser = memory_sub.add_parser(
        "reset", help="Erase all built-in memory (MEMORY.md and USER.md)")
    add_yes_flag(_reset_parser)
    _reset_parser.add_argument(
        "--target", choices=["all", "memory", "user"], default="all",
        help="Which store to reset: 'all' (default), 'memory', or 'user'")
    _trust_parser = memory_sub.add_parser(
        "trust", help="Review unlabeled legacy memory entries (memory_provenance)")
    _trust_sub = _trust_parser.add_subparsers(dest="trust_command")
    _trust_list = _trust_sub.add_parser("list", help="List unlabeled entries awaiting review")
    _trust_list.add_argument("--target", choices=["memory", "user"], default="memory",
                             help="Which store to list (default: memory)")
    _trust_promote = _trust_sub.add_parser(
        "promote", help="Promote entries to user_explicit (root-signed, per-entry confirmation)")
    _trust_promote.add_argument("--target", choices=["memory", "user"], default="memory",
                                help="Which store to promote in (default: memory)")
    _trust_promote.add_argument("--match", default=None,
                                help="Body substring to match (one confirmation per entry)")
    _trust_promote.add_argument("--batch", action="store_true",
                                help="Promote ALL unlabeled entries (still per-entry confirmation)")
    _trust_promote.add_argument("--dry-run", action="store_true",
                                help="Preview candidates and store hash; write nothing")
    _trust_promote.add_argument("--allow-home-noninteractive", action="store_true",
                                help="HOME anchor only: allow promotion without a tty "
                                     "(audited to trust/audit.log)")
    _trust_revoke = _trust_sub.add_parser(
        "revoke", help="Revoke a signed entry (root-only list; it reads as unknown)")
    _trust_revoke.add_argument("--target", choices=["memory", "user"], default="memory",
                               help="Which store to revoke in (default: memory)")
    _trust_revoke.add_argument("--match", default=None,
                               help="Body substring of the signed entries to revoke")
    memory_parser.set_defaults(func=cmd_memory)
