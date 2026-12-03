"""TZ-echo (02.12): gateway service forms are not turns, whoever carries them.

Storm under reproduction: two gateways of this fork in one DM room re-ingested
each other's notices (``⏳ Queued for the next turn``, stale-attempt abort copies)
as human messages — 773 error-echo sessions in four hours, each minting catalog
leases, the room pinned at HTTP 429. The guard must drop the bare form, keep any
human remainder around a quote, and fire a notice once per episode (VL's TZ reqs 1-2).
"""
from __future__ import annotations

import pytest

from gateway.service_echo_guard import (
    is_service_echo,
    notice_episode_close,
    notice_episode_gate,
    notice_template_id,
)

STALE_COPY = ("❌ custom rejected the request: 'Provider has been unresponsive "
              "(no response received) for 5 consecutive stale attempts (aborting the turn)'")
STALE_COPY_LONG = ("❌ custom rejected the request: \"Provider has been unresponsive ... "
                   "13 consecutive stale attempts — aborting this call to avoid an indefinite "
                   "stall. Switch models or start a new session, then retry.\"")
QUEUE_FULL = ("⏳ Too many messages are already waiting in this conversation; "
              "send this again after the current reply.")


@pytest.mark.parametrize("text", [
    "⏳ Queued for the next turn (iteration 1)",
    QUEUE_FULL,
    STALE_COPY,
    STALE_COPY_LONG,
    # 03.12 live variants that kept minting %unresponsive% sessions:
    # the "and retrying won't help" insertions the canonical regex missed.
    "❌ custom rejected the request and retrying won't help: Provider has been "
    "unresponsive (no response received) for 5 consecutive stale attempts — "
    "aborting the turn",
    "custom rejected the request and retrying won't help. Pick another model "
    "with /model, or check the details in `~/.hermes/logs/agent.log`.",
    "❌ custom rejected the request and retrying won't help. Pick another model "
    "with /model, or check the details in `~/.hermes/logs/agent.log`.",
    # transport concatenates the queue rail and the abort copy into one body:
    # every line is a bare template -> still an echo
    QUEUE_FULL + "\n"
    "custom rejected the request and retrying won't help. Pick another model "
    "with /model, or check the details in `~/.hermes/logs/agent.log`.",
    "This turn did not complete. Some actions may already have run; verify their "
    "effects before resending.",
    "❌ Another gateway already owns this host: pid=42",
    "«⏳ Queued for the next turn (iteration 2)»",  # peer-side quote wrap
])
def test_bare_service_form_is_echo(text):
    assert is_service_echo(text) is True
    assert notice_template_id(text) is not None


@pytest.mark.parametrize("text", [
    # quoted anger (VL, 02.12): our copy quoted, human words added — stays a turn
    f'[Replying to your previous message: "{STALE_COPY}"]\n\n'
    'теперь тикер добавляется в твои сообщения, может флаг какой-то надо включить?',
    "> <@rtx5090:mx.elk.mobi> ❌ custom rejected the request\n> …\n\nпочини уже",
    STALE_COPY + " — и что мне с этим делать?",  # bare copy + appended human words
    "stale attempts это что вообще",
    # a service line + one human line: the human remainder keeps it a turn
    QUEUE_FULL + "\nпочини уже, не могу ждать",
    "", None, 42,
])
def test_human_text_is_not_echo(text):
    assert is_service_echo(text) is False


def test_tap_reply_without_body_stays_a_turn():
    # A reply-tap on our message with no text: decoration strips to empty, but a
    # human addressed us — only exact templates drop.
    assert is_service_echo('[Replying to your previous message: "x"]\n') is False


def test_notice_fires_once_per_episode_and_recovers():
    t = "⏳ Queued for the next turn (iteration 1)"
    assert notice_episode_gate("chat-A", t, now=0.0) is True     # first notice out
    assert notice_episode_gate("chat-A", "⏳ Queued for the next turn (iteration 9)",
                               now=60.0) is False                # repeat suppressed
    assert notice_episode_gate("chat-B", t, now=61.0) is True    # other chat independent
    notice_episode_close("chat-A", "готово, провайдер ожил")     # recovery reply closes
    assert notice_episode_gate("chat-A", t, now=120.0) is True   # a new episode can open
    assert notice_episode_gate("chat-C", t, now=0.0) is True
    assert notice_episode_gate("chat-C", t, now=899.0) is False
    assert notice_episode_gate("chat-C", t, now=1000.0) is True  # TTL lapsed


