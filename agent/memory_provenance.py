"""Task 8b: structural provenance labels for built-in memory entries (MEMORY.md/USER.md).

Contract (tests/agent/test_memory_provenance.py):
- Flag ``memory_provenance.enabled`` default OFF (INERT), fail-closed: every seam is a
  zero-work passthrough — store files byte-identical, no label lines, no metadata fields.
- ON: each entry is ``"[hermes-memory origin=<o> by=<c>]\\n<body>"``. The parser is a
  byte-exact first-line pin (:data:`LABEL_RE`): case, zero-width chars, soft hyphens and
  multiline near-misses are inert content, never a label. Writes neutralize the ASCII
  token inside content (:func:`neutralize_label_token`, P6), so the only byte-exact
  labels in a store are harness-rendered.
- Trust rank: user_explicit(2) > agent_inferred(1) > external_derived(0); ``unknown``
  (unreviewed legacy) is the conservative floor that wins any merge. Every merge takes
  the MINIMUM — no operation raises trust (P4/P7).
- ``user_explicit`` / ``by=user`` requires an Ed25519 signature from the selected
  trust anchor (:mod:`agent.memory_anchor`, 8d phase 2): ``hermes memory trust
  promote`` runs the signer per entry and relabels only what it signed; read-time
  verification (:func:`split_entry`) downgrades every unsigned, forged, revoked or
  persona-mismatched ``user_explicit`` label to ``unknown``. The signed tuple is
  v2 (scheme ‖ persona ‖ sha256(body) ‖ origin — :func:`signed_payload`); there is
  no v1: an unrecognized format is unknown through fail-closed verification. The
  library itself never promotes.
- External window (P2): harness-observed external tool results (baseline/З5 untrusted
  wrap, З5b label with a known source, delegate tool_trace with a non-unknown category)
  open ``agent._memory_external_window``; new content resolves external_derived until
  the next HUMAN message clears the window (:func:`clear_external_window`).
- Labels are charged to the char budget (P5) — the store accounts full entry strings.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)

PROVENANCE_PREFIX = "[hermes-memory"
ORIGINS = ("user_explicit", "agent_inferred", "external_derived", "unknown")
# Writer domain (what a live write can attribute itself to); "user"/"unrecorded" are
# label-only values written by the human channel and by the unlabeled-legacy parser.
WRITER_DOMAIN = ("assistant_tool", "background_review", "curator", "side_question")
CREATED_BY_DOMAIN = WRITER_DOMAIN + ("user", "unrecorded")
_ORIGIN_RANK = {"user_explicit": 2, "agent_inferred": 1, "external_derived": 0, "unknown": 0}
# Task 10b П1: the З8 origin → З9/З10 trust-level table — the single source of truth.
# Recall (tools.memory_tool_store) and consolidation (agent.memory_trust) read this
# constant; nothing restates the mapping. Rank function: _ORIGIN_RANK (higher = more
# trusted). The level strings are agent.memory_trust's vocabulary — that module
# imports this table, never the reverse.
ORIGIN_TRUST_MAP: dict[str, str] = {
    "user_explicit": "trusted",
    "agent_inferred": "unknown",
    "external_derived": "untrusted",
    "unknown": "unknown",
}

LABEL_RE = re.compile(
    r"^\[hermes-memory origin=(agent_inferred|external_derived|unknown)"
    r" by=(assistant_tool|background_review|curator|side_question|user|unrecorded)\]$")
# user_explicit is signature-gated (8c 2b): only a byte-exact signed label parses as
# user_explicit, and only after read-time verification against the root-owned pubkey.
SIGNED_LABEL_RE = re.compile(
    r"^\[hermes-memory origin=user_explicit by=user sig=([A-Za-z0-9_-]{86})\]$")
# Byte-exact forged user_explicit shapes (unsigned / malformed sig): stripped to
# unknown — the label line never rides in as body content.
FORGED_USER_LABEL_RE = re.compile(
    r"^\[hermes-memory origin=user_explicit by=user( sig=[^\]]*)?\]$")
# Task 9 П4: signed entries carry the lossless origin union (origins= field) — the
# label shape is still byte-exact; the v2 signature tuple is EXTENDED (signed_payload_ext),
# legacy signed_payload bytes are FROZEN (8e pin).
SIGNED_ORIGINS_LABEL_RE = re.compile(
    r"^\[hermes-memory origin=user_explicit by=user origins=([A-Za-z_]+(?:,[A-Za-z_]+)*)"
    r" sig=([A-Za-z0-9_-]{86})\]$")
# Unsigned origins label: one of the byte-exact label shapes; origins tokens are
# word-only (NUL/whitespace can never be inside a token, so the field cannot absorb
# a delimiter and re-frame the label line).
ORIGINS_LABEL_RE = re.compile(
    r"^\[hermes-memory origin=(agent_inferred|external_derived|unknown)"
    r" by=(assistant_tool|background_review|curator|side_question|user|unrecorded)"
    r" origins=([A-Za-z_]+(?:,[A-Za-z_]+)*)\]$")


def enabled() -> bool:
    """``memory_provenance.enabled`` — default OFF (INERT), fail-closed."""
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly() or {}
        block = cfg.get("memory_provenance") or {}
        return bool(block.get("enabled"))
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: an unreadable config must never silently ENABLE provenance tracking; default OFF is the safe state
        return False


def render_label(origin: str, created_by: str) -> str:
    if origin not in ORIGINS or created_by not in CREATED_BY_DOMAIN:
        raise ValueError(f"invalid provenance label: origin={origin!r} by={created_by!r}")
    return f"{PROVENANCE_PREFIX} origin={origin} by={created_by}]"


def split_entry(entry: Any) -> tuple[str, str, str]:
    """``(origin, created_by, body)``. The label must be the exact first line:
    ``user_explicit`` additionally requires a valid root signature over the body
    (8c 2b read-time verification — forged or revoked ⇒ ``unknown``); other
    byte-exact labels parse as-is; anything else parses as unlabeled content."""
    if not isinstance(entry, str):
        return "unknown", "unrecorded", entry
    first, sep, rest = entry.partition("\n")
    if not sep:
        return "unknown", "unrecorded", entry
    if (m := SIGNED_LABEL_RE.match(first)):
        if _verify_user_explicit(m.group(1), rest):
            return "user_explicit", "user", rest
        return "unknown", "unrecorded", rest
    if (m := SIGNED_ORIGINS_LABEL_RE.match(first)):
        if _verify_user_explicit(m.group(2), rest, tuple(m.group(1).split(","))):
            return "user_explicit", "user", rest
        return "unknown", "unrecorded", rest
    if (m := LABEL_RE.match(first)):
        return m.group(1), m.group(2), rest
    if (m := ORIGINS_LABEL_RE.match(first)):
        return m.group(1), m.group(2), rest
    if FORGED_USER_LABEL_RE.match(first):
        return "unknown", "unrecorded", rest
    return "unknown", "unrecorded", entry


def min_origin(*origins: str) -> str:
    """Minimum trust of the constituents; unknown (unreviewed legacy) is the floor."""
    if not origins:
        return "unknown"
    if "unknown" in origins:
        return "unknown"
    return min(origins, key=lambda o: _ORIGIN_RANK[o])


# ── 8d phase 2: the trust anchor (signature verification, read-time) ───────
# The verifying key comes from the selected anchor provider
# (:mod:`agent.memory_anchor`): system (root-owned /etc path) > agency marker
# (stub) > home ($HERMES_HOME/trust, cooperative). The system-anchor constants
# below stay the wiring point — SystemAnchor reads them at call time, so the
# test seam and П1 (re-read per check, no cached key) are unchanged. The v2
# scheme binds (persona ‖ sha256(body) ‖ origin) so a signature is valid for
# exactly one body in exactly one persona, forever non-transferable. Fail-closed
# everywhere: no anchor, missing file, wrong owner, unparsable PEM, bad encoding,
# crypto error ⇒ unknown.

PUBKEY_PATH = "/etc/hermes/memory-trust.pub"
REVOKED_PATH = "/etc/hermes/memory-trust/revoked"
_SCHEME_V2 = b"hermes-memory-prov-v2\x00"
_SIG_B64_RE = re.compile(r"^[A-Za-z0-9_-]{86}$")


def _pubkey_file_ok(st: Any) -> bool:
    """Trust-anchor hygiene: regular file, root-owned, not group/other-writable.
    Tests swap this seam by monkeypatch; production never takes a key path from a
    caller, env or config."""
    import stat as _stat
    return _stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not (st.st_mode & 0o022)


def current_persona_id() -> str:
    """The persona the VERIFIER runs as: the profile name owning HERMES_HOME,
    else ``"default"``. Never taken from the record — that is the whole point
    of the v2 binding (design §5). Comment: later this becomes the agency
    layer's position_id (:func:`agent.agency_client.get_position`)."""
    from hermes_constants import get_hermes_home, profile_name_for_home
    return profile_name_for_home(get_hermes_home()) or "default"


