"""Claims recompute: numbers in a report must be reproducible from artifacts.

Reads an eval results jsonl, recomputes choice/fields counts, compares against
the --claim values; nonzero exit on mismatch. The jq equivalent is printed so
the report carries a one-line machine check (bench discipline, Primordial-Order
pattern 6).
"""
from __future__ import annotations

import argparse
import json
import sys


def recompute(path: str) -> dict:
    rows = [json.loads(line) for line in open(path) if line.strip()]
    ok = [r for r in rows if r.get("choice_ok")]
    return {"n": len(rows),
            "choice_ok": len(ok),
            "fields_ok": sum(1 for r in ok if r.get("fields_ok"))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("jsonl")
    ap.add_argument("--claim-choice", type=int, required=True)
    ap.add_argument("--claim-fields", type=int, default=None)
    args = ap.parse_args()
    got = recompute(args.jsonl)
    ok = got["choice_ok"] == args.claim_choice and (
        args.claim_fields is None or got["fields_ok"] == args.claim_fields)
    print(json.dumps(got))
    print(f"jq: jq -s '[.[]|select(.choice_ok)]|length' {args.jsonl}"
          f"  # claim={args.claim_choice}")
    if not ok:
        print(f"MISMATCH claim_choice={args.claim_choice} claim_fields={args.claim_fields}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())