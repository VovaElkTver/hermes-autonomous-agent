# Реестр намерений форка — v3 (2026-12-11)

**База:** origin/main `556a208a5d7` (VovaElkTver/hermes-autonomous-agent) + коммиты ветки исполнения
(`8a27d95fad4` MoA-дефолты, `407dcc9db57` контент-гейт заметок, `14a19a3db1`+`456d8757ac` A7-wiring).
**Источник:** отчёт исследования `cbdecb6012` (schaefer + omp-делегат, 10.12.2026), §7 (12 пунктов) и §3 (9 новых позиций).
**Метод:** КАЖДЫЙ file:line-пин перепроверен grep'ом по дереву 11.12 (не скопирован из отчёта). Дрейф
`cbdecb6012 → 556a208a5d7` отмечен как «дрейф» с новым пином. Пины, не подтверждённые в текущем дереве,
отмечены «не подтверждено».

---

## 1. Двенадцать пунктов §7 (принятые после реверификации schaefer)

1. **Метод: скоуп grep — всё дерево.** Подтверждается фактически: в v3 все пины ниже INCLUDE корень,
   `controller/`, `tasks_kernel/`, `hermes_state_*.py`, `gateway/`, `plugins/`, `docs/`, `README.md`, `journal/`.
2. **A1 P1 TTSR judged-гейт — код-разрешён 11.12, гейт INERT до включения.** Статус отчёта (🟡, судья-заглушка)
   СНЯТ: коммит `73fb2c30a16` «feat(ttsr): wire real judge client into judged gate (replace INERT stub)».
   Evidence (дерево 11.12): `agent/ttsr_judge_client.py` — 121 строка, существует; `agent/ttsr_judged.py` —
   254 строки, stub-маркеры (`TODO: implement actual judge` / `Judge client not implemented` /
   `No judge client available`) grep=0; INERT логируется ЯВНО один раз на процесс
   (`agent/ttsr_judged.py:21-22`, `:181-186`); диспетч `agent/turn_stop_gates.py:247-287` (:250 бюджет
   `_ttsr_judged_nudges < 1`, :252-253 импорт `TtsrJudgedGate` + `judge_client_from_config`, :260 «None = INERT»).
   Default-off: judge-клиент берётся из конфига, при отсутствии ключа гейт INERT; пример конфига
   `ttsr-config-example.yaml:12` — `enabled: false`. Вывод: ложная уверенность «P1 закрыт» устранена (заглушки
   нет, INERT виден в логах), но гейт по-прежнему НЕ задвинет, пока judge не включён явно.
3. **A7 консолидация+RRF — 🟢 WIRED (гейты default-off), коммиты `14a19a3db1` (3a) + `456d8757ac` (3b), 11.12.**
   `agent/memory_consolidation.py:11` «All operations are soft (marking, not deletion)» ✓; supersession
   `:124` (отчёт :123-127 ✓), decay `:189` (отчёт :188-192 ✓); дефолты `hermes_cli/config_defaults.py:1434`
   (interval_days) / `:1436` (decay_days), enabled False (диапазон отчёта :1429-1437 ✓).
   3a — периодический диспатч: `hermes_events/handlers.py:32` `memory_consolidation(ts)` (гейт
   `memory.consolidation.enabled` default False → return БЕЗ state-файла и БЕЗ DB; interval-gate
   `~/.hermes/events/memory_consolidation.state` = ts последнего успешного прохода; период
   interval_days*86400; db_path = get_hermes_home()/"memory.sqlite" — та же деривация, что CLI),
   регистрация `register_code_owned_handlers` (kind=periodic + period_s, идемпотентна между
   рестартами) — call site `gateway/run_bootstrap.py:397,404`. CLI-диспетч сохранён:
   `hermes_cli/main_agent_cmds.py:275` (диапазон отчёта :275-326 ✓), диспатч :67;
   `hermes_cli/subcommands/memory.py:28` ✓.
   3b — recall_hybrid в реальном пути recall: `agent/recall_hybrid.py:340` `hybrid_recall_rows`
   (гейт `agent.hybrid_recall.enabled` default False, сид `hermes_cli/config_defaults.py:398`;
   3 голоса sqlite/lancedb/graph — docstring `:5-7`, sources `:66`; RRF_K=60 `:23` ✓; отсутствие
   источника в рантайме = logger.warning + fallback на встроенный путь — страховка, не деградация).
   Точка fusion — `_prefetch_worker` L1-провайдера (`plugins/memory/sqlite/__init__.py:525` через
   `_recall_rows:505`, публичный seam `recall_hook:138`); установка core-side
   `agent/memory_manager.py:357` `_wire_recall_hook` (add_provider :327) — plugin НЕ может
   импортировать agent.recall_hybrid (вне published plugin API — boundary lint, новых crossings НОЛЬ).
   Прод-потребитель: MemoryManager prefetch-путь (`run_agent.py:933` → `turn_context.py:1082`);
   живой профиль memory.provider=sqlite → wiring эффективен. Вердикт/evidence — отчёт
   `omp-report-a7-20261211.md`.
