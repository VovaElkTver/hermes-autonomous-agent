#!/usr/bin/env python
"""Eval a graphify graph.json against ground truth extracted from the corpus.

Ground truth (deterministic, no LLM):
  - РЭ sections/clauses: parse "Содержание" page of each РЭ PDF (pypdf text layer)
    -> expected section numbers + titles.
  - СО remark rows: parse each СО xlsx sheet (openpyxl) -> (remark №, clause ref
    from column "Раздел, подраздел, пункт РЭ", final status token).

Metrics printed:
  - section recall: expected sections found as graph nodes (number-token match)
  - remark coverage: expected remark rows present as graph nodes (№ + clause)
  - addresses precision: structural remark->clause links vs expected pairs
  - status coverage: rationale tokens (принято/согласовано/отклонено) present
  - noise: nodes whose source_file is a graphify artifact (manifest/graph.html)

Usage: eval_structure.py --graph <graph.json> --corpus <dir with pdf+xlsx>
"""
import argparse, json, os, re, sys, collections
from pathlib import Path

SEC_RE = re.compile(r"^\s*(\d{1,2})\.\s+([А-ЯЁA-Za-z][^\u2026.]{3,60})")
CLAUSE_NUM = re.compile(r"\b(\d{1,2}(?:\.\d+){0,2})\b")
STATUS_RE = re.compile(r"(принят\w*|согласован\w*|отклон\w*)", re.I)

def norm(s):
    return re.sub(r"[^0-9a-zA-Zа-яёА-ЯЁ]+", " ", (s or "").lower()).strip()

def ground_truth_toc(pdf_paths):
    """Return {pdf_stem: [(sec_no, sec_title_norm), ...]} from Содержание pages."""
    from pypdf import PdfReader
    gt = {}
    for p in pdf_paths:
        r = PdfReader(str(p))
        secs = []
        for pg in r.pages[:4]:
            t = pg.extract_text() or ""
            if "Содержание" not in t:
                continue
            for line in t.splitlines():
                m = SEC_RE.match(line)
                if m:
                    secs.append((m.group(1), norm(m.group(2))[:25]))
            if secs:
                break
        gt[Path(p).stem] = secs
    return gt

