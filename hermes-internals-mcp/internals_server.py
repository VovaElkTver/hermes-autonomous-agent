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
from typing import Annotated

from pydantic import Field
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

TOOL_CONTRACT_VERSION = "2026-12-17.1"


def _v(payload: dict) -> dict:
    payload["v"] = TOOL_CONTRACT_VERSION
    return payload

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
        "Поля строки, которые заполняет модель: title, body, chat_id (plan_create); "
        "event_id (queue_emit). Читает модель state/wait_event через queue_list. "
        "Машина состояний tk_task: ready->running->wait_human->done; "
        "подписка на событие = колонка wait_event у строки state=wait_human "
        "(queue_emit будит именно эту связку). Дифференц-таблица намерение->тулз: "
        "ждать внешнего факта -> queue_emit; ждать времени -> schedule_intent; "
        "многошаговая задача -> plan_create; запомнить факт -> memory_store_intent; "
        "отдельный agent-run -> run_agent. Ошибки: нет подписчиков / неизвестный "
        "event_id = {fired:0, resumed:0} — это не ошибка, а «никто не ждал»; "
        "отказ гейта/исключение = {status:error, error_type}. Post-DRAFT flow: "
        "run_agent создаёт DRAFT и НЕ исполняет; согласие/отказ приходит строкой "
        "контроллера и словом человека, тулзом не опрашивается. Примеры: верно — "
        "queue_emit('disk-full') после парковки строки на этом событии; неверно — "
        "queue_emit вместо «напомни через час» (это schedule_intent) и plan_create "
        "вместо «напомни завтра». v=2026-12-17.1."),
    "internals://schedule-contract": (
        "Поля, которые заполняет модель: when_iso (ISO-8601, сервер кладёт в "
        "due_at строки), text (что будит), goal. Остальное дописывает сервер: "
        "kind=reminder, max_repeats=1, recipient=agent, provenance; "
        "period_s/rrule/steps_json модель не заполняет. "
        "Ошибки: неверный when_iso = {status:error, error_type}; дубль намерения — "
        "новая строка с уникальным followup_id (дедупа нет намеренно: два обещания "
        "— две строки). Примеры: верно when_iso='2027-01-01T09:00', text='wake-probe'; "
        "неверно — заполнять period_s или max_repeats > 1. v=2026-12-17.1."),
    "internals://memory-intents": (
        "Поля факт-строки L1: id, text, kind, entities, valid_at, invalid_at, "
        "source_profile (embedding ставит провайдер). Recall = вектор (пороги "
        "min_score латиница / min_score_ru кириллица) + FTS(ascii) + LIKE-фолбэк "
        "для не-ascii. Ошибки: пустые hits = нет совпадений, не ошибка; отказ "
        "гейта = {status:error, error_type}. Bi-temporal: удаление нет, "
        "invalidate ставит invalid_at. Слои выше L1 модели не видны. "
        "v=2026-12-17.1."),
}

_QUEUE_LIST_DOC = (
    "Read-only view of queue rows: intent and status without body "
    "({title, state, updated_at}). Effect: SELECT only, no side effects. "
    "Call when: need to know what is currently parked/running in the queue. "
    "Do not call when: need memory (memory_recall), need your own promises "
    "(followups are not the queue), or need to create rows (plan_create). "
    "Output {tasks: [...]}; fields and errors in internals://queue-contract."
)
_QUEUE_EMIT_DOC = (
    "Event row: fire(event_id) wakes tk_task rows state=wait_human with "
    "wait_event=event_id -> state=ready + deterministic delivery. Side effect: "
    "resumes rows and sends messages; irreversible for the woken row. Call "
    "when: an external fact has arrived matching a named event_id a parked "
    "row waits on. Do not call when: waiting for time (schedule_intent) or "
    "creating work (plan_create); when in doubt between event, wake and plan "
    "first read_resource internals://queue-contract. fired=0 means no "
    "subscribers now, not an error. Output {fired, resumed}; error branches "
    "in the resource."
)
_SCHEDULE_INTENT_DOC = (
    "Wake row: {when_iso, text, goal} -> ctl_followup row (server appends "
    "kind=reminder, max_repeats=1, recipient=agent); gateway ticker wakes by "
    "due_at, delivery via listeners. Side effect: creates a scheduler row "
    "(reversible until followups.cancel). Call when: promises/intents about "
    "the future and any 'in N'. Do not call when: waiting for an external "
    "fact (queue_emit) or multi-step work (plan_create); when in doubt first "
    "read_resource internals://schedule-contract. Output {id, v}; error "
    "branches in the resource."
)
_MEMORY_RECALL_DOC = (
    "Recall of fact rows: (query, top_k) -> ranked facts (vector thresholds "
    "min_score/min_score_ru + FTS + LIKE fallback). Effect: read-only. Call "
    "when: questions about memory/decisions/history. Do not call when: disk/"
    "shell state, queue status (queue_list), or scheduler rows. Output "
    "{results/hits: [...]}; thresholds and errors in internals://memory-intents."
)
_MEMORY_STORE_DOC = (
    "Write a fact row (text, kind) through provider gates. Side effect: "
    "creates an L1 row (nothing is deleted; invalidate sets invalid_at). "
    "Call when: a durable fact worth keeping across sessions. Do not call "
    "when: task state (queue_list/plan_create) or timed intent "
    "(schedule_intent). Output {id, v}; gates in internals://memory-intents."
)

