"""Done-certificate contract tests (donor audit elie222 sweep item C, 01.12).

Incident grounding: 2026-11-24 LoRA stop ("ckpt <20, v1 quarantine") and the
2026-11-03 declaration-gate incident — "done" asserted on narrative. The gate
re-reads cited artifacts (git hashes via the configured repo, absolute paths)
and appends a verdict; flag-off must be byte-identical passthrough.
"""
import os
import subprocess

import pytest

from gateway import done_certificate as dc


@pytest.fixture(autouse=True)
def _flag_off(monkeypatch):
    monkeypatch.delenv("HERMES_DONE_CERTIFICATE", raising=False)
    monkeypatch.delenv("HERMES_DONE_CERT_REPO", raising=False)


# ---- flag-off passthrough --------------------------------------------------------

def test_flag_off_is_byte_identical_even_with_bogus_artifacts():
    reply = "Готово: /nonexistent/path/to/file.py и hash deadbeefdeadbeef."
    assert dc.annotate(reply) == reply
    assert dc.annotate("") == ""


# ---- artifact extraction / verdicts ----------------------------------------------

def test_no_checkable_artifact_is_unknown_and_annotates_nothing(monkeypatch):
    monkeypatch.setenv("HERMES_DONE_CERTIFICATE", "1")
    reply = "Всё готово, работа завершена успешно."
    assert dc.check_artifacts(reply)["verdict"] == "unknown"
    assert dc.annotate(reply) == reply  # nothing to certify -> silence


def test_cited_existing_path_is_trusted(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_DONE_CERTIFICATE", "1")
    f = tmp_path / "a" / "b" / "result.json"
    f.parent.mkdir(parents=True)
    f.write_text("{}")
    cert = dc.check_artifacts(f"Сделано, артефакт {f} на месте.")
    assert cert["verdict"] == "trusted"
    assert any(a["kind"] == "path" and a["status"] == "verified" for a in cert["artifacts"])
    out = dc.annotate(f"Сделано, артефакт {f} на месте.")
    assert out.startswith("Сделано") and "done-certificate: trusted" in out


def test_cited_missing_path_is_not_trusted(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_DONE_CERTIFICATE", "1")
    reply = f"Файл {tmp_path}/x/y/absent.bin создан."
    cert = dc.check_artifacts(reply)
    assert cert["verdict"] == "not_trusted"
    out = dc.annotate(reply)
    assert "done-certificate: not_trusted" in out


def test_git_hash_verified_in_configured_repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "f").write_text("x")
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "-C", str(repo), "add", "f"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "c"], check=True, env=env)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    monkeypatch.setenv("HERMES_DONE_CERTIFICATE", "1")
    monkeypatch.setenv("HERMES_DONE_CERT_REPO", str(repo))
    cert = dc.check_artifacts(f"Закоммичено: {head} — готово.")
    git_arts = [a for a in cert["artifacts"] if a["kind"] == "git"]
    assert git_arts and git_arts[0]["status"] == "verified"
    assert cert["verdict"] == "trusted"


def test_unknown_git_hash_without_repo_is_unknown_not_failed(monkeypatch):
    monkeypatch.setenv("HERMES_DONE_CERTIFICATE", "1")
    cert = dc.check_artifacts("См. commit 0123456789abcdef01.")
    git_arts = [a for a in cert["artifacts"] if a["kind"] == "git"]
    assert git_arts and git_arts[0]["status"] == "unknown"
    assert cert["verdict"] == "unknown"  # no checkable artifact passed


def test_fake_git_hash_in_configured_repo_is_not_trusted(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setenv("HERMES_DONE_CERTIFICATE", "1")
    monkeypatch.setenv("HERMES_DONE_CERT_REPO", str(repo))
    cert = dc.check_artifacts("Закоммичено: feedfacefeedface12 — готово.")
    git_arts = [a for a in cert["artifacts"] if a["kind"] == "git"]
    assert git_arts and git_arts[0]["status"] == "failed"
    assert cert["verdict"] == "not_trusted"


def test_decimal_epoch_is_not_read_as_failed_hash(tmp_path, monkeypatch):
    # baseline noise 01.12: "epoch 1796154505" cited in a time-check reply
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setenv("HERMES_DONE_CERTIFICATE", "1")
    monkeypatch.setenv("HERMES_DONE_CERT_REPO", str(repo))
    cert = dc.check_artifacts("Сейчас epoch 1796154505 — время сверено.")
    git_arts = [a for a in cert["artifacts"] if a["kind"] == "git"]
    assert git_arts and git_arts[0]["status"] == "unknown"
    assert cert["verdict"] == "unknown"


def test_test_count_cited_not_rerun(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_DONE_CERTIFICATE", "1")
    f = tmp_path / "d" / "e" / "ok.txt"
    f.parent.mkdir(parents=True)
    f.write_text("")
    cert = dc.check_artifacts(f"Приёмка: tests/agent/test_x.py 12/12 зелёных, {f}")
    assert any(a["kind"] == "test_count" and a["status"] == "unknown"
               for a in cert["artifacts"])
    assert cert["verdict"] == "trusted"  # from the verified path, not the count


def test_annotate_never_raises_on_weird_input(monkeypatch):
    monkeypatch.setenv("HERMES_DONE_CERTIFICATE", "1")
    monkeypatch.setattr(dc, "check_artifacts",
                        lambda r: (_ for _ in ()).throw(RuntimeError("boom")))
    assert dc.annotate("что-то") == "что-то"