def ground_truth_remarks(xlsx_paths):
    """Return {xlsx_stem: [(remark_no, clause_no_or_None, status_or_None), ...]}."""
    import openpyxl
    gt = {}
    for p in xlsx_paths:
        wb = openpyxl.load_workbook(str(p), data_only=True)
        rows = []
        for ws in wb.worksheets:
            hdr_raw = [str(c or "") for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
            hdr = [norm(c) for c in hdr_raw]
            try:
                col_no = next(i for i, h in enumerate(hdr_raw) if "№" in h or "п/п" in h.lower())
                col_clause = next(i for i, h in enumerate(hdr) if "раздел" in h or "пункт" in h)
            except StopIteration:
                continue
            last_status_col = max(i for i, h in enumerate(hdr) if h)
            for row in ws.iter_rows(min_row=2, values_only=True):
                no = row[col_no] if col_no < len(row) else None
                if no is None:
                    continue
                clause = str(row[col_clause] or "") if col_clause < len(row) else ""
                cm = CLAUSE_NUM.search(clause)
                st = None
                for c in row:
                    if isinstance(c, str):
                        sm = STATUS_RE.search(c)
                        if sm:
                            st = sm.group(1).lower()
                rows.append((str(no).strip(), cm.group(1) if cm else None, st))
        gt[Path(p).stem] = rows
    return gt

def stem_family(name):
    """Map file stem to product family (kipchatelnik/kuler/...) by prefix keywords."""
    n = norm(name)
    keys = {
        "kipchatelnik": "kipchatelnik", "кипятильник": "kipchatelnik",
        "kuler": "kuler", "кулер": "kuler",
        "kofemachine": "kofemachine", "кофемашина": "kofemachine", "jl33": "kofemachine",
        "pech": "pech", "печь": "pech",
        "holod": "holod", "холодильник": "holod", "молочн": "holod", "молока": "holod", "molotka": "holod", "molotk": "holod",
        "shkaf": "shkaf", "шкаф": "shkaf", "вина": "shkaf", "vina": "shkaf",
    }
    fams = {v for k, v in keys.items() if k in n}
    return fams or {"?" + norm(name)[:12]}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--graph", required=True)
    ap.add_argument("--corpus", required=True)
    a = ap.parse_args()
    g = json.load(open(a.graph, encoding="utf-8"))
    nodes = g["nodes"]; links = g["links"]
    corpus = Path(a.corpus)
    pdfs = sorted(corpus.glob("*.pdf"))
    xlsxs = sorted(corpus.glob("*.xlsx"))
    gt_toc = ground_truth_toc(pdfs)
    gt_rem = ground_truth_remarks(xlsxs)

    labels = [(n, norm(n.get("label") or ""), str(n.get("source_file") or "")) for n in nodes]
    blob_all = " || ".join(l[1] for l in labels)

    # 1) section recall (per РЭ family)
    tot_exp = tot_hit = 0
    per_fam = {}
    for stem, secs in gt_toc.items():
        fams = stem_family(stem)
        fam_labels = [l[1] for l in labels if any(f in l[2] for f in fams) or any(f in l[1] for f in fams)]
        hit = 0
        for no, title in secs:
            pat = re.compile(r"(^|\s)" + re.escape(no) + r"(\.|\s|$)")
            if any(pat.search(fl) and any(w in fl for w in title.split()[:2]) for fl in fam_labels):
                hit += 1
        per_fam[stem] = (hit, len(secs))
        tot_exp += len(secs); tot_hit += hit
    print("== SECTION RECALL (Содержание -> graph nodes)")
    for k, (h, e) in per_fam.items():
        print(f"  {k}: {h}/{e}")
    print(f"  TOTAL: {tot_hit}/{tot_exp} = {tot_hit/max(tot_exp,1):.0%}")

    # 2) remark coverage + 3) addresses links
    lab = {n["id"]: norm(n.get("label") or "") for n in nodes}
    srcf = {n["id"]: str(n.get("source_file") or "") for n in nodes}
    remark_nodes = [(nid, l) for nid, l in lab.items() if "замечан" in l or re.match(r"^ответ \d", l)]
    tot_r = tot_rhit = 0
    for stem, rows in gt_rem.items():
        fams = stem_family(stem)
        fam_remarks = [(nid, l) for nid, l in remark_nodes if any(f in srcf[nid] for f in fams)]
        hit = 0
        for no, clause, st in rows:
            if any(l.startswith("замечание " + no.lower() + " ") or f"замечание {no}:" in l or f"замечание №{no}" in l for _, l in fam_remarks):
                hit += 1
        tot_r += len(rows); tot_rhit += hit
        print(f"  remarks {stem}: {hit}/{len(rows)}")
    print(f"== REMARK COVERAGE: {tot_rhit}/{tot_r}")

    addr = [l for l in links if l.get("relation") in ("addresses", "amends", "agrees", "rejects", "responds_to")]
    addr_ok = 0
    for l in addr:
        sl, tl = lab.get(l["source"], ""), lab.get(l["target"], "")
        if "замечан" in sl and CLAUSE_NUM.search(tl):
            addr_ok += 1
    print(f"== ADDRESSES-type links: {len(addr)} total, remark->clause: {addr_ok}")

    # 4) statuses in rationale
    st_count = collections.Counter()
    for n in nodes:
        for m in STATUS_RE.finditer(n.get("rationale") or ""):
            st_count[m.group(1).lower()[:10]] += 1
    print("== STATUS tokens in rationale:", dict(st_count))

    # 5) noise
    noise = [n["id"] for n in nodes if re.search(r"(manifest|graph\.html|graphify)", str(n.get("source_file") or ""), re.I)
             and "converted" not in str(n.get("source_file") or "")]
    print(f"== NOISE nodes (tool artifacts as source): {len(noise)}", noise[:5])

if __name__ == "__main__":
    main()
