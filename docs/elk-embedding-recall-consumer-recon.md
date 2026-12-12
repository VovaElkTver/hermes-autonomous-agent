# Recon: embedding-recall consumer — почему послойные эмбеддинги не востребованы контуром агента

Ветка: `elk/embedding-recall-consumer` (worktree `~/zoo/wt-embed-recall` @ `6541faaee94` = `origin/main`).
Дата: 2026-12-12. Только чтение + этот документ; продукт не тронут.

## TL;DR (решающее)
Потребительская цепочка **полностью начерчена в коде, гейт ON**, но послойный (эпизодический) эмбеддинг-реколл не работает по причине ДЕПЛОЯ: lancedb НЕ
установлен в рантайм-дерево, write-side выключен конфигом, стор пуст.
**Исправление 12.12:** первоначальный вердикт «у lancedb нет cp314-wheel → заблокировано» ЛОЖЕН
— регулярка учла cp-тег, но пропустила абия-тег. Проверено по PyPI: lancedb 0.42.1 ships
`cp311-abi3` wheels (stable ABI → любой CPython ≥3.11, включая 3.14); рантайм — обычная GIL-
сборка (не 3.14t), linux-x86_64 → ставится через `manylinux_2_28_x86_64`. duckdb в requires_dist
lancedb 0.42.1 НЕТ (ранее担心的 зависимость — ни к чему). Заметка Вл 11.12 про lancedb не
выполняется лишь в части «уже установлен в рантайм-дерево» — но установим.

## Потребительская цепочка (существует, начерчена)
- `agent/memory_manager.py:357-370` `_wire_recall_hook` ставит
  `provider.recall_hook = lambda query, top_k: hybrid_recall_rows(provider, query, top_k)`
  на провайдер с швом `recall_hook` (plugins/memory/sqlite). Core-side by design — плагин не
  может импортировать `agent.recall_hybrid` (boundary lint).
- `agent/recall_hybrid.py:340` `hybrid_recall_rows` — гейт `agent.hybrid_recall.enabled`
  (читается per-prefetch, :361-366); default False, но **живое значение = true**
  (проверено `hermes config get agent.hybrid_recall.enabled`).
- `HybridSearchEngine` (recall_hybrid.py:61): источники `['sqlite','lancedb','graph']` (:66);
  RRF-fusion (:37 `reciprocal_rank_fusion`, :218 `hybrid_search`).
- **Требование всех трёх**: :369-375 — если любой из
  `_load_sqlite_provider/_load_lancedb_store/_load_graph_db` вернул None →
  `logger.warning("hybrid recall: a source is unavailable at runtime …")` + return None
  (фоллбэк на встроенный реколл).
- Write-side: `gateway/run_agent_session.py:42/67/107` (`GatewayAgentSessionMixin`, импорт в
  `gateway/run.py:2198`) → `add_message` → `LanceDBMemoryStore` → `episodes.lance`.
  Гейт — `agent_session.enabled`.
- `_load_lancedb_store` (recall_hybrid.py:91-111): путь `get_hermes_home()/agent_session_lancedb`,
  условие `(path/"episodes.lance").exists()` (:103); import + construction в try/except (:97-109)
  → при отсутствии отдаёт None чисто. `_load_graph_db` (:113-130): `LADYBUG_AVAILABLE` флаг.

## Живое состояние (замер 2026-12-12)
- Гейт `agent.hybrid_recall.enabled` = **true**; `agent_session.enabled` = **false**.
- `~/.hermes/agent_session_lancedb` — каталог пуст (0 entries, ни одного `*.lance`) →
  write-side не наполнял эпизоды.
- Рантайм-интерпретатор = **python 3.14.9** (bundled `~/.hermes/tools/python-3.14.9+202…`;
  wrapper `rtx5090-agent/.hermes/bin/hermes` — `#!/bin/sh`, exec'ит его с `-I` + sys.path на
  rtx5090-agent). Его site-packages: lancedb / ladybug / duckdb / numpy = **OTCUТСТВУЮТ**
  (присутствует только pyarrow).
