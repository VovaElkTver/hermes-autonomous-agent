#!/usr/bin/env python
"""Sidecar NC-manifest for an indexed corpus: relpath -> canonical NC location.

The index is built on a LOCAL COPY of the corpus (docs live in Nextcloud); the
graph nodes carry local relpaths. This script writes `nc-map.json` next to the
graph so any consumer can resolve a node's source document back to NC:

  python nc_manifest.py --corpus <local copy dir> --nc-root <synced NC dir> \
      [--nc-base <webdav/https base>] [--out <graph dir>/nc-map.json]

Idempotent: re-running rewrites the manifest. Files present locally but absent
from --nc-root are listed under "missing_in_nc" (drift signal), never dropped.
"""
import argparse, json, sys
from pathlib import Path


def relpaths(root: Path):
    for p in sorted(root.rglob("*")):
        if p.is_file():
            yield p.relative_to(root).as_posix()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--nc-root", required=True)
    ap.add_argument("--nc-base", default="", help="public NC base (webdav/https) prepended to nc-root paths")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    corpus, nc_root = Path(a.corpus), Path(a.nc_root)
    if not corpus.is_dir() or not nc_root.is_dir():
        print("corpus/nc-root must be dirs", file=sys.stderr)
        return 2
    nc_set = set(relpaths(nc_root))
    loc_set = set(relpaths(corpus))
    mapping = {r: r for r in sorted(loc_set & nc_set)}
    missing = sorted(loc_set - nc_set)
    out = Path(a.out) if a.out else corpus.parent / "nc-map.json"
    out.write_text(json.dumps({"nc_root": str(nc_root), "nc_base": a.nc_base,
                               "note": "mapped keys/values are paths relative to nc_root",
                               "mapped": mapping, "missing_in_nc": missing},
                              indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"nc-map: {len(mapping)} mapped, {len(missing)} missing_in_nc -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())