4. **A8 planning — цитата исправлена (подтверждение отчёта).** Диспетч встарта: `gateway/run_bootstrap.py:892-895`
   (`should_initialize_planning_bridge` → `initialize_planning_bridge`; отчёт :891-897, дрейф +1). Гейт:
   `gateway/run_planning_integration.py:77` `return bool(config.get("enabled", False))` — точный пин ✓;
   требует ladybug `:30-41` — точный пин ✓. `run.py:2189` из v2 — строка импорта, не диспетч.
5. **C1.1 per-turn ветвление — частично закрыто (подтверждение отчёта).** `hermes_state_rewind.py:1`
   (carrier-aware rewind) ✓, `SessionRewindMixin :92` ✓; `gateway/session_transcript.py:755` `rewind_session` ✓;
   `gateway/slash_commands_session.py` — /undo :712 (отчёт :725, дрейф −13), /retry :517 (отчёт :566, дрейф −49);
   `gateway/session_mutations.py:116` mutation 'rewind' ✓; `hermes_state_branches.py:1` ✓;
   `gateway/slash_commands_fork.py:43-46` /fork ✓ (/join в том же модуле);
   `gateway/slash_commands_branch_thread.py:5,21` /branch --here ✓; `docs/preface-autonomous-agent.md:28` ✓.
   Остаётся ❌ (подтверждено отсутствием): per-message дерево — `branch_summary` grep=0 по всему дереву;
   `/tree` — совпраймера нет (tree-kill/treeless/projects-tree); claim «rewind = комментарии компакции» удалён.
6. **C1.2 durable workflow DAG — частично закрыто (подтверждение отчёта, одна позиция исправлена).**
   `tasks_kernel/__init__.py:36` состояния ✓, `:377` emit ✓, `:401` fanout ✓, `:538` set_wake_check ✓.
   Wiring: `gateway/run_busy.py` — /next :1212, /skip :1228, /qlist :1244, /qhold :1256, /qresume :1264,
   список команд :1112 (отчёт :1217-1266 и имена «/qnext /qskip» — дрейф: текущие имена /next /skip);
   `gateway/task_bridge.py:54` ✓; `scripts/task_emit.py` ✓. **ИСПРАВЛЕНИЕ:** «tools/task_tools.py (10 тулов)» —
   НЕ подтверждено: файл 189 строк, один тул `task_queue` (`:78` def, `:181` name=). Structured yield:
   `tools/delegate_tool.py:909` (schema_valid/schema_errors; диапазон отчёта :905-911 ✓). Causal-DAG:
   `controller/causal.py:234` supersede_impact ✓, `:263` projection ✓. Тесты: `tests/tasks_kernel/` — 8 файлов
   (отчёт «6» — дрейф, выросло). `journal/20261106-task-kernel-v0.md` ✓. Остаётся ❌: checkpoint-per-step
   crash-resume, revive мёртвых детей, именованный worker pool (отсутствием в текущем дереве не подтверждено
   заново —claim отчёта сохранён как есть).
