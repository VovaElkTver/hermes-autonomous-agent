"""Д12.1/Д12.2 (wave-2b): /reset and /reset-safe never quit-force a live gateway.

Incident 29.11 (Win): ``/reset`` during a busy turn killed two already-admitted messages
with no trace. Wave-2 patched that by receipting before the kill; wave-2b removes the
kill itself: ``/reset`` on the ordinary identity is a pure state rotation (same funnel
as /new), and an identity change (``/reset-safe``, or ``/reset`` while SAFE runs) goes
through the drain-first ``request_restart`` path, whose own Д1b machinery receipts
anything still in flight when the drain is forced. ``_hard_reboot``/``_receipt_hard_reset``
stay for flows that genuinely need an outside executor — these handlers must not touch them.
"""
import asyncio

from gateway.run_busy import GatewayBusySessionMixin


class _Stub(GatewayBusySessionMixin):
    def __init__(self):
        self.rebooted = []
        self.restart_calls = []
        self.state_op_calls = 0

    def _hard_reboot(self, mode):
        self.rebooted.append(mode)

    def request_restart(self, *, detached: bool = False, via_service: bool = False) -> bool:
        self.restart_calls.append((detached, via_service))
        return True

    async def _handle_reset_command(self, event):
        self.state_op_calls += 1
        return "session rotated"


FLAG = "NEXT_BOOT_SAFE"


def _setup(monkeypatch, tmp_path, safe: bool):
    import agent.safe_mode as sm
    monkeypatch.setattr(sm, "home_dir", lambda: tmp_path)
    monkeypatch.setattr(sm, "_state", safe)
    monkeypatch.delenv("HERMES_SAFE_MODE", raising=False)
    return tmp_path


def test_reset_full_identity_is_state_op_only(monkeypatch, tmp_path):
    """/reset on the ordinary identity: session rotates in-process, no kill, no restart."""
    env = _setup(monkeypatch, tmp_path, safe=False)
    stub = _Stub()
    out = asyncio.run(stub._handle_hard_reset_full_command(object()))
    assert stub.state_op_calls == 1
    assert stub.rebooted == [] and stub.restart_calls == []
    assert out == "session rotated"
    assert not (env / FLAG).exists()


def test_reset_disarms_pending_safe_flag_without_process(monkeypatch, tmp_path):
    """A never-consumed NEXT_BOOT_SAFE is removed by /reset even on the pure state path."""
    env = _setup(monkeypatch, tmp_path, safe=False)
    (env / FLAG).write_text("stale\n")
    stub = _Stub()
    asyncio.run(stub._handle_hard_reset_full_command(object()))
    assert not (env / FLAG).exists()
    assert stub.state_op_calls == 1 and stub.restart_calls == []


def test_reset_from_safe_identity_restarts_gracefully(monkeypatch, tmp_path):
    """Running SAFE, /reset cannot conjure the autonomous subsystems in-process: it must
    drain-first restart and must NOT quit-force."""
    _setup(monkeypatch, tmp_path, safe=True)
    stub = _Stub()
    out = asyncio.run(stub._handle_hard_reset_full_command(object()))
    assert stub.rebooted == []
    assert stub.restart_calls == [(False, True)]
    assert stub.state_op_calls == 0
    assert "рестарт" in out


def test_reset_safe_arms_flag_before_drain(monkeypatch, tmp_path):
    """full → SAFE: the boot flag is armed BEFORE the restart is requested (boot consumes
    it after the drain), via the graceful path, never quit-force."""
    env = _setup(monkeypatch, tmp_path, safe=False)
    order = []
    stub = _Stub()

    def fake_restart(**kw):
        order.append((env / FLAG).exists())
        return True

    stub.request_restart = fake_restart
    asyncio.run(stub._handle_reset_safe_command(object()))
    assert order == [True]  # flag already on disk when the drain started
    assert stub.rebooted == []


def test_reset_safe_when_already_safe_is_pure_flag(monkeypatch, tmp_path):
    """Already SAFE: re-arm the flag, leave the process alone — no restart, no rotation."""
    env = _setup(monkeypatch, tmp_path, safe=True)
    stub = _Stub()
    out = asyncio.run(stub._handle_reset_safe_command(object()))
    assert (env / FLAG).exists()
    assert stub.restart_calls == [] and stub.rebooted == []
    assert "не тронут" in out


def test_restart_already_in_flight_is_reported_truthfully(monkeypatch, tmp_path):
    """request_restart()==False (another restart owns the exit) is a truthful reply, not
    a double restart and not a hang."""
    env = _setup(monkeypatch, tmp_path, safe=False)
    stub = _Stub()
    stub.request_restart = lambda **kw: False
    out = asyncio.run(stub._handle_reset_safe_command(object()))
    assert (env / FLAG).exists()
    assert "уже идёт" in out
