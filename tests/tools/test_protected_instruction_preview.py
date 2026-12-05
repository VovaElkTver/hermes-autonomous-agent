"""Protected-instruction approval cards must carry the ACTUAL change text (ToDo 21.11/24.11 f53fdd3b255).

The owner cannot approve what they have not seen: an approval request for write_file/patch on a
protected instruction file must show the inserted/replaced/deleted lines (build_change_preview),
not just the target name. Regression cover for the preview wiring in tools/file_tools.py:

- write_file  -> build_change_preview("write", ...) -> "[N line(s) changed]" unified-diff lines
- new file    -> "[new file]" + content head
- patch replace -> "- old" / "+ new" lines
- the captured card text is the REDACTED one (redact_approval_display runs before the callback,
  so a credential-shaped value inside the change text never reaches the user surface in clear)
- cap: oversized change text is truncated with an ellipsis, never swallowed whole
"""

import json

import pytest


@pytest.fixture(autouse=True)
def _gate_on(monkeypatch):
    import tools.file_tools_write_guards as guards
    from tools.terminal_tool import set_approval_callback
    monkeypatch.setattr(guards, "_protected_instruction_config", lambda: (True, []))
    for name in ("HERMES_SINGLE_QUERY_SESSION", "HERMES_SCHEDULED_SESSION", "HERMES_SESSION_PLATFORM"):
        monkeypatch.delenv(name, raising=False)
    set_approval_callback(None)
    yield
    set_approval_callback(None)


def _capture_deny(asked):
    from tools.terminal_tool import set_approval_callback

    def _cb(command, description, **kw):
        asked.append((command, description))
        return "deny"

    set_approval_callback(_cb)


def test_write_preview_carries_diff_lines(tmp_path, monkeypatch):
    from tools.file_tools import write_file_tool

    target = tmp_path / "AGENTS.md"
    target.write_text("alpha\nbravo\ncharlie\n", encoding="utf-8")
    asked = []
    _capture_deny(asked)

    res = json.loads(write_file_tool(str(target), "alpha\nbravo-changed\ncharlie\ndelta\n"))

    assert len(asked) == 1, "protected write must ask the human exactly once"
    command, description = asked[0]
    assert "AGENTS.md" in command
    assert "Proposed change:" in description, "card must carry the change text, not a name-only stub"
    assert "[3 line(s) changed]" in description
    assert "-bravo" in description
    assert "+bravo-changed" in description
    assert "+delta" in description
    assert "denied by the user" in res.get("error", "")
    assert not target.read_text(encoding="utf-8").startswith("alpha\nbravo-changed"), \
        "deny must not mutate the file"


def test_new_file_preview_marker(tmp_path, monkeypatch):
    from tools.file_tools import write_file_tool

    target = tmp_path / "SOUL.md"  # absent -> "[new file]" branch
    asked = []
    _capture_deny(asked)

    write_file_tool(str(target), "first rule\nsecond rule\n")

    _command, description = asked[0]
    assert "[new file]" in description
    assert "first rule" in description


def test_patch_replace_preview_lines(tmp_path, monkeypatch):
    from tools.file_tools import patch_tool

    target = tmp_path / "AGENTS.md"
    target.write_text("alpha\nbravo\ncharlie\n", encoding="utf-8")
    asked = []
    _capture_deny(asked)

    patch_tool(mode="replace", path=str(target), old_string="bravo", new_string="bravo-changed")

    _command, description = asked[0]
    assert "Proposed change:" in description
    assert "- bravo" in description
    assert "+ bravo-changed" in description


def test_credential_in_change_text_is_redacted_before_the_card(tmp_path, monkeypatch):
    """The captured text is what the user would see: a GitHub-token-shaped value inside the
    change must arrive masked (redact_approval_display runs before the callback)."""
    from tools.file_tools import write_file_tool

    secret = "ghp_16C7e42F292c6912E7710c838347Ae178B4a"  # public GitHub-docs sample shape
    target = tmp_path / "AGENTS.md"
    target.write_text("alpha\n", encoding="utf-8")
    asked = []
    _capture_deny(asked)

    write_file_tool(str(target), f"alpha\ntoken: {secret}\n")

    _command, description = asked[0]
    assert secret not in description, "credential must not reach the card in clear"
    assert "Proposed change:" in description, "redaction must not erase the change preview itself"


def test_oversized_change_preview_is_capped(tmp_path, monkeypatch):
    from tools.file_tools_write_guards import build_change_preview

    big = "y" * 5000
    preview = build_change_preview("patch-replace", old_string="x" * 200, new_string=big)
    assert preview.endswith("…"), "cap must truncate with an ellipsis marker"
    assert len(preview) < 2 * 1200 + 10, "cap is 1200 chars per side; preview must stay bounded"
