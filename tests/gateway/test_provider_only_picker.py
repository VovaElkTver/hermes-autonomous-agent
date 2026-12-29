"""rtx5000-agent 29.12 (Вл): ``/model --provider <p>`` must OFFER a choice when the
provider advertises several models.  CHECKOUT env can point at another checkout,
which is how the test proved the feature was absent before the patch."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(os.environ.get("CHECKOUT", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(ROOT))

from gateway.slash_commands_model import GatewayModelCommandsMixin, _ModelSwitchContext


def _ctx(providers, one_turn=False):
    return _ModelSwitchContext(
        session_key="k", source=SimpleNamespace(platform="matrix", chat_id="c"),
        config_path=Path("/tmp/no.yaml"), persist_global=False, one_turn=one_turn,
        user_provs=providers, custom_provs=None, current_model="old",
        current_provider="basalt", current_base_url="http://127.0.0.1:30020/v1",
    )


class _Adapter:
    async def send_model_picker(self, **kwargs):
        return SimpleNamespace(success=True)


class _Harness(GatewayModelCommandsMixin):
    def __init__(self, ids, adapter=None):
        self.ids = ids
        self.adapter = adapter
        self.sent = None
        self.switches = []
        self.commits = []
        self.config = SimpleNamespace(multiplex_profiles=False)
        self._session_model_overrides = {}

    # Minimal gateway plumbing the handler reads before it reaches our branch.
    def _session_key_for_source(self, source):
        return "k"

    def _snapshot_session_model_override(self, session_key):
        return None

    def _normalize_source_for_session_key(self, source):
        return source

    def _delivery_adapter_for(self, source):
        return self.adapter

    def _thread_metadata_for_source(self, source, reply_to):
        return None

    def _reply_anchor_for_event(self, event):
        return None

    async def _perform_model_switch(self, ctx, model_id, provider_slug, source):
        self.switches.append((model_id, provider_slug))
        return SimpleNamespace(model=model_id), None

    async def _commit_model_switch(self, result, ctx, *, source, picker=False):
        self.commits.append((result.model, picker, ctx.persist_global))
        return f"switched:{result.model}:{picker}"

    async def _send_model_picker(self, event, source, adapter, session_key, kwargs, cb,
                                 providers_override=None):
        self.sent = (providers_override, cb, kwargs)
        return True


def _event(args=""):
    return SimpleNamespace(
        source=SimpleNamespace(platform="matrix", chat_id="c"),
        get_command_args=lambda: args,
    )


@pytest.mark.asyncio
async def test_two_models_are_offered_as_live_picker(monkeypatch):
    """Two ids from /v1/models -> picker, both ids in override, no manual typing."""
    import hermes_cli.runtime_provider as rp

    monkeypatch.setattr(rp, "_list_local_model_ids", lambda url: ["Hy4-flash NVFP4", "Mistral-5-Nano-Preview MXFP4"])
    h = _Harness(["Hy4-flash NVFP4", "Mistral-5-Nano-Preview MXFP4"], adapter=_Adapter())
    ctx = _ctx({"basalt": {"model": "old", "base_url": "http://127.0.0.1:30020/v1"}})
    handled, reply = await h._provider_only_picker(_event(), ctx, "basalt", None)
    assert handled is True and reply is None
    override, cb, kwargs = h.sent
    assert [p["models"] for p in override] == [["Hy4-flash NVFP4", "Mistral-5-Nano-Preview MXFP4"]]
    assert kwargs["probe_current_custom_provider"] is False
    assert await cb("c", "Hy4-flash NVFP4", "basalt") == "switched:Hy4-flash NVFP4:True"
    assert h.switches == [("Hy4-flash NVFP4", "basalt")]
    # Picker callback commits session-wide (picker=True), never a --once/global write.
    assert h.commits == [("Hy4-flash NVFP4", True, False)]


@pytest.mark.asyncio
async def test_handler_routes_provider_only_command_to_picker(monkeypatch):
    """Dynamic wiring: the real /model handler calls the picker for '--provider X' alone."""
    import gateway.run as grun
    import hermes_cli.model_switch as ms

    seen = {}

    async def fake_picker(event, ctx, provider_arg, profile_home):
        seen["provider"] = provider_arg
        return True, "PICKER-SENT"

    monkeypatch.setattr(grun, "_hermes_home", Path("/tmp/no-home"))
    monkeypatch.setattr(ms, "parse_model_switch_args", lambda raw: SimpleNamespace(
        errors=(), error_messages=list, force_refresh=False, is_reset=False,
        explicit_provider="basalt", target="", is_once=False, is_global=False,
        is_session=False, reasoning_effort=""))
    h = _Harness([], adapter=_Adapter())
    h._provider_only_picker = fake_picker
    result = await h._handle_model_command_locked(_event("--provider basalt"))
    assert result == "PICKER-SENT"
    assert seen["provider"] == "basalt"
    assert h.switches == []  # no typed-model switch happened


@pytest.mark.asyncio
async def test_single_model_keeps_normal_autodetect(monkeypatch):
    """One id -> no picker, normal switch_model auto-detect path unchanged."""
    import hermes_cli.runtime_provider as rp

    monkeypatch.setattr(rp, "_list_local_model_ids", lambda url: ["OnlyOne"])
    h = _Harness(["OnlyOne"], adapter=_Adapter())
    ctx = _ctx({"basalt": {"model": "old", "base_url": "http://127.0.0.1:30020/v1"}})
    assert await h._provider_only_picker(_event(), ctx, "basalt", None) == (False, None)
    assert h.sent is None


@pytest.mark.asyncio
async def test_once_gets_text_instead_of_session_picker(monkeypatch):
    """--once can't use the picker (picker commits session-wide): give the commands as text."""
    import hermes_cli.runtime_provider as rp

    monkeypatch.setattr(rp, "_list_local_model_ids", lambda url: ["A", "B"])
    h = _Harness(["A", "B"], adapter=_Adapter())
    ctx = _ctx({"basalt": {"model": "old", "base_url": "http://127.0.0.1:30020/v1"}}, one_turn=True)
    handled, reply = await h._provider_only_picker(_event(), ctx, "basalt", None)
    assert handled is True and "/model A --provider basalt" in reply and "/model B --provider basalt" in reply
    assert h.sent is None


@pytest.mark.asyncio
async def test_unknown_provider_falls_through(monkeypatch):
    """Unknown provider: no fake picker, switch_model's normal error path wins."""
    import hermes_cli.runtime_provider as rp

    monkeypatch.setattr(rp, "_list_local_model_ids", lambda url: ["A", "B"])
    h = _Harness([], adapter=_Adapter())
    ctx = _ctx({})
    assert await h._provider_only_picker(_event(), ctx, "no-such-provider", None) == (False, None)
    assert h.sent is None


@pytest.mark.asyncio
async def test_more_than_ten_models_cap_picker_and_report_remainder(monkeypatch):
    """12 ids -> first 10 pickable, remainder reported in text fallback."""
    import hermes_cli.runtime_provider as rp

    ids = [f"M{i}" for i in range(12)]
    monkeypatch.setattr(rp, "_list_local_model_ids", lambda url: ids)
    h = _Harness(ids, adapter=None)
    ctx = _ctx({"basalt": {"model": "old", "base_url": "http://127.0.0.1:30020/v1"}})
    handled, reply = await h._provider_only_picker(_event(), ctx, "basalt", None)
    assert handled is True and "12 моделей" in reply and "ещё 2" in reply