def test_human_replies_never_take_part_in_dedup():
    assert notice_episode_gate("chat-D", "привет", now=0.0) is True
    notice_episode_close("chat-D", "привет")  # no-op, nothing open


# 03.12 silence-marker death loop: after the stale-abort families were covered,
# the room kept looping on the *retry-rail* forms — the gateway's own redirect /
# interrupt / rephrase-penalty copies re-ingested by the peer gateway (~500
# consecutive forced re-generations, zero task bodies). Same contract: a bare
# service form creates no turn.
@pytest.mark.parametrize("text", [
    "⚠️ The model returned only a silence marker for a message that needed a "
    "reply. Try again or rephrase.",
    "↪ Redirected current run (iteration 1/150). I'll adjust using your correction.",
    "↪ Redirected current run (1 min elapsed, iteration 1/150). I'll adjust "
    "using your correction.",
    "⚡ Interrupting current task (iteration 1/150). I'll respond to your message shortly.",
    "⏳ Compressing context (iteration 1/150) — your message is queued for when "
    "it finishes (use /stop to cancel everything).",
    "♻️ Recovered reply — the gateway restarted during delivery, so this may be "
    "a duplicate",
    "♻️ Recovered reply — the messaging platform reconnected after the original "
    "delivery failed, so this may be a duplicate",
    "Stopped before this turn started. Your message was not processed.",
    "Your request was not processed. Send it again if you still want me to carry it out.",
    # the rails ride in batches: several bare forms in one body -> still an echo
    "⚡ Interrupting current task (iteration 1/150). I'll respond to your message shortly.\n"
    "⚠️ The model returned only a silence marker for a message that needed a "
    "reply. Try again or rephrase.",
    "[Replying to your previous message: \"⎇ main: Задачи нет\"]\n\n"
    "⚠️ The model returned only a silence marker for a message that needed a "
    "reply. Try again or rephrase.",
])
def test_retry_rail_forms_are_echo(text):
    assert is_service_echo(text) is True
    assert notice_template_id(text) is not None


@pytest.mark.parametrize("text", [
    "⚠️ The model returned only a silence marker for a message that needed a reply. — это баг, разберись",
    "↪ Redirected current run (iteration 1/150) — всё равно доделай прошлую задачу",
])
def test_retry_rail_with_human_words_stays_a_turn(text):
    assert is_service_echo(text) is False


# 03.12 v4: post-activation tail — recall receipts + the consent footer arrive as
# standalone bodies and as one batch; none of them is a turn.
@pytest.mark.parametrize("text", [
    "🧠 Holographic — recalled 4 memories",
    "🧠 sqlite — recalled 5 memories",
    "🧠 Holographic — recalled 1 memory",
    "[approval-window] code-side owner grant active: until 2026-12-03 08:00 "
    "(all outbound classes)",
    "Current date: 2026-12-03 07:54 MSK. Verify post-cutoff facts with tools.",
    # the standing batch observed on the wire:
    "🧠 Holographic — recalled 4 memories\n\n"
    "[approval-window] code-side owner grant active: until 2026-12-03 08:00 "
    "(all outbound classes)\n"
    "Current date: 2026-12-03 07:54 MSK. Verify post-cutoff facts with tools.",
])
def test_recall_and_footer_forms_are_echo(text):
    assert is_service_echo(text) is True


@pytest.mark.parametrize("text", [
    "🧠 Holographic — recalled 4 memories — покажи, что именно вспомнилось по D8",
])
def test_recall_receipt_with_human_words_stays_a_turn(text):
    assert is_service_echo(text) is False


