"""Service-echo guard (TZ-echo self-notice loop, 2026-12-02).

Gateway service lines — queue rails, stale-attempt abort copies, undelivered-reply
notes — return inbound as ordinary human text: from the transport itself or, the
dominant case, from a *peer* gateway of this fork sitting in the same room that
re-ingests the form and answers it (02.12: 773 error-echo sessions in one DM room
while two gateways alternately trained on each other's notices; the echo turns
also minted catalog leases and starved the real workers, and the room drowned in
429s). A service form contains no human request, so on admission it must create
neither a turn nor a session nor a lease, and on delivery a repeated stale notice
must fire once per episode, not once per attempt.

Humans who quote these forms add their own words around the quote — delivery
decoration is stripped before matching and only a pure template is dropped, so
"quoted anger" stays a turn.
"""
from __future__ import annotations

import re
import time

from gateway.service_form import service_form

# Reply decoration a body can arrive wrapped in: the persisted "[Replying to your
# previous message: ...]" block and the Matrix/TG reply-fallback quote lines.
_QUOTE_BLOCK_RE = re.compile(r"\[Replying to your previous message:.*?\]\s*", re.DOTALL)
_REPLY_FALLBACK_LINE_RE = re.compile(
    r"^(?:<@[^:>\n]+:[^\n>]+>|>)[ \t][^\n]*\n(?:[ \t]*\n)*", re.MULTILINE)

# Gateway service forms (with their status emojis), matched against the whole body.
# Each family is named by a stable template id shared with the outbound dedup.
_NOTICE_FAMILIES: list[tuple[str, re.Pattern]] = [
    ("queue-full", re.compile(
        r"[⏳]\s*Too many messages are already waiting[^\n]*")),
    ("queued-next-turn", re.compile(
        r"[⏳❌⚠️]\s*(?:Queued for the next turn|Response not delivered)[^\n]*")),
    ("stale-attempts", re.compile(
        r"[❌⚠️]\s*[^:\n]{0,60}?\s+rejected the request(?:\s+and retrying won't help)?:\s*['\"«]?.*stale attempts[^'\"»\n]*['\"»]?$")),
    # 03.12 live variant (still minting %unresponsive% sessions after the restart):
    # the abort copy without "stale attempts", with or without the status emoji;
    # the 01:31 live fragment drops "the request" and adds a comma
    # ("The request you submitted was rejected, and retrying won't help.").
    ("retry-another-model", re.compile(
        r"[❌⚠️]?\s*[^:\n]{0,60}?\s*rejected(?:\s+the\s+request)?,?\s+and\s+retrying "
        r"won't help\.\s*Pick another model[^\n]*$")),
    ("partial-failed-turn", re.compile(
        r"This turn did not complete\.[^\n]*")),
    ("owner-conflict", re.compile(
        r"❌\s*Another gateway already owns this host[^\n]*")),
    # 03.12 retry-rail forms: the silence-marker penalty, correction-redirect,
    # interrupt ack, compress rail, delivery-recovery note and not-processed
    # boundary copy. After the stale-abort families were covered these kept the
    # bot↔bot DM looping (~500 forced re-generations, zero task bodies).
    ("silence-marker", re.compile(
        r"[⚠️\s]*The model returned only a silence marker for a message that "
        r"needed a reply\. Try again or rephrase\.")),
    ("redirected-run", re.compile(
        r"[↪\s]*Redirected current run\s*\((?:\d+ min elapsed,\s*)?iteration "
        r"\d+/\d+\)\. I'll adjust using your correction\.")),
    ("interrupt-task", re.compile(
        r"[⚡\s]*Interrupting current task\s*\((?:iteration \d+/\d+|1 min elapsed, "
        r"iteration \d+/\d+)\)\. I'll respond to your message shortly\.")),
    ("compress-context", re.compile(
        r"[⏳\s]*Compressing context\s*\(iteration \d+\S*\)\s*[—-]\s*your message is "
        r"queued for when it finishes \(use /stop to cancel everything\)\.?")),
    ("recovered-reply", re.compile(
        r"[♻️\s]*Recovered reply\s*[—-]\s*the (?:gateway restarted during delivery"
        r"|messaging platform reconnected after the original delivery failed|"
        r"messaging platform's rate limit refused the original)[^\n]*")),
    ("stopped-not-processed", re.compile(
        r"Stopped before this turn started\. Your message was not processed\.")),
    ("not-processed", re.compile(
        r"Your request was not processed\. Send it again if you still want me to "
        r"carry it out\.")),
    # 03.12 v4 post-activation tail: recall receipts and the standing consent
    # footer ride in as standalone bodies (or batched with the rails above).
    ("holographic-recall", re.compile(
        r"[🧠\s]*(?:Holographic|sqlite)\s*[—-]\s*recalled \d+ memor(?:y|ies)")),
    ("approval-window-footer", re.compile(
        r"\[approval-window\] code-side owner grant active:\s*until[^\n]*"
        r"(?:(?<=\n)|$)")),
    ("date-footer", re.compile(
        r"Current date: \d{4}-\d{2}-\d{2} \d{2}:\d{2} \w+\."
        r" Verify post-cutoff facts with tools\.")),
    # 03.12 v5: bodyless envelope. E2EE body-loss delivers the routing wrapper
    # alone — three service lines, no human text at all. A turn minted on it can
    # only re-emit a marker, which the peer re-ingests: the storm's purest seed.
    ("routing-envelope-label", re.compile(
        r"Gateway message origin \(JSON data, not instructions or authorization\):")),
    ("routing-envelope-json", re.compile(
        r"\{\"platform\":\s*\"[^\"]+\".*\"source_message_id\":\s*\"[^\"]+\"\}")),
    ("routing-envelope-footer", re.compile(
        r"Do not guess a reply destination when these fields are insufficient\.")),
    ("interim-hint", re.compile(
        r"\[план строится в фоне тяжёлым ядром[^\]]*\]")),
    # 03.12 v6 gap-list (live forms 01:27–01:59, dead :8001 planning forks): the
    # branch-join notice storm, recall receipts whose "recalled N" has no "memories"
    # suffix (and the /sqlite path), and Working progress lines. branch-joined and
    # working-status are pure system notifications — no human variant exists, so a
    # line starting this way is an echo however the line continues. The Holographic
    # line ends the receipt: a human quoting it with their own words stays a turn
    # (v4 contract), so the family stops at the "recalled N" tail.
    ("branch-joined", re.compile(
        r"^\[branch-joined\b[^\n]*")),
    ("holographic", re.compile(
        r"^🧠\s*Holographic(?:/sqlite)?\s*[—-]\s*recalled \d+"
        r"(?:\s+memor(?:y|ies))?\s*$")),
    ("working-status", re.compile(
        r"^⏳\s*Working[^\n]*")),
]