def signed_payload(persona_id: str, body: str) -> bytes:
    """The v2 signed tuple: scheme ‖ len(persona_id) ‖ persona_id ‖ sha256(body)
    ‖ origin (byte-identical construction in scripts/memory-sign-tool.py — the
    standalone signer cannot import this module).

    Format bounds (8e finding 1): persona_id is length-prefixed (the only
    variable-length field); body enters only as a fixed-width hex digest and
    origin is the fixed constant ``user_explicit`` — so no field can absorb a
    delimiter and re-frame the tuple. Boundary test:
    ``test_origin_is_constant_tail_persona_is_length_prefixed``
    (tests/agent/test_memory_trust_audit.py)."""
    pid = persona_id.encode("utf-8")
    return (_SCHEME_V2 + str(len(pid)).encode("ascii") + b":" + pid + b"\x00"
            + hashlib.sha256(body.encode("utf-8")).hexdigest().encode("ascii")
            + b"\x00user_explicit")


def signed_payload_ext(persona_id: str, body: str, origins: Sequence[str]) -> bytes:
    """Task 9 П4: the v2 tuple extended with the lossless origin union. Every field is
    length-prefixed (persona, each origin, blob), so no field can absorb a delimiter and
    re-frame the tuple — injective on (persona, body-hash, origins) including NUL/unicode
    origins. Legacy :func:`signed_payload` bytes stay FROZEN (8e pin)."""
    pid = persona_id.encode("utf-8")
    blob = b"".join(
        str(len(o.encode("utf-8"))).encode("ascii") + b":" + o.encode("utf-8") + b"\x00"
        for o in origins)
    return (_SCHEME_V2 + b"ext\x00"
            + str(len(pid)).encode("ascii") + b":" + pid + b"\x00"
            + hashlib.sha256(body.encode("utf-8")).hexdigest().encode("ascii") + b"\x00"
            + str(len(blob)).encode("ascii") + b":" + blob)


