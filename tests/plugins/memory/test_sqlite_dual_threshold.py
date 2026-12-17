"""Dual threshold: Cyrillic queries get min_score_ru ceiling, latin keep min_score."""

import pytest

from plugins.memory.sqlite import SqliteMemoryProvider


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    p = SqliteMemoryProvider()
    p.initialize("test-thresholds")
    return p


def test_max_score_selects_per_script(provider):
    assert provider._max_score("disk full at night") == pytest.approx(0.35)
    assert provider._max_score("диск в ноль ночью") == pytest.approx(0.45)


def test_min_score_ru_override(provider, monkeypatch):
    monkeypatch.setattr(provider, "_cfg",
                        lambda key, default=None: 0.6 if key == "min_score_ru" else default)
    assert provider._max_score("диск ночью") == pytest.approx(0.6)
    assert provider._max_score("disk night") == pytest.approx(0.35)