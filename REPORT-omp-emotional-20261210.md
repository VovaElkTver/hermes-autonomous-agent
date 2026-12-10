# REPORT — харденинг эмоционального слоя (Phase-4i), 2026-12-10

Ветка: `omp-emotional-hardening`, база `4bede5d2b51`.
Python тестов: `/home/qwen/.hermes/cache/scratch/wt-merge-venv/bin/python`, запуск `env -u PYTHONPATH <python> -m pytest <файл> -q -p no:cacheprovider`.

## Пункт 1 — живучий init: OK

**Что сделано.** Инлайн-блок инициализации в `GatewayRunner.__init__` вынесен в новый модуль
`gateway/phase4_bootstrap.py` (импорты `gateway.emotional_integration` / `gateway.phase4_integration` — ленивые, внутри функции, только stdlib на уровне модуля). Вся обёртка в `try/except Exception`: при любом сбое — `logger.error("Phase 4i emotional system initialization failed; continuing without it", exc_info=True)` и нормальный возврат. Старт гейтвея больше не зависит от успеха эмоционального слоя.

**Изменения:**
- `gateway/phase4_bootstrap.py` (новый) — `init_phase4_emotional_layer()`.
- `gateway/run.py:2186-2187` — импорты заменены на `from gateway.phase4_bootstrap import init_phase4_emotional_layer`.
- `gateway/run.py:3452-3454` — вместо инлайн-блока один вызов `init_phase4_emotional_layer()`.

**Доказательство.** `tests/gateway/test_phase4_init_resilience.py` (новый): monkeypatch `init_emotional_system` и `init_phase4_system` на `raise OSError`; вызов обёртки не бросает исключение, ошибка залогирована с `exc_info` (проверяется `errors[0].exc_info is not None`); плюс success-path тест (путь БД = `$HERMES_HOME/cache/emotional_context.db` под `tmp_path`, без записи в `~/.hermes`).

```
6 passed in 0.60s   (3 resilience + 3 detection, см. пункт 2)
```

## Пункт 2 — детекция по границам слов: OK

**Что сделано** (`gateway/two_process_architecture.py`):
- Стоп-лист технических токенов: `TECHNICAL_STOP_TOKENS = frozenset({'когда', 'токен', 'invoke', 'пока', 'окно'})` (строка 25). Сообщение с любым стоп-токеном (как целым словом) → neutral.
- Матчинг по границам слов: `_WORD_BOUNDARY = r"(?<![\wа-яё])%s(?![\wа-яё])"` (строка 29) + `re.escape` + `re.IGNORECASE | re.UNICODE`; скомпилированные паттерны кешируются (`_word_boundary_pattern`, строки 34-42).
- Из `EMOTION_PATTERNS['frustration']` удалены генерические `'again'`, `'still'`, `'yet another'`; истинные паттерны (`'не работает'`, `'опять'`, `'снова'`, `'очередной'`, `'чертова'`, `'not working'`, `'another'`) и все остальные эмоции сохранены целиком.
- `detect()` (строки ~88-113) использует регексп-поиск по границам вместо `pattern in message_lower`.

**Доказательство.** `tests/gateway/test_two_process_detection.py` (новый), фиксированные наборы из задания:
- Набор N (12 технических сообщений): все → `dominant == 'neutral'` — зелёный.
- Набор P (`"ничего не работает"`, `"опять всё сломалось"`, `"снова та же ошибка"`): все → `dominant == 'frustration'` — зелёный.
- Дополнительная регрессия на подстрочные фрагменты: `"когданибудь"`, `"окностройка"`, `"покатест"` → neutral.

```
test_technical_messages_do_not_trigger PASSED
test_true_frustration_still_detected PASSED
test_substring_fragments_do_not_match PASSED
```

## Пункт 3 — существующие тесты и гигиена: OK (с одной предсуществующей независимой неудачей)

`grep -rln 'phase4\|two_process' tests/` → 4 файла:

| Тест | Результат |
|---|---|
| `tests/test_agent_session_integration.py` | **4 passed** — прогон против этого worktree |
| `tests/hermes_state/test_state_db_malformed_repair.py::test_two_processes_repairing_at_once_perform_surgery_once` | **FAILED — предсуществующая**, не связана с изменениями |
| `tests/tools/test_browser_launcher.py::test_two_processes_on_one_profile_never_share_an_ephemeral_profile` | **passed** |
| `tests/tools/test_browser_launcher_shared_start.py::test_two_processes_racing_a_first_launch_get_one_browser` | **passed** |

Детали:
- `test_agent_session_integration.py` **не опирался на подстрочный матчинг**: его сообщение `"не работает, опять та же проблема"` срабатывает и при word-boundary матчинге; адаптация тела теста не потребовалась. Но в файле был `sys.path.insert(0, '/home/qwen/hermes-autonomous-agent-next')` — жёсткая ссылка на ЧУЖОЙ checkout (каталог существует и содержит свои `gateway/phase4_integration.py`, `gateway/two_process_architecture.py`), из-за чего тест фактически импортировал код другого репозитория, а не этого worktree. Строка удалена (гигиена); после этого тест гоняет код этого дерева и проходит: `4 passed, 4 warnings in 0.66s`.
- Неудача `test_two_processes_repairing_at_once_perform_surgery_once` (домен `hermes_state`, subprocess-восстановление state.db) воспроизводится **идентично на чистой базе** с моими изменениями, убранными через `git stash`: тот же `AssertionError: TEST BUG: file I/O against the REAL hermes home: /home/qwen/.hermes/cache/scratch/manifest.json`. Это окружностная/предсуществующая проблема изоляции HERMES_HOME, к эмоциональному слою отношения не имеет; не чинилась (вне scope задачи).

**Компиляция и линт:**
- `py_compile` всех изменённых файлов (`gateway/phase4_bootstrap.py`, `gateway/run.py`, `gateway/two_process_architecture.py`, оба новых теста, `tests/test_agent_session_integration.py`) — OK.
- `/home/qwen/.local/bin/ruff check` по всем изменённым файлам — `All checks passed!` (ruff 0.15.10).
- Pre-commit хук lefthook (pin ruff 0.15.22 через `uvx`) — `All checks passed!` на оба коммита (первый прогон упал только из-за холодного кеша `uvx ruff@0.15.22` в sandbox; после прогрева хук зелёный).

## Изменённые файлы

| Файл | Тип |
|---|---|
| `gateway/phase4_bootstrap.py` | новый |
| `gateway/run.py` | изменён |
| `gateway/two_process_architecture.py` | изменён |
| `tests/gateway/test_phase4_init_resilience.py` | новый |
| `tests/gateway/test_two_process_detection.py` | новый |
| `tests/test_agent_session_integration.py` | изменён (удалён чужой sys.path.insert) |

## Хэши коммитов

- `95d36544ccf4a2a3c6cb6254f3f301e0e31b29fb` — fix(gateway): make Phase 4i emotional init best-effort at startup (пункт 1 + гигиена теста)
- `27e2bca360dd353190600b2fd7358d3b6fc62c35` — fix(gateway): word-boundary emotion detection in two-process architecture (пункт 2)
- коммит этого отчёта — последний в ветке (хэш см. `git log -1`).
