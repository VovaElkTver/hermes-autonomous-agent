"""1c verdict (owner 14.12): git-ref audit field in the write ledger.

`_git_push_ref` extracts the ref/sha token of `git push <remote> <ref>` for the
ledger trace 'which push under which owner window'. Audit-only: the function
must never influence enforcement (no verdict, no block).
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path


def _load_plugin():
    if "plugins" not in sys.modules:
        pkg = types.ModuleType("plugins")
        pkg.__path__ = [str(Path(__file__).resolve().parents[2] / "plugins")]
        sys.modules["plugins"] = pkg
    src = Path(__file__).resolve().parents[2] / "plugins" / "fork-guardrails" / "__init__.py"
    modname = "plugins.fork_guardrails_git_ref_test"
    if modname in sys.modules:
        del sys.modules[modname]
    spec = importlib.util.spec_from_file_location(modname, src)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


def test_git_push_ref_extracts_token():
    mod = _load_plugin()
    assert mod._git_push_ref("git push origin main") == "main"
    assert mod._git_push_ref("git push git@github.com:r/r.git 1a2b3c4") == "1a2b3c4"
    assert mod._git_push_ref("git push -f origin feature/x") == "feature/x"
    assert mod._git_push_ref("git push origin main:main") == "main:main"


def test_git_push_ref_none_when_absent():
    mod = _load_plugin()
    assert mod._git_push_ref("git status") is None
    assert mod._git_push_ref("git push") is None  # no ref token
    assert mod._git_push_ref("") is None
    assert mod._git_push_ref(None) is None