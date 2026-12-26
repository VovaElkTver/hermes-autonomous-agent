"""opwatch — built-in liveness tracking for long-running background operations.

Owner directive (Вл, 26.12): an observability mechanism like this must be part
of the fork by default, not an optional add-on. The recurring failure it
addresses: a detached pytest/omp/batch run goes silent, and neither the agent
nor the owner can tell "computing" from "wedged" without manual /proc digging
(observed: a baseline pytest spent 80 wall minutes at 14 CPU seconds).

Usage (any background op):

    from tools.opwatch import track
    with track("baseline-tests", pid=os.getpid(), log="/tmp/x.out"):
        ...

or from the outside:

    python -m tools.opwatch register <label> <pid> [logfile]
    python -m tools.opwatch sweep                 # refresh all, reap dead
    python -m tools.opwatch list                  # human table

State lives in $HERMES_HOME/cache/opwatch/*.json (scratch-class data:
entries of dead processes are reaped automatically; nothing here is precious).
"""

from __future__ import annotations

import argparse
import json
import os
import time

CACHE_DIRNAME = "cache/opwatch"
POLL_S = 5.0


def _dir() -> str:
    home = os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
    return os.path.join(home, CACHE_DIRNAME)


def _path(label: str) -> str:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in label)[:64]
    return os.path.join(_dir(), f"{safe}.json")


def _proc_cpu_s(pid: int) -> float | None:
    """Total CPU seconds (utime+stime) of pid, reading /proc directly."""
    try:
        fields = open(f"/proc/{pid}/stat", "rb").read().rsplit(b")", 1)[1].split()
        ticks = int(fields[11]) + int(fields[12])
        return round(ticks / os.sysconf("SC_CLK_TCK"), 1)
    except Exception:
        return None


def register(label: str, pid: int, log: str | None = None) -> dict:
    """Create or refresh an op entry. Returns the stored record."""
    rec = {
        "label": label,
        "pid": int(pid),
        "log": log or "",
        "t0": time.time(),
        "cpu0": _proc_cpu_s(int(pid)) or 0.0,
        "cpu_last": _proc_cpu_s(int(pid)) or 0.0,
        "t_cpu_last": time.time(),
    }
    d = _dir()
    os.makedirs(d, exist_ok=True)
    tmp = _path(label) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(rec, f)
    os.replace(tmp, _path(label))
    return rec


def sample(label: str) -> dict | None:
    """Refresh cpu/timestamps for one op; drop entries whose pid is gone."""
    try:
        with open(_path(label)) as f:
            rec = json.load(f)
    except Exception:
        return None
    cpu = _proc_cpu_s(rec["pid"])
    if cpu is None:
        try:
            os.unlink(_path(label))
        except OSError:
            pass
        return {**rec, "dead": True}
    rec["cpu_last"] = cpu
    rec["t_cpu_last"] = time.time()
    tmp = _path(label) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(rec, f)
    os.replace(tmp, _path(label))
    return rec


def sweep() -> list[dict]:
    """Sample every tracked op; returns live records (dead ones reaped)."""
    live = []
    d = _dir()
    if not os.path.isdir(d):
        return live
    for name in sorted(os.listdir(d)):
        if name.endswith(".json"):
            rec = sample(name[:-5])
            if rec and not rec.get("dead"):
                live.append(rec)
    return live


def summarize(rec: dict) -> str:
    """One-line human view: label, wall age, CPU total, cpu-per-wall-min rate."""
    age_min = max((time.time() - rec["t0"]) / 60.0, 0.01)
    cpu_now = rec.get("cpu_last", 0.0)
    rate = cpu_now / age_min
    return (
        f"{rec['label']}: pid={rec['pid']} age={age_min:.0f}m "
        f"cpu={cpu_now:.0f}s ({rate:.1f} cpu-min/wall-min)"
    )


class track:
    """Context manager: register this process as a named op, refresh on exit."""

    def __init__(self, label: str, pid: int | None = None, log: str | None = None):
        self.label = label
        self.pid = pid or os.getpid()
        self.log = log

    def __enter__(self):
        register(self.label, self.pid, self.log)
        return self

    def __exit__(self, *exc):
        try:
            os.unlink(_path(self.label))
        except OSError:
            pass


def main() -> None:  # pragma: no cover - thin CLI
    ap = argparse.ArgumentParser(prog="opwatch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("register")
    r.add_argument("label")
    r.add_argument("pid", type=int)
    r.add_argument("log", nargs="?", default="")
    sub.add_parser("sweep")
    sub.add_parser("list")
    args = ap.parse_args()
    if args.cmd == "register":
        print(json.dumps(register(args.label, args.pid, args.log or None)))
    elif args.cmd == "sweep":
        for rec in sweep():
            print(summarize(rec))
    else:
        for rec in sweep():
            print(summarize(rec))


if __name__ == "__main__":  # pragma: no cover
    main()