- **PyPI wheels (исправлено 12.12)**: lancedb 0.42.1 — все 4 wheels `cp311-abi3` (stable ABI →
  ставится на любой CPython ≥3.11, включая 3.14); рантайм = обычная GIL-сборка 3.14.9
  (`sys._is_gil_enabled()=True`, не free-threaded), linux-x86_64 → wheel
  `manylinux_2_28_x86_64` подходит. requires_dist lancedb: deprecation / numpy / packaging /
  pyarrow>=16 / pydantic / tqdm / lance-namespace — **duckdb НЕТ**; pyarrow 26.0.1 имеет cp314
  wheels; остальное pure-python. ladybug 0.23.1 — cp314 wheel. sqlite-vec 0.1.9 —
  `py3-none-manylinux_x86_64` (тоже установим, но больше не нужен как обход).
- Живое свидетельство: `~/.hermes/logs/gateway.log` (3.8 МБ) — всего **2** recall-хита →
  гибридный реколл фактически редко/не вызывается на prefetch-пути (шов recall_hook, возможно,
  не установлен на живом провайдере, либо prefetch его не зовёт) — агент не пытается
  эпизодический реколл на большинстве ходов.

## Противоречие (заметка Вл 11.12)
`recall_hybrid.py:354-356`: «Вл 11.12: lancedb + ladybug are deployed, so all three voices
work, and a source missing at runtime is a deployment fault to surface, not a branch to
design around». Рантайм показывает: lancedb отсутствует + заблокирован на cp314 + write-side
OFF. ladybug разворачиваем (cp314). Значит деплой не в том состоянии, которое предполагает
заметка; по доктрине самой заметки — это deployment fault, который надлежит surface'ить
(этот документ и есть тот surface).

## Что действительно блокирует «эмбеддинги первыми» (исправлено 12.12)
«Послойные эмбеддинги → моментальный доступ к истории» = эпизодическая память = lancedb-
источник `episodes`. Блокер НЕ в wheel-совместимости (lancedb ставится на 3.14 через abi3) и
НЕ в отсутствии объявления — **решение уже в форке**: `[project.optional-dependencies.
agent-session]` в pyproject.toml объявляет `lancedb==0.42.1` (+ `pyarrow==26.0.1`, `numpy==2.5.4`,
`ladybug==0.23.1`, `networkx==3.7`; marker linux / non-win-ARM64 — на наш x86_64 linux ставится).
Столкновение — чисто деплой-щель: extras-группа `agent-session` ни разу не установлена в
рантайм-дерево гейтвея (site-packages пуст: lancedb/ladybug/numpy/pyarrow отсутствуют) +
write-side `agent_session.enabled=false` → стор пуст → `_load_lancedb_store` → None → фоллбэк.
Лечится установкой extras (`pip install .[agent-session]` из дерева форка, или точечно те же
пины) + включением write-side + наполнением стора; код-потребитель готов (гейт ON).
Ошибка ранней версии этого документа («lancedb не объявлен в форке») — артефакт обрезки grep по
манифестам, а не факт.

## Пути (исправлено 12.12 — lancedb viable)
1. **Прямая установка lancedb в рантайм (ПРАВИЛЬНЫЙ путь)**: `pip install lancedb` в
   рантайм-дерево (abi3-wheel) → включить write-side (`agent_session.enabled=true`) → наполнить
   стор → гейт уже ON. Деплой-шаг (установка пакета + рестарт гейтвея) — owner-gated.
2. sqlite-vec — demoted до альтернативы (установим, но больше не нужен как обход).
3. py3.12 sidecar / Понизжение рантайма — не нужны (lancedb ставится на 3.14 напрямую).
Рекомендация: путь 1 (lancedb напрямую). sqlite-vec/sidecar — только если установка упрётся в
неожиданный runtime-дефект.

## Следующие in-fork шаги (после решения о backend)
- Contract pin: green на начерченный потребитель (recall_hook + гейт), strict-xfail на
  «эпизодный источник фолдится в реколл» (умрёт, когда любой backend оживит эпизоды).
- Реализация + приёмка по выбранному backend; деплой/рестарт + конфиг (write-side ON) —
  owner-gated.