# hermes-internals-mcp

Тонкий MCP-адаптер поверх внутренних API форка (план док-07 `~/zoo/oa-int/agent-mech-mcp-20261212/`, шаг 1 — skeleton).

## Статус: skeleton

Сервер-объявление + instructions + 3 resources-контракта + 4 тулза-заглушки с контрактами (`queue_list`, `queue_emit`, `schedule_intent`, `memory_recall`). Никакие internals не подключены: каждая тулза отвечает `{"status": "not_wired", contract, hint}` — каталог-форма ревьюабельна и тестируема до exposition (фазовая: queue_*/schedule_* → memory-* → plan_*/task_* → run_agent последним, док-07 §8.3).

## Рамка (Вл, док-07)

Модели достаются намерения и контракты; рантайму — loop, таймеры, будильники; процедуры — в код сервера; жёсткие гарантии — на стороне сервера. Тикеры/pump/lease/prompt-сборка/echo-guard и главный loop НЕ выставляются. Память — только намерения, не слои.

## Запуск

```
HERMES_INT_TRANSPORT=stdio python internals_server.py          # default
HERMES_INT_TRANSPORT=streamable-http HERMES_INT_PORT=8099 python internals_server.py
```

Зависимость: `mcp` (как у reltime-mcp, 1.29.x). Образец — `reltime-mcp/reltime_server.py`.