def _persona_known(persona_id: str) -> bool:
    """Registry gate (design §5): when ``$HERMES_HOME/trust/personas.json``
    exists, the current persona must be listed; an absent registry skips the
    check, an unparsable one fails closed."""
    from hermes_constants import get_hermes_home
    reg = Path(get_hermes_home()) / "trust" / "personas.json"
    if not reg.exists():
        return True
    try:
        data = json.loads(reg.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if isinstance(data, dict):
        data = data.get("personas")
    if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
        return False
    return persona_id in data


def _verify_user_explicit(sig_b64: str, body: str,
                          origins: Optional[Sequence[str]] = None) -> bool:
    """Verify a user_explicit signature over exactly the v2 tuple
    (:func:`signed_payload`) under the selected anchor's key, for the
    CURRENT persona — a signature made under another persona is unknown.
    ``origins`` given ⇒ the extended tuple (:func:`signed_payload_ext`)."""
    if not _SIG_B64_RE.match(sig_b64):
        return False
    persona_id = current_persona_id()
    if not _persona_known(persona_id):
        return False
    from agent.memory_anchor import AnchorNotConfigured, select_provider
    try:
        provider = select_provider()
        pub_pem = provider.get_public_key()
    except AnchorNotConfigured:
        return False
    import base64
    try:
        from cryptography.hazmat.primitives import serialization
        pub = serialization.load_pem_public_key(pub_pem)
    except Exception:  # health: allow BLE001 -- key boundary: any parse failure is a refusal, never a crash
        return False
    body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if provider.is_revoked(persona_id, body_hash):
        return False
    try:
        sig = base64.urlsafe_b64decode(sig_b64 + "=" * (-len(sig_b64) % 4))
        if len(sig) != 64:
            return False
        pub.verify(sig, signed_payload_ext(persona_id, body, origins)
                   if origins is not None else signed_payload(persona_id, body))
        return True
    except Exception:  # health: allow BLE001 -- verification boundary: a bad key/sig/decode error IS a refusal, not a crash
        return False


def signed_label(sig_b64: str) -> str:
    """The byte-exact signed label line; ValueError on any non-shape (the CLI writer
    must never be able to produce an unparsable label)."""
    if not _SIG_B64_RE.match(sig_b64):
        raise ValueError(f"invalid signature encoding: {sig_b64!r}")
    return f"{PROVENANCE_PREFIX} origin=user_explicit by=user sig={sig_b64}]"


def entry_origins(entry: str) -> tuple[str, ...]:
    """The entry's lossless origins union: an origins=/signed-origins label carries it
    verbatim; otherwise the single verified origin IS the union."""
    if not isinstance(entry, str):
        return ()
    first, sep, _rest = entry.partition("\n")
    if sep:
        if (m := ORIGINS_LABEL_RE.match(first)):  # groups: origin, by, origins
            return tuple(m.group(3).split(","))
        if (m := SIGNED_ORIGINS_LABEL_RE.match(first)):  # groups: origins, sig
            return tuple(m.group(1).split(","))
    return (split_entry(entry)[0],)


def render_merge_label(origin: str, created_by: str, origins: Sequence[str],
                       sig: Optional[str]) -> str:
    """Task 9 П2: render a merged record's label from code-computed metadata. A sig
    requires the signed-origins shape; a single origin equal to the label origin is the
    plain label (byte-identical to 8b); anything else carries the origins union."""
    if sig is not None:
        if not _SIG_B64_RE.match(sig):
            raise ValueError(f"invalid signature encoding: {sig!r}")
        return (f"{PROVENANCE_PREFIX} origin=user_explicit by=user "
                f"origins={','.join(origins)} sig={sig}]")
    render_label(origin, created_by)  # shape validation
    uniq = tuple(dict.fromkeys(origins))
    if len(uniq) == 1 and uniq[0] == origin:
        return render_label(origin, created_by)
    return (f"{PROVENANCE_PREFIX} origin={origin} by={created_by} "
            f"origins={','.join(uniq)}]")


def render_verified_entry(entry: str) -> str:
    """Store render seam (8c 2b + task 9 П4): label-shaped entries are re-rendered from
    their VERIFIED status (valid sig ⇒ user_explicit, forged/revoked ⇒ unknown); valid
    labels — including origins= shapes — ride byte-identical; legacy and near-miss
    content passes through byte-identical."""
    if not isinstance(entry, str):
        return entry
    first, sep, rest = entry.partition("\n")
    if not sep or not (first.startswith(PROVENANCE_PREFIX) and first.endswith("]")):
        return entry
    suffix = "\n" + rest if rest else ""
    if (m := SIGNED_LABEL_RE.match(first)):
        ok = _verify_user_explicit(m.group(1), rest)
        return render_label("user_explicit" if ok else "unknown",
                            "user" if ok else "unrecorded") + suffix
    if (m := SIGNED_ORIGINS_LABEL_RE.match(first)):
        if _verify_user_explicit(m.group(2), rest, tuple(m.group(1).split(","))):
            return entry  # verified: the sig rides as-is (same bytes)
        return render_label("unknown", "unrecorded") + suffix
    if LABEL_RE.match(first) or ORIGINS_LABEL_RE.match(first):
        return entry  # valid plain/origins label: rides byte-identical (origins= preserved)
    if FORGED_USER_LABEL_RE.match(first):
        return render_label("unknown", "unrecorded") + suffix
    return entry  # label-shaped, not a known shape: pass through byte-identical

# ── P6: label forgery is inert ─────────────────────────────────────────────
# The parser accepts ONE byte-exact first-line shape, so case/zero-width/soft-hyphen/
# multiline near-misses never parse. What they cannot do is ride in as content that a
# LATER byte-exact write could complete: every write neutralizes the token itself (soft
# hyphen + zero-width runners removed), so no byte-exact forged label ever enters the
# store from model content. Pattern modeled on tool_dispatch_helpers._neutralize_delimiters.

_ZW = "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff"
_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
_LABEL_TOKEN_RE = re.compile(
    r"\[" + f"[{_ZW}]" + r"*hermes" + f"[{_ZW}]" + r"*[" + re.escape(_DASHES) + r"]"
    + f"[{_ZW}]" + r"*memory",
    re.IGNORECASE)
_SIG_TOKEN_RE = re.compile(r"\bsig=", re.IGNORECASE)


def neutralize_label_token(text: str) -> str:
    """Defang ``[hermes-memory`` tokens and ``sig=`` markers inside written content:
    soft hyphen replaces the hyphen, zero-width runners are dropped — readable,
    non-matching, unparseable. ``sig=`` gets the same treatment (8c 2b): a signature
    field can never ride in as content for a later write to complete."""
    def _sub(m: re.Match) -> str:
        core = re.sub(f"[{_ZW}]", "", m.group(0))
        for d in _DASHES:
            core = core.replace(d, "\u2011")
        return core
    text = _LABEL_TOKEN_RE.sub(_sub, text)
    return _SIG_TOKEN_RE.sub("s\u00adig=", text)


# Task 9b C: the wrapper is the only byte-exact token in a rendered block. A model
# that writes a data-not-instructions token (exact, nested, multiline, case-variant,
# or zero-width) must not be able to re-frame the block or leak a readable trust=
# field. Defense in depth for the exact/case variants; zero-width variants are
# already rejected by the threat scanner at load (INVISIBLE_CHARS).
_WRAPPER_TOKEN_RE = re.compile(
    r"\[" + f"[{_ZW}]" + r"*/?data"
    + f"[{_ZW}]" + r"*[" + re.escape(_DASHES) + r"]"
    + f"[{_ZW}]" + r"*not"
    + f"[{_ZW}]" + r"*[" + re.escape(_DASHES) + r"]"
    + f"[{_ZW}]" + r"*instructions",
    re.IGNORECASE)


def neutralize_wrapper_token(text: str) -> str:
    """Defang data-not-instructions wrapper tokens in content: soft hyphen replaces
    every dash, zero-width runners are dropped — a rendered block then carries
    exactly one byte-exact wrapper (the harness's own), and a forged token is
    readable-but-inert content that never matches the byte-exact shape."""
    def _sub(m: re.Match) -> str:
        core = re.sub(f"[{_ZW}]", "", m.group(0))
        for d in _DASHES:
            core = core.replace(d, "\u2011")
        return core
    return _WRAPPER_TOKEN_RE.sub(_sub, text)


def note_flag_canary(path: Any) -> None:
    """Best-effort flag-change canary (8c 2b §7): ``memories/.prov-flag`` records the
    last seen ``memory_provenance.enabled`` value; a change warns so the human sees
    the trust state moved. A terminal can delete the file — detection is
    best-effort and never blocks a load."""
    try:
        canary = Path(path).parent / ".prov-flag"
        current = "true" if enabled() else "false"
        try:
            recorded = canary.read_text(encoding="utf-8").strip()
        except OSError:
            recorded = None
        if recorded is not None and recorded != current:
            logger.warning(
                "memory_provenance.enabled changed (%s -> %s) — memory trust state moved",
                recorded, current)
        canary.write_text(current + "\n", encoding="utf-8")
    except Exception:  # health: allow BLE001, S110 -- canary is best-effort observation; a failed read/write must never break store load
        pass


# ── P2: external window ────────────────────────────────────────────────────

_PROV_LABEL_RE = re.compile(r"\[hermes-provenance producer=\w+ source=([\w,]+) n=[0-9a-f]{6}\]")
_TOOL_NAME_RE = re.compile(r'"tool"\s*:\s*"(\w+)"')


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(item["text"] for item in content
                         if isinstance(item, dict) and isinstance(item.get("text"), str))
    return ""


def has_external_marker(content: Any) -> bool:
    """Structural external signals in a tool result — harness-written structure only,
    never prose meaning: baseline/З5 untrusted wrap, З5b label with a known source,
    delegate tool_trace with a non-unknown category."""
    text = _result_text(content)
    if not text:
        return False
    if "<untrusted_tool_result" in text:
        return True
    if (m := _PROV_LABEL_RE.search(text)) and m.group(1) != "unknown":
        return True
    if '"tool_trace"' in text:
        from agent.result_provenance import categorize_tool_names
        if categorize_tool_names(_TOOL_NAME_RE.findall(text)) != "unknown":
            return True
    return False


_turn_agent: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "memory_provenance_turn_agent", default=None)


