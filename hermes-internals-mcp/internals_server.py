#!/usr/bin/env python3
"""hermes-internals-mcp — thin MCP adapter over the fork's internal APIs.

Состояние: exposition фазы A–C + run_agent завершены — все 7 тулзов wired
onto канонические API форка (tasks_kernel, controller followups/ctl_enqueue,
L1-провайдер памяти); ``not_wired``-контракт остаётся как форма для будущих
неподключённых поверхностей (док-07 §8.3).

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
    "намерениями (recall/storeintent), не слоями. Все 7 тулзов wired; "
    "not_wired-контракт — форма для неподключённых поверхностей (их сейчас нет). "
    "Мысли архитектурой, не терминалом: строки (tk_task, ctl_followup, facts), "
    "их состояния, события, wake, lease, пороги. Модель заполняет строки "
    "тулзами; переходы состояний, claim, таймеры и доставка — рантайм, не "
    "тулзы и не модель."
)

_RES_CONTRACTS = {
    "internals://queue-contract": (
        "Строка очереди (tk_task, state.db): {task_id, chat_id, seq, title, body, "
        "state, wait_event, note, created_at, updated_at}. Машинa состояний cyclic: "
        "ready→running→{wait_human, wait_event}→done. Событийный wake: "
        "queue_emit(event_id) будит строки state=wait_human с wait_event=event_id "
        "→ state=ready + детерминированная доставка (hermes send, без LLM). "
        "Модель пишет строки plan_create (state=ready) и события queue_emit; "
        "переходы/claim/pump — рантайм. Аудит — state.db."),
    "internals://schedule-contract": (
        "Wake-строка (ctl_followup, state.db): {followup_id, kind, scope_task, "
        "scope_project, text, due_at, period_s, state, last_fired_at, retries, "
        "repeat_beats, max_repeats, created_by, created_at, provenance_json, "
        "recipient, dispatch_ref, rrule, steps_json}. Модель заполняет намерение "
        "{when_iso→due_at, text, goal}; сервер дописывает kind=reminder, "
        "max_repeats=1, recipient=agent. Тикер гейтвея будит по due_at/period_s; "
        "доставка через существующие listeners (Matrix/webhook). Переходы state "
        "и повторы — рантайм, не модель."),
    "internals://memory-intents": (
        "Факт-строка L1 (memory.sqlite): {id, text, kind, entities, embedding, "
        "valid_at, invalid_at, source_profile}. Recall = вектор (порог min_score "
        "латиница / min_score_ru кириллица) + FTS(ascii) + LIKE-фолбэк; "
        "store_intent пишет строку через gates провайдера; invalidate ставит "
        "invalid_at (bi-temporal, удаление нет). Слои выше L1 модели не видны."),
}

_QUEUE_LIST_DOC = (
    "Список живых задач очереди агента (title/state/depth). "
    "Контракт ответа: [{title, state, updated}] — только намерения и статусы, "
    "без внутренних тел."
)
_QUEUE_EMIT_DOC = (
    "Событийная строка очереди: fire(event_id) будит подписчиков — строки "
    "tk_task state=wait_human с wait_event=event_id переходят в ready и "
    "доставляются детерминированно. Зови когда назван event_id и событию "
    "эквивалентна названная строка-подписчик; НЕ создаёт строк и НЕ для "
    "просмотра очереди. Подписка на событие — wait_event у строки (ставит "
    "рантайм при парке wait_human/wait_event). Контракт: {fired, resumed}. "
    "Мысленно: «внешний факт X пришёл → поднять стоящие на нём строки»."
)
_SCHEDULE_INTENT_DOC = (
    "Wake-строка планировщика: {when_iso, text, goal} → строка ctl_followup "
    "(kind=reminder, max_repeats=1, recipient=agent дописывает сервер); "
    "тикер гейтвея будит по due_at, доставка через listeners. Зови для "
    "обещаний/намерений на будущее и любых «через N»; НЕ для просмотра "
    "очереди и НЕ для периодики свыше max_repeats. Ответ {id, contract}. "
    "Мысленно: «строка пробуждения с полем времени», таймер — не модель."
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
    "План-строка очереди: (title, body, chat_id) → строка tk_task state=ready "
    "(tasks_kernel.create_batch, порядок сохраняется). Ответ {ids}. Claim/pump/"
    "переходы состояний — рантайм (lease, gate валидации); модель строку не "
    "исполняет сама. Мысленно: «упорядоченный список намерений как строки»."
)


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
    "Предложение agent-run в контроллер (ctl_enqueue): строка падает как "
    "DRAFT до человеческого согласия; само-запуск структурно невозможен. "
    "Рабочим (HERMES_INT_ROLE=worker) тулз не выдаётся — структурный "
    "depth-обрыв рекурсии кодом, не обещанием. Мысленно: «строка-предложение "
    "с чужим согласием», не команда.")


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