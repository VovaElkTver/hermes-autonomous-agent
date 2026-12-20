"""Provenance stamper: cross-referenced file header + $HERMES_HOME registry."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import provenance_stamp as ps


@pytest.fixture()
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    (h / "config.yaml").write_text(
        "identity:\n  id: test-agent\n  generation: 7\n  name: test\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(h))
    monkeypatch.delenv("HERMES_AGENT_ID", raising=False)
    monkeypatch.delenv("HERMES_GENERATION", raising=False)
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    monkeypatch.delenv("HERMES_PROVENANCE_REGISTRY", raising=False)
    return h


def _run(path, why, **kw):
    argv = [str(path), "--why", why]
    for k, v in kw.items():
        argv += [f"--{k.replace('_', '-')}", str(v)] if v is not True else [f"--{k.replace('_', '-')}"]
    return ps.main(argv)


def test_py_stamp_uses_config_identity_and_home_registry(tmp_path, home):
    f = tmp_path / "x.py"
    f.write_text('#!/usr/bin/env python3\nprint(1)\n', encoding="utf-8")
    assert _run(f, "first") == 0
    head = f.read_text(encoding="utf-8").splitlines()[1]
    assert head.startswith("# provenance: ref=prov-")
    assert "agent=test-agent" in head and "gen=7" in head
    reg = home / "provenance.jsonl"
    entry = json.loads(reg.read_text(encoding="utf-8").strip())
    assert entry["agent"] == "test-agent" and entry["gen"] == 7
    assert entry["prev_ref"] is None and entry["ref"] in head


def test_restamp_chains_prev_ref(tmp_path, home):
    f = tmp_path / "x.py"
    f.write_text("print(1)\n", encoding="utf-8")
    _run(f, "first")
    _run(f, "second")
    assert f.read_text(encoding="utf-8").count("# provenance:") == 1
    entries = [json.loads(l) for l in (home / "provenance.jsonl").read_text().splitlines()]
    assert len(entries) == 2 and entries[1]["prev_ref"] == entries[0]["ref"]


def test_md_stamp_after_frontmatter(tmp_path, home):
    f = tmp_path / "doc.md"
    f.write_text("---\ntitle: t\n---\n# H\nbody\n", encoding="utf-8")
    assert _run(f, "md touch") == 0
    lines = f.read_text(encoding="utf-8").splitlines()
    assert lines[3].startswith("<!-- provenance:") and lines[3].endswith("-->")
    assert lines[4] == "# H"


def test_no_registry_flag_skips_registry(tmp_path, home):
    f = tmp_path / "x.sh"
    f.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    assert _run(f, "sh", no_registry=True) == 0
    assert not (home / "provenance.jsonl").exists()


def test_refuses_other_suffixes(tmp_path, home):
    f = tmp_path / "x.txt"
    f.write_text("hi\n", encoding="utf-8")
    assert _run(f, "nope") == 2