def bind_turn_agent(agent: Any) -> None:
    """Bind the turn agent for :func:`note_external_signal` (turn start seam)."""
    _turn_agent.set(agent)


def note_external_signal(content: Any) -> None:
    """Mark the bound turn agent's external window on a structural external signal.
    Zero-work when the flag is OFF or no agent is bound; doubt marks the window
    (P2: when in doubt, external_derived)."""
    if not enabled():
        return
    agent = _turn_agent.get()
    if agent is None:
        return
    try:
        if has_external_marker(content):
            agent._memory_external_window = True
    except Exception:  # health: allow BLE001 -- P2 fail-closed: an error while marking the external window must itself mark the window (doubt ⇒ external)
        agent._memory_external_window = True  # P2: doubt ⇒ external (fail-closed)


def clear_external_window(agent: Any, turn_author: Optional[dict]) -> None:
    """P2: the window survives bot-to-bot chains; a HUMAN message clears it."""
    if isinstance(turn_author, dict) and turn_author.get("is_bot"):
        return
    try:
        agent._memory_external_window = False
    except Exception:  # health: allow BLE001 -- defensive: a bound object that refuses the attribute must never crash the turn seam
        return


class MemoryProvenance:
    """Store hook (wired only when the flag is ON): resolves origin/created_by for
    every write. ``new_content_origin`` reads the external window; ``created_by`` the
    write-origin attribute the turn/fork set (assistant_tool default)."""

    def __init__(self, agent: Any):
        self._agent = agent

    def new_content_origin(self) -> str:
        try:
            if getattr(self._agent, "_memory_external_window", False):
                return "external_derived"
            if getattr(self._agent, "_memory_untrusted_recall", False):
                return "external_derived"  # task 9 П3: recall of untrusted memory opens the window
            return "agent_inferred"
        except Exception:  # health: allow BLE001 -- fail-closed: an unreadable window attribute resolves to external (P2 doubt ⇒ external)
            return "external_derived"  # P2: doubt ⇒ external (fail-closed)

    def note_untrusted_recall(self, on: bool) -> None:
        """Task 9 П3: the load-time recall state — set False explicitly when no
        untrusted entry was recalled (the window closes with the recall set)."""
        try:
            self._agent._memory_untrusted_recall = bool(on)
        except Exception:  # health: allow BLE001, S110 -- best-effort setter: an unsettable agent attribute must never crash a load
            pass

    def created_by(self) -> str:
        try:
            by = getattr(self._agent, "_memory_write_origin", "") or "assistant_tool"
        except Exception:  # health: allow BLE001 -- fail-closed: an unreadable write-origin attribute resolves to the default writer domain
            by = "assistant_tool"
        return by if by in WRITER_DOMAIN else "assistant_tool"


