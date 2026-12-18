# Implementation notes — harness→LLM dialogue improvements

Коммиты (ветка `main`, не пушено; identity repo-local `schaefer <schaefer@ps.local>`):

- `58ada6ff84` — `feat(agent): machine-readable error preamble on failed tool results` (улучшение A)
- `bc5bf2cd3b` — `feat(tools): deferred-tool protocol invariants in tool_search/tool_describe` (улучшение B)

Среда: `venv/bin/python` в репо отсутствует (инструкция задачи нереализуема). Фактически
использовались `scripts/run_tests.sh <files> -q` и `scripts/run-in-hermes-env python scripts/check`
(полный линт-прогон; `--only health` для точечной проверки ратчета).

## A — машиночитаемый error-preamble

### Изменения

- `agent/tool_result_classification.py`
  - `:129` `_TIMEOUT_HINT_RE` — маркер таймаута в первых 200 символах.
  - `:132` `_ERROR_PREAMBLE_CLASSES` — таблица `error_type -> (retryable, cause_hint, suggestion)`;
    классы: `approval_denied`, `rate_limit`, `command_failed`, `tool_timeout`, `tool_error`,
    `tool_blocked`, `tool_scope_block`, `plugin_block`, `suspected_pruned_tool_arguments`,
    `guardrail_block`.
  - `:153` `_unblocked_error_class(result)` — классификация НЕдублирует логику: использует
    существующие хелперы payload'ов (`is_rate_limited`, `extract_*`); порядок: dict с
    `approved is False`/`user_consent is False` → `approval_denied`; rate limit → `rate_limit`;
    dict с ненулевым int `exit_code` → `command_failed`; строка с «timed out after» →
    `tool_timeout`; иначе `tool_error`.
  - `:171` `error_preamble(result, *, blocked=False, block_error_type=None)` — одна JSON-строка
    `{"error_type", "retryable", "cause_hint", "suggestion"}`; blocked → тип блока или
    `tool_blocked` (retryable False).
- `agent/tool_executor.py`
  - `:39-40` импорты `error_preamble` и вынесенного хелпера.
  - `:279-280` поле `_ToolCallRef.block_error_type: Optional[str] = None`.
  - `:672` `_blocked_tool_result` записывает `ref.block_error_type = error_type`.
  - `:1158-1163` инъекция в `_commit_tool_result` после `note_tool_result`: преамбула
    добавляется только к model-visible сообщению; observation/persist/UI-колбэки видят чистое
    тело; multimodal-дикты пропускаются (`isinstance(persisted_result, str)`); тексты
    guardrail/approval сохранены дословно под строкой.
- `agent/tool_executor_persisted_paths.py` — новый sibling: `_record_persisted_path_for_stub`
  перенесён из `tool_executor.py` (health-ратчет: файл был 1997/2000 строк; перенос даёт
  офсет + компрессия комментариев, итог ~1994 строки). `scripts/check --only health` — ok.

### Адаптация существующих контракт-тестов (новый контракт: первая строка — преамбула)

- `tests/agent/test_run_agent.py:2000` — parse body blocked-результата.
- `tests/agent/test_terminal_approval_batch.py:218,312-316` — то же + helper `_body`.
- `tests/agent/test_tool_call_guardrail_runtime.py:400` — parse body blocked-результата.
- `tests/agent/test_inline_edit_persistence.py:106` — parse body для варианта `failed`.

### Новые тесты

- `tests/agent/test_tool_result_classification.py` (+8): классы `_unblocked_error_class`
  (approval/rate-limit/command-failed/timeout/generic), таблица, blocked-ветки.
- `tests/agent/test_tool_error_preamble.py` (3, новый файл): executor-тесты — преамбула +
  дословное тело для ошибки; тип блока для blocked; отсутствие преамбулы для успеха.

### Что протестировано (фактические прогоны)

