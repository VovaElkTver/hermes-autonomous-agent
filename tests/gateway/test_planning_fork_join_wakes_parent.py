"""Reaction duty (Вл 01.12): a planning-fork join must wake the parent, not
wait for the next user ping. The join already durably appended the work-note;
the wake is a fail-open delivery on top of it. These tests pin the admission
contract: exactly one successful deliver_wake, bounded retries on transient
refusals, immediate drop on permanent ones, silence without an adapter.
"""
import asyncio
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from gateway import wake as wake_mod
from gateway.planning_fork import GatewayPlanningForkMixin


class _Source:
    chat_id = "!chat:example"
    thread_id = None


class _Adapter:
    pass


class _Runner(GatewayPlanningForkMixin):
    def __init__(self, adapter):
        self._adapter = adapter

    def _delivery_adapter_for(self, source):
        return self._adapter


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def fast_sleep(monkeypatch):
    async def _no_sleep(_delay):
        return None
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)


@pytest.fixture
def recorded(monkeypatch):
    calls = []

    async def _fake(adapter, *, text, session_id="", source=None, **kw):
        calls.append(text)
    monkeypatch.setattr(wake_mod, "deliver_wake", _fake)
    return calls


def test_join_wakes_parent_once(recorded):
    runner = _Runner(_Adapter())
    _run(runner._wake_parent_join_reaction(_Source(), "plan-224028"))
    assert len(recorded) == 1
    assert "plan-224028" in recorded[0]
    assert "branch-joined" in recorded[0]


def test_transient_refusal_retries_until_success(monkeypatch, fast_sleep):
    calls = []

    async def _flaky(adapter, *, text, **kw):
        calls.append(text)
        if len(calls) < 3:
            raise wake_mod.WakeNotAccepted("queue_full", reason="queue_full")
    monkeypatch.setattr(wake_mod, "deliver_wake", _flaky)
    _run(_Runner(_Adapter())._wake_parent_join_reaction(_Source(), "plan-x"))
    assert len(calls) == 3  # bounded: attempts 1..3, third succeeds


def test_permanent_refusal_drops_immediately(monkeypatch, fast_sleep):
    calls = []

    async def _gone(adapter, *, text, **kw):
        calls.append(text)
        err = wake_mod.WakeNotAccepted("not_found", reason="not_found")
        err.permanent = True
        raise err
    monkeypatch.setattr(wake_mod, "deliver_wake", _gone)
    _run(_Runner(_Adapter())._wake_parent_join_reaction(_Source(), "plan-x"))
    assert len(calls) == 1  # no retry storms on proven-dead routes


def test_missing_adapter_is_silent_no_raise():
    _run(_Runner(None)._wake_parent_join_reaction(_Source(), "plan-x"))  # must not raise


def test_unexpected_error_swallowed_after_first_attempt(monkeypatch, fast_sleep):
    calls = []

    async def _boom(adapter, *, text, **kw):
        calls.append(text)
        raise RuntimeError("adapter exploded")
    monkeypatch.setattr(wake_mod, "deliver_wake", _boom)
    _run(_Runner(_Adapter())._wake_parent_join_reaction(_Source(), "plan-x"))
    assert len(calls) == 1  # fail-open: join stands, no retry on unknown errors