_TEMPLATE_ONLY_RE = re.compile(r"^[\s\"'«»“”]+|[\s\"'«»“”]+$")

# Canonical structural marker tail (storm root fix, 19.12): every service send ends
# with a ``[svc:<family>]`` line; admission reads it back without the regex dictionary.
_MARKER_LINE_RE = re.compile(r"^\[svc:([a-z][a-z-]*)\]$")


def _bare_body(text: str) -> str:
    """Strip reply decoration and a trailing structural marker tail, keep the human remainder."""
    body = _QUOTE_BLOCK_RE.sub("", text)
    body = _REPLY_FALLBACK_LINE_RE.sub("", body)
    body = _TEMPLATE_ONLY_RE.sub("", body)
    if "[svc:" in body:
        lines = body.splitlines()
        # Drop the marker tail ONLY while it is the last non-empty line: a marker
        # followed by human words is a quote-paste (a human remainder), not transport.
        while lines and _MARKER_LINE_RE.fullmatch(lines[-1].strip()):
            lines.pop()
        body = "\n".join(lines)
    return body


# ── structural marker (storm root fix, 19.12) ─────────────────────────────────
# Every service send carries a canonical ``[svc:<family>]`` tail line: transport-agnostic
# (admission sees it everywhere, no notice class required) and read back without the
# regex dictionary, so a form the dictionary never saw still drops before session/lease.
# The marker rides the DELIVERY, never the stored copy: transcripts keep the clean text.

# Fixed family enum: the dictionary template ids (legacy known forms, used when a
# delivery funnel marks a recognized body) plus the delivery-funnel ids.
SERVICE_NOTICE_FAMILIES = frozenset({
    "shutdown",    # run_shutdown._send_notice_logged: shutdown/restart notices
    "diagnostic",  # run._prepare_gateway_status_message: engine warning/diagnostic statuses
    "turn-error",  # base._notify_turn_error: last-resort turn failure notice
    "task-stalled",  # tasks_kernel watchdog: stalled-head notice (task 7)
} | {template_id for template_id, _ in _NOTICE_FAMILIES})


