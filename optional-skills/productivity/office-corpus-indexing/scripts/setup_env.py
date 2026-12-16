#!/usr/bin/env python
"""Idempotent environment setup for office-corpus-indexing.

Creates a dedicated venv with graphifyy[office,pdf,openai], seeds a
placeholder provider config (NO keys — the key env var is referenced by name),
and verifies the install. Re-running is safe: existing venv/config are kept.

Usage: setup_env.py [--venv <dir>] [--providers <path>]
"""
import argparse, json, os, re, subprocess, sys
from pathlib import Path

DEFAULT_VENV = "~/.hermes/cache/office-corpus-venv"
SKILL_CONFIG = "~/.hermes/office-corpus.json"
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


def resolve_provider(skill_cfg: Path, hermes_cfg: Path):
    """Provider for graphify: skill config block > agent config > None (template)."""
    if skill_cfg.exists():
        try:
            blk = json.loads(skill_cfg.read_text(encoding="utf-8")).get("provider")
            if blk and blk.get("base_url"):
                return blk.get("name", "office-agent"), blk
        except (json.JSONDecodeError, OSError):
            pass
    if hermes_cfg.exists():
        txt = hermes_cfg.read_text(encoding="utf-8")
        m = re.search(r"^\s*base_url:\s*(\S+)", txt, re.MULTILINE)
        d = re.search(r"^\s*default:\s*(\S+)", txt, re.MULTILINE)
        if m:
            return "office-agent", {
                "base_url": m.group(1).rstrip("'\""),
                "default_model": d.group(1) if d else "<model>",
                "env_key": "",
                "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
                "temperature": 0,
                "max_tokens": 131072,
            }
    return None, None


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--venv", default=DEFAULT_VENV)
    ap.add_argument("--providers", default="~/.graphify/providers.json")
    ap.add_argument("--skill-config", default=SKILL_CONFIG,
                    help="skill config with separate provider block (override)")
    ap.add_argument("--hermes-config", default="~/.hermes/config.yaml",
                    help="agent config used as provider default")
    ap.add_argument("--index", default="https://pypi.org/simple",
                    help="package index for uv (host mirror may lack the package)")
    a = ap.parse_args(argv)
    venv = Path(a.venv).expanduser()
    prov = Path(a.providers).expanduser()

    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not py.exists():
        r = run(["uv", "venv", str(venv), "--python", "3.12"])
        if r.returncode != 0:
            print("uv venv failed:", r.stderr.strip()[:300], file=sys.stderr)
            return 1
    r = run(["uv", "pip", "install", "--python", str(py), "-q",
             "--default-index", a.index,
             "graphifyy[office,pdf,openai]==0.9.130"])
    if r.returncode != 0:
        print("pip install failed:", r.stderr.strip()[:300], file=sys.stderr)
        return 1
    if not prov.exists():
        prov.parent.mkdir(parents=True, exist_ok=True)
        name, blk = resolve_provider(
            Path(a.skill_config).expanduser(), Path(a.hermes_config).expanduser())
        if blk:
            prov.write_text(json.dumps({name: blk}, indent=2), encoding="utf-8")
            print(f"seeded providers from config: {prov} [{name}] {blk['base_url']}")
        else:
            prov.write_text(json.dumps(PROVIDERS_TEMPLATE, indent=2), encoding="utf-8")
            print(f"seeded placeholder providers: {prov} (fill base_url/model/env_key; NO keys)")
    r = run([str(py), "-c", "import graphify, openpyxl, pypdf, openai; print('graphify', graphify.__version__ if hasattr(graphify,'__version__') else 'ok')"])
    if r.returncode != 0:
        print("verify failed:", r.stderr.strip()[:300], file=sys.stderr)
        return 1
    print(r.stdout.strip())
    print(f"venv: {venv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())