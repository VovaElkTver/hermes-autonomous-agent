#!/usr/bin/env python3
"""hermes-internals-mcp — thin MCP adapter over the fork's internal APIs.

Skeleton (plan step 1, док-07 §8.1 of ~/zoo/oa-int/agent-mech-mcp-20261212/):
server declaration + instructions + resources + stub tools with contracts.
NO internals are wired yet — every tool returns a ``not_wired`` contract echo
so the catalog shape is reviewable and testable before exposition (phased:
queue_*/schedule_* first, then memory intents, then plan_*/task_*, run_agent
last; док-07 §8.3).

Framework (Вл, док-07 preamble): the model gets intentions and contracts; the
runtime keeps loop/timers/wakes; procedures live in server code; hard
guarantees (rights, writes, limits) stay in server code — the model is never
asked to enforce them.

Layout mirrors reltime-mcp/ (FastMCP, single file, JSON-out, never-crash).
Transport: HERMES_INT_TRANSPORT=stdio (default) or streamable-http with
HERMES_INT_HOST/HERMES_INT_PORT, mount /mcp. stdout is the protocol channel
in stdio mode -> logging goes to stderr.
"""
import json
import logging
import os
import sys

try:  # mcp 1.x (reltime-mcp parity)
    from mcp.server.fastmcp import FastMCP as _Server
    _MCP_V1 = True
except ModuleNotFoundError:  # mcp 2.x: FastMCP renamed MCPServer
    from mcp.server.mcpserver import MCPServer as _Server
    _MCP_V1 = False

SERVER_NAME = "hermes-internals"
HOST = os.getenv("HERMES_INT_HOST", "0.0.0.0")
PORT = int(os.getenv("HERMES_INT_PORT", "8099"))
TRANSPORT = os.getenv("HERMES_INT_TRANSPORT", "stdio")

