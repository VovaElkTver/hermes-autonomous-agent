#!/usr/bin/env python
"""Idempotent environment setup for office-corpus-indexing.

Creates a dedicated venv with graphifyy[office,pdf,openai], seeds a
placeholder provider config (NO keys — the key env var is referenced by name),
and verifies the install. Re-running is safe: existing venv/config are kept.

Usage: setup_env.py [--venv <dir>] [--providers <path>]
"""
import argparse, json, os, subprocess, sys
from pathlib import Path

DEFAULT_VENV = "~/.hermes/cache/office-corpus-venv"
PROVIDERS_TEMPLATE = {
    "office-local": {
        "base_url": "http://<openai-compat-endpoint>/v1",
        "default_model": "<model>",
        "env_key": "<KEY_ENV>",
        "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
        "temperature": 0,
        "max_tokens": 131072,
        "pricing": {"input": 0.0, "output": 0.0},
    }
}


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--venv", default=DEFAULT_VENV)
    ap.add_argument("--providers", default="~/.graphify/providers.json")
    a = ap.parse_args(argv)
    venv = Path(a.venv).expanduser()
    prov = Path(a.providers).expanduser()

    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not py.exists():
        r = run(["uv", "venv", str(venv), "--python", "3.12"])
        if r.returncode != 0:
            print("uv venv failed:", r.stderr.strip()[:300], file=sys.stderr)
            return 1
    r = run([str(py), "-m", "pip", "install", "-q", "graphifyy[office,pdf,openai]==0.9.130"])
    if r.returncode != 0:
        print("pip install failed:", r.stderr.strip()[:300], file=sys.stderr)
        return 1
    if not prov.exists():
        prov.parent.mkdir(parents=True, exist_ok=True)
        prov.write_text(json.dumps(PROVIDERS_TEMPLATE, indent=2), encoding="utf-8")
        print(f"seeded placeholder providers: {prov} (fill base_url/model/env_key; NO keys)")
    r = run([str(py), "-c", "import graphify, openpyxl, pypdf; print('graphify', graphify.__version__ if hasattr(graphify,'__version__') else 'ok')"])
    if r.returncode != 0:
        print("verify failed:", r.stderr.strip()[:300], file=sys.stderr)
        return 1
    print(r.stdout.strip())
    print(f"venv: {venv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())