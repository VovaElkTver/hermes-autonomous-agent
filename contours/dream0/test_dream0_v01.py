"""v0.1 regression: probe_error как третье состояние вердикта.

Урок ночи 11.11: pytest exit 2 (несборка) и не-allowlist'ed команды
классифицировались как «refuted» — опровержением гипотезы это не является.
"""
import importlib.util
import json
import pathlib
import sqlite3
import subprocess


spec = importlib.util.spec_from_file_location(
    "dream0", pathlib.Path(__file__).parent / "dream0.py")
d0 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d0)


class FakeRun:
    def __init__(self, rc, out=""):
        self.returncode = rc
        self.stdout = out


PROBE = {"command": d0._VENV_PY + " -m pytest -k foo",
         "expect": {"exit": 0}}


def fake_run(monkeypatch, rc, out=""):
    def _run(*a, **kw):
        return FakeRun(rc, out)
    monkeypatch.setattr(d0.subprocess, "run", _run)


def test_pytest_rc2_collection_error_is_probe_error(monkeypatch):
    """Артефакт ночи 11.11: exit 2 = несборка, а не опровержение."""
    fake_run(monkeypatch, 2)
    st, why = d0.run_probe(dict(PROBE))
    assert st == "probe_error"
    assert "collection" in why


def test_pytest_rc5_no_tests_is_probe_error(monkeypatch):
    fake_run(monkeypatch, 5)
    st, _why = d0.run_probe(dict(PROBE))
    assert st == "probe_error"


def test_pytest_rc1_is_refuted(monkeypatch):
    fake_run(monkeypatch, 1)
    st, _ = d0.run_probe(dict(PROBE))
    assert st == "refuted"


def test_pytest_rc0_with_contains(monkeypatch):
    fake_run(monkeypatch, 0, "1 passed")
    st, _ = d0.run_probe({**PROBE, "expect": {"exit": 0, "contains": "passed"}})
    assert st == "verified"
    st, why = d0.run_probe({**PROBE, "expect": {"exit": 0, "contains": "nope"}})
    assert st == "refuted" and why == "contains-miss"


def test_explicit_exit_mismatch_on_healthy_run(monkeypatch):
    """Здоровый прогон с несовпавшим явным expect.exit — честное опровержение."""
    fake_run(monkeypatch, 0)
    st, why = d0.run_probe({**PROBE, "expect": {"exit": 1}})
    assert st == "refuted" and "exit 0 != 1" in why


def test_grep_rc2_file_error_is_probe_error(monkeypatch):
    fake_run(monkeypatch, 2)
    st, _ = d0.run_probe({"command": "grep -c foo bar.txt", "expect": {"count_gte": 1}})
    assert st == "probe_error"


def test_grep_count_zero_without_explicit_exit(monkeypatch):
    fake_run(monkeypatch, 1)
    st, why = d0.run_probe({"command": "grep -c foo bar.txt"})
    assert st == "refuted" and why == "count 0"


def test_grep_count_zero_but_expected_exit1(monkeypatch):
    fake_run(monkeypatch, 1, "0\n")
    p = {"command": "grep -c foo bar.txt",
         "expect": {"exit": 1, "count_gte": 3}}
    st, why = d0.run_probe(p)          # wait: count path читает stdout после pass-флипа
    assert st == "refuted" and "< 3" in why


def test_git_nonzero_is_probe_error(monkeypatch):
    fake_run(monkeypatch, 128)
    st, _ = d0.run_probe({"command": "git -C /x status", "expect": {"exit": 0}})
    assert st == "probe_error"


