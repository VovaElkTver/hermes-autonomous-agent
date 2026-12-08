# CHANGELOG-fleet

Хроника правок ветки хранения форка (ТЗ «агент-хранитель форка Hermes», 28.11).
Формат записи: пункт ТЗ (Д*) → коммит/ветка → положительная проверка (вывод теста) → статус выкатки на ноды (rtx5090 → Win → zoo).
Откат каждой правки: один `git revert` или `hermes update` на предыдущий тег — способ указан в записи.

## Реестр инцидентов

| ID | Дефект | Статус |
|---|---|---|
| Д1 | Самоубийство хода при `hermes update` из активного хода (28.11, Win) | 🔴 spike-тесты, реализация в работе |
| Д2 | Зомби-гейт 9¼ ч без обработки Matrix (28.11); примитивы свежести есть, потребителя внутри форка нет | 🔴 spike-тесты, реализация в работе |
| Д3 | Потери трнов «Your request was not processed» (12 случаев на снимке GEPA 28.11) | ⏳ очередь (P0, следующая итерация) |
| Д1b | Win 28.11 13:31: updater SIGKILL'нул гейтвей в окне drain (гейтвей объявил 1800s defer, ACK нёс ~30s config drain) → пользовательский turn ампутирован → sticky `unknown_execution` паузы, отбивающие каждое сообщение | P0 | **реализовано 28.11**: (а) pause-ACK несёт эффективный deferral-budget (max(config, _restart_after_turn_timeout) + active_work); (б) durable receipt активных leases в момент паузы → boot settle как `update_interrupted` (никогда не re-run, consume-once, TTL 3600s); (в) person-unknown при второй встрече оседает terminal (one-shot) | `tests/gateway/test_fleet_maint_d1b_*` 8 passed |
| Д4 | Дубли `platform_message_id` (11 случаев, gap 0 с) — дедуп в памяти адаптера, не переживает рестарт | 🔴 spike-тесты, реализация в работе |
| Д5 | След временного патча `runtime_ownership.py` на rtx5090 — в живом дереве `main@38130e4660d` **не найден** (28.11 read-back); проверить эквивалентность upstream-версии | ⏳ P1 |
| Д6 | E2EE на Windows: python-olm недостижим (manylinux-only). Режим `optional`, предупреждение при старте — штатное | ⚪ наблюдение, кода не требует |
| Д7 | Взаимная заводка ботов служебными формами (28.11, #hermes-win; **ТЗ v2 — P0**): m.text-формы приёма/очереди, 20+ форм/мин read-back из комнаты | 🔴 spike-тесты, реализация в работе |

## 28.11 — spike: контракты Д1/Д2/Д4 заморожены тестами (elk/fleet-maint)

- Ветка: `elk/fleet-maint` от `origin/fleet/upstream-sync@bd5eea7fc96`.
- Правка: только `tests/gateway/test_fleet_maint_d{1,2,4}_*.py` + этот файл + `docs/fleet-maint-recon.md`. Продуктовый код не тронут.
- Проверка: `pytest` — зелёные пины существующих примитивов (маркер `_HERMES_GATEWAY`, atomic heartbeat, in-memory dedup) + строгие `xfail` на отсутствующих механизмах; xfail обязан погаснуть при реализации (strict=True не даст забыть).
- Откат: `git revert` этого коммита (тесты не влияют на рантайм).
- Выкатка: не требуется до появления продуктовой правки.

## 28.11 — spike Д7 (ТЗ v2): контракт подавления form-storm (elk/fleet-maint)

- Правка: `tests/gateway/test_fleet_maint_d7_service_form_storm.py` + обновление реестра (Д7 из кандидатов → P0).
- Разведка: приёмная конвенция есть — чужой `m.notice` отбрасывается (default `process_notices=false`); шторм живёт на **отправке**: все служебные формы идут `m.text` (read-back комнаты: 20+ форм за 70 с, оба бота).
- Проверка: `pytest -q` — `4 passed, 7 xfailed` (зелёный пин конвенции notice-drop; строгие xfail: notice-отправка форм, фильтр «не адресовано — не в очередь» в `admit_message`, штатный silence-marker для bot-vs-bot).
- Откат: `git revert` коммита. Выкатка: как выше.

## 28.11 — P0 итерация 1: Д1 hand-off + Д2 stale-transport guard (elk/fleet-maint)

- **Д1**: `hermes_cli/update_cmd.py::gateway_turn_handoff_argv` (решение по маркеру
  `_HERMES_GATEWAY`) + вызов из `main.cmd_update` до hangup-защиты/лока; детей —
  detached setsid/`windows_detach_popen_kwargs`, `--gateway` режим (prompt → default по
  таймауту), лог `$HERMES_HOME/update-gateway-handoff.log`. xfails Д1 погашены.
- **Д2**: `gateway/run_watchers.py::GatewaySessionWatchersMixin._stale_transport_guard` —
  внутренняя (не крон!) реакция на живой-луп/мёртвый-транспорт: возраст `_last_sync_ts`
  подключённого matrix-адаптера > 600 с два тика подряд → critical diag +
  `request_restart(via_service=True)` (drain-aware, durably admitted очереди живут в
  state-store). Регистрация в `_POST_RECONNECT_WATCHERS`. Оптовут `stale_transport_watchdog=false`.
  Поведенческие тесты (зомби-инъекция + негатив) вместо xfail.
- Проверка: fleet-maint suite `9 passed, 4 xfailed` (остались Д4/Д7 — следующая итерация);
  consumers `test_cmd_update.py`, `test_old_updater_main_shims.py`, `test_local_runtime_updates.py`
  — `6 passed, 3 skipped`; imports чисто.
- Известно: `test_cmd_update_docker.py::...guidance...` падает и на чистой базе bd5eea7f
  в комбинации main-venv × worktree (ретаргет владеющей установки) — не регрессия
  (базовая проверка на detached worktree).
- Откат: `git revert` этого коммита. Выкатка: после мержа — ноды `hermes update`'ом.
## 29.11 — волна-1 приёмки флота: Д3 автоповтор + Д4 оконный дедуп (elk/fleet-receipt-wave1)

- **Д3**: `gateway/turn_autoretry.py::AutoretryLedger` — ровно 1 машинный `/retry` на
  упавший retryable-ход человека, бэкофф 30 с, бюджет 1/60 с на сессию, 429-класс
  (`rate_limit`, `upstream_rate_limit`) повторять запрещено; вторая смерть = штатная
  форма «send it again» (третьей попытки нет). Хук `run_turn_persistence.
  _hmwa_schedule_autoretry` (после закрытия failed-turn), diag-id в gateway.log.
- **Д4**: `gateway/inbound_dedupe.py::classify_existing` — дедуп по
  (session, platform_message_id, digest контента) с окном 24 ч; ноль-gap дубли и
  redelivery гасятся, **повторно использованный id (9,9 суток, другой текст) — больше
  не тихая потеря**, а обычный персист + diag `id-reuse`/`late-dupe`. Прогул lookup'а
  = fail-open (сообщение будет записано повторно, но не потеряно).
- **Windows-среда (постановка В.А. 29.11)**: дедуп-запрос живёт в asyncio-обёртке
  стора (не `to_thread`), приёмка модулей обязана проходить на managed-python Win
  (vbs-гейт, без venv) — pytest-колёса для Win депонируются в `/AI-trening/`.
  Пустые стримы `:8002` (Д8) — флотское обслуживание, у нас на нём сидят все;
  терминальный ретрай клиента не отменяет серверного разбора (вторая волна).
- Проверка: `tests/gateway/test_inbound_dedupe.py` + `test_turn_autoretry.py` (16 новых)
  и мигрированный `test_duplicate_user_message.py` — `21 passed`; база
  `test_dedupe_user_turns.py`, `test_incomplete_gateway_turns.py`,
  `test_restart_drain_recovery_dedup.py` — зелёные в составе прогона.
- Откат: `git revert` этого коммита (хуки только добавляют ветки поведения; выключатель
  — удалить вызов `_hmwa_schedule_autoretry`). Выкатка: мерж в main → ноды `hermes update`.

## 2026-11-30 — волна-2 (Д12): наблюдаемость и добиваемость приёмa входa

- **Д12.3 — timestamps приёмов** (`hermes_state_common.py`, `hermes_state_runtime.py`):
  `session_admissions` получает `admitted_at` (в момент приёма) и `settled_at` (только
  терминальный переход; `unknown`-ограждение — не расчёт, остаётся NULL). Живые БД
  добираются колонки штатным `_reconcile_columns` при открытии. Инцидент 29.11 (Win):
  два принятых сообщения, убитых /reset, были недатируемы — постмортем упирался в
  «между чем-то». Тесты: `tests/gateway/test_admission_timestamps.py` (4).
- **Д12.2 — receipt перед hard-reset** (`gateway/run_busy.py`, `session_automation.py`):
  /reset и /reset-safe пишут update-interrupt receipt по активным сессиям ДО
  `_hard_reboot` — бут settles unknown-строки как ИЗВЕСТНОЕ прерывание с человек
  -уведомлением вместо паузы FIFO. Receipt пишется из обеих веток (Linux/Win) — механизм
  один, Windows-twin гейтвея уже использует `os._exit` путь. Механизм не блокирует сам
  reset при сбое записи. Тесты: `tests/gateway/test_hard_reset_receipt.py` (4).
  Ограничение: полной перезаписи /reset в state-op (без kill процесса) здесь нет —
  семантика identity-switch требует рестарта; ампутированный ход теперь хотя бы
  не теряется молча. State-op /reset — волна-2b.
- **Д12.4 — clamp перепиненного контекста** (`agent/context_pin.py`,
  `agent/model_metadata.py`): `model.context_length` ПОВЕРХ locally-advertised окна
  клампится к advertised (effective = min(pin, advertised)); пин НИЖЕ advertised
  по-прежнему выигрывает (законный кейс пина — эндпоинт, не умеющий сообщить окно);
  неизвестное advertised — fail-open на пин. Инцидент 29.11 (WSL): пин 250K против
  131K провайдера долгие ходы упёрлись в refusals, конфиг правился руками.
  Тесты: `tests/agent/test_context_pin_clamp.py` (5, включая resolver step-0).
- **Д12.5 — memory-full не рвёт ход**: проверено в этом же дереве — cap
  `#42405` (`_MAX_CONSOLIDATION_FAILURES_PER_TURN=3`) + сброс счётчика на границе хода
  (`agent/turn_context.py:687`) уже в main; отдельного кода не потребовалось.
- Win-совместимость: никаких новых потоков/тредов, только `time.time()` + SQL +
  существующий receipt-механизм; тесты без pytest-asyncio (plain `asyncio.run`).
- Прогон: 11 файлов (новые 3 + соседние admission/busy/pin-сьюты) — 40 passed, 0 failed.
- Откат: `git revert` коммита; кламп выключается конфигурационным пином НИЖЕ advertised.

## 2026-11-30 — волна-2b (Д12.1): /reset перестаёт быть убийством процесса (elk/reset-stateop)

- **Д12.1 — /reset = чистая state-операция**: на обычном автономном identity /reset
  ротирует сессию тем же внутрипроцессным воронком, что и /new (`_handle_reset_command`);
  процесс жив, quit-force путь из обработчиков убран совсем. Инцидент 29.11 (Win: /reset
  во время занятого хода потерял два принятых сообщения) становится структурно
  невозможен — нечего терять при отсутствии kill.
- **Смена identity — только graceful**: `/reset-safe` с полного и `/reset` из SAFE
  поднимают `NEXT_BOOT_SAFE` (для safe) / снимают его (для full) и идут через
  `request_restart(via_service=True)` — drain-first путь Д1b: активные ходы дорабатывают,
  receipt пишется самим механизмом рестарта. SAFE уже активен → только перевыставление
  флага, процесс не трогаем.
- `_hard_reboot`/`_receipt_hard_reset` остаются как внешний исполнитель для прочих
  сценариев; из двух слэш-обработчиков они больше не вызываются.
- Win-совместимость: `request_restart` — платформо-независимый in-process путь (тот же,
  что у SIGUSR1/update-pause); флаг identity — обычный файл в home. Никаких systemd-only
  вызовов на /reset-пути больше нет.
- Тесты: `tests/gateway/test_hard_reset_receipt.py` переписан под новые семантики
  (6: state-op без kill, disarm флага, graceful из SAFE, arm-до-drain, already-safe
  идемпотентность, честный ответ при уже идущем рестарте); Win-тесты `_hard_reboot`
  не затронуты (5 passed).



## approval_window (v0.6.0) — Д12-окно: «approve до HH:MM» как механизм кода (Вл 02.12 «делаем окно», «механизм кода, а не llm»)
- ТЗ: ночной инцидент 01.12→02.12 — устная выдача окна одобрения не имела persistent-носителя; карточки-одобрения вставали на спящего владельца и останавливали автономную работу (аудит ~/zoo/oa-int/audit-overnight-20261202.md, R1–R3; там же поправлено: двойного гейта нет — kind=approve в audit.jsonl есть эскалация к человеку, а не согласие).
- Механизм: plugins/fork-guardrails v0.6.0 — OWNER-сообщение вида «approve|апрув|одобр* до HH[:MM] [утра|дня|вечера|ночи]» на seam pre_llm_call рождает durable грант approval_windows.json (рядом с audit.jsonl, atomic write); дедлайн = ближайшее будущее от utterance (сутки вперёд, если час прошёл). Слова-классы (push/gh/docker/rm/…) сужают грант до OUTBOUND-классов, без слов — все четыре. Пока окно активно, эскалация outbound_approve гасится В КОДЕ (_aw_cover в _decide, audit kind=window-approve) — человек и LLM в вердикте не участвуют; текст агента грант родить не может (parser только на seam владельца). Отзыв — OWNER-сообщение «отзови окно». mandat_gate не затронут (рuling 23.11 об turn-scoped). feature-тумблер approval_window default-ON; деградация хранилища = legacy-карточка (fail-safe).
- Тесты: tests/plugins/test_fork_guardrails_window.py (11: replay 23:53→08:00, deadline revival, класс-скоуп, отзыв, перезапуск-персистентность, агентный текст не грантит, идемпотентность реплея, mandate не покрыт, тумблер off, арифметика дедлайнов). Весь guardrails-набор 69/69 зелёный (общий namespace модуля). Найденный pitfall: default-home путь окна ловился home-IO guard (AssertionError !== OSError) → fail-degrade broadened, как audit/turn-state.
- Раскатка: ветка elk/approval-window-20261202 → main (ff) → узлы через hermes update; активация на этом узле — рестарт гейтвея (по команде Вл). Откат: git revert одного коммита.
- 02.12 v0.6.2 lease source-reclaim (VL «не первая блокировка форком»): took_over_from даёт прежнему владельцу право забрать ресурс после 300 с тишины заёмщика; грязное git-дерево по-прежнему не угоняется; блок-сообщение стало самоместным ( hint о праве реклайма). Тесты: tests/plugins/test_fork_guardrails_lease_reclaim.py (4), вся lease-сюита 47/47.


## 04.12 — rust-редактор + echo v5/v6 в несущей линии; деплой-ритуал нод (Д8)

- Правка: merge эхо-линии 03.12 (v4 + L1/L2 donor sweeps) с надстройкой v5/v6
  (superset доказан diff'ами конфликтов); `agent/redact.py` несёт оба механизма:
  флаг-хук fa-port (путь + `enabled`) и env-переключатель
  `HERMES_REDACT_BACKEND` (дефолт python). Инструкция для нод — linux/win,
  с Rust+PyO3 и без: `vendor/fa_agent_redact/README.md` — прилетает на узел с
  каждым `hermes update`.
- Д8 (инцидент 04.12, rtx5090, P1→закрыт): `hermes update` из живой сессии
  обновил maintenance-дерево wrapper'а, а исполнявшееся дерево гейтвея
  оставалось на detached-pin 01.12 (reflog молчал); лог "✓ Up to date" этого
  не выдал. Компенсировано: pin снят, exec-дерево main@e4dc2ce299b,
  MainPID 2925587, PATCHED в fa-port.log со pid гейтвея.
- Приёмка апдейта на ноде — триада (ref исполняемого чекаута == sha; время
  старта MainPID > момента выкатки; PATCHED-строка со pid гейтвея), а не
  «галочка» в логе. Роллбэк редактора: `rm $HERMES_HOME/fa-port/enabled` +
  рестарт, код не трогать.
- Проверка: pytest 130 passed (echo/redact/guardrails/ticker/L1-L2). 2 красных
  sabot-харнесc — pre-existing его линии против живой state.db (вход побайтово
  == origin/main), к правке не относятся.
- Выкатка: rtx5090 ✓ (04.12 21:35 MSK). Win/zoo — по следующему update-циклу.

## 08.12 — merge feat/conversation-graph-system (rtx5000) → main (elk/cg-merge)

- Источник: `~/rtx5000-agent`, ветка `feat/conversation-graph-system` @ `dc888f12d398` (7 коммитов над базой `53347318aa`, 27 файлов +4418/−3). Авто-merge чистый (конфликтов нет); работа в worktree `~/zoo/wt-cg` (ветка `elk/cg-merge` от `origin/main` @ `19c6136421`).
- Состав: граф диалогов (NetworkX) с identity-привязкой + иерархическая память agent-session (LanceDB). **Всё по умолчанию ВЫКЛ**: гейт `conversation_graph.enabled` в `$HERMES_HOME/config.yaml` или env `HERMES_CONVERSATION_GRAPH=1` (читается один раз на runner, fail-safe: любая ошибка = выкл); плагин `agent_session.enabled` = false; трекинг инертен, пока не включено И не установлен extra.
- Упаковка: pyproject extra `agent-session` = networkx==3.7 + lancedb==0.42.1 + pyarrow==26.0.1 + numpy==2.5.4 (lancedb/pyarrow исключены на win_arm64 — нет wheels, проверено по PyPI 08.12); НЕ в [all] (политика 12.05.2026: memory-backends только в своём extra). **ladybug исключён** (решение-лог peer'а в fork_registry.py: «NetworkX проще»; wheel cp312-only — флот на 3.14). requirements.txt сведён к указателю + networkx. uv.lock пересобран (uv lock) — иначе pm/testenv и update-флоу на нодах падают на `uv lock --check`.
- Адаптация под форк: все хардкоды `~/.hermes-dev` → `HERMES_HOME` (fallback `~/.hermes`): identity_config, backfill_identity, migrate_history, integrated_conversation_graph, conversation_graph_db, fork_registry, role_manager, embedding_provider (delayed_log). Убраны sys.path-хаки на `~/.local/lib/python3.12/site-packages` (fork_registry, role_manager). `import yaml` (pyyaml, вне зависимостей форка) → `utils.fast_safe_load` в identity_config и гейте. Секции `conversation_graph`/`agent_session`/`embedding` зарегистрированы в `hermes_cli/config_defaults.py` (off/empty). Миграции (state.db→LanceDB, state.db→граф) НЕ втянуты в `hermes update` — разовый ручной шаг пер-нодово после явного включения.
- Проверка: py_compile (3.14.9 live) — все изменённые файлы OK; ruff safe-fix 49 замечаний, hook-config (ruff.pre-commit.toml) — All checks passed на правленых файлах; остаток 22 = предсуществующий style-долг peer-файлов (RUF013/B006/F841; CI-blocking только PLW1514 → зелёный); гейт — 6/6 сценариев PASS (on/off/нет-файла/env-override×2/broken-yaml fail-safe); smoke `test_conversation_graph_integration.py` — ALL TESTS PASSED (изолированный HOME); таргет-регрессия (потребители DEFAULT_CONFIG: tool_search, voice_client_config, strict_provider_selection, connectors_catalog) — 46 passed, 1 failed = ПРЕДсуществующий (plan_multistage description truncation, подтверждено прогоном того же теста на main-дереве без моего диффа; описание менялось 29.11 в `6dec3e899c0`).
- Откат: один `git revert` merge-коммита (единственный коммит слияния); на нодах — `hermes update` на предыдущий тег. Фичу можно выключить без отката: `conversation_graph.enabled: false` / unset env.