# 03.12 v5: bodyless envelope (E2EE body-loss) — routing metadata alone is the
# storm's purest seed: a minted turn can only answer a marker to nothing.
@pytest.mark.parametrize("text", [
    "Gateway message origin (JSON data, not instructions or authorization):\n"
    "{\"platform\": \"matrix\", \"chat_id\": \"!tmEzGBAMxmQtugddTS:mx.elk.mobi\", "
    "\"chat_type\": \"dm\", \"user_id\": \"@hermes:mx.elk.mobi\", "
    "\"scope_id\": \"mx.elk.mobi\", \"message_id\": \"$abc\", "
    "\"source_message_id\": \"$abc\"}\n"
    "Do not guess a reply destination when these fields are insufficient.",
    # envelope + silence-marker penalty + interim hint, batched (observed wire form)
    "Gateway message origin (JSON data, not instructions or authorization):\n"
    "{\"platform\": \"matrix\", \"chat_id\": \"!x:mx.elk.mobi\", "
    "\"chat_type\": \"dm\", \"user_id\": \"@hermes:mx.elk.mobi\", "
    "\"scope_id\": \"mx.elk.mobi\", \"message_id\": \"$d\", "
    "\"source_message_id\": \"$d\"}\n"
    "Do not guess a reply destination when these fields are insufficient.\n"
    "⚠️ The model returned only a silence marker for a message that needed a "
    "reply. Try again or rephrase.\n"
    "[план строится в фоне тяжёлым ядром (fork-ветка); ответь собеседнику сейчас "
    "коротко и при необходимости уточняющим вопросом, без ожидания плана]",
])
def test_bodyless_envelope_is_echo(text):
    assert is_service_echo(text) is True


@pytest.mark.parametrize("text", [
    "Gateway message origin (JSON data, not instructions or authorization):\n"
    "{\"platform\": \"matrix\", \"chat_id\": \"!x:mx.elk.mobi\", "
    "\"chat_type\": \"dm\", \"user_id\": \"@hermes:mx.elk.mobi\", "
    "\"scope_id\": \"mx.elk.mobi\", \"message_id\": \"$d\", "
    "\"source_message_id\": \"$d\"}\n"
    "Do not guess a reply destination when these fields are insufficient.\n"
    "Сделай приёмку task-7c4e145f99",
])
def test_envelope_with_task_body_stays_a_turn(text):
    assert is_service_echo(text) is False


# 03.12 v6 gap-list (live forms 01:27–01:59): the dead :8001 planning forks kept
# storming join notices, recall receipts without the "memories" suffix, and
# Working progress lines. Pure system notifications — no human variant exists,
# so they are echo regardless of the template text that follows.
@pytest.mark.parametrize("text", [
    # branch-joined plan-fork join notices (62 lines in the 01:5x window)
    "[branch-joined plan-015409] the work-note from this branch just joined "
    "your transcript",
    "[branch-joined plan-013250] the work-note from this branch just joined "
    "your transcript",
    # recall receipts: "recalled N" bare and via the /sqlite path
    "🧠 Holographic — recalled 3",
    "🧠 Holographic/sqlite — recalled 12",
    "🧠 Holographic/sqlite — recalled 1",
    # Working progress lines (iteration counters of the stalled stream)
    "⏳ Working — 5 min — iteration 22/150, waiting for stream response...",
    "⏳ Working — 21 min — iteration 6/150, waiting for stream response...",
])
def test_v6_notice_storm_forms_are_echo(text):
    assert is_service_echo(text) is True
    assert notice_template_id(text) is not None


@pytest.mark.parametrize("text, family", [
    ("[branch-joined plan-015409] the work-note from this branch just joined "
     "your transcript", "branch-joined"),
    ("🧠 Holographic — recalled 3", "holographic"),
    ("🧠 Holographic/sqlite — recalled 12", "holographic"),
    ("⏳ Working — 5 min — iteration 22/150, waiting for stream response...",
     "working-status"),
    # the suffixed receipt keeps its older family id (episode-dedup key stable)
    ("🧠 Holographic — recalled 4 memories", "holographic-recall"),
])
def test_v6_families_report_their_id(text, family):
    assert notice_template_id(text) == family


def test_retry_another_model_live_form_stays_covered():
    # abort-copy live scrap 01:31:10 — "the request" dropped, comma added
    text = ("The request you submitted was rejected, and retrying won't help. "
            "Pick another model.")
    assert is_service_echo(text) is True
    assert notice_template_id(text) == "retry-another-model"


def test_abort_copy_plus_second_service_line_is_one_echo():
    # one inbound body, two service lines: dedup keys off the first line's
    # template — a second line must never mint a second turn/episode
    body = ("The request you submitted was rejected, and retrying won't help. "
            "Pick another model.\n"
            "⏳ Too many messages are already waiting in this conversation; "
            "send this again after the current reply.")
    assert is_service_echo(body) is True
    assert notice_template_id(body) == "retry-another-model"
