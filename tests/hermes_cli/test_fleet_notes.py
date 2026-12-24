"""Fleet-notes notification tests.

Contract: on a moved checkout HEAD (stamp absent/other), the newest
FLEET-FEATURES.md `##` section is emitted exactly once into the provided sink and
the stamp is recorded; an unchanged HEAD prints nothing; a moved HEAD without a
notes file prints nothing but still stamps.
"""

from pathlib import Path

from hermes_cli import fleet_notes as fn


NOTES = """# FLEET-FEATURES — что нового во флоте (для агентов)

## 24.12 steering + config features

- steering body line one
- steering body line two

## 23.12 older topic

- old body
"""


def _make_repo(tmp_path: Path, head: str = "abc1234") -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "FLEET-FEATURES.md").write_text(NOTES, encoding="utf-8")
    # Stub git: fleet_notes shells out only for HEAD; emulate by stamp file control below.
    git_shim = tmp_path / "git"
    git_shim.write_text(
        f"#!/bin/sh\nif [ \"$1\" = rev-parse ]; then echo {head}; fi\n", encoding="utf-8")
    git_shim.chmod(0o755)
    return root


def test_prints_newest_section_once(tmp_path, monkeypatch):
    root = _make_repo(tmp_path)
    home = tmp_path / "home"
    monkeypatch.setattr(fn, "_git_short_head", lambda _root: "abc1234")

    out: list[str] = []
    assert fn.maybe_print_fleet_notes(root=root, home=home, log=out.append) is True
    text = "\n".join(out)
    assert "## 24.12 steering" in text
    assert "steering body line two" in text
    assert "older topic" not in text  # newest section only
    assert (home / fn.STAMP_FILENAME).read_text().strip() == "abc1234"

    # Same HEAD again: silent.
    out.clear()
    assert fn.maybe_print_fleet_notes(root=root, home=home, log=out.append) is False
    assert out == []


def test_head_moved_reprints(tmp_path, monkeypatch):
    root = _make_repo(tmp_path)
    home = tmp_path / "home"
    monkeypatch.setattr(fn, "_git_short_head", lambda _root: "1111111")
    assert fn.maybe_print_fleet_notes(root=root, home=home) is True
    monkeypatch.setattr(fn, "_git_short_head", lambda _root: "2222222")
    out: list[str] = []
    assert fn.maybe_print_fleet_notes(root=root, home=home, log=out.append) is True
    assert any("Fleet notes" in line for line in out)


def test_no_notes_file_stamps_silently(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setattr(fn, "_git_short_head", lambda _root: "abc1234")
    home = tmp_path / "home"
    out: list[str] = []
    assert fn.maybe_print_fleet_notes(root=root, home=home, log=out.append) is False
    assert (home / fn.STAMP_FILENAME).exists()


def test_truncated_section_gets_ellipsis(tmp_path, monkeypatch):
    long_body = "\n".join(f"- line {i}" for i in range(30))
    root = tmp_path / "repo"
    root.mkdir()
    (root / "FLEET-FEATURES.md").write_text(
        f"# header\n\n## newest\n\n{long_body}\n", encoding="utf-8")
    monkeypatch.setattr(fn, "_git_short_head", lambda _root: "abc1234")
    out: list[str] = []
    assert fn.maybe_print_fleet_notes(root=root, home=tmp_path / "home", log=out.append) is True
    joined = "\n".join(out)
    assert "…" in joined
