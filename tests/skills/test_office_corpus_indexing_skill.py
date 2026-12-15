"""Smoke tests for the office-corpus-indexing skill scripts (no network).

- so_extractor: synthetic xlsx -> remark/clause nodes, typed EXTRACTED links,
  status captured in rationale. Skipped where openpyxl is absent (the skill's
  Prerequisites venv carries it; the fork test env may not).
- compose_prompt: fixture llm.py -> compose embeds base rules + profile and
  extends the relation enum; --restore returns the pristine bytes.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[2] / "optional-skills" / "productivity" / "office-corpus-indexing"
SCRIPTS = SKILL / "scripts"


def _py():
    return sys.executable


@pytest.fixture
def synthetic_xlsx(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Лист замечаний"
    ws.append(["№ п/п", "Раздел, подраздел, пункт РЭ", "Описание замечания",
               "Замечания", "Круг 1", "Круг 2"])
    ws.append(["1", "п. 8.4 Уход при эксплуатации", "Требует уточнения",
               "Уточнить режим", "Принято", ""])
    ws.append(["2", "п. 12.1 Хранение", "Несостыковка", "Править", "Отклонено", "Принято"])
    p = tmp_path / "so.xlsx"
    wb.save(p)
    return p


def test_so_extractor_nodes_links_status(synthetic_xlsx, tmp_path):
    out = tmp_path / "frag.json"
    r = subprocess.run(
        [_py(), str(SCRIPTS / "so_extractor.py"),
         "--corpus", str(synthetic_xlsx.parent), "--out", str(out)],
        capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stderr
    g = json.loads(out.read_text(encoding="utf-8"))
    labels = " | ".join(n["label"] for n in g["nodes"])
    assert "Замечание 1" in labels and "п. 8.4" in labels
    stubs = [n for n in g["nodes"] if n.get("metadata", {}).get("graphify_reference_stub")]
    assert stubs, "clause stubs expected"
    links = g["links"]
    assert links and all(l["confidence"] == "EXTRACTED" for l in links)
    rels = {l["relation"] for l in links}
    assert rels <= {"addresses", "agrees", "rejects"}
    assert any("согласован" in (l["relation"]) or "Принято" in json.dumps(
        {n["id"]: n.get("rationale") for n in g["nodes"]}, ensure_ascii=False)
        for l in links) or any(
        "статус" in (n.get("rationale") or "") for n in g["nodes"])


def test_compose_prompt_embeds_profile_and_restores(tmp_path):
    pristine = (
        '_EXTRACTION_SYSTEM = """\\\n'
        "OLD RULES\n"
        '"""\n'
        'SCHEMA = {"relation":"calls|implements|references|cites|conceptually_related_to|shares_data_with|semantically_similar_to"}\n'
    )
    llm = tmp_path / "llm.py"
    llm.write_text(pristine, encoding="utf-8")
    backup = tmp_path / "llm.py.bak-pre-struct-prompt"
    backup.write_text(pristine, encoding="utf-8")
    profile = tmp_path / "profile.md"
    profile.write_text("PROFILE-RULE-X", encoding="utf-8")

    r = subprocess.run(
        [_py(), str(SCRIPTS / "compose_prompt.py"),
         "--profile", str(profile), "--llm", str(llm)],
        capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stderr
    patched = llm.read_text(encoding="utf-8")
    assert "PROFILE-RULE-X" in patched
    assert "STRUCTURE-FIRST" in patched
    assert "contains_section" in patched
    assert (SCRIPTS / "base_rules.txt").read_text(encoding="utf-8").splitlines()[0] in patched

    r2 = subprocess.run(
        [_py(), str(SCRIPTS / "compose_prompt.py"), "--restore", "--llm", str(llm)],
        capture_output=True, text=True, timeout=60, check=False)
    assert r2.returncode == 0, r2.stderr
    assert llm.read_text(encoding="utf-8") == pristine


def test_nc_manifest_maps_and_flags_drift(tmp_path):
    loc, ncr = tmp_path / "copy", tmp_path / "nc"
    (loc / "РЭ").mkdir(parents=True)
    (ncr / "РЭ").mkdir(parents=True)
    (loc / "РЭ" / "a.pdf").write_bytes(b"x")
    (loc / "РЭ" / "b.pdf").write_bytes(b"x")
    (ncr / "РЭ" / "a.pdf").write_bytes(b"x")  # b.pdf absent in NC -> drift
    out = tmp_path / "graph" / "nc-map.json"
    out.parent.mkdir()
    r = subprocess.run(
        [_py(), str(SCRIPTS / "nc_manifest.py"), "--corpus", str(loc),
         "--nc-root", str(ncr), "--out", str(out)],
        capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stderr
    m = json.loads(out.read_text(encoding="utf-8"))
    assert m["mapped"] == {"РЭ/a.pdf": "РЭ/a.pdf"}
    assert m["missing_in_nc"] == ["РЭ/b.pdf"]