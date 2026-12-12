"""Phase 4 skill-selection prep (prescription 2): ``process_message`` must draw
``available_skills`` from the real skill catalog — ``status == "unique"`` rows
only — instead of the hardcoded tool list that made selection degenerate."""

from unittest.mock import MagicMock

import pytest

from gateway import phase4_integration

# Fixture rows mirror ``_skill_catalog()`` entries; the wiring reads only
# ``name`` and ``status``.
EMOTION_RESULT = {
    "emotion": {"dominant": "neutral", "emotions": {}, "intensity": 0.5},
    "tone_adjustment": {"tone": "standard"},
}


@pytest.fixture
def phase4(monkeypatch, tmp_path):
    """The phase4_integration module over fully mocked subsystems, with the
    global instance bound so the module-level ``process_message`` runs the
    real ``process_inbound_message`` pipeline."""
    for name in ("init_selection_system", "init_lifecycle_system",
                 "init_layer_separation", "init_two_process_system"):
        monkeypatch.setattr(phase4_integration, name, MagicMock())
    monkeypatch.setattr(phase4_integration, "process_message_with_two_process",
                        MagicMock(return_value=EMOTION_RESULT))
    monkeypatch.setattr(phase4_integration, "log_selection_with_layers",
                        MagicMock(return_value={"warnings": None}))
    monkeypatch.setattr(phase4_integration, "check_synthesis_needed",
                        MagicMock(return_value={"should_synthesize": False}))
    monkeypatch.setattr(phase4_integration, "select_skill",
                        MagicMock(return_value={"skill": "terminal", "strategy": "D_hierarchical",
                                                "confidence": 0.9}))
    integration = phase4_integration.Phase4Integration(cache_dir=str(tmp_path / "cache"))
    monkeypatch.setattr(phase4_integration, "_phase4_integration", integration)
    return phase4_integration


def test_process_message_selects_from_catalog(phase4, monkeypatch):
    catalog_rows = [
        {"name": "terminal", "tier": "local", "status": "unique"},
        {"name": "read_file", "tier": "local", "status": "unique"},
        {"name": "web_search", "tier": "external", "status": "shadowed"},
        {"name": "ghost_copy", "tier": "local", "status": "ambiguous"},
    ]
    catalog = MagicMock(return_value=[dict(row) for row in catalog_rows])
    monkeypatch.setattr(phase4, "_skill_catalog", catalog)

    result = phase4.process_message("session-1", "run the tests")

    assert "error" not in result
    catalog.assert_called_once_with(skip_disabled=True)
    kwargs = phase4.select_skill.call_args.kwargs
    assert kwargs["available_skills"] == ["terminal", "read_file"]
    assert kwargs["query"] == "run the tests"
    assert kwargs["session_id"] == "session-1"


def test_shadowed_and_ambiguous_skills_excluded(phase4, monkeypatch):
    # A shadowed lower-tier copy shares the winner's name; a per-name dedup or
    # a missing status filter would leak it into the pool as a duplicate.
    catalog_rows = [
        {"name": "terminal", "tier": "local", "status": "unique"},
        {"name": "terminal", "tier": "external", "status": "shadowed"},
        {"name": "stale_copy", "tier": "local", "status": "ambiguous"},
    ]
    monkeypatch.setattr(phase4, "_skill_catalog", MagicMock(return_value=catalog_rows))

    result = phase4.process_message("session-2", "hello")

    assert "error" not in result
    passed = phase4.select_skill.call_args.kwargs["available_skills"]
    assert passed == ["terminal"]