# A/B of description modes (review 17.12): hybrid = selection+safety in
# description; short = one-liner + resource pointer. HERMES_INT_DESC_MODE.
_DESC_MODE = os.getenv("HERMES_INT_DESC_MODE", "hybrid")
_SHORT_DOCS = {
    "_QUEUE_LIST_DOC": (
        "Read-only: queue rows ({title, state, updated_at}). Call when queue "
        "state is needed; otherwise don't. Fields: internals://queue-contract."),
    "_QUEUE_EMIT_DOC": (
        "Event row: fire(event_id) wakes parked rows with wait_event=event_id. "
        "Call when an external fact arrived; time->schedule_intent, work->"
        "plan_create. fired=0 is not an error; details: queue-contract."),
    "_SCHEDULE_INTENT_DOC": (
        "Wake row {when_iso, text, goal} -> ctl_followup. Call for future "
        "promises; fact->queue_emit, work->plan_create. Details: "
        "schedule-contract."),
    "_MEMORY_RECALL_DOC": (
        "Recall of fact rows (query, top_k), read-only. Call for memory "
        "questions; thresholds: memory-intents."),
    "_MEMORY_STORE_DOC": (
        "Write a fact row (text, kind) via gates. Call for durable facts; "
        "gates: memory-intents."),
    "_PLAN_CREATE_DOC": (
        "Plan rows (title, body, chat_id) -> tk_task ready. Call for "
        "multi-step work; 'remind'->schedule_intent. Details: queue-contract."),
    "_RUN_AGENT_DOC": (
        "Proposal row into controller (DRAFT, not executed). Call when a "
        "separate run is needed; worker: DepthCutoff. Details: queue-contract."),
}


def _pick(name: str, fallback: str) -> str:
    if _DESC_MODE == "short" and name in _SHORT_DOCS:
        return _SHORT_DOCS[name]
    return fallback


def _not_wired(tool: str, contract: str) -> str:
    return json.dumps({"status": "not_wired", "tool": tool,
                       "contract": contract,
                       "hint": "skeleton phase; exposition per док-07 §8.3"},
                      ensure_ascii=False)


if _MCP_V1:
    mcp = _Server(SERVER_NAME, instructions=INSTRUCTIONS, host=HOST, port=PORT)
else:
    mcp = _Server(SERVER_NAME, instructions=INSTRUCTIONS)


@mcp.tool(description=_pick("_QUEUE_LIST_DOC", _QUEUE_LIST_DOC))
async def queue_list(
        limit: Annotated[int, Field(ge=1, le=100)] = 20) -> str:
    """Live agent-queue tasks (intent-level view)."""
    import internals_core
    try:
        rows = internals_core.list_queue(limit)
        return json.dumps(_v({"status": "ok", "tasks": rows}), ensure_ascii=False)
    except Exception as e:
        logger.exception("queue_list failed")
        return json.dumps(_v({"status": "error", "tool": "queue_list",
                           "contract": _RES_CONTRACTS["internals://queue-contract"],
                           "message": str(e), "error_type": type(e).__name__}), ensure_ascii=False)


@mcp.tool(description=_pick("_QUEUE_EMIT_DOC", _QUEUE_EMIT_DOC))
async def queue_emit(
        event_id: Annotated[str, Field(min_length=1, max_length=64,
                                 pattern=r"^[A-Za-z0-9_.:-]+$")] ) -> str:
    """Fire a queue wake event."""
    import internals_core
    try:
        resumed = internals_core.emit_event(event_id)
        return json.dumps(_v({"status": "ok", "fired": True, "resumed": resumed}), ensure_ascii=False)
    except Exception as e:
        logger.exception("queue_emit failed")
        return json.dumps(_v({"status": "error", "tool": "queue_emit",
                           "contract": _RES_CONTRACTS["internals://queue-contract"],
                           "message": str(e), "error_type": type(e).__name__}), ensure_ascii=False)


@mcp.tool(description=_pick("_SCHEDULE_INTENT_DOC", _SCHEDULE_INTENT_DOC))
async def schedule_intent(
        when_iso: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:\d{2})?$")],
        wake: Annotated[str, Field(min_length=1, max_length=4000)],
        goal: Annotated[str, Field(min_length=1, max_length=4000)]) -> str:
    """Accept a future-intent into the scheduler."""
    import internals_core
    try:
        row = internals_core.schedule_intent(when_iso, wake, goal)
        return json.dumps(_v({"status": "ok", "row": row}), ensure_ascii=False)
    except Exception as e:
        logger.exception("schedule_intent failed")
        return json.dumps(_v({"status": "error", "tool": "schedule_intent",
                           "contract": _RES_CONTRACTS["internals://schedule-contract"],
                           "message": str(e), "error_type": type(e).__name__}), ensure_ascii=False)


