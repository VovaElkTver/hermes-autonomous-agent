"""TZ-echo req 1: a service form entering inbound never reaches admission.

The router drop must happen before ``admit_native`` — the 02.12 storm shows what
happens otherwise: every echo opened its own session row and a turn. The PR#46
ratchet (addressed traffic is untouchable) is honored: only *bare* service forms
drop, and human messages sail past the filter untouched.
"""
from __future__ import annotations

import pytest

from gateway import service_echo_guard
from gateway.session_ingress import admit_message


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


@pytest.mark.asyncio
async def test_service_form_from_peer_gateway_is_not_a_turn():
    authority = _Authority()
    event = _Event("⏳ Queued for the next turn (iteration 1)", metadata={})
    assert await admit_message(authority, event) is None
    assert authority.calls == 0  # dropped at routing: no admission row, no session


@pytest.mark.asyncio
async def test_stale_notice_echo_is_not_a_turn():
    authority = _Authority()
    event = _Event("❌ custom rejected the request: 'Provider has been unresponsive "
                   "(no response received) for 5 consecutive stale attempts "
                   "(aborting the turn)'")
    assert await admit_message(authority, event) is None
    assert authority.calls == 0


@pytest.mark.asyncio
async def test_human_message_passes_the_filter():
    authority = _Authority()
    event = _Event("почини уже свой эхо-шторм")
    with pytest.raises(AssertionError, match="admit_native reached"):
        await admit_message(authority, event)
    assert authority.calls == 1


@pytest.mark.asyncio
async def test_quoted_notice_with_human_words_passes_the_filter():
    authority = _Authority()
    event = _Event('[Replying to your previous message: "⏳ Queued for the next turn '
                   '(iteration 1)"]\n\nпочему снова?')
    with pytest.raises(AssertionError, match="admit_native reached"):
        await admit_message(authority, event)
    assert authority.calls == 1