7. **C1.6 intake — частично закрыто (подтверждение отчёта).** `plugins/controller/agent_tools.py`: `ctl_enqueue`
   :158 ✓ (диапазон :158-161 ✓), `ctl_step_add`/check_cmd :324 ✓ (:324-346 ✓), verdict-ledger :234/:310 ✓
   (:234-237/:310-321 ✓), `ctl_todo` :402, «only a human materializes» :422 ✓ (:402-423 ✓).
   `docs/agents/operating.md:53-56` — контракт + флаг controller.enabled ✓; `docs/controller.md` ✓.
   Остаётся ❌: авто-вывод критериев из спеки (claim отчёта сохранён).
8. **C1.8 budgeted evolution — только адаптер (подтверждение отчёта).** `plugins/skill-gate/__init__.py:1-12` ✓;
   «budget»/«max_*» в plugin — grep=0, ПЕРЕПРОВЕРЕНО 11.12: бюджеты в форк-коде отсутствуют. Внешний движок
   wiki-gate — вне репозитория, по клону не верифицируем (блокер отчёта §8 сохранён).
9. **C1.10 speculative compaction — закрыто (opt-in) (подтверждение отчёта, все пины точны).**
   `agent/prepared_compaction.py:56` PREPARE_BAND_RATIO=0.12 ✓, `:526` release_for_agent ✓, `:534` adopt ✓,
   `:554` maybe_prepare ✓. Гейт `compression.prepare_ahead` — `hermes_cli/config_defaults.py:792` (отчёт :791,
   дрейф +1), default off. Hook'и: вызов maybe_prepare — `agent/turn_finalizer.py:817`; adopt —
   `agent/context_compressor_window.py:66`; инициализация — `agent/agent_init.py:1918`.
10. **D1.9 scoped YOLO — закрыто (градуированный стек) (подтверждение отчёта; один пин исправлен).**
    `AUTONOMY_PHASES_SUMMARY.md` ✓ (Phase A/B завершены); `plugins/controller/agent_tools.py:142`
    ctl_autonomy_permission ✓ (:141-142 ✓); `controller/__init__.py:1` ✓; `controller/forecast.py:33`
    compute_approval_forecast ✓; `ctl_forecast` agent_tools.py:371-397, регистр :812 ✓ (:371-399,:812-828 ✓);
    `controller/human_presence.py:69` available ✓; `controller/queue.py:79-80` FORECAST_THRESHOLD=0.5 /
    BOOST_PENALTY=100 ✓ (:76-129 ✓), graph-first deps :14-20 ✓. **ИСПРАВЛЕНИЕ:** цикл-детект —
    `plugins/controller/agent_tools.py:41` `_check_dep_cycle`; в `controller/queue.py` содержимого про cycles
    в текущем дереве НЕТ (пин отчёта queue.py:222-239 не подтверждён). `controller/barrier.py:26`
    COGNITIVE_ACTIONS ✓. Гейт: `gateway/run_inbound.py:55-61` `_ctl_flag_on` + env HERMES_CONTROLLER_ENABLED ✓
    (:57-61 ✓). `agent/terminal_approval_batch.py:1-7` — desktop-consent батчинг, смежен ✓.
    `plugin-catalog/yolo-auto.yaml` — существует, посторонний (community-провайдер) ✓. Тест:
    `test_autonomy_integration.py` — В КОРНЕ репозитория (отчёт ссылался как tests/-файл; дрейф пути).
11. **E1/E2 — процессные, вне кодовой верификации.** Хэши коммитов (2ef366a950/95d36544cc/27e2bca360/cbdecb6012),
    авторство, runtime-состояние ps — не верифицируемо по depth-1 клону (блокер отчёта §8 сохранён).
    `tests/gateway/test_two_process_detection.py` — существует в дереве (E1-гейт).
12. **Новое в v3 — девять позиций §3** — см. раздел 2 ниже (статусы + wiring-гейты).

---

