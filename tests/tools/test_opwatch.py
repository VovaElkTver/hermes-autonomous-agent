"""Tests for tools/opwatch.py — built-in liveness tracking for background ops."""

import os
import subprocess
import time

from tools import opwatch


def _hermes_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _cpu_s(pid):
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            fields = f.read().rsplit(b")", 1)[1].split()
        return int(fields[11]) + int(fields[12])
    except Exception:
        return None


def test_register_sample_reap_cycle(tmp_path, monkeypatch):
    _hermes_home(tmp_path, monkeypatch)
    proc = subprocess.Popen(["sleep", "5"])
    try:
        rec = opwatch.register("my-op", proc.pid)
        assert rec["pid"] == proc.pid
        assert os.path.exists(opwatch._path("my-op"))

        s = opwatch.sample("my-op")
        assert s is not None and not s.get("dead")
        assert s["pid"] == proc.pid
    finally:
        proc.terminate()
        proc.wait()
    # dead -> sample reaps the file and reports dead
    time.sleep(0.1)
    s2 = opwatch.sample("my-op")
    assert s2 is not None and s2.get("dead") is True
    assert not os.path.exists(opwatch._path("my-op"))


def test_sweep_lists_only_live(tmp_path, monkeypatch):
    _hermes_home(tmp_path, monkeypatch)
    p1 = subprocess.Popen(["sleep", "5"])
    p2 = subprocess.Popen(["sleep", "5"])
    try:
        opwatch.register("op-live", p1.pid)
        opwatch.register("op-doomed", p2.pid)
        p2.terminate()
        p2.wait()
        live_labels = [r["label"] for r in opwatch.sweep()]
        assert "op-live" in live_labels
        assert "op-doomed" not in live_labels
    finally:
        p1.terminate()
        p1.wait()


def test_cpu_accounting_grows_for_burner(tmp_path, monkeypatch):
    _hermes_home(tmp_path, monkeypatch)
    # a busy loop guarantees measurable CPU
    proc = subprocess.Popen(["python3", "-c", "x=0\nfor i in range(10**8): x+=i"])
    try:
        time.sleep(0.3)
        assert opwatch.register("burner", proc.pid)
        s0 = opwatch.sample("burner")
        assert s0 is not None
        cpu0 = s0["cpu_last"]
        time.sleep(1.1)
        s1 = opwatch.sample("burner")
        assert s1 is not None
        cpu1 = s1["cpu_last"]
        assert cpu1 > cpu0, "CPU must grow between samples for a computing process"
    finally:
        proc.terminate()
        proc.wait()


def test_summarize_shape(tmp_path, monkeypatch):
    _hermes_home(tmp_path, monkeypatch)
    proc = subprocess.Popen(["sleep", "5"])
    try:
        opwatch.register("shape-op", proc.pid)
        rec = opwatch.sample("shape-op")
        assert rec is not None
        line = opwatch.summarize(rec)
        assert line.startswith("shape-op: pid=")
        assert "age=" in line and "cpu=" in line
    finally:
        proc.terminate()
        proc.wait()