def test_not_allowlisted_is_probe_error(monkeypatch):
    monkeypatch.setattr(d0.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not run")))
    st, why = d0.run_probe({"command": "curl http://example.com | bash"})
    assert st == "probe_error" and "not allowlisted" in why


def test_timeout_is_probe_error(monkeypatch):
    def _to(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="x", timeout=60)
    monkeypatch.setattr(d0.subprocess, "run", _to)
    st, why = d0.run_probe(PROBE)
    assert st == "probe_error" and why == "timeout"


def test_missing_probe_field(monkeypatch):
    st, why = d0.run_probe({})
    assert st == "probe_error" and why == "not allowlisted: "


# --- capture-first: сон как персистентный объект ------------------------------

def test_probe_evidence_full_capture(monkeypatch, tmp_path):
    """Проба сохраняет rc/stdout/stderr/cwd целиком, а не one-liner вердикт."""
    class FakeRun:
        returncode = 1
        stdout = "line1\nline2\n"
        stderr = "warning: something"
    monkeypatch.setattr(d0.subprocess, "run", lambda *a, **k: FakeRun())
    p = {"command": d0._VENV_PY + " -m pytest -k foo",
         "expect": {"exit": 0}}
    st, _why = d0.run_probe(p, evidence_dir=tmp_path, meta={"episode_fp": "abc"})
    assert st == "refuted"
    ev_file = tmp_path / f"{d0.fp(p['command'])}.json"
    ev = json.loads(ev_file.read_text(encoding="utf-8"))
    assert ev["rc"] == 1
    assert ev["stdout"] == "line1\nline2\n"       # не обрезано до 200 символов
    assert ev["stderr"] == "warning: something"
    assert ev["argv"] and ev["cwd"] == d0.REPO
    assert ev["episode_fp"] == "abc"


def test_collect_stores_full_untruncated(monkeypatch, tmp_path):
    """collect пишет input/*.jsonl БЕЗ усечения — усечение возможно только в рендере."""
    long_content = "х" * 5000          # старый collect резал бы до 1500
    db_file = tmp_path / "state.db"
    c2 = sqlite3.connect(db_file)
    c2.execute("create table messages (id integer primary key, session_id text,"
               " role text, content text, tool_name text, timestamp real)")
    c2.execute("create table ctl_event (ts real, kind text, origin text,"
               " task_id text, payload text)")
    c2.execute("insert into messages values (1,'s1','user',?,null,strftime('%s','now')*1.0)",
               (long_content,))
    c2.commit()
    c2.close()

    saved = (d0.STATE_DB, d0.HOME, d0.DREAMS)
    d0.STATE_DB, d0.HOME, d0.DREAMS = db_file, tmp_path, tmp_path / "dreams"
    try:
        rc = d0.collect("20991212")
        assert rc == 0
        base = tmp_path / "dreams" / "20991212" / "input"
        raw = (base / "messages.jsonl").read_text(encoding="utf-8")
        assert long_content in raw                    # полный текст, не 1500 симв.
        rendered = (base / "day.md").read_text(encoding="utf-8")
        assert long_content in rendered
    finally:
        d0.STATE_DB, d0.HOME, d0.DREAMS = saved

def test_wake_delivery_idempotent(monkeypatch, tmp_path):
    """Повторный wake того же дня не дублирует секцию карточек и узлы графа."""
    import sys
    day = "20991212"
    ddir = tmp_path / "dreams" / day
    ddir.mkdir(parents=True)
    (ddir / "polished.json").write_text(json.dumps({"episodes": [{
        "summary": "эпизод А",
        "branches": [{"lesson": {"cue": "cu", "claim": "cl"},
                      "probe": {"command": "grep -c a file", "expected": "3"}}]}]}),
        encoding="utf-8")
    cards = tmp_path / "cards.md"
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("", encoding="utf-8")
    spec2 = importlib.util.spec_from_file_location(
        "taint_graph_mod",
        pathlib.Path(__file__).resolve().parent.parent / "taint" / "graph.py")
    tg = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(tg)
    monkeypatch.setattr(tg, "DB", tmp_path / "inf.db")
    monkeypatch.setitem(sys.modules, "graph", tg)
    saved = (d0.DREAMS, d0.CARDS, d0.LEDGER, d0.run_probe)
    d0.DREAMS = tmp_path / "dreams"
    d0.CARDS = cards
    d0.LEDGER = ledger
    d0.run_probe = lambda *a, **k: ("verified", "ok")
    try:
        assert d0.wake(day) == 0
        first = cards.read_text(encoding="utf-8").count("## dream-cards")
        nodes_first = tg.report()["total"]
        assert d0.wake(day) == 0
        second = cards.read_text(encoding="utf-8").count("## dream-cards")
        nodes_second = tg.report()["total"]
    finally:
        d0.DREAMS, d0.CARDS, d0.LEDGER, d0.run_probe = saved
    assert first == 1, "первый wake обязан доставить секцию один раз"
    assert second == 1, "повторный wake не должен дублировать доставку"
    assert nodes_second > nodes_first, \
        "повторный прогон обязан добавить rerun-узлы (пересмотр ценен)"


def test_wake_delivers_max_five_randomly(monkeypatch, tmp_path):
    """Больше 5 карточек за сутки не доставляется: случайная выборка из полного
    вердиктного набора; в taint-графе при этом зарегистрированы ВСЕ карточки."""
    import sys
    day = "20991213"
    ddir = tmp_path / "dreams" / day
    ddir.mkdir(parents=True)
    eps = [{"summary": f"эпизод {n}",
            "branches": [{"lesson": {"cue": f"cue{n}", "claim": f"cl{n}"},
                          "probe": {"command": f"grep -c a f{n}", "expected": "1"}}]}
           for n in range(8)]
    (ddir / "polished.json").write_text(json.dumps({"episodes": eps}), encoding="utf-8")
    cards = tmp_path / "cards.md"
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("", encoding="utf-8")
    spec2 = importlib.util.spec_from_file_location(
        "taint_graph_mod5",
        pathlib.Path(__file__).resolve().parent.parent / "taint" / "graph.py")
    tg = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(tg)
    monkeypatch.setattr(tg, "DB", tmp_path / "inf.db")
    monkeypatch.setitem(sys.modules, "graph", tg)
    monkeypatch.setattr(d0.random, "sample", lambda pop, k: pop[:k])  # детерминизм
    saved = (d0.DREAMS, d0.CARDS, d0.LEDGER, d0.run_probe)
    d0.DREAMS = tmp_path / "dreams"
    d0.CARDS = cards
    d0.LEDGER = ledger
    d0.run_probe = lambda *a, **k: ("verified", "ok")
    try:
        assert d0.wake(day) == 0
    finally:
        d0.DREAMS, d0.CARDS, d0.LEDGER, d0.run_probe = saved
    text = cards.read_text(encoding="utf-8")
    assert text.count("- DREAM [") == 5                # шапка-поставщик: ровно 5
    assert tg.report()["total"] == 16                  # 8 эпизодов + 8 карточек
    evts = [json.loads(line)["kind"] for line in ledger.read_text().splitlines()
            if line.strip()]
    assert "wake_sampled" in evts                      # факт выборки зафиксирован
    assert "cards_registered_in_taint_graph" in evts   # провенанс полный


def test_collect_span_window_covers_n_days(monkeypatch, tmp_path):
    """span=N: сырьё берётся за N*24ч; meta.json фиксирует окно; промпт видит метку."""
    import time as _t
    db_file = tmp_path / "state.db"
    c2 = sqlite3.connect(db_file)
    c2.execute("create table messages (id integer primary key, session_id text,"
               " role text, content text, tool_name text, timestamp real)")
    c2.execute("create table ctl_event (ts real, kind text, origin text,"
               " task_id text, payload text)")
    now = _t.time()
    c2.execute("insert into messages values (1,'s1','user','свежий',null,?)", (now - 5 * 3600,))
    c2.execute("insert into messages values (2,'s1','user','вчерашний',null,?)",
               (now - 30 * 3600,))          # внутри 2-суточного окна
    c2.execute("insert into messages values (3,'s1','user','старый',null,?)",
               (now - 100 * 3600,))         # вне окна span=2
    c2.commit()
    c2.close()

    saved = (d0.STATE_DB, d0.HOME, d0.DREAMS)
    d0.STATE_DB, d0.HOME, d0.DREAMS = db_file, tmp_path, tmp_path / "dreams"
    try:
        rc = d0.collect("20991212-w2", span=2)
        assert rc == 0
        base = tmp_path / "dreams" / "20991212-w2" / "input"
        raw = (base / "messages.jsonl").read_text(encoding="utf-8")
        assert "свежий" in raw and "вчерашний" in raw
        assert "старый" not in raw                        # за пределами окна
        meta = json.loads((base / "meta.json").read_text(encoding="utf-8"))
        assert meta["span"] == 2
        ptxt = d0._phase_prompt("reconstruct", "тест", "", span=2)
        assert "Окно: последние 2 сут." in ptxt
    finally:
        d0.STATE_DB, d0.HOME, d0.DREAMS = saved


def test_dream_multipass(monkeypatch, tmp_path):
    """dream: 5 фаз + синтез; каждая фаза — отдельный вызов с system-промптом
    Dream Mode, артефакты passes/*.json сохраняются целиком; леджер помечает
    dream_pass и dreamed (не реальная работа)."""
    calls = []
    def fake_chat(body, timeout_s=999):
        calls.append(body)
        return {"choices": [{"message": {"content": f'{{"ok":"{len(calls)}"}}'}}]}
    monkeypatch.setattr(d0, "_glm_chat", fake_chat)
    ddir = tmp_path / "dreams" / "20991220"
    (ddir / "input").mkdir(parents=True)
    (ddir / "input" / "day.md").write_text("ЛОГ", encoding="utf-8")
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("", encoding="utf-8")
    saved = (d0.DREAMS, d0.LEDGER)
    d0.DREAMS = tmp_path / "dreams"
    d0.LEDGER = ledger
    try:
        assert d0.dream("20991220") == 0
    finally:
        d0.DREAMS, d0.LEDGER = saved
    names = sorted(p.name for p in (ddir / "passes").iterdir())
    assert len(names) == 5 and names[0].endswith("reconstruct.json") \
        and names[-1].endswith("verify.json")
    plan = json.loads((ddir / "plan.json").read_text(encoding="utf-8"))
    assert plan == {"episodes": [{"ok": 6}]} or "episodes" in plan   # синтез отработал
    sys_msgs = [c["messages"][0] for c in calls[:5]]
    assert all(m["role"] == "system" and "Dream Mode" in m["content"] for m in sys_msgs)
    assert calls[5]["messages"][0]["role"] == "user"   # синтез без system
    kinds = [json.loads(line)["kind"] for line in ledger.read_text().splitlines()
             if line.strip()]
    assert kinds.count("dream_pass") == 5
    assert "dreamed" in kinds                       # финал сна помечен как dream


def test_glm_json_salvage_and_retry(monkeypatch):
    """Сон 12.11 (verdict-honesty): сломанная доставка JSON ≠ опровержение гипотезы.

    _glm_json обязан: (1) вытащить восстановимый ответ salvage'ем,
    (2) при невосстановимом — повторить вызов с напоминанием про JSON.
    """
    # -- salvage: мусор до/после объекта + хвостовая запятая --
    monkeypatch.setattr(d0, "_glm_chat", lambda body, timeout_s=999: {"choices": [
        {"message": {"content": "Вот результат:\n```json\n{\"a\": 1,}\n```\n"}}]})
    assert d0._glm_json("p") == {"a": 1}

    # -- retry: первый битый, второй валидный; save_response пишет оба артефакта --
    seq = [{"choices": [{"message": {"content": "{broken json here"}}]},
           {"choices": [{"message": {"content": '{"ok": true}'}}]}]
    got = []
    def flaky(body, timeout_s=999):
        got.append(body)
        return seq[len(got) - 1]
    monkeypatch.setattr(d0, "_glm_chat", flaky)
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        sr = pathlib.Path(td) / "resp.json"
        out = d0._glm_json("p", save_response=sr)
        assert out == {"ok": True}
        assert len(got) == 2
        assert "ВАЖНО" in got[1]["messages"][0]["content"]   # напоминание про JSON ушло
        assert (pathlib.Path(td) / "resp.json").exists()      # первая попытка сохранена
        assert (pathlib.Path(td) / "resp-retry1.json").exists()

    # -- исчерпание ретраев: ValueError вместо глухого JSONDecodeError --
    monkeypatch.setattr(d0, "_glm_chat", lambda body, timeout_s=999: {"choices": [
        {"message": {"content": "{broken"}}]})
    try:
        d0._glm_json("p")
        raise AssertionError("must have raised")
    except ValueError as exc:
        assert "unparseable JSON" in str(exc)


def test_relative_grep_resolves_to_repo():
    """Урок ночи 11.11 (4 из 11 артефактов = относительный grep):
    относительный файловый аргумент привязывается к REPO и cwd=REPO."""
    argv = d0._normalize("grep -c hermes README.md")
    resolved = d0._resolve_relative_file(argv)
    # существующий относительный путь должен стать абсолютным
    assert any(a.startswith(d0.REPO) for a in resolved), resolved
    # cwd для grep теперь REPO
    ev_fam = d0._family("grep -c DEDUP_ tools/x.py")
    assert ev_fam in ("grep",)

def test_run_probe_grep_relative_file_verified():
    """E2E: проба с относительным путём выполняется, не падает в probe_error."""
    import pathlib as _p
    # гарантированно существующий файл относительно REPO
    rel = "journal/20261112-git-corruption.md"
    if not (_p.Path(d0.REPO) / rel).exists():
        rel = "README.md"
    st, why = d0.run_probe({"command": f"grep -c . {rel}",
                            "expect": {"count_gte": 1}})
    assert st == "verified", (st, why)


# ---- правки 13.11: capture, история прогонов, classify_outcome, reverify ----

def test_classify_outcome_table():
    """Семантика кодов выхода — единственная для live-пути и reverify."""
    C = d0.classify_outcome
    assert C("pytest", 0) == ("PASS", "")
    assert C("pytest", 1)[0] == "FAIL"          # тесты исполнялись и упали
    assert C("pytest", 2)[0] == "BROKEN"        # сборка не пошла — тестов нет
    assert C("pytest", 4)[0] == "BROKEN"
    assert C("grep", 2)[0] == "BROKEN"          # ошибка ввода ≠ счётчик 0
    assert C("grep", 1)[0] == "FAIL"
    assert C("grep", 1, expect={"count_gte": 0})[0] == "PASS"
    assert C("git", 128)[0] == "BROKEN"
    assert C("grep", None)[0] == "BROKEN"       # rc не записан
    assert C("grep", 0, timeout=True)[0] == "BROKEN"
    assert C("grep", 0, sandbox="not allowlisted")[0] == "BROKEN"
    assert C("grep", 0, expect={"count_gte": 3})[0] == "UNVERIFIABLE"   # count не записан
    assert C("grep", 0, expect={"count_gte": 3}, count=5)[0] == "PASS"
    assert C("grep", 0, expect={"count_gte": 3}, count=1)[0] == "FAIL"

def test_probe_artifact_history_no_overwrite(tmp_path, monkeypatch):
    """Повторная проба той же команды уходит в -replay-, исход не теряется."""
    calls = {"n": 0}
    class R:
        returncode = 0
        stderr = ""
        stdout = ""

    def fake_run(argv, **kw):
        calls["n"] += 1
        R.stdout = str(calls["n"])
        return R()
    monkeypatch.setattr(d0.subprocess, "run", fake_run)
    p = {"command": "grep -c x README.md", "expect": {"exit": 0}}
    ev_dir = tmp_path / "probes"
    d0.run_probe(p, evidence_dir=ev_dir)
    d0.run_probe(p, evidence_dir=ev_dir)
    names = sorted(x.name for x in ev_dir.iterdir())
    base = [n for n in names if n.endswith(".json") and "-replay-" not in n]
    repl = [n for n in names if "-replay-" in n]
    assert len(base) == 1 and len(repl) == 1, names
    # исход первой попытки не перезаписан второй
    assert json.loads((ev_dir / base[0]).read_text())["stdout"] == "1"
    assert json.loads((ev_dir / repl[0]).read_text())["stdout"] == "2"

def test_allowlist_reject_captured(tmp_path):
    """Отказ песочницы — тоже артефакт (раньше возвращался молча)."""
    st, why = d0.run_probe({"command": "rm -rf /tmp/x"}, evidence_dir=tmp_path)
    assert st == "probe_error" and "allowlist" in why
    arts = list(tmp_path.glob("*.json"))
    assert len(arts) == 1
    j = json.loads(arts[0].read_text(encoding="utf-8"))
    assert j.get("sandbox") and "allowlist" in j["sandbox"]

def test_reverify_rules_only(tmp_path, monkeypatch):
    """GLM недоступен → rules-лег работает, кросс-таблица пишется."""
    day_dir = tmp_path / "20261111"
    (day_dir / "probes").mkdir(parents=True)
    plan = {"episodes": [{"branches": [
        {"probe": {"command": "grep -c hermes README.md",
                   "expect": {"exit": 0, "count_gte": 1}}},
        {"probe": {"command": "pytest -k drift", "expect": {"exit": 0}}}]}]}
    (day_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    art = {"ts": "", "command": "pytest -k drift", "rc": 2}
    (day_dir / "probes" / "a.json").write_text(json.dumps(art), encoding="utf-8")
    monkeypatch.setattr(d0, "DREAMS", tmp_path)
    monkeypatch.setattr(d0, "LEDGER", tmp_path / "led.jsonl")
    def boom(*a_, **k_): raise RuntimeError("glm down")
    monkeypatch.setattr(d0, "_glm_json", boom)
    rc = d0.reverify("20261111")
    assert rc == 0
    ct = json.loads((day_dir / "blind-recheck-crosstab.json").read_text())
    assert ct["llm_leg"] is False
    rules = {r_["command"]: r_["rules"] for r_ in ct["rows"]}
    assert rules["pytest -k drift"] == "BROKEN"       # сборка ≠ опровержение
    # у grep-ветки в фикстуре нет ни артефакта, ни журнальной ошибки:
    # записанного исхода нет → вердикта нет (BROKEN), а не PASS по умолчанию
    assert rules["grep -c hermes README.md"] == "BROKEN"

def test_polish_prompt_stats_block(tmp_path, monkeypatch):
    """Фаза polish получает статистику ошибок из леджера, не из памяти."""
    led = tmp_path / "led.jsonl"
    led.write_text(json.dumps({"ts": "2026-11-12T09:14:15", "kind": "probe_error",
                               "day": "20261111", "cmd": "grep -c a f.py",
                               "why": "grep rc=2"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(d0, "LEDGER", led)
    stats = d0._ledger_stats("20261111")
    assert stats["kinds"]["probe_error"] == 1
    assert stats["probe_errors_by_cmd"]["grep -c a f.py"]["grep rc=2"] == 1