## 2. Девять новых позиций §3 (со статусами и пинами дерева 11.12)

1. **controller autonomy-стек** — подтверждено: `controller/` = 41 файл (отчёт «~40» ✓); 9 тулов ctl_* в
   `plugins/controller/agent_tools.py` (регистры :653-812: ctl_status, ctl_enqueue, ctl_step_done, ctl_block,
   ctl_todo, ctl_followup, ctl_step_add, ctl_decision, ctl_forecast); гейт `controller.enabled` —
   off by default (`gateway/run_inbound.py:55-61`). Статус: код есть, по умолчанию выключен.
2. **tasks_kernel** — подтверждено: `tasks_kernel/__init__.py` (состояния :36, emit :377, fanout :401,
   wake_check :538); wiring `gateway/run_busy.py:1112,1212-1269`, `gateway/task_bridge.py:54`,
   `tools/task_tools.py:78,181` (ОДИН тул task_queue — «10 тулов» отчёта не подтверждено),
   `scripts/task_emit.py`; тесты `tests/tasks_kernel/` — 8 файлов; `journal/20261106-task-kernel-v0.md`.
3. **Conversation fork/join + rewind** — подтверждено: `hermes_state_branches.py:1`, `hermes_state_rewind.py:1,92`,
   `gateway/slash_commands_fork.py:43`, `gateway/slash_commands_branch_thread.py:5,21`,
   `gateway/session_transcript.py:755`, `gateway/session_mutations.py:116`; `README.md:19-20` («fork/join
   conversation branches with work-note merge»; отчёт :16-20 ✓).
4. **prepared_compaction** — подтверждено: `agent/prepared_compaction.py:56,526,534,554`; гейт
   `compression.prepare_ahead` default off (`hermes_cli/config_defaults.py:792`); hook'и
   `agent/turn_finalizer.py:817`, `agent/context_compressor_window.py:66`, `agent/agent_init.py:1918`.
5. **plugins/write-permission** — подтверждено: `plugin.yaml:3` ✓; `_FEATURES = (post_delete_lock,
   auto_lock_on_rm, inject_constraints, audit_log)` — `plugins/write-permission/__init__.py:45-46` ✓ (отчёт
   ссылался на plugin.yaml:45-46 — дрейф пути, содержимое там же в __init__.py); rm -rf → lock:
   `_RM_RECURSIVE_RE` `__init__.py:61` (отчёт :60-61 ✓); audit JSONL `~/.hermes/write-permission/audit.jsonl`
   — докстринг `__init__.py:12,20` (отчёт :47 — дрейф, пин обновлён).
6. **plugins/skill-gate** — подтверждено: адаптер к внешнему wiki-gate (`plugins/skill-gate/__init__.py:1-12`);
   бюджетов в форк-коде нет (grep=0, перепроверено).
7. **hermes_events** — подтверждено: каталог содержит __init__.py, store.py, clock.py, handlers.py,
   manifest.py, processor.py, registry.py (7 файлов ✓); AGENTS.md репо: «Deferred work is an event, not a
   timer: home = hermes_events» ✓.
8. **turn_shadow + message_shadow** — подтверждено: `hermes_cli/config_defaults.py:92` `turn_shadow`
   (enabled False, wrap_up False), `:97-98` `message_shadow` (enabled False, judge_model critic,
   judge_url `http://192.168.9.100:8012/v1/chat/completions` — уже на локальном эндпоинте directives 11.12).
   Ключи в DEFAULT_CONFIG репозитория ПРИСУТСТВУЮТ (off by default); «ключей нет в конфиге» отчёта §5 —
   про конфиг инстанса ps (instance-side, grep=0 по отчёту; из репозитория не верифицируемо).
9. **Методический вывод (слепой патч)** — подтверждается фактически: все переворота статуса v2→v3 находились
   в корневом слое (controller/, tasks_kernel/, hermes_state_*.py, agent/prepared_compaction.py).

---

## F. Дополнительные позиции (решение Вл 11.12; риски отчёта §6.5)

