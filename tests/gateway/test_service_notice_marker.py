"""Storm root fix (19.12): the structural ``[svc:<family>]`` tail makes service
notices non-turns WITHOUT the regex dictionary, and a human quoting a marked line
with their own words stays a turn.

Layer contract: the marker layer owns marked bodies (admission reads the tail with
no dictionary — a form it never saw drops too); the regex dictionary owns unmarked
legacy forms. Words after a marked paste, or a quoted marked notice, are turns: the
marker is a transport tail token, not a search key.
"""
from __future__ import annotations

import pytest

from gateway import service_echo_guard
from gateway.service_echo_guard import (
    is_service_echo,
    mark_service_notice,
    notice_template_id,
    service_notice_marker_family,
)
from gateway.service_form import is_service_form
from gateway.session_ingress import admit_message

STALE_COPY = ("❌ custom rejected the request: 'Provider has been unresponsive "
              "(no response received) for 5 consecutive stale attempts "
              "(aborting the turn)'")
# A notice form the dictionary NEVER saw — the marker layer must still drop it.
MARKED_UNKNOWN = ("Gateway provider error: HTTP 400 unknown model alias 'fast'"
                  "\n[svc:diagnostic]")


class _Event:
    def __init__(self, text, **kw):
        self.text = text
        self.metadata = kw.pop("metadata", {})
        self.message_id = "$ev1"
        self.reply_expected = kw.pop("reply_expected", None)
        self.reply_to_is_own_message = False
        self.internal = False


class _Authority:
    def __init__(self):
        self.calls = 0

    async def admit_native(self, event):
        self.calls += 1
        raise AssertionError("admit_native reached")  # tests only assert pass/drop


@pytest.fixture(autouse=True)
def _clean_episodes():
    service_echo_guard._open_episodes.clear()
    yield
    service_echo_guard._open_episodes.clear()


# ── write side: marking at the delivery boundary ──────────────────────────────

def test_mark_appends_canonical_tail_and_form_class():
    marked = mark_service_notice("provider exploded", "diagnostic")
    assert marked == "provider exploded\n[svc:diagnostic]"
    assert is_service_form(marked)  # m.notice class where the transport has one


def test_mark_is_idempotent():
    once = mark_service_notice("provider exploded", "diagnostic")
    twice = mark_service_notice(str(once), "diagnostic")
    assert str(twice) == str(once)  # corrective duplicates never stack a second tail


def test_mark_empty_body_stays_unmarked():
    assert str(mark_service_notice("", "shutdown")) == ""


# ── read side: marker family detection ────────────────────────────────────────

def test_marker_family_of_marked_notice():
    assert service_notice_marker_family(MARKED_UNKNOWN) == "diagnostic"


def test_words_after_marker_stay_a_turn():
    assert service_notice_marker_family(MARKED_UNKNOWN + "\nпочему так?") is None


def test_unknown_family_token_is_not_canonical():
    assert service_notice_marker_family("anything\n[svc:not-a-family]") is None


def test_human_quoting_marked_notice_stays_a_turn():
    # quote fallback: the "> " decoration carries the marked line (and its tail) out
    quoted = f"> {MARKED_UNKNOWN.splitlines()[0]}\n> [svc:diagnostic]\n\nпочему снова это?"
    assert service_notice_marker_family(quoted) is None
    # in-reply decoration: the block strips, the human remainder stays
    inreply = ('[Replying to your previous message: "provider exploded\n[svc:diagnostic]"]'
               "\n\nпочему снова?")
    assert service_notice_marker_family(inreply) is None


# ── dictionary layer: marked legacy forms stay recognized (trailing-only strip) ──

def test_marked_legacy_form_is_recognized_by_dictionary():
    marked = mark_service_notice(STALE_COPY, "stale-attempts")
    assert notice_template_id(marked) == "stale-attempts"
    assert is_service_echo(marked) is True


def test_human_words_after_marked_form_are_not_echo():
    marked = mark_service_notice(STALE_COPY, "stale-attempts")
    assert is_service_echo(marked + "\nпочему?") is False


# ── admission: marked notices never mint a session/lease ──────────────────────

@pytest.mark.asyncio
async def test_marked_notice_is_dropped_before_admission():
    authority = _Authority()
    event = _Event(MARKED_UNKNOWN)
    assert await admit_message(authority, event) is None
    assert authority.calls == 0  # no admission row, no session, no lease


@pytest.mark.asyncio
async def test_unmarked_legacy_notice_still_dropped_by_dictionary():
    authority = _Authority()
    event = _Event("⏳ Queued for the next turn (iteration 1)")
    assert await admit_message(authority, event) is None
    assert authority.calls == 0


@pytest.mark.asyncio
async def test_quoted_marked_notice_with_human_words_is_a_turn():
    authority = _Authority()
    event = _Event('[Replying to your previous message: "provider exploded\n[svc:diagnostic]"]'
                   "\n\nпочему снова?")
    with pytest.raises(AssertionError, match="admit_native reached"):
        await admit_message(authority, event)
    assert authority.calls == 1