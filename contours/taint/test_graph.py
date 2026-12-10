"""Тесты taint-механизма: рекурсивная пометка ветки, наследование при рождении,
запрет выводов без провенанса (кроме manual), resolve в refuted/superseded."""
import importlib.util
import pathlib

import pytest

spec = importlib.util.spec_from_file_location(
    "taint_graph", pathlib.Path(__file__).resolve().parent.parent / "taint" / "graph.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)


@pytest.fixture
def tmp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(g, "DB", tmp_path / "inference.db")
    return g


def test_provenance_required(tmp_db):
    with pytest.raises(ValueError, match="provenance"):
        g.add(kind="dream_card", claim="без родителей", parents=[])


def test_episode_may_be_root(tmp_db):
    iid = g.add(kind="episode", claim="эпизод сна", parents=[])
    assert iid.startswith("inf-")


def test_manual_can_be_root(tmp_db):
    iid = g.add(kind="manual", claim="наблюдение владельца", parents=[])
    assert iid.startswith("inf-")


def test_mark_bad_flips_whole_branch(tmp_db):
    root = g.add("manual", "корень", [])
    a = g.add("dream_card", "A", [root])
    b = g.add("probe", "B", [a])
    other = g.add("manual", "независимый вывод", [])
    res = g.mark_bad(root, "реплей показал неполноту")
    assert res["marked"] == 3                       # root + A + B
    st = {r["id"]: r["status"] for r in _all(tmp_db)}
    assert st[root] == st[a] == st[b] == "tainted"
    assert st[other] == "valid"                     # чужая ветка не задета


def test_child_born_tainted_from_tainted_parent(tmp_db):
    root = g.add("manual", "корень", [])
    g.mark_bad(root, "ранее допущенная ошибка")
    child = g.add("dream_card", "рождён после порчи", [root])
    st = {r["id"]: r["status"] for r in _all(tmp_db)}
    assert st[child] == "tainted"                   # наследование при записи


def test_resolve_terminal_states(tmp_db):
    i = g.add("manual", "x", [])
    g.resolve(i, "superseded")
    st = {r["id"]: r["status"] for r in _all(tmp_db)}
    assert st[i] == "superseded"
    with pytest.raises(AssertionError):
        g.resolve(i, "valid")                        # назад к valid нельзя


def test_mark_bad_unknown_root(tmp_db):
    with pytest.raises(ValueError, match="нет такого узла"):
        g.mark_bad("inf-does-not-exist", "причина")


# helper: все узлы через публичный connect()
def _all(tmp_db):
    con = g.connect()
    try:
        return con.execute("select id, status from inference").fetchall()
    finally:
        con.close()
