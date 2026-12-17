# hermes-internals-mcp

Тонкий MCP-адаптер поверх внутренних API форка (план док-07 `~/zoo/oa-int/agent-mech-mcp-20261212/`, шаг 1 — skeleton).

## Статус: exposition фаз A–C wired, B eval 24/24

Wired: `queue_list` (ro SELECT tk_task), `queue_emit` (tasks_kernel.emit), `memory_recall` / `memory_store_intent` (L1-провайдер через handle_tool_call, invalidate-очистка), `schedule_intent` (контроллерский followups-surface: op=add reminder, max_repeats=1 — вся валидация в коде сервера). Eval-набор выбора тулов: 24 сценария, runner прогоняет на локальной модели (Qwen3.8-27B NVFP4): после тюнинга описаний 24/24 (было 20/24).

## Архитектура и границы ответственности

Три слоя, ответственность разведена явно — чтобы спорить было о пункте, а не о догадке:

1. **Рантайм гейтвея** (loop, тикеры, pump/lease, echo-guard, prompt-сборка, контроллер) — НЕ выставляется в MCP. Будильники/повторы исполняет он; адаптер лишь принимает намерения.
2. **Адаптер `hermes-internals-mcp`** — тонкий серверный слой: каталог намерений-тулзов, ресурсы-контракты, instructions-рамка. Вся валидация и жёсткие гарантии (права, лимиты, записи) — в коде сервера; модель их не обходит и не обеспечивает. Никогда не падает: каждый тулз возвращает JSON `{status: ok|error|not_wired}` + контракт; exception из internals не покидает тулз.
3. **Внутренние API форка** (tasks_kernel, controller followups, L1-провайдер памяти) — источники истины. Адаптер делегирует каноническим поверхностям (`tasks_kernel.emit/create_batch`, `_ctl_followup`, `handle_tool_call`) и ничего не дублирует: ни очередей, ни памяти, ни планировщика.

Каталог (7 тулзов): `queue_list` (read-only SELECT tk_task), `queue_emit` (tasks_kernel.emit), `schedule_intent` (_ctl_followup op=add reminder, max_repeats=1), `memory_recall` / `memory_store_intent` (L1-провайдер), `plan_create` (tasks_kernel.create_batch), `run_agent` (ctl_enqueue → DRAFT до человеческого согласия; workers получают DepthCutoff — структурный depth-обрыв рекурсии).

Гигиена записи: живые записи в тестах запрещены — shape/shape-делегации через monkeypatch, live только read-only; probe-строки followups гасятся `followups.cancel` до «open=0». Прод-деlegации идут только через owner-APIs поверхных, не через ручные SQL.

Решение по транспорту (Вл 17.12): адаптер — чистый stdio-сервер; ни своего listener'а, ни юнита. Сетевое и время-живое остаётся гейтвею: его существующие listeners (Matrix + webhook) закрывают и будильники (followups → тикер → доставка), и внешний доступ. Если однажды понадобится http-доступ к адаптеру — монтируется роутом на существующую webhook-поверхность, второй резидентный процесс не поднимается.

Владение: ветка `elk/hermes-internals-mcp` в моём репо (`~/hermes-autonomous-agent`); main/прод не трогаются без команды; мердж и деплой — отдельная команда владельца. Eval-набор (24 сценария, 24/24 на локальной Qwen3.8-27B NVFP4) — артефакт тюнинга описаний, не гейт качества модели.

## Рамка (Вл, док-07)

Модели достаются намерения и контракты; рантайму — loop, таймеры, будильники; процедуры — в код сервера; жёсткие гарантии — на стороне сервера. Тикеры/pump/lease/prompt-сборка/echo-guard и главный loop НЕ выставляются. Память — только намерения, не слои.

## Запуск

```
HERMES_INT_TRANSPORT=stdio python internals_server.py          # default
HERMES_INT_TRANSPORT=streamable-http HERMES_INT_PORT=8099 python internals_server.py
```

Зависимость: `mcp` (как у reltime-mcp, 1.29.x). Образец — `reltime-mcp/reltime_server.py`.

## Dev-документ: полные схемы строк (не для модели)

Поля, которые модель НЕ заполняет и не видит в контрактах (оценка Вл
17.12, п.4 — вынесено из model-facing контрактов):

- `tk_task`: task_id, chat_id, seq, state, wait_event, note, created_at,
  updated_at (модель трогает только title/body/chat_id через plan_create
  и читает state/wait_event через queue_list).
- `ctl_followup`: followup_id, kind, scope_task, scope_project, due_at,
  period_s, state, last_fired_at, retries, repeat_beats, max_repeats,
  created_by, created_at, provenance_json, recipient, dispatch_ref, rrule,
  steps_json (модель даёт when_iso/text/goal; остальное дописывает сервер).
- `memory.sqlite facts`: entities, embedding, valid_at, source_profile
  (модель даёт text/kind; invalidate ставит invalid_at).

Версия контракта: `tool_contract_version` = 2026-12-17.1 — в ресурсах и в
поле `v` каждого ответа тулза; рассинхрон виден из лога.
