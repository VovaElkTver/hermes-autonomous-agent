"""Plugin-API ratchet (Schaefer letter 17.12, point 1).

Pins the plugin-visible symbol surface: every gateway/agent/tools/hermes_state
import made by fork plugins is recorded in plugin_api_manifest.json. An upstream
sync that moves or removes such a symbol fails here immediately instead of
breaking third-party plugins in production (upstream issue #163134 class).
Regenerate consciously: python tests/gateway/gen_plugin_manifest.py (this file's
scan logic is the single source of truth).
"""
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGINS = ROOT / "plugins"
MANIFEST = Path(__file__).parent / "plugin_api_manifest.json"
TOPS = ("gateway", "agent", "tools", "hermes_state", "model_tools")


def scan() -> dict:
    manifest = {}
    for p in sorted(PLUGINS.glob("*/**/*.py")):
        if ".venv" in str(p) or "/tests/" in str(p):
            continue
        try:
            tree = ast.parse(p.read_text())
        except Exception:
            continue
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in TOPS:
                    names.add(node.module + ":" +
                              ",".join(sorted(a.name for a in node.names)))
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.split(".")[0] in TOPS:
                        names.add(a.name)
        if names:
            manifest[p.relative_to(PLUGINS).as_posix()] = sorted(names)
    return manifest


def test_plugin_api_surface_matches_manifest():
    current = scan()
    pinned = json.loads(MANIFEST.read_text())
    added = {k: v for k, v in current.items() if pinned.get(k) != v}
    removed = {k: v for k, v in pinned.items() if current.get(k) != v}
    assert not added and not removed, (
        "plugin-visible API surface changed since manifest pin; "
        f"added/changed={sorted(added)[:5]} removed/changed={sorted(removed)[:5]}; "
        "regenerate manifest consciously after reviewing the sync diff")


if __name__ == "__main__":
    MANIFEST.write_text(json.dumps(scan(), indent=1, ensure_ascii=False) + "\n")
    print("manifest regenerated:", len(json.loads(MANIFEST.read_text())), "files")