- **controller.enabled** — off by default: `gateway/run_inbound.py:55-61` (`_ctl_flag_on`; top-level bool или
  plugins.entries.controller; env `HERMES_CONTROLLER_ENABLED=1`); документировано `docs/agents/operating.md:54-56`
  («Check both controller.enabled and plugins.disabled before assuming a code bug»).
- **turn_shadow / message_shadow / checkpoints** — в DEFAULT_CONFIG репозитория ключи ЕСТЬ, все off by default:
  `hermes_cli/config_defaults.py:92` (turn_shadow), `:97-98` (message_shadow), `:595-596` (checkpoints,
  enabled False). Конфиг инстанса ps — ключей нет (отчёт §5, grep=0; instance-side факт).
- **MoA-дефолты** — ЛОКАЛЬНЫЕ после пункта 1 брифа 11.12 (коммит `8a27d95fad4`):
  `hermes_cli/moa_config.py` — константы `MOA_LOCAL_PROVIDER/MOA_LOCAL_BASE_URL/MOA_LOCAL_MODEL`
  (`custom` + `http://192.168.9.100:8012/v1` + `glm-5.3-flash-libert`); дефолты reference/aggregator и сид
  `DEFAULT_CONFIG["moa"]` (`hermes_cli/config_defaults.py`) — оба на локальном эндпоинте; внешние провайдеры —
  только явный opt-in; egress-документация в докстринге модуля. Тесты: `tests/hermes_cli/test_moa_config.py`.
- **Статусы пунктов брифа 11.12 (на момент записи реестра):**
  - Пункт 1 (MoA-дефолт .100:8012) — ЗАКРЫТ, коммит `8a27d95fad4`.
  - Пункт 2 (санитайзер заметок советника) — ЗАКРЫТ, коммит `407dcc9db57`
    (`agent/advisor_note_gate.py`, гейты на стороне producer `agent/moa_shadow.py:append_aside_note` и delivery
    `agent/turn_request_assembly.py` aside-путь).
  - Пункт 3 (A7: wiring консолидации + RRF) — ЗАКРЫТ 11.12, коммиты `14a19a3db1` (3a: periodic
    memory_consolidation + code-owned registration) и `456d8757ac` (3b: hybrid RRF recall в путь
    prefetch L1-провайдера); гейты default-off (`memory.consolidation.enabled`,
    `agent.hybrid_recall.enabled`); docs-секция Scheduling `8a7aaec59d`; вердикт — в отчёте
    исполнения `omp-report-a7-20261211.md`.
- **Журнал дрейфа пинов (cbdecb6012 → 556a208a5d7+), сводно:** ttsr_judged.py:168-177 (stub) → удалён
  (73fb2c30a16); slash_commands_session.py /undo :725→:712, /retry :566→:517; run_busy.py /qnext,/qskip
  →/next :1212,/skip :1228; task_tools.py «10 тулов» → 1 тул (:78,:181); prepared_compaction hook →
  turn_finalizer.py:817; cycle-детект queue.py:222-239 → agent_tools.py:41; write-permission audit :47 →
  __init__.py:12,20; _FEATURES plugin.yaml:45-46 → __init__.py:45-46; tests/tasks_kernel 6 → 8 файлов;
  test_autonomy_integration.py tests/ → корень; run_bootstrap :891-897 → :892-895; config_defaults
  prepare_ahead :791 → :792; memory_consolidation :123-127/:188-192 → :124/:189 (в пределах диапазонов).
  Пины, совпавшие точно: run_planning_integration.py:77, :30-41; session_mutations.py:116;
  main_agent_cmds.py:275; subcommands/memory.py:28; recall_hybrid.py:23; prepared_compaction.py:56,526,534,554;
  queue.py:79-80; run_inbound.py:55-61; causal.py:234,263; hermes_state_rewind.py:1,92; session_transcript.py:755;
  agent_tools.py:142,158,234,310,324,371,402,812; delegate_tool.py:905-911 (в диапазоне); README.md:16-20 (в диапазоне).