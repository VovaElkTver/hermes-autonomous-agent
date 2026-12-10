"""Unit tests for the TTSR judged-gate judge transport (agent/ttsr_judge_client.py).

No network: urllib.request.urlopen is monkeypatched with a fake response.
Covers LocalJudgeClient (request shape, timeout clamp, truncation / malformed
handling, clipping) and judge_client_from_config (INERT when disabled, builds a
client when enabled, read-only config access per D7).
"""

import json

import pytest

import agent.ttsr_judge_client as tjc
from agent.ttsr_judge_client import LocalJudgeClient, judge_client_from_config


class _FakeResp:
    """Stand-in for the response object urlopen returns (a context manager)."""

    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _install_fake_urlopen(monkeypatch, payload):
    box = {}

    def _urlopen(req, timeout=None):
        box["req"] = req
        box["timeout"] = timeout
        return _FakeResp(payload)

    monkeypatch.setattr("urllib.request.urlopen", _urlopen)
    return box


_OK_PAYLOAD = {"choices": [{"message": {"content": '{"0": "yes"}'}, "finish_reason": "stop"}]}


def test_client_request_shape_and_content(monkeypatch):
    box = _install_fake_urlopen(monkeypatch, _OK_PAYLOAD)
    client = LocalJudgeClient(
        base_url="http://judge.test:8002/v1/", model="m1", timeout_s=5, max_tokens=1024
    )
    out = client("prompt-text")
    assert out == '{"0": "yes"}'

    req = box["req"]
    assert req.full_url == "http://judge.test:8002/v1/chat/completions"  # rstrip + join
    body = json.loads(req.data.decode())
    assert body["model"] == "m1"
    assert body["temperature"] == 0
    assert body["max_tokens"] == 1024
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["content"] == "prompt-text"
    assert req.headers.get("Authorization") == "Bearer EMPTY"
    assert box["timeout"] == 5


def test_client_timeout_clamped_to_max(monkeypatch):
    box = _install_fake_urlopen(monkeypatch, _OK_PAYLOAD)
    client = LocalJudgeClient(timeout_s=999)
    client("p")
    assert box["timeout"] == 30.0  # _MAX_TIMEOUT_S clamp


def test_client_records_last_finish_reason(monkeypatch):
    _install_fake_urlopen(monkeypatch, _OK_PAYLOAD)
    client = LocalJudgeClient()
    client("p")
    assert client._last_finish_reason == "stop"


def test_client_truncation_raises_runtime_error(monkeypatch):
    _install_fake_urlopen(
        monkeypatch, {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}
    )
    client = LocalJudgeClient()
    with pytest.raises(RuntimeError, match="truncated"):
        client("p")


def test_client_malformed_response_raises_runtime_error(monkeypatch):
    _install_fake_urlopen(monkeypatch, {"unexpected": "shape"})
    client = LocalJudgeClient()
    with pytest.raises(RuntimeError, match="malformed") as exc_info:
        client("p")
    assert exc_info.value.__cause__ is not None  # chained from the KeyError/IndexError/TypeError


def test_client_clips_long_prompt(monkeypatch):
    box = _install_fake_urlopen(monkeypatch, _OK_PAYLOAD)
    client = LocalJudgeClient()
    client("x" * 20000)  # > _CLIP_CHARS (12000) -> head/tail clip
    body = json.loads(box["req"].data.decode())
    content = body["messages"][0]["content"]
    assert "chars cut" in content  # clip marker present
    assert len(content) < 20000  # actually clipped


def test_factory_inert_when_no_ttsr_section(monkeypatch):
    monkeypatch.setattr("hermes_cli.config.load_config_readonly", dict)
    assert judge_client_from_config() is None


def test_factory_inert_when_judge_disabled(monkeypatch):
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {"ttsr": {"judge": {"enabled": False}}},
    )
    assert judge_client_from_config() is None


def test_factory_builds_client_when_enabled(monkeypatch):
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {
            "ttsr": {
                "judge": {
                    "enabled": True,
                    "base_url": "http://judge.test:8002/v1",
                    "model": "qwen4-35b",
                    "timeout_s": 20,
                    "max_tokens": 2048,
                }
            }
        },
    )
    client = judge_client_from_config()
    assert isinstance(client, LocalJudgeClient)
    assert client._base_url == "http://judge.test:8002/v1"
    assert client._model == "qwen4-35b"
    assert client._timeout == 20
    assert client._max_tokens == 2048


def test_factory_defaults_when_minimal_enabled(monkeypatch):
    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {"ttsr": {"judge": {"enabled": True}}},
    )
    client = judge_client_from_config()
    assert isinstance(client, LocalJudgeClient)
    assert client._base_url == tjc._DEFAULT_BASE_URL  # fleet judge, NOT localhost
    assert client._model == tjc._DEFAULT_MODEL
    assert client._max_tokens == 1024


def test_factory_read_only_does_not_mutate_config(monkeypatch):
    """D7: load_config_readonly returns a shared cache; the factory must not mutate it."""
    cfg = {"ttsr": {"judge": {"enabled": True}}}
    monkeypatch.setattr("hermes_cli.config.load_config_readonly", lambda: cfg)
    judge_client_from_config()
    assert cfg == {"ttsr": {"judge": {"enabled": True}}}  # unchanged
