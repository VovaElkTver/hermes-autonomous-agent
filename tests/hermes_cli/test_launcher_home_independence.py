"""Launch-time interpreter resolution in POSIX shell launchers.

Incident class (rtx5000, 24.12): a launcher generated under one HERMES_HOME
baked that home's ``tools/python-*/bin/python3`` as a literal and kept exec-ing
it after the home moved on — "HERMES_HOME as postfix". Contract now:
the recorded path is a fast path; a missing binary falls back to the newest
``tools/python-*/bin/python3`` under $HERMES_HOME (else the recorded home).
"""

import os
import stat
import subprocess
import sys
from pathlib import Path

from hermes_cli import _launchers


def _mint(tmp_path: Path, python_exe: Path, recorded_home: str) -> str:
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    script = (
        "import os, sys\n"
        "sys.path.insert(0, '/nonexistent-root')\n"  # parser fixture: checkout token present
        "print(os.environ.get('HERMES_HOME', ''), sys.version_info[0])\n"
        "print('PY=' + sys.executable)\n"
    )
    # Reuse the real mint path so format and parser can never drift apart.
    original = _launchers._mint_shell_launcher
    result = original("hermes-test", out, python_exe, script)
    assert result is not None
    text = Path(result).read_text(encoding="utf-8")
    os.remove(result) if False else None
    return text


def test_launcher_falls_back_to_hermes_home_python(tmp_path):
    """Recorded interpreter gone + HERMES_HOME set -> its newest python-* wins."""
    real_python = Path(sys.executable)
    fake_store = tmp_path / "gone-home" / "tools" / "python-9.9.9+deadbeef-linux-x64" / "bin"
    fake_store.mkdir(parents=True)
    recorded = fake_store / "python3"  # deliberately never created -> -x fails

    other_home = tmp_path / "other-home"
    py_dir = other_home / "tools" / "python-3.14.9+00000000-linux-x64" / "bin"
    py_dir.mkdir(parents=True)
    shim = py_dir / "python3"
    shim.write_text("#!/bin/sh\necho \"shim:$0\"\n", encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)

    body = _mint(tmp_path, recorded, recorded_home=str(other_home))

    assert "PY0=" in body
    env = dict(os.environ, HERMES_HOME=str(other_home))
    proc = subprocess.run(["sh", "-c", f"{body}\n"], capture_output=True, text=True,
                          env=env, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert "shim:" in proc.stdout


def test_parser_reads_py0_line(tmp_path):
    """_launcher_python returns the RECORDED interpreter from the PY0= line."""
    real_python = Path(sys.executable)
    out = tmp_path / "out"
    out.mkdir()
    launcher = _launchers._mint_shell_launcher(
        "hermes-test", out, real_python, "import sys\nsys.path.insert(0, '/x')\nprint()\n")
    assert launcher is not None
    parsed = _launchers._launcher_python(launcher)
    # The PY0 definition carries the recorded literal even though exec uses "$PY0".
    assert parsed == real_python.resolve() or parsed == real_python