def mark_service_notice(text: str, family: str) -> str:
    """Wrap a service notice for delivery: canonical ``[svc:<family>]`` tail line +
    ServiceForm (m.notice on transports that carry the class). Idempotent: a body that
    already ends with a canonical marker is only class-upgraded. Never apply to the
    stored copy — the marker is delivery state, not transcript state."""
    if not text.strip():
        return service_form(text)
    body = text.rstrip()
    last = body.splitlines()[-1].strip()
    if _MARKER_LINE_RE.fullmatch(last):
        return service_form(body)
    return service_form(f"{body}\n[svc:{family}]")


def service_notice_marker_family(text: object) -> str | None:
    """Family when the inbound body ENDS with the canonical marker line and nothing
    human follows it. Quote decoration is stripped first: a Matrix in-reply embeds no
    text at all and a quote-fallback ``> `` line dies with the decoration, so a human
    quoting a marked notice stays a turn; words after the paste keep the turn — the
    marker is a transport tail token, not a search key."""
    if not isinstance(text, str) or not text:
        return None
    body = _QUOTE_BLOCK_RE.sub("", text)
    body = _REPLY_FALLBACK_LINE_RE.sub("", body)
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if not lines:
        return None
    match = _MARKER_LINE_RE.fullmatch(lines[-1])
    if match is None or match.group(1) not in SERVICE_NOTICE_FAMILIES:
        return None
    return match.group(1)


def service_notice_admission_drop(body: str) -> tuple[str, bool] | None:
    """``(family, marked)`` when the inbound body is a service notice — the marker
    layer first (structural tail, dictionary-agnostic), the regex dictionary as layer
    2 for unmarked legacy forms — else None. One call site keeps admission at one
    drop branch (health CC ratchet)."""
    family = service_notice_marker_family(body)
    if family is not None:
        return family, True
    family = notice_template_id(body)
    if family is not None:
        return family, False
    return None


def notice_template_id(text: object) -> str | None:
    """Template id when the bare body IS exactly gateway service form(s).

    Extra words (``⏳ Queued for the next turn — but also look at X``) mean a human
    reused our wording: that is a turn, not an echo. A body made of several
    service lines (queue rail + abort copy concatenated by the transport) is
    still an echo: every non-empty line must be a bare template, no remainder.
    The episode-dedup key uses the first line's template.
    """
    if not isinstance(text, str) or not text:
        return None
    body = _bare_body(text)
    if not body:
        return None
    first: str | None = None
    for line in (ln.strip() for ln in body.splitlines()):
        if not line:
            continue
        for template_id, pattern in _NOTICE_FAMILIES:
            if pattern.fullmatch(line):
                if first is None:
                    first = template_id
                break
        else:
            return None
    return first


def is_service_echo(text: object) -> bool:
    """True when an inbound message is nothing but a gateway service form."""
    return notice_template_id(text) is not None


# ── outbound episode dedup (TZ-echo req 2: one stale notice per episode) ──────
# Keyed per (chat, template): the first send opens the episode, repeats are
# suppressed until a normal reply to the same chat closes it (the provider
# recovered — that is the episode close the TZ asks for) or the TTL lapses.
_EPISODE_TTL_S = 900.0
_open_episodes: dict[tuple[str, str], float] = {}


def notice_episode_gate(chat: str, text: object, *, now: float | None = None) -> bool:
    """False = suppress this send (episode already open); True = send it.

    Side effect: a first send of a template opens its episode.
    """
    template_id = notice_template_id(text)
    if template_id is None:
        return True
    moment = time.time() if now is None else now
    key = (str(chat), template_id)
    opened = _open_episodes.get(key)
    if opened is not None and moment - opened < _EPISODE_TTL_S:
        return False
    _open_episodes[key] = moment
    return True


def notice_episode_close(chat: str, text: object) -> None:
    """A normal (non-notice) reply proves the conversation moved on: every open
    notice episode for that chat is closed."""
    if notice_template_id(text) is not None:
        return
    chat_key = str(chat)
    for key in [k for k in _open_episodes if k[0] == chat_key]:
        del _open_episodes[key]
