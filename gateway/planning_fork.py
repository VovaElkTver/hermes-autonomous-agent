"""Headless planning forks (v0.10): heavy-core conveyor riding a non-switching /fork child.

Owner-approved 14.11 («го» на headless-форк): admission detaches the work to a
fork CHILD session (branch row created, console NOT switched), the child turn
runs the heavy planning model with full toolsets in background, and the result
lands twice: pushed to the chat (visibility) and appended to the PARENT session
as a work-note (context join — no cron-style "not my message" disowning).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import uuid
from datetime import datetime
from typing import Any, Optional

logger = logging.getLogger("gateway.planning_fork")


def _planning_fork_cfg(user_config: dict) -> dict:
    cfg = user_config.get("planning") if isinstance(user_config, dict) else None
    cfg = cfg if isinstance(cfg, dict) else {}
    return {
        "base_url": str(cfg.get("fork_base_url") or "").strip() or None,
        "model": str(cfg.get("fork_model") or "").strip() or None,
        "api_key_env": str(cfg.get("fork_api_key_env") or "").strip() or None,
        "max_tokens": int(cfg.get("fork_max_tokens") or 0) or None,
        # Reasoning-effort override for the fork child ONLY (low/medium/high/none).
        # Without it the child inherits the session reasoning level, and a thinking
        # model pays full reasoning tokens on every stage call of the 5-pass plan.
        "fork_reasoning": str(cfg.get("fork_reasoning") or "").strip() or None,
    }


def _work_note_content(name: str, note: str, *, advisory: bool = False) -> str:
    """Work-note text for the parent-transcript join.

    With ``planning.advisory_note`` on, the plan arrives as an ADVISORY question —
    the parent LLM weighs whether to adopt it (В. 27.12: «если бы мы начали задачу
    с такого плана — прислушались бы? И пусть LLM решает»). Default keeps the
    verbatim work-note byte-identical.
    """
    if advisory:
        return (f"[advisory from branch {name}] Если бы мы начали задачу с такого плана — "
                f"прислушались бы? Принимай только по обоснованию:\n{note}")[:4800]
    return f"[work-note from branch {name}] {note}"[:4800]


def _branch_console_label(branch_id: str, title: str) -> str:
    """The ``⎇ <name>:`` prefix a planning-fork artifact carries.

    The name is the branch's friendly title (``plan-XXXX``), never a bare hex id
    (Вл 30.10: hex console names are a mockery). ``branch_display_name`` reads the
    title from ``meta_json``; passing it there yields the friendly name and falls
    back to the hex id only when the title is empty.
    """
    from gateway.branch_prefix import branch_display_name, format_branch_prefix

    row = {"branch_id": branch_id, "meta_json": json.dumps({"title": title})}
    return format_branch_prefix(branch_display_name(row))


class GatewayPlanningForkMixin:  # composed into GatewayRunner (session plumbing host)
    """Mixed into GatewayRunner; needs the same session plumbing as the fork mixin."""

    async def spawn_planning_fork(self, prompt: str, source: Any) -> Optional[str]:
        """Create a headless fork child of ``source``'s session, run ``prompt`` on it in
        background with the heavy planning model, deliver the result to the chat and
        append a durable work-note into the parent transcript. Returns branch_id."""
        from agent.i18n import t

        parent_entry = await self.async_session_store.get_or_create_session(source)
        parent_session_id = parent_entry.session_id
        last_uid = await self._session_db.get_last_message_uid(parent_session_id)
        title = f"plan-{datetime.now().strftime('%H%M%S')}"
        new_session_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        branch_id = await self._session_db.new_branch_id()

        try:
            parent = await self._session_db.get_session(parent_session_id)
            await self._session_db.create_session(
                session_id=new_session_id,
                source=source.platform.value if source.platform else "gateway",
                model=None,
                model_config={"_forked_from": parent_session_id},
                parent_session_id=parent_session_id,
                user_id=source.user_id, session_key=parent_entry.session_key,
                chat_id=source.chat_id, chat_type=source.chat_type,
                thread_id=source.thread_id,
                origin_json=None,
                display_name=parent_entry.display_name,
                system_prompt=(parent or {}).get("system_prompt") or None)
            await self._session_db.create_branch_row(
                branch_id, parent_session_id, new_session_id, last_uid, title=title)
        except Exception as e:
            logger.error("planning fork create failed: %s", e)
            return None
        self._journal_fork(parent_session_id, {"event": "planning.fork.created",
                                               "branch_id": branch_id,
                                               "child": new_session_id})

        # register for shutdown-drain awareness: a restart while a conveyor runs is
        # irresponsible with a heavy child mid-turn (owner rule 14.11)
        fork_record = {"branch_id": branch_id, "child_session_id": new_session_id,
                       "started_at": datetime.now().timestamp()}
        reg = getattr(self, "_planning_forks", None)
        if reg is None:
            reg = self._planning_forks = set()
        reg.add(id(fork_record))
        result = await self._run_planning_fork_child(new_session_id, source, prompt)
        reg.discard(id(fork_record))

        # chat visibility (same channel the interim ack promised)
        if result.get("response"):
            adapter = self._delivery_adapter_for(source)
            metadata = {}
            with contextlib.suppress(Exception):
                metadata = {"thread_id": source.thread_id} if source.thread_id else {}
            if adapter:
                header = t("gateway.background.complete_header", preview=prompt[:60])
                # Вл 15.11: the child's data must arrive signed by the CHILD branch
                # (friendly title — never "main", never a hex id), so a join is a
                # distinct, attributable contribution instead of a re-sent main line.
                # Prepending our own label makes the generic wrapper's _ALREADY_PREFIXED
                # guard skip its parent-of-chat "⎇ main:" mislabel.
                child_label = _branch_console_label(branch_id, title)
                with contextlib.suppress(Exception):
                    await adapter.send(chat_id=source.chat_id,
                                       content=child_label + header + result["response"],
                                       metadata=metadata)
        # durable context join into the PARENT transcript (work-note semantics, no LLM)
        note = result.get("response") or result.get("error") or "(пустой ответ ядра)"
        name = title or branch_id  # friendly console name; hex id only as a fallback
        advisory = False
        with contextlib.suppress(Exception):
            from gateway.run import _load_gateway_config
            advisory = bool(_planning_fork_cfg(_load_gateway_config()).get("advisory_note"))
        with contextlib.suppress(Exception):
            await self._session_db.append_messages_batch(parent_session_id, [
                dict(role="user",
                     content=_work_note_content(name, note, advisory=advisory))])
        with contextlib.suppress(Exception):
            await self._session_db.set_branch_status(branch_id, "joined", join_strategy="note")
        # Terminality: release the joined branch's session state (fork-guardrails
        # leases). The child shares the parent's routing key (see create_session
        # above), so the store's terminal-branch route heal re-points the key to
        # the parent on next use — no posts land on the terminal child.
        with contextlib.suppress(Exception):
            from tools.session_fork_tool import finalize_branch_terminal

            finalize_branch_terminal(
                None, {"branch_id": branch_id, "child_session_id": new_session_id},
                reason="join:note", session_key=parent_entry.session_key)
        self._journal_fork(parent_session_id, {
            "event": "planning.fork.joined", "branch_id": branch_id,
            "ok": bool(result.get("response")), "error": result.get("error", "")[:200]})
        # Reaction duty (Вл 01.12: «если б я не спросил, ты бы до утра не
        # реагировал»). A work-note alone only joins the transcript — an idle
        # parent carries it until the next inbound ping, so the completion
        # itself must start the parent's reaction turn. Deliver through the
        # standard internal-wake admission (same session-FIFO rules as
        # kanban/watch wakes: queues behind a live turn, never interrupts it).
        # Transient refusals retry with backoff; permanent refusals degrade to
        # the old join-only behavior — the note stands, the miss is logged.
        await self._wake_parent_join_reaction(source, name)
        return branch_id

    async def _wake_parent_join_reaction(self, source: Any, name: str) -> None:
        """Wake the parent session after a planning-fork work-note join.

        Fail-open by contract: the join already happened durably; losing the
        wake loses only the immediate reaction, never the data."""
        from gateway.wake import WakeNotAccepted, deliver_wake

        adapter = self._delivery_adapter_for(source)
        if adapter is None:
            logger.warning("planning-fork join wake: no adapter for chat %s",
                           getattr(source, "chat_id", "?"))
            return
        text = (f"[branch-joined {name}] the work-note from this branch just joined your "
                "transcript — resolve its age (reltime), act on what it opens; the join, "
                "not a user ping, is your cue to react.")
        for attempt, delay in ((1, 0.0), (2, 5.0), (3, 15.0)):
            try:
                await deliver_wake(adapter, text=text, source=source)
                return
            except WakeNotAccepted as e:
                if e.permanent:
                    logger.warning("planning-fork join wake dropped (permanent, reason=%s): %s",
                                   e.reason, e)
                    return
                logger.info("planning-fork join wake refused (reason=%s), attempt %d", e.reason, attempt)
            except Exception:
                logger.exception("planning-fork join wake failed for branch %s", name)
                return
            if delay:
                await asyncio.sleep(delay)

    async def _run_planning_fork_child(self, session_id: str, source: Any, prompt: str) -> dict:
        """One full agent turn on the fork child: heavy model, full toolsets."""
        from agent.secret_scope import get_secret_str
        from gateway.run import _checkpoint_agent_kwargs, _current_max_iterations, \
            _load_gateway_config, _platform_config_key
        from run_agent import AIAgent

        user_config = _load_gateway_config()
        fcfg = _planning_fork_cfg(user_config)
        try:
            model, runtime_kwargs = self._resolve_session_agent_runtime(
                source=source, user_config=user_config)
        except Exception:
            model, runtime_kwargs = None, {}
        platform_key = _platform_config_key(source.platform)
        enabled_toolsets, disabled_toolsets = self._resolve_turn_toolsets(user_config, source, platform_key)
        max_iterations = _current_max_iterations()

        fork_model = fcfg["model"] or model
        api_key = (get_secret_str(fcfg["api_key_env"], "") if fcfg["api_key_env"] else "") \
            or get_secret_str("OPENAI_API_KEY", "") or "local"
        runtime_overrides = {}
        if fcfg["base_url"]:
            runtime_overrides = {"base_url": fcfg["base_url"], "api_key": api_key,
                                 "api_mode": "chat"}
        reasoning_config = self._resolve_session_reasoning_config(source=source, model=model)
        if fcfg["fork_reasoning"]:
            from hermes_constants import parse_reasoning_effort
            _fc = parse_reasoning_effort(fcfg["fork_reasoning"])
            if _fc is not None:
                reasoning_config = _fc

        def run_sync():
            from agent.planning_coordinator import PLANNING_PURPOSE
            from gateway.session_context import declare_stateless_channel
            declare_stateless_channel()
            token = PLANNING_PURPOSE.set("planning")  # child must not re-enter admission
            try:
                agent = AIAgent(
                    model=fork_model,
                    **{k: v for k, v in runtime_kwargs.items() if k not in runtime_overrides},
                    **runtime_overrides,
                    **_checkpoint_agent_kwargs(user_config),
                    max_iterations=max_iterations,
                    quiet_mode=True, verbose_logging=False,
                    enabled_toolsets=enabled_toolsets, disabled_toolsets=disabled_toolsets,
                    reasoning_config=reasoning_config,
                    service_tier=self._service_tier,
                    session_id=session_id,
                    platform=platform_key,
                    **{k: getattr(source, k) for k in (
                        "user_id", "user_id_alt", "user_name", "chat_id", "chat_name",
                        "chat_type", "thread_id")},
                    session_db=getattr(self._session_db, "_db", self._session_db),
                    fallback_model=self._refresh_fallback_model(),
                )
                try:
                    out = agent.run_conversation(user_message=prompt, task_id=session_id)
                    return {"response": (out or {}).get("final_response", ""),
                            "error": (out or {}).get("error", "")}
                finally:
                    self._cleanup_agent_resources(agent)
            finally:
                PLANNING_PURPOSE.reset(token)

        try:
            return await self._run_in_executor_with_context(run_sync)
        except Exception as exc:
            logger.exception("planning fork child %s failed", session_id)
            return {"response": "", "error": f"{type(exc).__name__}: {exc}"}

    async def _db_call(self, method: str, *args, **kwargs):
        """Invoke ``method`` on ``self._session_db`` in either world.

        A sync ``SessionDB`` returns its value directly; the live ``AsyncSessionDB``
        wrapper offloads every callable through ``asyncio.to_thread`` and yields a
        coroutine. Normalize both into one awaited value so no call site leaks an
        un-awaited coroutine (which silently degrades to skipped rows)."""
        res = getattr(self._session_db, method)(*args, **kwargs)
        if asyncio.iscoroutine(res):
            res = await res
        return res

    async def sweep_orphaned_planning_forks(self) -> int:
        """Boot-sweep: planning forks left 'active' by a previous process death.

        The child transcript holds real work; summarize its tail deterministically
        (no LLM) and deliver the work-note to the parent as an interrupted-restart
        report. Idempotent: only rows still 'active' are touched; join marks them.
        Returns the count of swept branches. Every DB call goes through ``_db_call``
        so the sweep works identically on a sync ``SessionDB`` (tests) and the live
        ``AsyncSessionDB`` wrapper (gateway boot)."""
        import contextlib as _ctxlib

        from gateway.branch_prefix import branch_display_name

        try:
            rows_raw = await self._db_call(
                "_read_all", "SELECT * FROM session_branches WHERE status = 'active'")
            rows = [dict(r) for r in (rows_raw or [])]
        except Exception:
            logger.exception("planning fork boot-sweep: branch listing failed")
            return 0
        swept = 0
        for row in rows:
            child_id = row.get("child_session_id", "")
            # planning fork children carry our marker in model_config["_forked_from"]
            with _ctxlib.suppress(Exception):
                meta = await self._db_call("get_session", child_id)
                raw_cfg = (meta or {}).get("model_config")
                cfg = json.loads(raw_cfg) if isinstance(raw_cfg, str) else (
                    raw_cfg if isinstance(raw_cfg, dict) else {})
                if not isinstance(cfg, dict) or not cfg.get("_forked_from"):
                    continue  # not ours: manual /fork or /branch child
            parent_id = row.get("parent_session_id")
            summary_tail = await self._summarize_branch(child_id)  # type: ignore[attr-defined]
            note = f"[план оборван рестартом гейтвея — ветка {branch_display_name(row)}: {summary_tail}]"[:4800]
            with _ctxlib.suppress(Exception):
                await self._db_call("append_messages_batch", parent_id,
                                     [dict(role="user", content=note)])
            swept += 1
            with _ctxlib.suppress(Exception):
                await self._db_call("set_branch_status", row["branch_id"], "joined",
                                    join_strategy="note")
                # Terminality: release the swept branch's session state (leases).
                from tools.session_fork_tool import finalize_branch_terminal
                finalize_branch_terminal(
                    None, {"branch_id": row["branch_id"], "child_session_id": child_id},
                    reason="join:note")
                self._journal_fork(row.get("parent_session_id", ""),
                                   {"event": "planning.fork.joined",
                                    "branch_id": row["branch_id"],
                                    "join_strategy": "boot_sweep"})
        if swept:
            self._journal_fork("", {"event": "planning.fork.boot_sweep", "swept": swept})
        return swept

    def planning_fork_count(self) -> int:
        """Live headless planning conveyors; wired into _active_work_count for drains."""
        return len(getattr(self, "_planning_forks", ()) or ())

    def _journal_fork(self, _session_id: str, event: dict) -> None:
        """Mirror fork lifecycle into the planning events ledger (observer parity)."""
        with contextlib.suppress(Exception):
            runs_dir = os.path.join(os.path.expanduser("~"), ".hermes", "planning-runs")
            os.makedirs(runs_dir, exist_ok=True)
            with open(os.path.join(runs_dir, "events.jsonl"), "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": datetime.now().timestamp(),
                                     **event}, ensure_ascii=False) + "\n")
