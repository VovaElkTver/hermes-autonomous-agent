"""controller.checkrun — detector commands for check steps
(TZ controller-wake-syscalls v1, §B/D).

A check step carries a machine predicate (``check_cmd``): a command whose rc
decides the step without an LLM turn. The pump's pre-gate runs it BEFORE the
wake turn:

- rc=0 → the step is closed silently: no run row, no LLM wake, no chat
  noise. ("тишина в чате, шум к человеку" applies to machine checks too —
  a passing detector wakes nobody.)
- rc!=0 → the report becomes the step's wake brief: ONE agent turn with the
  report, not N detector logs.
"""
from __future__ import annotations

import subprocess

#: Detector budget (seconds): a detector is a probe, not a build.
CHECK_TIMEOUT_S = 60
#: How much of the detector output rides in the wake brief.
REPORT_TAIL_CHARS = 2000


def run_check(cmd: str, workdir: str, timeout: int = CHECK_TIMEOUT_S,
              env: dict | None = None) -> tuple[bool, str]:
    """Run a detector command. Returns ``(rc == 0, report)`` where report is
    the trimmed stdout+stderr tail (the text a failed check's wake turn
    sees). A timeout/exception counts as a failure with a report — a
    detector that cannot run is not a pass."""
    try:
        p = subprocess.run(cmd, shell=True, cwd=workdir or ".",
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout, check=False, env=env)
        report = ((p.stdout or "") + ("\n" + p.stderr if p.stderr else "")).strip()
        return p.returncode == 0, report[-REPORT_TAIL_CHARS:]
    except subprocess.TimeoutExpired:
        return False, f"check_cmd timed out after {timeout}s: {cmd}"
    except Exception as exc:
        return False, f"check_cmd could not run: {exc}"
