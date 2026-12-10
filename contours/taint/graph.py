#!/usr/bin/env python3
"""inference-graph — реестр выводов контура с рекурсивным taint-механизмом.

Реализация вердикта критика 8012 (12.11) и доктрины Вл: ошибка может быть
выявлена ПОЗЖЕ (реплей команды, эксплуатация) ⇒ вывод имеет жизненный цикл,
и при порче наблюдения tainted помечается вся ветка зависимых выводов.

Хранение: ~/projects/outer-contour/data/inference.db (sqlite, WAL).
НЕ hermes state.db — контур живёт вне агента (приёмочная оговорка №0).

Схема:
  inference(id TEXT PK, ts REAL, kind TEXT, claim TEXT, verdict TEXT,
            status TEXT, repro TEXT, evidence TEXT)
  edge(parent_id TEXT, child_id TEXT)   -- child опирается на parent

Статусы: valid → tainted → refuted | superseded. Пометка — новое событие
(taint_event), записи immutable.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sqlite3
import time

DB = pathlib.Path.home() / "projects/outer-contour/data/inference.db"
STATUSES = ("valid", "tainted", "refuted", "superseded")


def connect() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("pragma journal_mode=WAL")
    con.executescript(
        """
        create table if not exists inference (
            id       text primary key,
            ts       real not null,
            kind     text not null,        -- dream_card|probe|manual|imported
            claim    text not null,
            verdict  text,                 -- verified|refuted|probe_error|null
            status   text not null default 'valid',
            repro    text,                 -- команда воспроизведения / файл evidence
            evidence text                  -- путь к артефакту-телю (json/md)
        );
        create table if not exists edge (
            parent_id text not null references inference(id),
            child_id  text not null references inference(id),
            primary key (parent_id, child_id)
        );
        create table if not exists taint_event (
            event_id  text primary key,
            ts        real not null,
            root_id   text not null,
            reason    text not null,
            marked    integer not null      -- сколько узлов перевернулось
        );
        """)
    return con


def _new_id(con: sqlite3.Connection) -> str:
    n = con.execute("select count(*) from inference").fetchone()[0]
    return f"inf-{int(time.time())}-{n:04d}"


def add(kind: str, claim: str, parents: list[str], verdict: str | None = None,
        repro: str | None = None, evidence: str | None = None) -> str:
    """Добавить вывод. parents обязателен по доктрине провенанса:
    вывод без родителей допустим только для kind='manual' (наблюдение владельца)."""
    con = connect()
    try:
        if not parents and kind not in ("manual", "episode"):
            raise ValueError("provenance required: pass parents[] or kind='manual'|'episode'")
        # эпизод сна обязан ссылаться на своё тело (plan.json) — провенанс через evidence
        iid = _new_id(con)
        con.execute("insert into inference values (?,?,?,?,?,?,?,?)",
                    (iid, time.time(), kind, claim, verdict, "valid", repro, evidence))
        for p in parents:
            ok = con.execute("select 1 from inference where id=?", (p,)).fetchone()
            if not ok:
                raise ValueError(f"parent {p} не существует")
            con.execute("insert into edge values (?,?)", (p, iid))
        # если родитель уже tainted — ребёнок рождается tainted (наследование при записи)
        for p in parents:
            row = con.execute("select status from inference where id=?", (p,)).fetchone()
            if row and row["status"] == "tainted":
                con.execute("update inference set status='tainted' where id=?", (iid,))
                break
        con.commit()
        return iid
    finally:
        con.close()


def mark_bad(root_id: str, reason: str) -> dict:
    """Пометить ветку выводов tainted: транзакционный обход графа вниз (CTE).
    Одна операция переворачивает ВСЁ зависимое — ретрейсинг задним числом."""
    con = connect()
    try:
        if not con.execute("select 1 from inference where id=?", (root_id,)).fetchone():
            raise ValueError(f"{root_id}: нет такого узла")
        cur = con.execute("""
            with recursive bad(id) as (
                select id from inference where id=:root
                union all
                select e.child_id from edge e join bad b on e.parent_id = b.id
            )
            select id from bad
        """, {"root": root_id})
        ids = [r["id"] for r in cur.fetchall()]
        q = ",".join("?" * len(ids))
        con.execute(f"update inference set status='tainted' where id in ({q})", ids)
        eid = f"te-{int(time.time()*1000)}"
        con.execute("insert into taint_event values (?,?,?,?,?)",
                    (eid, time.time(), root_id, reason, len(ids)))
        con.commit()
        return {"event": eid, "marked": len(ids), "ids": ids}
    finally:
        con.close()


def resolve(iid: str, new_status: str) -> None:
    assert new_status in ("refuted", "superseded"), new_status
    con = connect()
    try:
        con.execute("update inference set status=? where id=?", (new_status, iid))
        con.commit()
    finally:
        con.close()


def report() -> dict:
    con = connect()
    try:
        by_status = {r["status"]: r["n"] for r in con.execute(
            "select status, count(*) n from inference group by status")}
        recent_taints = [dict(r) for r in con.execute(
            "select * from taint_event order by ts desc limit 5")]
        return {"total": sum(by_status.values()), "by_status": by_status,
                "recent_taints": recent_taints}
    finally:
        con.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a_add = sub.add_parser("add")
    a_add.add_argument("--kind", required=True)
    a_add.add_argument("--claim", required=True)
    a_add.add_argument("--parents", nargs="*", default=[])
    a_add.add_argument("--verdict")
    a_add.add_argument("--repro")
    a_add.add_argument("--evidence")
    a_mb = sub.add_parser("mark-bad")
    a_mb.add_argument("--id", required=True)
    a_mb.add_argument("--reason", required=True)
    a_rs = sub.add_parser("resolve")
    a_rs.add_argument("--id", required=True)
    a_rs.add_argument("--status", choices=["refuted", "superseded"], required=True)
    sub.add_parser("report")
    a = ap.parse_args()
    if a.cmd == "add":
        print(add(a.kind, a.claim, a.parents, a.verdict, a.repro, a.evidence))
    elif a.cmd == "mark-bad":
        print(json.dumps(mark_bad(a.id, a.reason), ensure_ascii=False))
    elif a.cmd == "resolve":
        resolve(a.id, a.status)
        print("ok")
    else:
        print(json.dumps(report(), ensure_ascii=False, indent=1))
