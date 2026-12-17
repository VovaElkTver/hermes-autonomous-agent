# hermes-internals-mcp

Тонкий MCP-адаптер поверх внутренних API форка (план док-07 `~/zoo/oa-int/agent-mech-mcp-20261212/`, шаг 1 — skeleton).

## Статус: exposition фаз A–C wired, B eval 24/24

Wired: `queue_list` (ro SELECT tk_task), `queue_emit` (tasks_kernel.emit), `memory_recall` / `memory_store_intent` (L1-провайдер через handle_tool_call, invalidate-очистка), `schedule_intent` (контроллерский followups-surface: op=add reminder, max_repeats=1 — вся валидация в коде сервера). Eval-набор выбора тулов: 24 сценария, runner прогоняет на локальной модели (Qwen3.8-27B NVFP4): после тюнинга описаний 24/24 (было 20/24).

## Рамка (Вл, док-07)

Модели достаются намерения и контракты; рантайму — loop, таймеры, будильники; процедуры — в код сервера; жёсткие гарантии — на стороне сервера. Тикеры/pump/lease/prompt-сборка/echo-guard и главный loop НЕ выставляются. Память — только намерения, не слои.

## Запуск

```
HERMES_INT_TRANSPORT=stdio python internals_server.py          # default
HERMES_INT_TRANSPORT=streamable-http HERMES_INT_PORT=8099 python internals_server.py
```

Зависимость: `mcp` (как у reltime-mcp, 1.29.x). Образец — `reltime-mcp/reltime_server.py`.