@mcp.tool(description=_pick("_MEMORY_RECALL_DOC", _MEMORY_RECALL_DOC))
async def memory_recall(
        query: Annotated[str, Field(min_length=1)],
        top_k: Annotated[int, Field(ge=1, le=10)] = 5) -> str:
    """Intent-level memory recall over live sources."""
    import internals_core
    try:
        hits = internals_core.recall(query, top_k)
        return json.dumps(_v({"status": "ok", "hits": hits}), ensure_ascii=False)
    except Exception as e:
        logger.exception("memory_recall failed")
        return json.dumps(_v({"status": "error", "tool": "memory_recall",
                           "contract": _RES_CONTRACTS["internals://memory-intents"],
                           "message": str(e), "error_type": type(e).__name__}), ensure_ascii=False)


@mcp.tool(description=_pick("_MEMORY_STORE_DOC", _MEMORY_STORE_DOC))
async def memory_store_intent(
        text: Annotated[str, Field(min_length=1, max_length=4000)],
        kind: Annotated[str, Field(min_length=1, max_length=32)] = "fact") -> str:
    """Write an intent into L1 memory (server-side gates)."""
    import internals_core
    try:
        fid = internals_core.store_intent(text, kind)
        return json.dumps(_v({"status": "ok", "id": fid}), ensure_ascii=False)
    except Exception as e:
        logger.exception("memory_store_intent failed")
        return json.dumps(_v({"status": "error", "tool": "memory_store_intent",
                           "contract": _RES_CONTRACTS["internals://memory-intents"],
                           "message": str(e), "error_type": type(e).__name__}), ensure_ascii=False)


_PLAN_CREATE_DOC = (
    "Plan rows: (title, body, chat_id) -> ordered tk_task rows state=ready; "
    "claim/pump/transitions are runtime. Side effect: creates queue rows. "
    "Call when: multi-step ordered work. Do not call when: 'remind in an "
    "hour' (schedule_intent) or waiting for a fact (queue_emit); when in "
    "doubt first read_resource internals://queue-contract. Output {ids, v}."
)
@mcp.tool(description=_pick("_PLAN_CREATE_DOC", _PLAN_CREATE_DOC))
async def plan_create(
        title: Annotated[str, Field(min_length=1, max_length=500)],
        body: Annotated[str, Field(max_length=8000)],
        chat_id: Annotated[str, Field(min_length=1, max_length=128)]) -> str:
    """Create a queue task from a plan intent."""
    import internals_core
    try:
        ids = internals_core.plan_create(title, body, chat_id)
        return json.dumps(_v({"status": "ok", "ids": ids}), ensure_ascii=False)
    except Exception as e:
        logger.exception("plan_create failed")
        return json.dumps(_v({"status": "error", "tool": "plan_create",
                           "contract": _RES_CONTRACTS["internals://queue-contract"],
                           "message": str(e), "error_type": type(e).__name__}), ensure_ascii=False)


_RUN_AGENT_DOC = (
    "Proposal row into the controller (ctl_enqueue): invariant — creates a "
    "DRAFT, does not execute. Side effect: controller draft row until human "
    "agreement. Call when: a separate agent run with validation_cmd is "
    "needed. Do not call when: queue work (plan_create); in worker role "
    "(HERMES_INT_ROLE=worker) structural DepthCutoff in code. Output {row, v}; "
    "post-DRAFT flow in internals://queue-contract."
)
@mcp.tool(description=_pick("_RUN_AGENT_DOC", _RUN_AGENT_DOC))
async def run_agent(
        goal: Annotated[str, Field(min_length=1, max_length=8000)],
        workdir: Annotated[str, Field(min_length=1, max_length=512)],
        validation_cmd: Annotated[str, Field(min_length=1, max_length=2000)],
        owner: Annotated[str, Field(min_length=1, max_length=64)] = "agent") -> str:
    """Propose an agent-run into the controller (draft, human-agreed)."""
    import os
    if os.getenv("HERMES_INT_ROLE") == "worker":
        return json.dumps(_v({"status": "error", "tool": "run_agent",
                           "message": "depth cutoff: workers do not get run_agent",
                           "error_type": "DepthCutoff"}), ensure_ascii=False)
    import internals_core
    try:
        row = internals_core.run_agent(goal, workdir, validation_cmd, owner)
        return json.dumps(_v({"status": "ok", "row": row}), ensure_ascii=False)
    except Exception as e:
        logger.exception("run_agent failed")
        return json.dumps(_v({"status": "error", "tool": "run_agent",
                           "contract": _RES_CONTRACTS["internals://queue-contract"],
                           "message": str(e), "error_type": type(e).__name__}), ensure_ascii=False)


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