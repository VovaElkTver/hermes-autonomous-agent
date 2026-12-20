"""Red tests for task 10 item 3: CompactionTaskReminder injection.

Trigger: a compaction that evicted the original task text (the first real
user message is inside the compressed window and its text survives nowhere
in the compressed output). The reminder — 2–3 lines of the original request,
marked ``kind=compaction-task`` — is appended inside the summary carrier,
immediately after ``_SUMMARY_END_MARKER``. Default OFF: byte-identical.
Master channel gate applies. Dedup: when the task text survives (protected
head/tail or the in-flight reappend), nothing is injected.
"""

from unittest.mock import patch

import pytest

from hermes_cli.config_defaults import DEFAULT_CONFIG


def _mod():
    try:
        import agent.compaction_task_reminder as ctr
    except ImportError:
        pytest.fail("agent.compaction_task_reminder missing (task 10 not implemented)")
    return ctr


def _channel(monkeypatch, on=True):
    import agent.context_steer as cs

    monkeypatch.setattr(cs, "enabled", lambda: on)


def _compressor():
    from agent.context_compressor import ContextCompressor

    # protect_first_n=0: the head is the system prompt only, so the original task
    # (first user message) sits in the compressible region and gets evicted.
    cc = ContextCompressor(
        model="test-model",
        threshold_percent=0.75,
        protect_first_n=0,
        protect_last_n=2,
        quiet_mode=True,
        config_context_length=40960,
        provider="test",
    )
    return cc


def _conversation():
    msgs = [{"role": "system", "content": "system prompt"}]
    msgs.append({"role": "user", "content": "REFAC-77: migrate the billing service to the new ledger API"})
    for i in range(8):
        msgs.append({"role": "assistant", "content": f"step {i} " + "z" * 400})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "ok " + "y" * 400})
    msgs.append({"role": "user", "content": "what's the status?"})
    msgs.append({"role": "assistant", "content": "working on it"})
    return msgs


class TestReminderUnit:
    def test_injected_after_end_marker_when_task_evicted(self, monkeypatch):
        ctr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(ctr, "enabled", lambda: True)
        from agent.context_compressor import _SUMMARY_END_MARKER

        pre = _conversation()
        compressed = [{"role": "user", "content": "SUMMARY: work done"},
                      {"role": "assistant", "content": _SUMMARY_END_MARKER,
                       "_compressed_summary": True}]

        out = ctr.maybe_append_task_reminder(compressed, pre)

        carrier = [m for m in out if m.get("_compressed_summary")]
        assert len(carrier) == 1
        text = carrier[0]["content"]
        after = text.split(_SUMMARY_END_MARKER, 1)[1]
        assert "[hermes-steer level=trusted kind=compaction-task]" in after
        assert "REFAC-77" in after
        assert len(out) == len(compressed)  # no new rows: merge/alternation safe

    def test_no_injection_when_task_text_survives(self, monkeypatch):
        ctr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(ctr, "enabled", lambda: True)
        from agent.context_compressor import _SUMMARY_END_MARKER

        pre = _conversation()
        compressed = [{"role": "user", "content": "REFAC-77: migrate the billing service to the new ledger API"},
                      {"role": "assistant", "content": _SUMMARY_END_MARKER,
                       "_compressed_summary": True}]

        out = ctr.maybe_append_task_reminder(compressed, pre)
        assert out == compressed

    def test_no_injection_without_user_task(self, monkeypatch):
        ctr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(ctr, "enabled", lambda: True)
        from agent.context_compressor import _SUMMARY_END_MARKER

        pre = [{"role": "assistant", "content": "only assistant turns"}]
        compressed = [{"role": "assistant", "content": _SUMMARY_END_MARKER,
                       "_compressed_summary": True}]
        out = ctr.maybe_append_task_reminder(compressed, pre)
        assert out == compressed

    def test_flag_off_byte_identical(self, monkeypatch):
        ctr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(ctr, "enabled", lambda: False)
        from agent.context_compressor import _SUMMARY_END_MARKER

        pre = _conversation()
        compressed = [{"role": "assistant", "content": _SUMMARY_END_MARKER,
                       "_compressed_summary": True}]
        out = ctr.maybe_append_task_reminder(compressed, pre)
        assert out == compressed

    def test_channel_off_byte_identical(self, monkeypatch):
        ctr = _mod()
        _channel(monkeypatch, on=False)
        monkeypatch.setattr(ctr, "enabled", lambda: True)
        from agent.context_compressor import _SUMMARY_END_MARKER

        pre = _conversation()
        compressed = [{"role": "assistant", "content": _SUMMARY_END_MARKER,
                       "_compressed_summary": True}]
        out = ctr.maybe_append_task_reminder(compressed, pre)
        assert out == compressed

    def test_no_carrier_no_injection(self, monkeypatch):
        ctr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(ctr, "enabled", lambda: True)
        pre = _conversation()
        compressed = [{"role": "assistant", "content": "no metadata here"}]
        out = ctr.maybe_append_task_reminder(compressed, pre)
        assert out == compressed

    def test_excerpt_bounded_to_200_tokens(self, monkeypatch):
        ctr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(ctr, "enabled", lambda: True)
        from agent.context_compressor import _SUMMARY_END_MARKER

        long_task = "REFAC-77 " + "detail " * 2000
        pre = [{"role": "user", "content": long_task}]
        compressed = [{"role": "assistant", "content": _SUMMARY_END_MARKER,
                       "_compressed_summary": True}]
        out = ctr.maybe_append_task_reminder(compressed, pre)
        text = out[0]["content"]
        after = text.split(_SUMMARY_END_MARKER, 1)[1]
        assert len(after.strip()) <= 200 * 4


class TestDefaults:
    def test_default_off(self):
        assert DEFAULT_CONFIG["compaction_task_reminder"] == {"enabled": False}


class TestIntegration:
    def test_compress_path_injects_when_flag_on(self, monkeypatch):
        ctr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(ctr, "enabled", lambda: True)
        cc = _compressor()
        msgs = _conversation()
        with patch.object(cc, "_generate_summary", return_value="SUMMARY BODY"):
            out = cc.compress(msgs, current_tokens=999999, force=True)
        joined = "\n".join(str(m.get("content", "")) for m in out)
        assert "[hermes-steer level=trusted kind=compaction-task]" in joined

    def test_compress_path_byte_identical_when_off(self, monkeypatch):
        ctr = _mod()
        _channel(monkeypatch)
        monkeypatch.setattr(ctr, "enabled", lambda: False)
        cc_on = _compressor()
        cc_off = _compressor()
        msgs = _conversation()
        with patch.object(cc_on, "_generate_summary", return_value="SUMMARY BODY"):
            cc_on.compress(list(msgs), current_tokens=999999, force=True)
        with patch.object(cc_off, "_generate_summary", return_value="SUMMARY BODY"):
            off_out = cc_off.compress(list(msgs), current_tokens=999999, force=True)
        joined = "\n".join(str(m.get("content", "")) for m in off_out)
        assert "hermes-steer" not in joined