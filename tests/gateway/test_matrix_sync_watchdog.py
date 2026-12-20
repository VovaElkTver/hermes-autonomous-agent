"""Sync-watchdog unit tests (Вл 19.12 silent-sync-death incident).

The watchdog must (a) stay quiet while sync is alive and fresh, (b) reconnect when the
sync task dies or goes silent >300s, (c) respect _closing.
"""
import asyncio
import time

from plugins.platforms.matrix.adapter import MatrixAdapter


class _TaskStub:
    def __init__(self, dead):
        self._dead = dead

    def done(self):
        return self._dead


def _stub(gap, dead, closing=False):
    a = object.__new__(MatrixAdapter)
    a._last_sync_activity = time.monotonic() - gap
    a._sync_task = _TaskStub(dead)  # pyright: ignore[reportAttributeAccessIssue]
    a._closing = closing
    calls = []

    async def _connect(is_reconnect=False):
        calls.append(is_reconnect)

    a.connect = _connect  # pyright: ignore[reportAttributeAccessIssue]
    return a, calls


def test_tick_quiet_when_fresh():
    a, calls = _stub(gap=10, dead=False)
    assert asyncio.run(a._sync_watchdog_tick()) is False
    assert calls == []


def test_tick_reconnects_on_silence():
    a, calls = _stub(gap=301, dead=False)
    assert asyncio.run(a._sync_watchdog_tick()) is True
    assert calls == [True]


def test_tick_reconnects_on_dead_task():
    a, calls = _stub(gap=5, dead=True)
    assert asyncio.run(a._sync_watchdog_tick()) is True
    assert calls == [True]


def test_tick_respects_closing():
    a, calls = _stub(gap=999, dead=True, closing=True)
    assert asyncio.run(a._sync_watchdog_tick()) is False
    assert calls == []