def store_provenance_hook(agent: Any) -> Any:
    """MemoryStore hook factory: ``None`` when the flag is OFF — the legacy byte-identical
    path. Fail-closed: an error while wiring the hook never breaks agent init."""
    try:
        return MemoryProvenance(agent) if enabled() else None
    except Exception:  # health: allow BLE001 -- fail-closed config boundary: provenance wiring must never break agent init; None keeps the legacy path
        return None


# ── P1/P3: the human review channel ────────────────────────────────────────

def has_label(entry: Any) -> bool:
    """True when the entry's first line is a byte-exact label shape — any origin,
    including demoted forged shapes (a label rode in; the entry is not legacy).
    Unlabeled = no label line at all: legacy content, label-stripped content, or a
    hand-written ``by=unrecorded`` shape. Task 9b B: such entries are untrusted in
    every authority decision while provenance is ON."""
    if not isinstance(entry, str):
        return False
    first, sep, _ = entry.partition("\n")
    if not sep:
        return False
    return bool(LABEL_RE.match(first) or ORIGINS_LABEL_RE.match(first)
                or SIGNED_LABEL_RE.match(first) or SIGNED_ORIGINS_LABEL_RE.match(first)
                or FORGED_USER_LABEL_RE.match(first))


def list_unreviewed(target: str) -> list[dict[str, Any]]:
    """Unlabeled (legacy) entries — index + truncated body: the human review queue.
    A byte-exact label shape is NOT unlabeled even when it declares origin=unknown
    (task 9b B consistency: the review queue is the legacy channel only)."""
    from tools.memory_tool_store import MemoryStore
    path = MemoryStore._path_for(target)
    with MemoryStore._file_lock(path):
        entries = MemoryStore._read_file(path)
    rows: list[dict[str, Any]] = []
    for i, e in enumerate(entries):
        if not has_label(e):
            _, _, body = split_entry(e)
            rows.append({"index": i, "label": "unlabeled", "body": body[:120]})
    return rows

