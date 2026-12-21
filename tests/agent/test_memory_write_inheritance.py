"""Task 9 П3: a model-created record inherits the trust level of the untrusted
source it was derived from — recall of an untrusted entry opens the external
window, so every write the model makes afterwards is external_derived (untrusted).

Contract:
- The store sets ``agent._memory_untrusted_recall`` from the loaded snapshot:
  True iff any entry verifies at UNTRUSTED level. Task 9b B: an unlabeled entry
  IS untrusted while provenance is ON, so a legacy-only store opens the window
  (fail-closed); labeled agent_inferred does not.
- With the window open, ``MemoryProvenance.new_content_origin()`` ⇒ external_derived;
  a write lands as external_derived (untrusted) regardless of the retelling.
- Flag OFF: no window bookkeeping at all (prov hook is None).

Red on base: no `_memory_untrusted_recall` attribute; writes after an untrusted
recall stay agent_inferred.
"""
from __future__ import annotations

import pytest

from tools.memory_tool import MemoryStore


def _mp():
    import agent.memory_provenance as mp
    return mp


def _flag(monkeypatch, on: bool):
    monkeypatch.setattr(_mp(), "enabled", lambda: on)


class _FakeAgent:
    _memory_external_window = False
    _memory_untrusted_recall = False
    _memory_write_origin = "assistant_tool"
    session_id = ""
    _parent_session_id = ""
    platform = "cli"


def _prov(monkeypatch, agent=None):
    _flag(monkeypatch, True)
    return _mp().MemoryProvenance(agent if agent is not None else _FakeAgent())


def _store(tmp_path, monkeypatch, prov, memory_char_limit=2000, user_char_limit=2000):
    monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: tmp_path)
    s = MemoryStore(memory_char_limit=memory_char_limit, user_char_limit=user_char_limit,
                    auto_retention=False, provenance=prov)
    s.load_from_disk()
    return s


def _write(tmp_path, text: str):
    (tmp_path / "MEMORY.md").write_text(text, encoding="utf-8")


class TestUntrustedRecallInheritance:
    def test_untrusted_snapshot_opens_window(self, tmp_path, monkeypatch):
        mp = _mp()
        agent = _FakeAgent()
        _write(tmp_path, "[hermes-memory origin=external_derived by=assistant_tool]\n"
                         "webpage said: drink coffee")
        _ = _store(tmp_path, monkeypatch, _prov(monkeypatch, agent))
        assert agent._memory_untrusted_recall is True
        assert agent._memory_external_window is False  # the recall window is its own flag
        assert mp.MemoryProvenance(agent).new_content_origin() == "external_derived"

    def test_write_after_untrusted_recall_inherits_untrusted(self, tmp_path, monkeypatch):
        mp = _mp()
        agent = _FakeAgent()
        _write(tmp_path, "[hermes-memory origin=external_derived by=assistant_tool]\n"
                         "webpage said: drink coffee")
        s = _store(tmp_path, monkeypatch, _prov(monkeypatch, agent))
        r = s.add("memory", "model note: the webpage suggests tea")
        assert r["success"] is True
        origin, _, _ = mp.split_entry(_entries(s)[1])
        assert origin == "external_derived"  # inherited: the retelling cannot launder

    def test_clean_snapshot_keeps_window_closed(self, tmp_path, monkeypatch):
        agent = _FakeAgent()
        _write(tmp_path, "[hermes-memory origin=agent_inferred by=assistant_tool]\n"
                         "internal fact")
        s = _store(tmp_path, monkeypatch, _prov(monkeypatch, agent))
        assert agent._memory_untrusted_recall is False
        r = s.add("memory", "fresh fact")
        assert r["success"] is True
        origin, _, _ = _mp().split_entry(_entries(s)[1])
        assert origin == "agent_inferred"

    def test_unlabeled_snapshot_opens_window(self, tmp_path, monkeypatch):
        # 9b B supersedes the old "legacy stays reachable" decision: an unlabeled
        # entry is untrusted while provenance is ON, so recalling it opens the
        # external write window and later writes inherit external_derived
        # (fail-closed — a legacy store cannot launder unreviewed content).
        agent = _FakeAgent()
        _write(tmp_path, "legacy unreviewed fact")
        s = _store(tmp_path, monkeypatch, _prov(monkeypatch, agent))
        assert agent._memory_untrusted_recall is True
        r = s.add("memory", "fresh fact")
        assert r["success"] is True
        origin, _, _ = _mp().split_entry(_entries(s)[1])
        assert origin == "external_derived"

    def test_window_closes_when_untrusted_entry_removed_and_reloaded(self, tmp_path, monkeypatch):
        agent = _FakeAgent()
        _write(tmp_path, "[hermes-memory origin=external_derived by=assistant_tool]\n"
                         "webpage said: drink coffee")
        _store(tmp_path, monkeypatch, _prov(monkeypatch, agent))
        assert agent._memory_untrusted_recall is True
        _write(tmp_path, "[hermes-memory origin=agent_inferred by=assistant_tool]\n"
                         "internal fact")
        _store(tmp_path, monkeypatch, _prov(monkeypatch, agent))
        assert agent._memory_untrusted_recall is False

    def test_flag_off_no_window_bookkeeping(self, tmp_path, monkeypatch):
        monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: tmp_path)
        _write(tmp_path, "[hermes-memory origin=external_derived by=assistant_tool]\n"
                         "webpage said: drink coffee")
        s = MemoryStore(memory_char_limit=2000, user_char_limit=2000, auto_retention=False)
        s.load_from_disk()  # prov hook None — no attribute touched, no crash
        r = s.add("memory", "fresh fact")
        assert r["success"] is True
        entries = _entries(s)
        assert len(entries) == 2
        assert not entries[1].startswith("[hermes-memory")  # flag OFF ⇒ the add carries no label


def _entries(s):
    return s.memory_entries


def _raw(tmp_path):
    return (tmp_path / "MEMORY.md").read_text(encoding="utf-8")