#!/usr/bin/env python
"""Compose graphify _EXTRACTION_SYSTEM from base_rules.txt + a subtype profile.

Patches the installed graphify/llm.py in place (graphify has no prompt hook).
The target is resolved as: --llm > $GRAPHIFY_LLM_PY > importlib find_spec
("graphify") site-packages/graphify/llm.py — never a machine-local path.

Usage:
  compose_prompt.py --profile profiles/re.md          # patch for RE pass
  compose_prompt.py --restore                        # restore pristine backup
"""
import argparse, importlib.util, re, shutil, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

SCHEMA_OLD = '"relation":"calls|implements|references|cites|conceptually_related_to|shares_data_with|semantically_similar_to"'
SCHEMA_NEW = ('"relation":"calls|implements|references|cites|conceptually_related_to|shares_data_with|'
              'semantically_similar_to|responds_to|amends|supersedes|agrees|rejects|addresses|contains_section"')

STRUCTURAL_RULES = """
- STRUCTURE-FIRST: for documents (manuals, operation manuals/РЭ, review sheets/
  протоколы, specs) extract the DOCUMENT STRUCTURE as first-class nodes: numbered
  sections and clauses ("Раздел 8", "п. 14.3", "Таблица 4"), revision rounds
  ("круг замечаний 1/2/3", "Ответ 2/3 изготовителя"), and decision statuses
  ("Принято", "согласовано", "отклонено"). Node label must carry the section/
  clause number VERBATIM (e.g. "п. 8.4 Уход при эксплуатации"). Link clause nodes
  to their parent section node.
- Prefer MANY small structural nodes (one per section/clause/remark-row) over few
  large concept nodes. A manual chapter yields one node per numbered clause; a
  review sheet yields one node per remark row. Sparse summaries are failures.
- STRUCTURAL RELATIONS: use `addresses` (remark -> clause it concerns), `amends`
  (text changes a formulation), `agrees`/`rejects` (acceptance verdict),
  `contains_section` (parent section -> direct child clause only), `responds_to`
  (answer -> remark). Do not collapse these into `references` when the text is a
  review/acceptance workflow.
- STATUS CAPTURE: per-item decisions ("Принято", "согласовано", "отклонено",
  rounds "Ответ 2/3") go into the `rationale` attribute of the item node; never
  create separate status nodes.
- CROSS-DOCUMENT STUBS: when a file names a clause/section/table of ANOTHER
  document, create a reference-stub node (metadata.graphify_reference_stub=true,
  source_file = enclosing file) and link it with a structural relation. Label
  stubs with the verbatim clause number so identical clauses deduplicate.
"""


def resolve_llm(cli_path=None) -> Path:
    if cli_path:
        return Path(cli_path)
    import os
    env = os.environ.get("GRAPHIFY_LLM_PY")
    if env:
        return Path(env)
    spec = importlib.util.find_spec("graphify")
    if spec is None or not spec.origin:
        raise SystemExit("graphify not importable; pass --llm <path to graphify/llm.py>")
    return Path(spec.origin).parent / "llm.py"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--llm", help="path to graphify/llm.py (overrides env/import)")
    a = ap.parse_args(argv)
    LLM = resolve_llm(a.llm)
    PRISTINE = Path(str(LLM) + ".bak-pre-struct-prompt")
    if not PRISTINE.exists() and LLM.exists():
        shutil.copy2(LLM, PRISTINE)  # first patch: snapshot pristine for --restore
    if a.restore:
        shutil.copy2(PRISTINE, LLM)
        print("restored pristine llm.py")
        return 0
    if not a.profile:
        print("need --profile or --restore", file=sys.stderr)
        return 2
    if not PRISTINE.exists():
        print("pristine backup missing:", PRISTINE, file=sys.stderr)
        return 2
    src = PRISTINE.read_text(encoding="utf-8")  # always compose from pristine
    base = (HERE / "base_rules.txt").read_text(encoding="utf-8")
    profile = Path(a.profile).read_text(encoding="utf-8")
    # rebuild _EXTRACTION_SYSTEM from pristine base + profile + structural rules
    m = re.search(r'(_EXTRACTION_SYSTEM = """\\\n)(.*?)("""\n)', src, re.DOTALL)
    assert m, "anchor _EXTRACTION_SYSTEM not found"
    new_block = m.group(1) + base.rstrip() + "\n" + STRUCTURAL_RULES.strip() + \
        "\n\nADDITIONAL PROFILE RULES:\n" + profile.strip() + "\n" + m.group(3)
    src = src[:m.start()] + new_block + src[m.end():]
    assert SCHEMA_OLD in src, "schema relation enum not found"
    src = src.replace(SCHEMA_OLD, SCHEMA_NEW, 1)
    LLM.write_text(src, encoding="utf-8")
    print("patched llm.py with profile:", a.profile, "| schema extended:", SCHEMA_NEW[:60], "...")
    return 0


if __name__ == "__main__":
    sys.exit(main())
