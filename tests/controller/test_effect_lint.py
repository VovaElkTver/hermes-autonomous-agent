"""PR-D (plan: доктрина + lint-хук). Mechanical enforcement of the effect-queue
contract: ``Effects.enqueue()`` is WRITE-ONLY — a producer that forgets the
commit loses the effect (the grant-request bug class, fixed in ca5d9ecfca2).

This lint is a deterministic test, not a daemon: it scans effect producers for
enqueue call sites with no commit in the same scope. New producers that forget
the commit fail CI instead of silently losing effects at runtime.

Doctrine (see also ~/zoo/oa-int/deny-grant-effectloop/PR-D-doctrine.md):
  enqueue → commit (producer scope) → pump replays → handler consumes.
  Long-lived PROCESSES survive lifecycle via persist_on_release (#41225);
  long-lived EFFECTS survive via the queue. systemd is not introduced.
"""
import ast
import pathlib

import pytest

# Directories whose effect producers must commit. Tests/venv excluded.
SCAN_ROOTS = ("controller", "plugins/controller", "tools")
# Call sites allowed to enqueue without an immediate commit (documented reasons).
ALLOWLIST = {
    ("controller/outbox.py", "send"):
        "ticker commits the holder conn at tick end (:180/:198/:732); deferred "
        "commit → atomic loss window is one tick, never a split receipt/effect",
}


def _is_effects_receiver(node):
    """True for Effects(...).enqueue / self.effects.enqueue / effects.enqueue —
    NOT for unrelated .enqueue (agent_events.enqueue, bus.enqueue, ...)."""
    recv = node.func.value
    # Effects(...) constructor call
    if isinstance(recv, ast.Call) and isinstance(recv.func, ast.Name) \
            and recv.func.id == "Effects":
        return True
    if isinstance(recv, ast.Call) and isinstance(recv.func, ast.Attribute) \
            and recv.func.attr == "Effects":
        return True
    # name/attribute ending in "effects" (self.effects, effects, _effects)
    if isinstance(recv, ast.Attribute):
        return recv.attr.lower().endswith("effects")
    if isinstance(recv, ast.Name):
        return recv.id.lower().endswith("effects")
    return False


def _enclosing_commit(lines, idx):
    """Heuristic: a `.commit()` within the same block (next 20 lines, indent <=
    the enqueue line's indent) counts as the producer's commit."""
    en_indent = len(lines[idx]) - len(lines[idx].lstrip())
    for j in range(idx + 1, min(idx + 21, len(lines))):
        stripped = lines[j].strip()
        if not stripped or stripped.startswith("#"):
            continue
        cur_indent = len(lines[j]) - len(lines[j].lstrip())
        if cur_indent <= en_indent and ".commit()" in lines[j]:
            return True
        if cur_indent < en_indent and stripped:
            # left the block without seeing a commit
            return False
    return False


def find_uncommitted(root):
    root = pathlib.Path(root)
    bad = []
    for rel in SCAN_ROOTS:
        base = root / rel
        if not base.is_dir():
            continue
        for py in base.rglob("*.py"):
            try:
                text = py.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            lines = text.splitlines()
            try:
                tree = ast.parse(text)
            except Exception:
                continue
            relf = str(py.relative_to(root))
            for func in [n for n in ast.walk(tree)
                         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
                for node in ast.walk(func):
                    if not (isinstance(node, ast.Call)
                            and isinstance(node.func, ast.Attribute)
                            and node.func.attr == "enqueue"
                            and _is_effects_receiver(node)):
                        continue
                    if (relf, func.name) in ALLOWLIST:
                        continue
                    idx = node.lineno - 1
                    if _enclosing_commit(lines, idx):
                        continue
                    bad.append(f"{relf}:{node.lineno} ({func.name})")
    return bad


def test_effect_producers_commit(repo_root):
    bad = find_uncommitted(repo_root)
    assert not bad, (
        "Effects.enqueue() is write-only — these producers never commit "
        "(lost-effect bug class):\n" + "\n".join(bad))


def test_lint_catches_uncommitted_producer(tmp_path):
    """Positive control: the lint must actually flag a forgotten commit —
    otherwise it is decoration (the grant-request bug class, ca5d9ecfca2)."""
    pkg = tmp_path / "controller"
    pkg.mkdir()
    (pkg / "bad_producer.py").write_text(
        "from controller.effects import Effects\n"
        "def produce(conn):\n"
        "    Effects(conn).enqueue('x', 'k', {})\n"
        "    return 'ok'\n", encoding="utf-8")
    (pkg / "__init__.py").write_text("")
    bad = find_uncommitted(tmp_path)
    assert any("bad_producer.py" in b for b in bad), bad


@pytest.fixture
def repo_root():
    return pathlib.Path(__file__).resolve().parents[2]