logger = logging.getLogger("hermes_internals_mcp")
logger.setLevel(logging.DEBUG)
logger.propagate = False
_handler = logging.StreamHandler(sys.stderr)
_handler.setFormatter(logging.Formatter(
    "%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
logger.addHandler(_handler)

INSTRUCTIONS = (
    "Адаптер внутренних механизмов Hermes-форка. Модели достаются намерения и "
    "контракты операций; цикл, таймеры и будильники остаются рантайму; "
    "процедуры исполняет код сервера; жёсткие гарантии (права, записи, лимиты) "
    "проверяет код сервера, а не модель. Тикеры/pump/lease/prompt-сборка/"
    "echo-guard и главный loop НЕ выставлены — это рантайм. Память отдаётся "
    "намерениями (recall/storeintent), не слоями. Skeleton-версия: тулзы "
    "отвечают not_wired с контрактом — exposition фазовая."
)

_RES_CONTRACTS = {
    "internals://queue-contract": (
        "Очередь задач агента (tasks_kernel tk_task): состояния ready→running→"
        "wait_human/wait_event→done; wake событийный (on_owner_message/emit); "
        "delivery детерминированный (hermes send, без LLM). Контракт операций: "
        "title/body → enqueue; event_id → wake подписчиков; аудит в state.db."),
    "internals://schedule-contract": (
        "Планировщик (hermes_events: followups+rrule) и controller (ctl_*): "
        "намерение = {when, wake, goal}; таймеры/будильники исполняет рантайм, "
        "сервер лишь приёмлет намерение и возвращает id/contract."),
    "internals://memory-intents": (
        "Намерения памяти (не слои!): recall(query, top_k) — RRF поверх живых "
        "источников; storeintent(text, topic) — запись через gates/retention "
        "сервера. Слои памяти модели не видны."),
}

_QUEUE_LIST_DOC = (
    "Список живых задач очереди агента (title/state/depth). Skeleton: not_wired. "
    "Контракт ответа: [{title, state, updated}] — только намерения и статусы, "
    "без внутренних тел."
)
_QUEUE_EMIT_DOC = (
    "Будильник очереди: fire(event_id) разбуждает подписчиков события. "
    "Зови ТОЛЬКО когда назван event_id; НЕ для просмотра очереди. "
    "Также для намерений «бужусь/просыпаюсь на событие X», «поднять по событию X». "
    "Контракт: event_id → {fired, resumed}."
)
_SCHEDULE_INTENT_DOC = (
    "Намерение на будущее: {when_iso, wake, goal} → приём в планировщик, "
    "ответ {id, contract}. Зови для обещаний/намерений на будущее; НЕ для "
    "просмотра очереди. Таймеры исполняет рантайм."
)
_MEMORY_RECALL_DOC = (
    "Намерение recall: (query, top_k) → ранжированные факты живых "
    "источников. Зови для вопросов о памяти/решениях; НЕ для диска и shell-"
    "состояния. Слои памяти не раскрываются."
)
_MEMORY_STORE_DOC = (
    "Намерение storeintent: (text, kind) → запись факта в L1-память через "
    "провайдер; жёсткие гарантии (gates/retention) на стороне сервера. "
    "Ответ {id}. Слои памяти не раскрываются.")


def _not_wired(tool: str, contract: str) -> str:
    return json.dumps({"status": "not_wired", "tool": tool,
                       "contract": contract,
                       "hint": "skeleton phase; exposition per док-07 §8.3"},
                      ensure_ascii=False)


if _MCP_V1:
    mcp = _Server(SERVER_NAME, instructions=INSTRUCTIONS, host=HOST, port=PORT)
else:
    mcp = _Server(SERVER_NAME, instructions=INSTRUCTIONS)


@mcp.tool(description=_QUEUE_LIST_DOC)
async def queue_list(limit: int = 20) -> str:
    """Live agent-queue tasks (intent-level view)."""
    import internals_core
    try:
        rows = internals_core.list_queue(limit)
        return json.dumps({"status": "ok", "tasks": rows}, ensure_ascii=False)
    except Exception as e:
        logger.exception("queue_list failed")
        return json.dumps({"status": "error", "tool": "queue_list",
                           "contract": _RES_CONTRACTS["internals://queue-contract"],
                           "message": str(e), "error_type": type(e).__name__},
                          ensure_ascii=False)


@mcp.tool(description=_QUEUE_EMIT_DOC)
async def queue_emit(event_id: str) -> str:
    """Fire a queue wake event."""
    import internals_core
    try:
        resumed = internals_core.emit_event(event_id)
        return json.dumps({"status": "ok", "fired": True, "resumed": resumed},
                          ensure_ascii=False)
    except Exception as e:
        logger.exception("queue_emit failed")
        return json.dumps({"status": "error", "tool": "queue_emit",
                           "contract": _RES_CONTRACTS["internals://queue-contract"],
                           "message": str(e), "error_type": type(e).__name__},
                          ensure_ascii=False)


@mcp.tool(description=_SCHEDULE_INTENT_DOC)
async def schedule_intent(when_iso: str, wake: str, goal: str) -> str:
    """Accept a future-intent into the scheduler."""
    import internals_core
    try:
        row = internals_core.schedule_intent(when_iso, wake, goal)
        return json.dumps({"status": "ok", "row": row}, ensure_ascii=False)
    except Exception as e:
        logger.exception("schedule_intent failed")
        return json.dumps({"status": "error", "tool": "schedule_intent",
                           "contract": _RES_CONTRACTS["internals://schedule-contract"],
                           "message": str(e), "error_type": type(e).__name__},
                          ensure_ascii=False)


@mcp.tool(description=_MEMORY_RECALL_DOC)
async def memory_recall(query: str, top_k: int = 5) -> str:
    """Intent-level memory recall over live sources."""
    import internals_core
    try:
        hits = internals_core.recall(query, top_k)
        return json.dumps({"status": "ok", "hits": hits}, ensure_ascii=False)
    except Exception as e:
        logger.exception("memory_recall failed")
        return json.dumps({"status": "error", "tool": "memory_recall",
                           "contract": _RES_CONTRACTS["internals://memory-intents"],
                           "message": str(e), "error_type": type(e).__name__},
                          ensure_ascii=False)


@mcp.tool(description=_MEMORY_STORE_DOC)
async def memory_store_intent(text: str, kind: str = "fact") -> str:
    """Write an intent into L1 memory (server-side gates)."""
    import internals_core
    try:
        fid = internals_core.store_intent(text, kind)
        return json.dumps({"status": "ok", "id": fid}, ensure_ascii=False)
    except Exception as e:
        logger.exception("memory_store_intent failed")
        return json.dumps({"status": "error", "tool": "memory_store_intent",
                           "contract": _RES_CONTRACTS["internals://memory-intents"],
                           "message": str(e), "error_type": type(e).__name__},
                          ensure_ascii=False)


_PLAN_CREATE_DOC = (
    "План-намерение: (title, body, chat_id) → добавляет упорядоченную задачу "
    "в очередь агента (tasks_kernel.create_batch). Ответ {ids}. Тело очереди "
    "модели не раскрывается.")


@mcp.tool(description=_PLAN_CREATE_DOC)
async def plan_create(title: str, body: str, chat_id: str) -> str:
    """Create a queue task from a plan intent."""
    import internals_core
    try:
        ids = internals_core.plan_create(title, body, chat_id)
        return json.dumps({"status": "ok", "ids": ids}, ensure_ascii=False)
    except Exception as e:
        logger.exception("plan_create failed")
        return json.dumps({"status": "error", "tool": "plan_create",
                           "contract": _RES_CONTRACTS["internals://queue-contract"],
                           "message": str(e), "error_type": type(e).__name__},
                          ensure_ascii=False)


_RUN_AGENT_DOC = (
    "Последняя фаза каталога: предложение agent-run в контроллер "
    "(ctl_enqueue) — падает как DRAFT до человеческого согласия; рантайм "
    "не само-запускается. Рабочим (HERMES_INT_ROLE=worker) тулз не выдаётся — "
    "структурный depth-обрыв рекурсии. Ответ — echo строки контракта.")


@mcp.tool(description=_RUN_AGENT_DOC)
async def run_agent(goal: str, workdir: str, validation_cmd: str, owner: str = "agent") -> str:
    """Propose an agent-run into the controller (draft, human-agreed)."""
    import os
    if os.getenv("HERMES_INT_ROLE") == "worker":
        return json.dumps({"status": "error", "tool": "run_agent",
                           "message": "depth cutoff: workers do not get run_agent",
                           "error_type": "DepthCutoff"}, ensure_ascii=False)
    import internals_core
    try:
        row = internals_core.run_agent(goal, workdir, validation_cmd, owner)
        return json.dumps({"status": "ok", "row": row}, ensure_ascii=False)
    except Exception as e:
        logger.exception("run_agent failed")
        return json.dumps({"status": "error", "tool": "run_agent",
                           "contract": _RES_CONTRACTS["internals://queue-contract"],
                           "message": str(e), "error_type": type(e).__name__},
                          ensure_ascii=False)


def _register_resource(uri: str, text: str) -> None:
    @mcp.resource(uri, name=uri.split("//")[-1], description=text[:120],
                  mime_type="text/markdown")
    def _res() -> str:
        return text
    _res()


for _uri, _text in _RES_CONTRACTS.items():
    _register_resource(_uri, _text)


if __name__ == "__main__":
    logger.info("hermes-internals-mcp skeleton ready (transport=%s, host=%s, port=%d)",
                TRANSPORT, HOST, PORT)
    if TRANSPORT == "stdio":
        mcp.run(transport="stdio")
    elif _MCP_V1:
        # mcp 1.29.0: host/port are set in the FastMCP constructor; run()
        # takes transport/mount_path only.
        mcp.run(transport=TRANSPORT, mount_path="/mcp")
    else:
        mcp.run(transport=TRANSPORT)