#!/usr/bin/env python
"""Deterministic SO-protocol extractor: xlsx review sheets -> graph.json fragment.

No LLM: rows of the СО table become remark nodes; clause references become stub
nodes; edges are typed (addresses). Status/rounds go to rationale. This is the
reliable path for the review-sheet half of the corpus (graphify's semantic pass
is unreliable on table sidecars; see scratch/vsm experiments 14-15.12.2026).

Usage: so_extractor.py --corpus <dir with *.xlsx> --out <fragment graph.json>
"""
import argparse, json, re, sys
from pathlib import Path

import openpyxl

CLAUSE_RE = re.compile(r"(\d{1,2}(?:\.\d+){0,3})")
STATUS_RE = re.compile(r"(принят\w*|согласован\w*|отклон\w*)", re.IGNORECASE)


def slug(s):
    return re.sub(r"[^0-9a-zA-Zа-яёА-ЯЁ]+", "_", s.lower()).strip("_")[:40]


def extract_xlsx(path: Path):
    wb = openpyxl.load_workbook(str(path), data_only=True)
    nodes, links = [], []
    stem = path.stem
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        hdr = [str(c or "") for c in rows[0]]
        hnorm = [re.sub(r"\s+", " ", h).strip().lower() for h in hdr]
        try:
            col_no = next(i for i, h in enumerate(hdr) if "№" in h or "п/п" in h.lower())
            col_clause = next(i for i, h in enumerate(hnorm) if "раздел" in h and "пункт" in h)
            col_desc = next(i for i, h in enumerate(hnorm) if h.startswith("описан"))
            col_rem = next(i for i, h in enumerate(hnorm) if h.startswith("замечания"))
        except StopIteration:
            print(f"  skip {path.name}/{ws.title}: header not recognized", file=sys.stderr)
            continue
        tail_cols = [i for i in range(col_rem, len(hdr)) if i != col_rem]
        for r_i, row in enumerate(rows[1:], start=2):
            if all(c is None or str(c).strip() == "" for c in row):
                continue
            no = str(row[col_no] or "").strip() or f"r{r_i}"
            clause_raw = str(row[col_clause] or "").strip()
            desc = str(row[col_desc] or "").strip()
            remark = str(row[col_rem] or "").strip()
            # status: last non-empty cell after the remark column (rounds/statuses)
            status_parts = []
            for i in tail_cols:
                v = row[i] if i < len(row) else None
                if v is None or str(v).strip() == "":
                    continue
                v = str(v).strip()
                if STATUS_RE.search(v) and len(v) < 60:
                    status_parts.append(v)
            cm = CLAUSE_RE.search(clause_raw) or CLAUSE_RE.search(desc)
            clause_no = cm.group(1) if cm else None
            remark_id = f"{stem}_{slug(ws.title)}_remark_{slug(no)}"
            # rationale: round + status
            rat_parts = []
            if len(tail_cols) > 1:
                rat_parts.append(f"колонок-кругов: {len(tail_cols)}")
            if status_parts:
                rat_parts.append("статус: " + "; ".join(status_parts[:2]))
            nodes.append({
                "id": remark_id,
                "label": f"Замечание {no}: {remark[:70] or desc[:70]} (п. {clause_no})" if clause_no else f"Замечание {no}: {remark[:70] or desc[:70]}",
                "file_type": "document",
                "source_file": str(path),
                "rationale": "; ".join(rat_parts) or None,
            })
            if clause_no:
                clause_id = f"{stem}_clause_{clause_no.replace('.', '_')}"
                clause_title = clause_raw[:60] if clause_raw else desc[:60]
                nodes.append({
                    "id": clause_id,
                    "label": f"п. {clause_no} {clause_title}",
                    "file_type": "document",
                    "source_file": str(path),
                    "metadata": {"graphify_reference_stub": True},
                })
                rel = "agrees" if any("согласован" in s.lower() for s in status_parts) else (
                      "rejects" if any("отклон" in s.lower() for s in status_parts) else "addresses")
                links.append({
                    "source": remark_id, "target": clause_id, "relation": rel,
                    "confidence": "EXTRACTED", "confidence_score": 1.0,
                    "source_file": str(path),
                })
    # dedupe nodes by id
    seen = {}
    for n in nodes:
        seen[n["id"]] = n
    return {"nodes": list(seen.values()), "links": links}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    all_nodes, all_links = [], []
    for p in sorted(Path(a.corpus).glob("*.xlsx")):
        frag = extract_xlsx(p)
        all_nodes += frag["nodes"]
        all_links += frag["links"]
        print(f"{p.name}: {len(frag['nodes'])} nodes, {len(frag['links'])} links")
    seen = {}
    for n in all_nodes:
        seen[n["id"]] = n
    g = {"directed": True, "multigraph": False,
         "graph": {"hyperedges": [], "schema_version": 1, "graphify_version": "so-extractor-1"},
         "nodes": list(seen.values()), "links": all_links, "hyperedges": []}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(g, ensure_ascii=False), encoding="utf-8")
    print(f"TOTAL: {len(seen)} nodes, {len(all_links)} links -> {a.out}")


if __name__ == "__main__":
    main()
