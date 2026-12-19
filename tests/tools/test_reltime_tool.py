"""reltime native tool: provenance pin + behavior pins + registration smoke."""
import hashlib
import json
from pathlib import Path

from tools.reltime import _reltime, RELTIME_SCHEMA
from tools.registry import registry

CORE_MD5 = "179d05306c8791eeb25e8f230f35c01d"  # byte-identical to ~/projects/reltime-mcp/core/reltime_core.py


def test_core_copy_is_byte_identical_to_canon():
    core = Path(__file__).resolve().parents[2] / "tools" / "reltime_core.py"
    assert hashlib.md5(core.read_bytes()).hexdigest() == CORE_MD5


def test_registered_and_in_core_toolset():
    import importlib
    mod = importlib.import_module("tools.reltime")  # triggers registry.register
    assert mod.RELTIME_SCHEMA["name"] == "reltime"
    assert registry.get_entry("reltime") is not None
    from toolsets import _HERMES_CORE_TOOLS
    assert "reltime" in _HERMES_CORE_TOOLS


def test_parse_yesterday_evening_ends_2359():
    out = json.loads(_reltime("parse", time="вчера вечером", now="2026-12-19T12:00:00"))
    assert out["start"] == "2026-12-18T18:00+03:00"
    assert out["end"] == "2026-12-18T23:59+03:00"
    assert out["state"] == "past"


def test_parse_day_after_tomorrow_not_day():
    out = json.loads(_reltime("parse", time="послезавтра", now="2026-12-19T12:00:00"))
    assert out["start"] == "2026-12-21T00:00+03:00"


def test_phrase_night_attribution():
    out = json.loads(_reltime("phrase", time="2026-12-19T03:00:00", now="2026-12-19T12:00:00"))
    assert "ночью" in out["phrase"]
    assert out["notes"], "hour<6 must carry the night note"


def test_phrase_yesterday_evening():
    out = json.loads(_reltime("phrase", time="2026-12-18T20:00:00", now="2026-12-19T12:00:00"))
    assert out["phrase"].startswith("вчера вечером")
    assert out["tense"] == "past"


def test_now_action():
    out = json.loads(_reltime("now", now="2026-12-19T12:00:00"))
    assert out["now_iso"] == "2026-12-19T12:00+03:00"
    assert out["weekday"] and out["part_of_day"]


def test_schema_shape():
    assert RELTIME_SCHEMA["name"] == "reltime"
    assert RELTIME_SCHEMA["parameters"]["required"] == ["action"]