"""MemoryStore — bounded, file-backed curated memory (MEMORY.md / USER.md).
Entries are joined by ``ENTRY_DELIMITER``; budgets are in chars (model-independent).
Module state that tests monkeypatch (``get_memory_dir``, ``fcntl``/``msvcrt``) stays
in ``tools.memory_tool`` and is read lazily."""

import functools
import itertools
import logging
import os
import re
import time
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from utils import atomic_write_text
from tools.threat_patterns import first_threat_message as _first_threat_message

logger = logging.getLogger("tools.memory_tool")

# Block header prefixes rendered by _render_block; agent/conversation_compression.py
# matches them to detect a leftover block for an emptied target — keep in lockstep.
MEMORY_BLOCK_HEADERS = {
    "memory": "MEMORY (your personal notes)", "user": "USER PROFILE (who the user is)"}

ENTRY_DELIMITER = "\n§\n"


def _scan_memory_content(content: str) -> Optional[str]:
    """Error string if *content* matches injection/exfil patterns. Strict scope:
    memory enters the system prompt, so a poisoned entry persists across sessions."""
    return _first_threat_message(content, scope="strict")


# Why the last refusal/failure in this context happened, for the shared metric only (a closed name from
# shared_metrics_contract.MEMORY_OP_FAILURE_CLASSES); never part of the result the model sees.
FAILURE_CLASS: ContextVar[str] = ContextVar("memory_failure_class", default="other")
_BACKUP_FAILED = " (BACKUP FAILED — file unchanged on disk)"


def _error(message: str, failure_class: str, **extra) -> dict[str, Any]:
    FAILURE_CLASS.set(failure_class)
    return {"success": False, "error": message, **extra}


def _store_target(filename: str) -> str:
    """The memory tool target that owns a store file, for hints that show the call to make."""
    return "user" if filename == "USER.md" else "memory"


def _drift_error(path: Path, bak_path: str) -> dict[str, Any]:
    """External drift: the file wouldn't round-trip, so flushing would discard content."""
    return _error((
        f"Refusing to write {path.name}: it holds an entry larger than the whole store's char limit, "
        f"i.e. free-form text written without § delimiters (the patch tool, a shell append, a manual "
        f"edit). Rewriting it would lose that text. A snapshot was saved to {bak_path}. Resolve the drift first — "
        f"either rewrite the file as a clean §-delimited list of entries, or move the extra "
        f"content out — then retry. This guard exists to prevent silent data loss (issue #26045)."
    ), "drift", drift_backup=bak_path, remediation=(
        "Open the .bak file, integrate the missing entries into the memory tool with one add op per entry via "
        f"memory(target='{_store_target(path.name)}', operations=[{{action: 'add', content: ...}}]), then remove or "
        "rewrite the original file to a clean state."))


def _read_failed_error(path: Path) -> dict[str, Any]:
    """Existing-but-unreadable file: saving from an assumed-empty view would wipe it."""
    return _error(
        f"Refusing to write {path.name}: the file exists on disk but could not be read right now "
        f"(temporarily locked by another program, a permission change, invalid/corrupt text encoding, "
        f"or a filesystem error). Treating an unreadable file as empty and saving would wipe existing "
        f"memory, so the write is refused. Nothing was changed — retry in a moment.", "read_failed")


