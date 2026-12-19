# Task 7b notes: boot-scan checkpoint evidence (19.12.2026)

Коммиты: `feat(tasks_kernel): boot-scan for stalled detection on restart`,
`fix(gateway): svc-note neutral in peer-echo chain`, `docs(tasks_kernel): task 7b notes`.

## 1. Долгоиграющие типы задач (плоский T_RUN=1800 — by design)

Порог 1800 s калибровался на диалоговых задачах; типы ниже живут дольше по своей
природе. До phase-2 спасает только уведомление владельцу (one-shot + cap,
backoff `next_notify_at`, watchdog.py:156); ложный stalled виден в
`scripts/task_stalled.py` и снимается рукой владельца.

| Тип | Типичная длительность | При 1800 s | Что до phase-2 |
|---|---|---|---|
| `delegate_task` / subagent (codegen, рефакторинг) | 10–120 мин | ложный stalled | уведомление владельцу; resume вручную |
| builds (pip/uv/compile/docker) | 5–60 мин | ложный stalled | dito |
| обучение / fine-tuning | часы | ложный stalled | dito; такие работы не должны быть tk_task-строками |
| крупные миграции / батч-обработка | 10–90 мин | ложный stalled | dito |
| `waiting_human` | порог T_WAIT=86400 (1 сут) | не stalled по таймеру | by design: ответ человека — не работа задачи |

**Phase-2 TODO** (записан в docstring watchdog.py:34-36): per-type overrides.
Механика уже полуготова: `scan()` читает порог per-row из
`meta["watchdog"]["threshold"]` (watchdog.py:156), так что override — это запись
порога в meta при `create_batch`, без смены схемы.

- `hold()` ставит tk_hold-строку; селекция кандидатов `scan()` (watchdog.py:126-127) и
  `boot_scan()` (watchdog.py:185-187) исключают held-чаты — явный парк, инвариант
  модуля (watchdog.py:18→23).
- `resume()` (tasks_kernel/__init__.py:371-377) удаляет tk_hold-строку — следующий
  scan/boot-scan снова видит чат. Возврата в скан не блокирует ничего.
- Тест: `tests/tasks_kernel/test_watchdog.py:251`
  `test_boot_scan_excludes_held_chat_and_returns_after_resume` — hold → ни scan, ни
  boot-scan не трогают running-строку; resume → boot-scan помечает.

## 3. Age-метрика при исчерпанном notify_cap (checkpoint 5)

`report()` (watchdog.py:203-224) перечисляет ВСЕ открытые задачи с `idle_s`,
сортировка по `last_progress_at` (старейшие первыми); notify_cap не фильтрует
вывод — только уведомления. `scripts/task_stalled.py:30-43` печатает всё.
Smoke 19.12 (stalled с `notify_count=10`, `next_notify_at=now+1e7`):

```
      idle  state      chat    seq  title
     0 мин  stalled    c1        1  fresh            <- NULL progress, boot-scan
     1.2 д  stalled    c1        2  ancient-capped   <- cap исчерпан, виден
```

NULL-progress строки сортируются первыми (SQLite: NULL < всего), возраст берётся
из `updated_at`-фолбэка (watchdog.py:213-215).

## 4. svc-note нейтральность в peer-echo (P2)

Факт порядка (изменений кода не потребовалось): marked svc-note отбрасывается
service-гардом ДО gate — `session_ingress.py admit_message`: drop :74-82,
`_peer_echo_drop` :83. Значит `note_human` (peer_echo_guard.py:207) до marked-заметки
не доходит: ни счёт хода, ни сброс цепи. Документировано в docstring
peer_echo_guard.py:18-22.

- Регресс «человек без маркеров сбрасывает цепь»: уже существовавший
  `tests/gateway/test_peer_echo_guard.py:237` `test_missing_bot_flag_fails_open_as_human`.
- Пиннущий тест порядка: `test_peer_echo_guard.py:304` `test_svc_note_is_neutral_in_chain`
  (K-1 хода → svc-note → ход: срабатывание ровно на K; перестановка drop/gate
  уронила бы тест — сброс цепи обнулил бы счёт).

## 5. Boot-scan (P1) — что закрыл

- Все `running`-строки → `stalled` на старте процесса, до первого периодического
  scan (run_bootstrap.py:416, внутри существующего try — fail-open).
- NULL `last_progress_at` (крах между INSERT и записью прогресса) невидим для
  `scan()` навсегда (`last_progress_at < cut` никогда не матчит NULL —
  watchdog.py:126); boot-scan не сравнивает, а помечает все running. Тест:
  test_watchdog.py:264.
- Held-чаты исключены (инвариант «явный парк»), `last_progress_at` не трогается,
  уведомление делает первый периодический scan (`next_notify_at=now`).