- `scripts/run_tests.sh tests/agent/test_tool_result_classification.py tests/agent/test_tool_error_preamble.py tests/tools/test_tool_search.py tests/tools/test_tool_search_listing_layout.py tests/agent/test_tool_guardrails.py -q`
  → 1 failed (предсуществующий, см. ниже), 48 passed.
- `scripts/run_tests.sh tests/agent/test_terminal_approval_batch.py tests/agent/test_tool_call_guardrail_runtime.py tests/agent/test_run_agent.py -q`
  → 3 failed (все предсуществующие, см. ниже), 274 passed.
- `scripts/run_tests.sh tests/agent/test_inline_edit_persistence.py -q` → 11 passed.
- `scripts/run_tests.sh tests/agent/test_setup_beat_card_round.py tests/agent/transports/test_codex_event_projector.py tests/hermes_cli/test_finite_chat_delegation.py tests/tools/test_completed_process_results.py -q`
  → 38 passed (проверка парсинга содержимого tool-сообщений вне зоны A/B).
- Широкий прогон `scripts/run_tests.sh tests/agent/ tests/tools/ -q -j 8`: множество падений
  полностью совпадает с baseline (проверено прогонами на `git stash`-состоянии: все падающие
  файлы падают и без изменений).

## B — инварианты deferred-tools

### Изменения

- `tools/tool_search.py`
  - `:297-298` описание `tool_describe`: «Loading a schema does not activate anything: invoke
    deferred tools only through `tool_call`.»
  - `:407` `"deferred": True` в записи каталога (`_shared_tool_record`) — пометка deferred для
    каждого листинга; заголовок каталога уже формулирует соглашение («Deferred tool catalog
    (call schemas via `tool_describe`, invoke via `tool_call`):»), построчные пометки не
    добавлялись из-за байтового бюджета листинга
    (`test_default_listing_cap_bounds_fixed_catalog_overhead` < 4500 токенов).
  - `:480-482` ключ `"protocol"` в ответе bridge-диспетчера `tool_search`: «Matched tools are
    deferred and inactive until their schema is loaded via `tool_describe`; invoke them only
    through `tool_call`.»
- `tests/fixtures/prompt_surface/tools/tool_describe.json` — фикстура обновлена под новое
  описание; снапшот проверен как свежий (отсутствует в stale-списке рендера).

### Новые тесты

- `tests/tools/test_tool_search.py` (`TestBridgeDispatch`, ~`:396-428`):
  `test_search_response_states_the_deferred_protocol`,
  `test_describe_schema_states_schemas_do_not_activate`.

### Что протестировано

- Те же прогоны, что и для A: `test_tool_search.py` — все тесты класса прошли (единственный
  fail файла — предсуществующий `test_builtin_catalog_lines_are_whole_first_sentences`).
- `test_tool_search_listing_layout.py` —passed (байтовый бюджет каталога не нарушен).

## Предсуществующие провалы (внеcope, подтверждены baseline-прогонами на чистом main)

- `tests/tools/test_tool_search.py::test_builtin_catalog_lines_are_whole_first_sentences` —
  строка каталога `plan_multistage` обрезана «…» (padding'ом `_short_desc`).
- `tests/ci/test_prompt_surface.py::test_committed_prompt_surface_is_current` — устаревшие
  снапшоты на main (surfaces.json, prompts/*, delegate_task.json, task_queue.json,
  tool_search.json, tool_search.desktop.claude.json); обновлённый `tool_describe.json` в списке
  stale отсутствует.
- Полный `scripts/check`: 8 проверок падают и на чистом main (footguns, shebangs, no-tmp,
  detached-spawns, install-root, config-writers, config-readers, agents-md, ruff — 90 errors в
  fork-файлах типа claims/xlsx_io); `health` после офсета — ok.
- Широкая зона tests/agent+tests/tools: ~34 файлов падают идентично baseline (i18n 49,
  send_message_*, kanban, curator, lsp/workspace_release и др.) — fork-дрейф/main.

## Что осталось

Ничего по задаче. Оба улучшения реализованы, протестированы и закоммичены атомарно; не
запушено.