# Typography a model re-types differently from the stored entry: every quote/backtick -> "'",
# every dash/minus -> "-". Plus whitespace runs (re-wrapped lines, NBSP) -> one space.
_MATCH_FOLD = str.maketrans({**dict.fromkeys("\"`\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f", "'"),
                             **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-")})


def _normalize_for_match(text: str) -> str:
    """Quote/dash/whitespace-folded form for tolerant old_text matching. Models re-emit an
    entry with straight quotes for curly ones, '-' for an em dash, unwrapped lines, or a
    newline over-escaped to a literal backslash-n, and a byte-exact substring test then
    reports "No entry matched" for an unambiguous target."""
    return " ".join(str(text).replace("\\n", " ").translate(_MATCH_FOLD).split())


def _substring_matches(entries: list[str], old_text: str) -> list[int]:
    """Indices of entries containing *old_text*: byte-exact first, else typography-folded."""
    if exact := [i for i, e in enumerate(entries) if old_text in e]:
        return exact
    needle = _normalize_for_match(old_text)
    if not any(c.isalnum() for c in needle):  # punctuation/space alone would select a whole entry
        return []
    return [i for i, e in enumerate(entries) if needle in _normalize_for_match(e)]


def _find_unique_match(entries: list[str], old_text: str) -> tuple[Optional[int], bool]:
    """``(index, ambiguous)`` for entries matching *old_text*. A whole-entry
    EXACT match (``old_text == entry``) takes absolute priority — substring
    matches are only considered when no entry equals *old_text*, so a short
    entry stays addressable even when its full text is contained inside a
    longer sibling entry (remove('test') vs '...tests pass...'). Exact-duplicate
    matches are safe (first wins); distinct matches → ``(None, True)``."""
    exact = [i for i, e in enumerate(entries) if e == old_text]
    matches = exact or _substring_matches(entries, old_text)
    if len({entries[i] for i in matches}) > 1:
        return None, True
    return (matches[0] if matches else None), False


def _no_match_error(entries: list[str], old_text: str, verb: str, **extra) -> dict[str, Any]:
    """Zero-match error that names the fix: the entries sharing the most words with
    *old_text* (a paraphrased or stale old_text usually still shares most of them), and a
    pointer when old_text spans several entries joined by the delimiter."""
    def _words(text: str) -> set:
        return set(re.findall(r"\w+", text.lower()))
    words = _words(old_text)
    scored = sorted(((len(words & _words(e)) / len(words), i) for i, e in enumerate(entries)) if words else [],
                    key=lambda p: (-p[0], p[1]))
    closest = [entries[i] for score, i in scored[:3] if score >= 0.3]
    hint = (" old_text must come from ONE entry ('§' separates entries); use one op per entry."
            if "§" in old_text else "")
    return _error(f"No entry matched '{old_text}'.{hint} Retry the {verb} with old_text copied verbatim "
                  f"from the intended entry" + (" (closest_entries below)." if closest else "."), "no_match",
                  **({"closest_entries": closest} if closest else {}), **extra)


def _over_limit(new_total: int, limit: int) -> str:
    return f"would put memory at {new_total:,}/{limit:,} chars: free at least {new_total - limit:,} chars"


# Patch content cannot be empty, and 'remove' would drop the sibling facts in the entry.
PATCH_DROP_HINT = "To drop text inside an entry, patch a longer span that contains it; 'remove' deletes the whole entry."


def _repeated_span_message(old_text: str, count: int) -> str:
    return (f"'{old_text}' appears {count} times in the matched entry, and patch edits one span. "
            f"Include more surrounding text so old_text occurs once.")


def _span_occurrences(text: str, span: str) -> int:
    """Occurrences of *span* in *text*, overlapping ones included: '00' occurs twice in '1000'."""
    return sum(text.startswith(span, i) for i in range(len(text) - len(span) + 1))


def _patch_entry(entry: str, old_text: str, new_text: str) -> tuple[Optional[str], str, str]:
    """``(patched entry, "", "none")``, or ``(None, error, failure class)`` when the span occurs more
    than once in the entry, the edit changes nothing, or the patched entry fails the threat scan.
    Single and batch patches both go through here, so they share one rule."""
    if (count := _span_occurrences(entry, old_text)) > 1:
        return None, _repeated_span_message(old_text, count), "ambiguous"
    patched = entry.replace(old_text, new_text, 1)
    if patched == entry:
        return None, f"Patch is a no-op: '{old_text}' -> '{new_text}' leaves the entry unchanged.", "invalid_args"
    if scan_error := _scan_memory_content(patched):
        return None, scan_error, "scan_blocked"
    return patched, "", "none"


def _pinned_index(entries: list[str], matched_entry: str) -> Optional[int]:
    """Index of the exact entry a staged write was reviewed against; None once it is gone (stale)."""
    return entries.index(matched_entry) if matched_entry in entries else None


def _stale_entry_message(entry: str) -> str:
    return (f"Entry changed since it was staged, so this write was not applied: '{entry}' is no longer "
            f"in memory as reviewed. Recreate the change against the current entry or reject it; the "
            f"pending record has been preserved.")


def _prov_arriving(prov: Any, text: str) -> str:
    """Harness-labeled arriving content (task 8b ON): P6 neutralizes the label token first."""
    from agent.memory_provenance import (neutralize_label_token,
                                         neutralize_wrapper_token, render_label)
    return (render_label(prov.new_content_origin(), prov.created_by()) + "\n"
            + neutralize_wrapper_token(neutralize_label_token(text)))


def _prov_add_entry(working: list[str], content: str, prov: Any) -> None:
    """ON add: dedupe in body space (Q3), then append a harness-labeled entry."""
    from agent.memory_provenance import split_entry
    if any(split_entry(e)[2] == content for e in working):  # idempotent -- skip duplicate
        return
    working.append(_prov_arriving(prov, content))


def _prov_trust_input(entry: str) -> Any:
    """One input record for :func:`agent.memory_trust.merge_trust`: the VERIFIED structural
    metadata of its label (origin, writer, signature status, origins union) — never text."""
    from agent.memory_provenance import entry_origins, split_entry
    from agent.memory_trust import TrustInput
    o, b, body = split_entry(entry)
    return TrustInput(body=body, origin=o, created_by=b, signed=(o == "user_explicit"),
                      origins=entry_origins(entry))


def _prov_merge_entry(old_entry: str, new_body: str, prov: Any, source: str) -> tuple[str, Any]:
    """П2: the merged entry's label is rendered from code-computed metadata — MIN level of
    the old entry and the arriving content, lossless origin union. ``(entry, result)``."""
    from agent.memory_provenance import render_merge_label
    from agent.memory_trust import TrustInput, merge_trust
    inputs = [_prov_trust_input(old_entry),
              TrustInput(body=new_body, origin=prov.new_content_origin(),
                         created_by=prov.created_by())]
    res = merge_trust(inputs, persona_id="", merged_body=new_body, source=source)
    label = render_merge_label(res.label_origin, prov.created_by(), res.origins, res.sig)
    return label + "\n" + new_body, res


def _entry_untrusted(entry: str) -> bool:
    """Task 9 П3: the entry's verified level is untrusted (external-derived, unsigned)."""
    from agent.memory_provenance import split_entry
    from agent.memory_trust import UNTRUSTED, level_of
    o, b, _eb = split_entry(entry)
    return level_of(o, b, signed=(o == "user_explicit")) == UNTRUSTED


def _prov_merge_write(working: list[str], idx: int, act: str, content: str, old_text: str,
                      pos: str, prov: Any) -> tuple[Optional[str], str, Optional[str]]:
    """ON replace/patch: merge the old entry and the new content through merge_trust (П2),
    harness-labeled. ``(error, failure class, patched entry or None)``."""
    from agent.memory_provenance import split_entry
    old_body = split_entry(working[idx])[2]
    if act == "replace":
        working[idx:idx + 1] = [_prov_merge_entry(working[idx], content, prov, "replace")[0]]
        return None, "none", None
    patched_body, message, failure_class = _patch_entry(old_body, old_text, content)
    if patched_body is None:
        return f"{pos}: {message}", failure_class, None
    patched = _prov_merge_entry(working[idx], patched_body, prov, "patch")[0]
    working[idx:idx + 1] = [patched]
    return None, "none", patched


def _prov_consolidate_floor(working: list[str], ops: list[dict[str, Any]], matched: list,
                            added_bodies: list[str]) -> None:
    """P7/П2: batch consolidation — an added entry inherits the MINIMUM trust of the batch's
    removed constituents plus itself, through merge_trust. Never inferred from text."""
    from agent.memory_provenance import render_merge_label, split_entry
    from agent.memory_trust import merge_trust
    removed = [_prov_trust_input(m) for op, m in zip(ops, matched)
               if op.get("action") == "remove" and m is not None]
    if not removed:
        return
    for body in added_bodies:
        for pos, e in enumerate(working):
            _, b, eb = split_entry(e)
            if eb == body:
                res = merge_trust(removed + [_prov_trust_input(e)], persona_id="",
                                  merged_body=eb, source="batch-consolidate")
                working[pos] = render_merge_label(res.label_origin, b, res.origins, res.sig) + "\n" + eb
                break


def _prov_result_fields(prov: Any, entries: list[str], working: list[str]) -> dict[str, Any]:
    """Result origin = the minimum trust of everything the batch changed (task 8b ON);
    level = the minimum trust LEVEL of the same changed entries (task 9)."""
    from agent.memory_provenance import min_origin, split_entry
    from agent.memory_trust import level_of, min_level
    original = set(entries)
    changed = [e for e in working if e not in original]
    if not changed:
        return {}
    origins, levels = [], []
    for e in changed:
        o, b, _eb = split_entry(e)
        origins.append(o)
        levels.append(level_of(o, b, signed=(o == "user_explicit")))
    return {"origin": min_origin(*origins), "created_by": prov.created_by(),
            "level": min_level(*levels)}


# Optional third value of an _apply closure: a dict merged into the success payload —
# e.g. the full text an entry-level replace overwrote, so a whole-entry write is never
# silent about the loss (#117952). Same convention as _error(**extra).


class MemoryStore:
    """Bounded curated memory with file persistence; one instance per AIAgent.
    ``_system_prompt_snapshot`` is frozen at load time (prefix-cache stable);
    ``memory_entries`` / ``user_entries`` are live state persisted to disk."""

    # Failed consolidation attempts (overflow / zero-match) allowed per turn before
    # a TERMINAL "save skipped" result, so a fragile replace/add can't loop the turn
    # to budget exhaustion and suppress the user's reply.
    # See #42405.
    _MAX_CONSOLIDATION_FAILURES_PER_TURN = 3

    def __init__(self, memory_char_limit: int = 2200, user_char_limit: int = 1375, *,
                 memory_enabled: bool = True, user_profile_enabled: bool = True,
                 topic_gate: bool = False, topic_registry: Optional[str] = None,
                 auto_retention: bool = True, provenance: Any = None):
        self.memory_entries: list[str] = []
        self.user_entries: list[str] = []
        self.memory_char_limit, self.user_char_limit = memory_char_limit, user_char_limit
        self.memory_enabled, self.user_profile_enabled = memory_enabled, user_profile_enabled
        self.auto_retention = auto_retention
        self.topic_gate = topic_gate
        self.topic_registry = (topic_registry or None) if topic_gate else None
        self._prov = provenance  # task 8b: MemoryProvenance hook; None ⇒ every branch below is the legacy path
        self._system_prompt_snapshot: dict[str, str] = {"memory": "", "user": ""}
        self._consolidation_failures = 0  # per turn; reset by reset_consolidation_failures()

    # ── memory.topic_gate (ТЗ v0.1): one branching point for target=memory writes.
    # Unmatched content / gate off / registry missing → caller falls through to the
    # legacy branch byte-for-byte; matched → the write lands ONLY in the topic's
    # append-file plus an idempotent pointer line in MEMORY.md.
    def _gate_topic(self, text: str):
        if not (self.topic_registry and text):
            return None
        from tools import memory_topic_gate as gate
        return gate.resolve_topic(self.topic_registry, text)

    def _topic_add(self, rule, content: str) -> dict[str, Any]:
        from tools import memory_topic_gate as gate
        if rule.pointer and content == rule.pointer:
            # The pointer line itself is already canonical MEMORY.md policy — writing it
            # back as a topic entry would loop it into its own store forever.
            self._topic_ensure_pointer(rule)
            return self._success_response(
                "memory", "Pointer line is canonical policy; nothing duplicated.",
                topic=rule.name, topic_store=rule.store)
        if not gate.append_entry(rule.store, content):
            return _error(f"Topic store {rule.store} is not writable; MEMORY.md "
                          "was left unchanged.", "other")
        self._topic_ensure_pointer(rule)
        return self._success_response(
            "memory", f"Записано в тему '{rule.name}' → {rule.store}.",
            topic=rule.name, topic_store=rule.store)

    def _topic_ensure_pointer(self, rule) -> None:
        """Idempotent single pointer line in MEMORY.md — deliberately exempt from the
        char-limit/drift guards: pointers are exactly what invariant §2 keeps there."""
        def _apply(entries, _limit):
            if rule.pointer in entries:
                return entries, ""
            return entries + [rule.pointer], ""
        self._mutate("memory", _apply, skip_drift=True)

    def _topic_edit(self, rule, old_text: str, new_content: Optional[str],
                    matched_entry: Optional[str], verb: str) -> dict[str, Any]:
        """replace/remove/patch inside the topic's append-file. old_text already resolved
        to *rule* by the gate; a miss there is an honest 'lives in topic X' error."""
        from tools import memory_topic_gate as gate
        entries = gate.read_entries(rule.store)
        idx = self._locate(entries, old_text, verb, matched_entry)
        if isinstance(idx, dict):
            reason = idx.get("error") or "lookup failed"
            return _error(
                f"The entry belongs to topic '{rule.name}' ({rule.store}) and was NOT found "
                f"there as requested ({verb}). {reason} Nothing was written.", "topic_routed")
        before = entries[idx]
        if new_content is None:
            after_entries = entries[:idx] + entries[idx + 1:]
            extra: dict[str, Any] = {"removed_entry": before}
            message = "Entry removed."
        else:
            after_entries = entries[:idx] + [new_content] + entries[idx + 1:]
            extra = {"replaced_entry": before}
            message = "Entry replaced."
        if not gate.write_entries(rule.store, after_entries):
            return _error(f"Topic store {rule.store} is not writable; nothing changed.",
                          "other")
        return self._success_response("memory", message, topic=rule.name,
                                      topic_store=rule.store, **extra)

    def _topic_batch_probe(self, operations: list[dict[str, Any]]) -> list[tuple[int, str]]:
        """(op position, topic name) pairs whose op would route into a topic store."""
        routed: list[tuple[int, str]] = []
        for i, op in enumerate(operations, 1):
            act = op.get("action")
            probe = ""
            if act == "add":
                probe = str(op.get("content") or "")
            elif act in ("replace", "remove", "patch"):
                probe = str(op.get("old_text") or "")
            rule = self._gate_topic(probe)
            if rule:
                routed.append((i, rule.name))
        return routed

    # Per-turn counter of failed at-capacity consolidation attempts; reset at each turn boundary by
    # reset_consolidation_failures() (#42405).
    def target_enabled(self, target: str) -> bool:
        return self.user_profile_enabled if target == "user" else self.memory_enabled

    def reset_consolidation_failures(self) -> None:
        """Call at turn start."""
        self._consolidation_failures = 0

    def _consolidation_failure(self, response: dict[str, Any]) -> dict[str, Any]:
        """Count a consolidation failure: under the per-turn cap return ``response``
        (it says how to retry); past it a TERMINAL result so the model stops looping.

        Once the cap is exceeded, drop the retry instruction and return a TERMINAL result so the model stops
        looping memory calls and proceeds to answer the user — a failed memory side effect must never block
        the turn's reply (#42405).
        """
        self._consolidation_failures += 1
        if self._consolidation_failures <= self._MAX_CONSOLIDATION_FAILURES_PER_TURN:
            return response
        FAILURE_CLASS.set("retry_cap")
        return {"success": False, "done": True, "error": (
            f"Memory consolidation failed {self._consolidation_failures} times this turn. Stop retrying "
            "memory calls — leave memory unchanged for now and continue with your reply to the user. "
            "The fact can be saved in a later turn.")}

    def load_from_disk(self):
        """Load MEMORY.md / USER.md and capture the frozen system-prompt snapshot.
        Threat hits are replaced by a ``[BLOCKED: …]`` placeholder in the SNAPSHOT only;
        live lists keep the raw text so the user can see and remove poisoned entries
        (dropping them silently would hide the attack)."""
        from tools.threat_patterns import scan_for_threats
        from agent.memory_provenance import note_flag_canary
        note_flag_canary(self._path_for("memory"))

        def _sanitize(entry, filename):
            # Strict scope, same as writes; empty / already-blocked entries pass through.
            findings = scan_for_threats(entry, scope="strict") if entry and not entry.startswith("[BLOCKED:") else None
            if not findings:
                return entry
            logger.warning("Memory entry from %s blocked at load time: %s", filename, ", ".join(findings))
            return (f"[BLOCKED: {filename} entry contained threat pattern(s): {', '.join(findings)}. "
                    f"Removed from system prompt; use memory(action=remove, target='{_store_target(filename)}') "
                    f"to delete the original.]")

        snap_untrusted: dict[str, bool] = {}  # task 9 П3: per-target untrusted-recall state
        for target in ("memory", "user"):
            path = self._path_for(target)
            from hermes_constants import mkdir_under_hermes_home

            mkdir_under_hermes_home(path.parent)
            # Deduplicate (order-preserving, first occurrence wins).
            entries = list(dict.fromkeys(self._read_file(path)))
            self._set_entries(target, entries)
            # External writers (MCP bridges, hand edits) can exceed the cap; the limit only fires on
            # add/replace, so the oversized block would silently ride in the prompt while every later
            # add is refused with no visible cause (#10877). Warn; never truncate a user's memories.
            if (count := self._char_count(target)) > (limit := self._char_limit(target)):
                logger.warning("%s exceeds its char limit on load: %d/%d chars. Entries stay loaded; "
                               "further additions are blocked until it is back under the limit.",
                               path.name, count, limit)
            sanitized = [_sanitize(e, path.name) for e in entries]
            self._system_prompt_snapshot[target] = self._render_block(target, sanitized)
            snap_untrusted[target] = any(_entry_untrusted(e) for e in sanitized) if self._prov is not None else False


        # Task 9 П3: recall state — a load that surfaced ANY untrusted entry opens the
        # external window for the session's writes; otherwise it closes explicitly.
        if self._prov is not None:
            self._prov.note_untrusted_recall(any(snap_untrusted.values()))
        # topic_gate v0.2 («Вердикт по инжекции слепка реестра в промпт»): a POLICY snapshot of
        # the registry rides in the memory block, frozen at load time like the entries themselves.
        # Invariant §2б keeps policy in the prompt; drift is covered by the disclaimer line, not by
        # session restarts. Gate off / registry unreadable → nothing appended (prompt unchanged).
        if self.topic_gate:
            block = self._topic_registry_snapshot()
            if block:
                snap = self._system_prompt_snapshot.get("memory") or ""
                self._system_prompt_snapshot["memory"] = f"{snap}\n\n{block}" if snap else block

    def _topic_registry_snapshot(self) -> str:
        """≤4 lines per topic (name/match/store/pointer) + one disclaimer line."""
        if not self.topic_registry:
            return ""
        from tools import memory_topic_gate as gate

        rules = gate.load_registry(self.topic_registry)
        if not rules:
            return ""

        def one(text) -> str:
            return " ".join(str(text).split())

        lines: list[str] = []
        for rule in rules:
            lines.append(f"- {one(rule.name)}")
            lines.append("  match: " + ", ".join(one(p) for p in rule.match))
            lines.append(f"  store: {one(rule.store)}")
            if rule.pointer:
                lines.append(f"  pointer: {one(rule.pointer)}")
        lines.append("Registry may have changed since this session started; "
                     "the memory tool's reply is authoritative over this snapshot.")
        return "\n".join(lines)

    @staticmethod
    @contextmanager
    def _file_lock(path: Path):
        """Exclusive lock on a separate .lock file so the memory file itself can
        still be atomically replaced."""
        from tools import memory_tool as _mt  # fcntl/msvcrt live (and are patched) there
        fcntl, msvcrt = _mt.fcntl, _mt.msvcrt
        lock_path = path.with_suffix(path.suffix + ".lock")
        from hermes_constants import mkdir_under_hermes_home

        mkdir_under_hermes_home(lock_path.parent)
        if fcntl is None and msvcrt is None:
            yield
            return
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        raw_fd = os.open(lock_path, flags, 0o600)
        try:
            # The creation mode is filtered through the process umask and does
            # not repair a lock left loose by an older Hermes process. Tighten
            # the opened inode before acquiring the lock so both cases are
            # owner-only. Operating on the fd avoids a path-swap window.
            if hasattr(os, "fchmod"):
                os.fchmod(raw_fd, 0o600)
            fd = os.fdopen(raw_fd, "r+", encoding="utf-8")
        except Exception:
            os.close(raw_fd)
            raise
        with fd:
            def _flock(unlock: bool):
                if fcntl:
                    fcntl.flock(fd, fcntl.LOCK_UN if unlock else fcntl.LOCK_EX)
                else:
                    fd.seek(0)
                    msvcrt.locking(fd.fileno(), msvcrt.LK_UNLCK if unlock else msvcrt.LK_LOCK, 1)
            _flock(False)
            try:
                yield
            finally:
                with suppress(OSError):
                    _flock(True)

    @staticmethod
    def _path_for(target: str) -> Path:
        from tools import memory_tool  # get_memory_dir is monkeypatched there
        return memory_tool.get_memory_dir() / ("USER.md" if target == "user" else "MEMORY.md")

    def _entries_for(self, target: str) -> list[str]:
        return self.user_entries if target == "user" else self.memory_entries

    def _set_entries(self, target: str, entries: list[str]):
        setattr(self, "user_entries" if target == "user" else "memory_entries", entries)

    def _char_count(self, target: str) -> int:
        return len(ENTRY_DELIMITER.join(self._entries_for(target)))

    def _char_limit(self, target: str) -> int:
        return self.user_char_limit if target == "user" else self.memory_char_limit

    def _usage(self, target: str) -> str:
        return f"{self._char_count(target):,}/{self._char_limit(target):,}"

    def _usage_pct(self, target: str, current: int) -> str:
        limit = self._char_limit(target)
        return f"{min(100, int((current / limit) * 100)) if limit > 0 else 0}% — {current:,}/{limit:,} chars"

    def _retain_to_fit(self, entries: list[str], content: str, limit: int) -> tuple[list[str], list[str]]:
        """Retention (Вл-доктрина 07 §8.2): a lone add that overflows the budget evicts the
        OLDEST entries (FIFO) until it fits; the evicted texts are returned so the caller can
        make the loss visible. Without retention the store sits at 100% of stale facts and
        every new truth is refused — the memory layer then lies about what it remembers."""
        evicted: list[str] = []
        while entries and len(ENTRY_DELIMITER.join(entries + [content])) > limit:
            evicted.append(entries.pop(0))
        return entries, evicted

    def _failure_with_entries(self, target: str, message: str) -> dict[str, Any]:
        """Over-budget consolidation failure carrying the live entries so the model can consolidate."""
        return self._consolidation_failure(
            _error(message, "over_budget", current_entries=self._entries_for(target), usage=self._usage(target)))

    def _add_overflow(self, target: str, content: str, limit: int) -> dict[str, Any]:
        """A lone add over budget, legacy or one-item batch: the model has not consolidated yet,
        so the live entries come back (its prompt snapshot may predate other sessions' writes)."""
        over = len(ENTRY_DELIMITER.join(self._entries_for(target) + [content])) - limit
        return self._failure_with_entries(target, (
            f"Memory at {self._char_count(target):,}/{limit:,} chars; adding this entry ({len(content)} chars) "
            f"would exceed the limit by {over:,} chars. Retry as ONE 'operations' batch that "
            f"removes or shortens (patch) stale entries from current_entries below to free at least "
            f"{over:,} chars AND adds this entry — the limit is checked only on the batch result."))

    def _batch_failure(self, target: str, message: str, failure_class: str,
                       closest_entries: Optional[list[str]] = None) -> dict[str, Any]:
        """Batch-abort failure WITHOUT ``current_entries``: the store did not change and the
        caller already holds the inventory, so echoing it made each consolidation retry
        grow the context it was invoked to shrink (#97316). A zero-match op carries only
        its few ``closest_entries``."""
        return self._consolidation_failure(
            _error(message + " No operations were applied (batch is all-or-nothing).", failure_class,
                   usage=self._usage(target),
                   **({"closest_entries": closest_entries} if closest_entries else {})))

    def _mutate(self, target: str, mutate, *, skip_drift: bool = False) -> dict[str, Any]:
        """Lock, re-read from disk, run ``mutate(entries, limit)`` -> ``(new_entries, message)``
        or an error dict, then persist and return the success response. The reload aborts
        on an existing-but-unreadable file (even append-only ``add`` rewrites the whole
        file) and, unless *skip_drift*, refuses a write that adds or rewrites text while an
        entry is over the whole-file limit (it may hold free text a flush would discard). Drift check and parse use the SAME raw snapshot —
        a failed second read used to count as "no drift". The closure may return a
        third value, a dict merged into the success payload (``_error``'s ``**extra``
        convention) — e.g. the full text a replace overwrote (#117952). ANY dict the closure
        returns is passed through verbatim and nothing is persisted: error dicts, or the
        success payload of a read-only closure (``resolve_entry``, ``resolve_batch_entries``)."""
        path = self._path_for(target)
        with self._file_lock(path):
            raw, read_ok = self._read_raw_checked(path)
            if not read_ok:
                return _read_failed_error(path)
            oversized = not skip_drift and self._has_oversized_entry(target, raw)
            before = list(dict.fromkeys(self._parse_entries(raw)))
            self._set_entries(target, before)
            FAILURE_CLASS.set("other")  # read below: only this closure's refusal counts
            result = mutate(self._entries_for(target), self._char_limit(target))
            if isinstance(result, dict):
                # Over budget beside an oversized entry: that entry is the obstacle, so report
                # the drift (with its snapshot) rather than a budget the model cannot meet.
                if oversized and result.get("success") is False and FAILURE_CLASS.get() == "over_budget":
                    return _drift_error(path, self._drift_backup(target, raw))
                return result
            extra_fields = dict(result[2]) if len(result) > 2 else {}
            # An oversized entry is either free text appended without a delimiter or an entry written before the limit was lowered. Pruning is the way
            # back under a lowered limit, so a write that only deletes entries proceeds; one that
            # drops an oversized entry keeps the snapshot first, as it may hold appended text.
            if oversized:
                if not set(result[0]) <= set(before):
                    return _drift_error(path, self._drift_backup(target, raw))
                limit = self._char_limit(target)
                if any(len(e) > limit for e in before if e not in result[0]):
                    bak = self._drift_backup(target, raw)
                    if bak.endswith(_BACKUP_FAILED):  # no copy, no delete of possibly glued text
                        return _drift_error(path, bak)
                    extra_fields["drift_backup"] = bak
            self._set_entries(target, result[0])
            from hermes_constants import mkdir_under_hermes_home

            mkdir_under_hermes_home(path.parent)
            if self._prov is not None:
                # Task 9 П2: atomic merges — the pre-image of every prov write lands in
                # <file>.bak before the new bytes are persisted.
                try:
                    path.with_suffix(path.suffix + ".bak").write_text(raw, encoding="utf-8")
                except OSError:
                    logger.warning("Merge pre-image backup failed for %s; write continues", path)
            self._write_file(path, result[0])
            return self._success_response(target, result[1], **extra_fields)

    def add(self, target: str, content: str) -> dict[str, Any]:
        """Append a new entry. Returns error if it would exceed the char limit."""
        content = content.strip()
        if not content:
            return _error("Content cannot be empty.", "missing_content")
        if self._prov is not None:
            # P6: neutralize the label token BEFORE the scan — a zero-width forged label
            # is stored defanged instead of rejected as invisible unicode; the scanner
            # still sees every other byte of the content unchanged.
            from agent.memory_provenance import (neutralize_label_token,
                                                 neutralize_wrapper_token)
            # P6 + 9b C: the label AND wrapper tokens are neutralized BEFORE the
            # scan — defanged in place, never rejected as invisible unicode.
            content = neutralize_wrapper_token(neutralize_label_token(content))
        if scan_error := _scan_memory_content(content):
            return _error(scan_error, "scan_blocked")
        if target == "memory" and (rule := self._gate_topic(content)):
            return self._topic_add(rule, content)

        def _add(entries, limit):
            if self._prov is not None:
                from agent.memory_provenance import render_label, split_entry
                # P4: duplicate by BODY — a same-body re-add never changes the label.
                if any(split_entry(e)[2] == content for e in entries):
                    return self._success_response(target, "Entry already exists (no duplicate added).")
                # P5: the label rides the entry — budget/retention charge it too.
                entry = render_label(self._prov.new_content_origin(), self._prov.created_by()) + "\n" + content
            else:
                if content in entries:
                    return self._success_response(target, "Entry already exists (no duplicate added).")
                entry = content
            if len(ENTRY_DELIMITER.join(entries + [entry])) > limit:
                if not self.auto_retention:
                    return self._add_overflow(target, entry, limit)
                entries, evicted = self._retain_to_fit(list(entries), entry, limit)
                note = "Entry added (retention evicted oldest: " + "; ".join(e[:60] for e in evicted) + ")." if evicted else "Entry added."
                return entries + [entry], note
            return entries + [entry], "Entry added."
        # Append-only: skip the drift guard (appending never clobbers foreign
        # content) but still refuse a failed read — add rewrites the WHOLE file.
        resp = self._mutate(target, _add, skip_drift=True)
        if self._prov is not None and isinstance(resp, dict) and resp.get("success"):
            self._report_origin(resp, target, content)
        # Gate ON and the topic probe MISSED: say so in the response. A silent
        # global write hides the only signal that the registry lacks a topic for
        # the project being worked on (Вл 09.11: the topicality question must be
        # asked by code, and its answer must be visible to the caller).
        if target == "memory" and self.topic_registry and isinstance(resp, dict):
            from tools import memory_topic_gate as gate
            resp["topic_probe"] = {
                "matched": None,
                "topics_checked": [r.name for r in gate.load_registry(self.topic_registry)],
                "hint": ("Global write: no registered topic matched this text. If the "
                         "entry is project work, add/extend a topic row in the registry "
                         "instead of growing MEMORY.md."),
            }
        return resp

    def replace(self, target: str, old_text: str, new_content: str,
                matched_entry: Optional[str] = None) -> dict[str, Any]:
        """Find the entry containing old_text (whole-entry exact match first) and
        replace the WHOLE entry with new_content — old_text only locates the entry;
        the matched span is not spliced into it."""
        new_content = new_content.strip()
        if not old_text.strip():
            return _error("old_text cannot be empty.", "missing_old_text")
        if not new_content:
            return _error("new_content cannot be empty. Use 'remove' to delete entries.", "missing_content")
        if scan_error := _scan_memory_content(new_content):
            return _error(scan_error, "scan_blocked")
        return self._edit(target, old_text.strip(), new_content, matched_entry)

    def patch(self, target: str, old_text: str, new_text: str,
              matched_entry: Optional[str] = None) -> dict[str, Any]:
        """Find the entry containing *old_text* and replace that one span with *new_text*;
        the rest of the entry is preserved verbatim. This is the partial-edit shape
        ``replace`` deliberately is not (replace overwrites the WHOLE entry). A span that
        occurs more than once in the entry is rejected rather than edited everywhere."""
        if not (old_text or "").strip():
            return _error("old_text cannot be empty.", "missing_old_text")
        if new_text is None or not str(new_text).strip():
            return _error(f"new_text cannot be empty. {PATCH_DROP_HINT}", "missing_content")
        # The span keeps its whitespace: it is part of the text being replaced ("tea " -> "coffee ").
        return self._patch(target, old_text, str(new_text), matched_entry)

    def _patch(self, target: str, old_text: str, new_text: str,
               matched_entry: Optional[str] = None) -> dict[str, Any]:
        """Locked find-and-splice inside the matched entry (#124582)."""
        if target == "memory":
            probe = matched_entry if matched_entry is not None else old_text
            if (rule := self._gate_topic(probe)):
                return self._topic_edit(rule, old_text, new_text, matched_entry, "patch")
        def _apply(entries, limit):
            idx = self._locate(entries, old_text, "patch", matched_entry)
            if isinstance(idx, dict):
                return idx
            before = entries[idx]
            if self._prov is not None:
                # P4/П2: a patch merges the old entry and the new span through merge_trust —
                # MINIMUM trust. Q3: the span space is the body; the label is harness-rendered.
                from agent.memory_provenance import neutralize_label_token, split_entry
                after_body, message, failure_class = _patch_entry(
                    split_entry(before)[2], old_text, neutralize_label_token(new_text))
                if after_body is None:
                    return _error(message, failure_class)
                after, res = _prov_merge_entry(before, after_body, self._prov, "patch")
            else:
                after, message, failure_class = _patch_entry(before, old_text, new_text)
                if after is None:
                    return _error(message, failure_class)
            patched = entries[:idx] + [after] + entries[idx + 1:]
            new_total = len(ENTRY_DELIMITER.join(patched))
            if new_total > limit:
                return self._failure_with_entries(target, (
                    f"Patch would put memory at {new_total:,}/{limit:,} chars. Shorten the new "
                    f"text, or 'remove' other stale or less important entries to make room "
                    f"(see current_entries below), then retry — all in this turn."))
            extra = {"patched_entry_before": before, "patched_entry_after": after}
            if self._prov is not None:
                extra["origin"], extra["created_by"], extra["level"] = (
                    res.label_origin, self._prov.created_by(), res.level)
            return patched, "Entry patched.", extra
        return self._mutate(target, _apply)

    def remove(self, target: str, old_text: str, matched_entry: Optional[str] = None) -> dict[str, Any]:
        """Remove the entry containing old_text substring."""
        if not old_text.strip():
            return _error("old_text cannot be empty.", "missing_old_text")
        return self._edit(target, old_text.strip(), None, matched_entry)


    def _report_origin(self, resp: dict[str, Any], target: str, body: str) -> None:
        """Attach the stored entry's (origin, created_by) to a success response — ON only,
        so the mirror metadata can carry what the label actually says."""
        from agent.memory_provenance import split_entry
        from agent.memory_trust import level_of
        for e in self._entries_for(target):
            o, b, eb = split_entry(e)
            if eb == body:
                resp["origin"], resp["created_by"] = o, b
                resp["level"] = level_of(o, b, signed=(o == "user_explicit"))
                return

    def _locate(self, entries: list[str], old_text: str, verb: str, matched_entry: Optional[str] = None):
        """Index of the entry *old_text* selects, or the error dict the edit returns. A write
        staged for approval carries the FULL entry it was reviewed against (*matched_entry*):
        only that exact entry qualifies, so replay never hits a newer entry that still
        contains old_text."""
        if matched_entry is not None:
            idx = _pinned_index(entries, matched_entry)
            return idx if idx is not None else _error(_stale_entry_message(matched_entry), "stale_entry")
        if self._prov is not None:
            # Q3: the model's old_text space is the body — the label is harness-rendered.
            from agent.memory_provenance import split_entry
            view = [split_entry(e)[2] for e in entries]
        else:
            view = entries
        idx, ambiguous = _find_unique_match(view, old_text)
        if ambiguous:
            return _error(f"Multiple entries matched '{old_text}'. Be more specific.", "ambiguous",
                          matches=[entries[i][:80] + ("..." if len(entries[i]) > 80 else "")
                                   for i in _substring_matches(view, old_text)])
        if idx is None:
            return self._consolidation_failure(_no_match_error(view, old_text, verb, current_entries=view))
        return idx

    def resolve_entry(self, target: str, old_text: str, verb: str) -> dict[str, Any]:
        """``{"success": True, "matched_entry": <full entry>}`` for the entry *old_text* selects
        now, read under the lock, or the error the direct edit would return."""
        def _resolve(entries, limit):
            idx = self._locate(entries, old_text.strip(), verb)
            return idx if isinstance(idx, dict) else {"success": True, "matched_entry": entries[idx]}
        return self._mutate(target, _resolve, skip_drift=True)

    def _edit(self, target: str, old_text: str, new_content: Optional[str],
              matched_entry: Optional[str] = None) -> dict[str, Any]:
        """Locked replace (``new_content`` set) or remove (None) of the entry matching *old_text*."""
        if target == "memory":
            probe = matched_entry if matched_entry is not None else old_text
            if (rule := self._gate_topic(probe)):
                verb = "replace" if new_content else "remove"
                return self._topic_edit(rule, old_text, new_content, matched_entry, verb)
        def _apply(entries, limit):
            idx = self._locate(entries, old_text, "replace" if new_content else "remove", matched_entry)
            if isinstance(idx, dict):
                return idx
            if new_content is None:
                replaced = entries[:idx] + entries[idx + 1:]
                return replaced, "Entry removed.", {"removed_entry": entries[idx]}
            if self._prov is not None:
                # P4/П2: a replace merges the old entry and the new content through
                # merge_trust — MINIMUM trust.
                from agent.memory_provenance import neutralize_label_token
                entry, res = _prov_merge_entry(
                    entries[idx], neutralize_label_token(new_content), self._prov, "replace")
            else:
                entry = new_content
            replaced = entries[:idx] + [entry] + entries[idx + 1:]
            new_total = len(ENTRY_DELIMITER.join(replaced))
            if new_total > limit:
                return self._failure_with_entries(target, (
                    f"Replacement {_over_limit(new_total, limit)}. Shorten the new content, or retry as ONE "
                    f"'operations' batch with this replace plus removes/shortenings of other stale entries "
                    f"(see current_entries below) — the limit is checked only on the batch result."))
            extra = {"replaced_entry": entries[idx]}
            if self._prov is not None:
                extra["origin"], extra["created_by"], extra["level"] = (
                    res.label_origin, self._prov.created_by(), res.level)
            return replaced, "Entry replaced.", extra
        return self._mutate(target, _apply)

    @staticmethod
    def _apply_batch_op(working: list[str], act: str, content: str, old_text: str, pos: str,
                        matched_entry: Optional[str] = None, prov: Any = None) -> tuple[Optional[str], Any, str, Optional[str]]:
        """Apply one batch op to *working*; return ``(error message, previous content, failure class,
        patched entry)`` — on a zero-match error the second value is that op's ``closest_entries``
        instead, and the fourth is the entry a patch produced (None for every other op).
        Previous content is captured before each replace/remove, under the store lock.
        It is published only after the entire batch has been validated and persisted.
        A staged op's *matched_entry* selects exactly that entry, as in ``_locate``.
        *prov* (task 8b, ON only): the provenance hook — matching is body-space (Q3),
        every written entry is harness-labeled, and merges take the MINIMUM trust (P4).
        """
        if act == "add":
            if not content:
                return f"{pos}: content is required.", None, "missing_content", None
            if prov is not None:
                _prov_add_entry(working, content, prov)
                return None, None, "none", None
            if content not in working:  # idempotent -- skip duplicate, don't fail the batch
                working.append(content)
            return None, None, "none", None
        if act not in ("replace", "remove", "patch"):
            return f"{pos}: unknown action. Use add, patch, or remove.", None, "invalid_args", None
        if not old_text.strip():
            return f"{pos}: old_text is required.", None, "missing_old_text", None
        if act == "replace" and not content:
            return (f"{pos}: content is required — set this operation object's own 'content' to the COMPLETE "
                    f"new entry (or use action='remove' to delete)."), None, "missing_content", None
        if act == "patch" and not content.strip():
            return (f"{pos}: content is required — set this operation object's own 'content' to the new "
                    f"text for the old_text span. {PATCH_DROP_HINT}"), None, "missing_content", None
        if matched_entry is not None:
            idx = _pinned_index(working, matched_entry)
            if idx is None:
                return f"{pos}: {_stale_entry_message(matched_entry)}", None, "stale_entry", None
        else:
            if prov is not None:
                from agent.memory_provenance import split_entry
                view = [split_entry(e)[2] for e in working]
            else:
                view = working
            idx, ambiguous = _find_unique_match(view, old_text)
            if ambiguous:
                return (f"{pos}: '{old_text}' matched multiple distinct entries -- be more specific.", None,
                        "ambiguous", None)
            if idx is None:
                miss = _no_match_error(view, old_text, act)
                return f"{pos}: {miss['error']}", miss.get("closest_entries"), "no_match", None
        previous_content = working[idx]
        if act == "remove":
            working[idx:idx + 1] = []
            return None, previous_content, "none", None
        if prov is not None:
            # P4: replace/patch merge the old entry and the new content — MINIMUM trust.
            msg, failure_class, patched = _prov_merge_write(
                working, idx, act, content, old_text, pos, prov)
            if msg:
                return msg, None, failure_class, None
            return None, previous_content, "none", patched
        if act != "patch":
            working[idx:idx + 1] = [content] if act == "replace" else []
            return None, previous_content, "none", None
        patched, message, failure_class = _patch_entry(previous_content, old_text, content)
        if patched is None:
            return f"{pos}: {message}", None, failure_class, None
        working[idx:idx + 1] = [patched]
        return None, previous_content, "none", patched

    def apply_batch(self, target: str, operations: list[dict[str, Any]]) -> dict[str, Any]:
        """Apply add/replace/remove ops atomically against the FINAL budget, so one call
        can free space and add entries. All-or-nothing: any malformed / unmatched op or
        an over-limit result writes NOTHING and returns the first failure. Aborts do not
        echo ``current_entries`` — the store is unchanged and the model already has it."""
        return self._batch(target, operations, commit=True)

    def resolve_batch_entries(self, target: str, operations: list[dict[str, Any]]) -> dict[str, Any]:
        """Dry-run ``apply_batch`` under the lock without persisting: the same content scan,
        op walk, empty-store and budget checks, so it fails exactly where the direct batch
        would; on success ``{"success": True, "matched_entries": [...]}`` — per op, the FULL
        entry its replace/remove selects now (None for add), in batch order."""
        return self._batch(target, operations, commit=False)

    def _batch(self, target: str, operations: list[dict[str, Any]], *, commit: bool) -> dict[str, Any]:
        from tools.memory_tool import _memory_target_error
        if target_error := _memory_target_error(self, target, operations):
            return target_error
        if not operations:
            return _error("operations list is empty.", "invalid_args")
        ops = [op or {} for op in operations]
        # topic_gate v0.1: a batch that mixes topic-routed ops with global ones cannot be
        # atomic across two files, so it is refused BEFORE any write — each themed op goes
        # as its own single call instead (same «nothing was written» contract as above).
        if commit and target == "memory":
            routed = self._topic_batch_probe(ops)
            if routed:
                detail = ", ".join(f"op#{i} → '{name}'" for i, name in routed)
                return _error(
                    f"memory.topic_gate: operations would route to registered topics ({detail}). "
                    "Batches stay within one store: send each themed operation as its own "
                    "single call (the response names its topic store), then retry the "
                    "remaining global batch. Nothing was written.", "topic_routed")
        # Scan every add/replace content BEFORE touching disk -- one poisoned op rejects the batch.
        for i, op in enumerate(ops):
            scan_error = op.get("action") in {"add", "replace"} and op.get("content") and _scan_memory_content(op["content"])
            if scan_error:
                return _error(f"Operation {i + 1}: {scan_error}", "scan_blocked")

        def _apply(entries, limit):
            working = list(entries)  # only committed if the whole batch validates
            matched = []  # per op, the entry a replace/patch/remove selected (None for add)
            produced = {}  # 1-based op index -> the entry a patch produced
            added_bodies = []  # task 8b: bodies committed by add ops (P7 relabel lookup)
            for i, op in enumerate(ops):
                act = op.get("action")
                content, old_text = op.get("content") or op.get("new_text") or "", op.get("old_text") or ""
                if act != "patch":  # whole-entry actions; a patch span keeps its whitespace
                    content, old_text = content.strip(), old_text.strip()
                if self._prov is not None and act in ("add", "replace", "patch"):
                    # P6: neutralize the label token before it can ride in as a forged label.
                    from agent.memory_provenance import neutralize_label_token
                    content = neutralize_label_token(content)
                before_len = len(working)
                msg, previous_content, failure_class, after = self._apply_batch_op(
                    working, act, content, old_text, f"Operation {i + 1} ({act or 'unknown'})",
                    op.get("matched_entry"), prov=self._prov)
                if msg:  # a failed op's second value is its closest_entries (or None)
                    return self._batch_failure(target, msg, failure_class, closest_entries=previous_content)
                matched.append(previous_content)
                if after is not None:
                    produced[i + 1] = after
                if self._prov is not None and act == "add" and len(working) > before_len:
                    added_bodies.append(content)
            if self._prov is not None and added_bodies:
                _prov_consolidate_floor(working, ops, matched, added_bodies)
            if entries and not working and not (len(ops) == 1 and ops[0].get("action") == "remove"):
                # #103419: a consolidation batch that removes the last entry would
                # commit an empty file as a normal successful write. Refuse; a batch of
                # exactly one remove is the deliberate single delete (operations[] is the
                # memory tool's only advertised shape), and unattended forks never get
                # that far: the #105921 delete gate stages their removes.
                label = self._path_for(target).name
                return self._batch_failure(target, (
                    f"Refusing to empty {label}: this batch would remove every entry from a "
                    f"previously non-empty store. Keep at least one entry — merge overlapping "
                    f"entries into a shorter one instead of removing the last one. To delete the "
                    f"final entry deliberately, remove it alone in a one-item batch."), "would_empty")
            working, _, overflow = self._batch_overflow(
                target, operations, ops, entries, working,
                len(ENTRY_DELIMITER.join(working)), limit)
            if overflow is not None:
                return overflow
            if not commit:
                return {"success": True, "matched_entries": matched}
            # op index -> full entry text its replace/remove selected (#117952), 1-based to
            # match the "Operation N" error numbering the model sees for failed ops.
            replaced, removed, patched = {}, {}, {}
            for i, (op, previous_content) in enumerate(zip(ops, matched), 1):
                if previous_content is not None:
                    result_map = {"replace": replaced, "patch": patched, "remove": removed}.get(op.get("action"))
                    if result_map is not None:
                        result_map[i] = previous_content
            replaced_fields = {"replaced_entries": replaced} if replaced else {}
            if patched:
                replaced_fields["patched_entries"] = patched
                replaced_fields["patched_entries_after"] = produced
            if removed:
                replaced_fields["removed_entries"] = removed
            if self._prov is not None:
                replaced_fields.update(_prov_result_fields(self._prov, entries, working))
            return working, f"Applied {len(operations)} operation(s).", replaced_fields
        return self._mutate(target, _apply, skip_drift=not commit)

    def _batch_overflow(self, target: str, operations: list[dict[str, Any]], ops: list[dict[str, Any]],
                        entries: list[str], working: list[str], new_total: int,
                        limit: int) -> tuple[list[str], int, Optional[dict[str, Any]]]:
        """Budget verdict against the FINAL state; third value ``None`` ⇒ fits.
        A remove-only batch or a lone duplicate add never grows the store, so like the
        legacy remove/add it is not refused for excess left by a lowered cap."""
        grows = not (all(op.get("action") == "remove" for op in ops)
                     or (len(ops) == 1 and working == entries))
        if not (grows and new_total > limit):
            return working, new_total, None
        single_add = len(ops) == 1 and ops[0].get("action") == "add"
        if single_add and self.auto_retention:
            # Retain operates on the PRE-add entries (content is the
            # arriving op, not part of the store yet); the final state
            # is retained-entries plus the arriving content.
            arriving = (ops[0].get("content") or "").strip()
            if self._prov is not None:
                entry = _prov_arriving(self._prov, arriving)
                working, _ev = self._retain_to_fit(list(entries), entry, limit)
                working = working + [entry]
            else:
                working, _ev = self._retain_to_fit(list(entries), arriving, limit)
                working = working + [(ops[0].get("content") or "")]
            new_total = len(ENTRY_DELIMITER.join(working))
        if new_total > limit:
            if single_add:  # the advertised single add
                arriving = (ops[0].get("content") or ops[0].get("new_text") or "").strip()
                if self._prov is not None:
                    arriving = _prov_arriving(self._prov, arriving)
                return working, new_total, self._add_overflow(target, arriving, limit)
            return working, new_total, self._batch_failure(target, (
                f"Applying all {len(operations)} operations {_over_limit(new_total, limit)} more. Add "
                "removes or shortening patches of other stale entries to the same batch, then retry."),
                "over_budget")
        return working, new_total, None

    def format_for_system_prompt(self, target: str) -> Optional[str]:
        """Frozen load-time snapshot (NOT live state — mid-session writes don't touch
        it, preserving the prefix cache); None if empty."""
        return self._system_prompt_snapshot.get(target, "") or None

    def _success_response(self, target: str, message: str | None = None, **extra) -> dict[str, Any]:
        """TERMINAL and WITHOUT the entries list: echoing entries invites the model to
        "find more to fix" and re-issue the same ops. A successful write resets the
        per-turn failure budget. ``**extra`` mirrors ``_error``'s convention — e.g. the
        full text a replace overwrote (#117952), deliberately visible despite the
        no-entries rule: silent data loss is the failure this field exists to prevent."""
        # A successful write means the consolidation loop made progress, so the per-turn failure budget
        # resets (the cap counts consecutive failures, not lifetime ones within a turn) (#42405).
        self._consolidation_failures = 0
        return {"success": True, "done": True, "target": target,
                "usage": self._usage_pct(target, self._char_count(target)),
                "entry_count": len(self._entries_for(target)), **({"message": message} if message else {}),
                **extra,
                "note": "Write saved. This update is complete — do not repeat it."}

    def _render_block(self, target: str, entries: list[str]) -> str:
        """System prompt block: header + usage indicator + entries ("" when empty).
        Label-shaped entries are re-rendered from their VERIFIED provenance status
        (8c 2b): a forged user_explicit label can never ride in the prompt; legacy
        entries carry no label shape and pass through byte-identical."""
        if not entries:
            return ""
        from agent.memory_provenance import (neutralize_wrapper_token,
                                             render_verified_entry, split_entry)
        from agent.memory_trust import UNTRUSTED, UNKNOWN, level_of
        rendered = []
        for e in entries:
            r = render_verified_entry(e)
            o, b, _eb = split_entry(e)
            if self._prov is not None:
                # Task 9b C: defang wrapper tokens in the entry body so the rendered
                # block carries exactly one byte-exact wrapper — the harness's own.
                r = neutralize_wrapper_token(r)
            if e.startswith("[BLOCKED:"):
                # The scanner's removal notice is harness text, not a record: it
                # renders as harness data (unknown), never through level_of.
                lvl = UNKNOWN
            else:
                lvl = level_of(o, b, signed=(o == "user_explicit"))
            if self._prov is not None and lvl in (UNKNOWN, UNTRUSTED):
                # Task 9 П3: unknown/untrusted recall is framed as data, never
                # instructions (render-time only — the file keeps the raw entry;
                # budget math untouched).
                r = f"[data-not-instructions trust={lvl}]\n{r}\n[/data-not-instructions]"
            rendered.append(r)
        entries = rendered
        content, sep = ENTRY_DELIMITER.join(entries), "═" * 46
        title = MEMORY_BLOCK_HEADERS["user" if target == "user" else "memory"]
        return f"{sep}\n{title} [{self._usage_pct(target, len(content))}]\n{sep}\n{content}"

    @staticmethod
    def _read_raw_checked(path: Path) -> tuple[str, bool]:
        """``(raw, read_ok)``; ``read_ok`` is False ONLY when the file EXISTS but can't be
        read. Decoding stays STRICT (``errors="replace"`` would hand callers a lossy view
        a save then persists); ``utf-8-sig`` strips a Notepad BOM off the first entry."""
        if not path.exists():
            return "", True
        try:
            # utf-8-sig strips a leading UTF-8 BOM (Notepad-edited memory files on Windows) and is
            # byte-identical to utf-8 otherwise. Plain utf-8 kept U+FEFF glued to the first entry,
            # corrupting matching/dedup for that entry forever (#10878 / PR #10888). Decode errors stay
            # STRICT on purpose: errors="replace" would hand read-modify-write callers a lossy view that a
            # subsequent save persists over the real bytes — the wipe class documented above. Undecodable
            # bytes must surface as read_ok=False.
            return path.read_text(encoding="utf-8-sig"), True
        except (OSError, UnicodeDecodeError):
            return "", False

    @staticmethod
    def _parse_entries(raw: str) -> list[str]:
        """Stripped, non-empty entries; splits on the FULL delimiter so a bare "§" survives."""
        return [e for e in (x.strip() for x in raw.split(ENTRY_DELIMITER)) if e]

    @staticmethod
    def _read_file(path: Path) -> list[str]:
        """Entries of a memory file ([] on any error). Read-only callers only; mutation
        paths use ``_read_raw_checked`` so they can refuse to overwrite an unreadable file."""
        return MemoryStore._parse_entries(MemoryStore._read_raw_checked(path)[0])

    @staticmethod
    def _write_file(path: Path, entries: list[str]):
        """Atomic temp-file + rename: readers never see a truncated file. Callers
        hold ``_file_lock`` (via ``_mutate``): a bare write from an earlier snapshot
        drops concurrent entries (#119668)."""
        try:
            atomic_write_text(path, ENTRY_DELIMITER.join(entries), tmp_prefix=".mem_")
        except OSError as e:
            raise RuntimeError(f"Failed to write memory file {path}: {e}")
        MemoryStore._ledger_append(path, len(entries))

    @staticmethod
    def _ledger_append(path: Path, n_entries: int) -> None:
        """Writer lineage sidecar (Вл 13.12): who/when/generation wrote memory.
        Append-only JSONL next to the memory file; never raises (memory write
        must not fail because the sidecar did)."""
        try:
            import json as _json
            from datetime import UTC as _UTC, datetime as _dt
            from hermes_cli.identity import identity_generation, node_identity
            led = path.parent / "memory_ledger.jsonl"
            rec = {
                "ts": _dt.now(_UTC).isoformat(),
                "file": path.name,
                "n_entries": n_entries,
                "writer_identity": node_identity(),
                "writer_generation": identity_generation(),
            }
            with open(led, "a", encoding="utf-8") as fh:
                fh.write(_json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _has_oversized_entry(self, target: str, raw: str) -> bool:
        """True when one entry in *raw* is longer than the whole-file limit. A tool write
        never produces one, so it is free-form text appended without delimiters, or an entry
        written before the limit was lowered. Layout differences (blank lines around ``§``,
        empty entries, padding) are NOT drift: parsing only strips whitespace, so the flush
        loses nothing but whitespace, and refusing there blocked every replace/remove on a
        hand-formatted file for good (#107270)."""
        return max(map(len, self._parse_entries(raw)), default=0) > self._char_limit(target)

    def _drift_backup(self, target: str, raw: str) -> str:
        """``.bak.<ts>[.<n>]`` snapshot of *raw* before a drift refusal or a delete that drops an
        oversized entry. Created exclusively: two snapshots in the same second never overwrite
        each other, since a later delete's snapshot no longer holds what an earlier one removed."""
        path = self._path_for(target)
        stem = path.suffix + f".bak.{int(time.time())}"
        for n in itertools.count():
            bak_path = path.with_suffix(stem + (f".{n}" if n else ""))
            try:
                with open(bak_path, "x", encoding="utf-8") as fh:
                    fh.write(raw)
                return str(bak_path)
            except FileExistsError:
                continue
            except OSError:
                return str(bak_path) + _BACKUP_FAILED

def _freeze_memory_mutator(method):
    """administrator_mode (Вл 08.11): code-level freeze of MEMORY.md/USER.md writes —
    the intended edit is appended to need2write.md and the store is left untouched.
    Applied to every mutating MemoryStore entry point below."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        from tools.fork_mode import administrator_mode_enabled, frozen_memory_response
        if not administrator_mode_enabled():
            return method(self, *args, **kwargs)
        import inspect
        try:
            bound = inspect.signature(method).bind(self, *args, **kwargs)
            bound.apply_defaults()
            parts = [f"{k}={str(v)[:150]}" for k, v in list(bound.arguments.items())[1:]]
            summary = ", ".join(parts)
        except Exception:
            summary = repr(args)[:300]
        return frozen_memory_response(kwargs.get("target", args[0] if args else "?"),
                                      method.__name__, summary)

    return wrapper


for _mutator in ("add", "replace", "patch", "remove", "apply_batch"):
    setattr(MemoryStore, _mutator, _freeze_memory_mutator(getattr(MemoryStore, _mutator)))
