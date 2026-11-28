# Инцидент 28.11: мерж Д4/Д7 ослепил Matrix-приём прода на 36 минут

## Хронология (проверено по логам/рефам)
- 17:18 мерж `5a31ab98f31` (fleet/upstream-sync Д4/Д7 → main), закоммичен и **запушен в origin/main**.
- 17:22 рестарт продa: с этого момента `_native_metadata` (закрытый контракт допуска,
  писался под Baileys) refused **любой** matrix-текст: адаптер Д7(б) штампует на каждое
  входящее `metadata={'sender_is_bot': bool}`, контракт знал только whatsapp-ключи.
  Slash-команды шли мимо допуска → `/new` отвечал, чат мёртв.
- 17:49/17:51 реплики Вла задохнулись (`Hermes refused this message (invalid_params)`).
- 17:58 rescue соседним агентом @rtx5000: `cab008d9a4c` (matrix-ветка контракта +
  runner-free регресс-тест + AST-контракт продюсеров), рестарт юнита. Первая же
  реплика Вла после рестарта (18:00:22 «жив ?») прошла — приём подтверждён inbound/sent пара́ми.

## Три слоя причины
1. **Код:** Д7-коммит добавил продюсера metadata, не расширив приёмочный контракт.
   Контрактный тест `test_native_codec_closed_metadata_contract_and_reply_expected`
   поймал это честно: на baseline `f5beedf9407` — 2 passed, на мерже — FAILED
   (`Extra items: plugins/platforms/matrix/adapter.py`). Проверено прогонами в
   временных worktree 28.11.
2. **Судейство мержа:** в красное сообщение мержа записано «pre-existing на бейзлайне» —
   ложь окружения: bare pytest наследует HERMES_HOME ядра, home_io_guard роняет
   GatewayRunner-тесты, которых нет в каноническом судье (`scripts/run_tests.sh`,
   там 3/3 зелёные). «Пред-существующее» требуется доказывать прогоном на baseline,
   а не объявлять.
3. **Самочувствие:** гейтвей 36 мин глох сам у себя, но сигнала не было — Д2
   stale-transport guard смотрит на свежесть sync, а refusals sync не тормозят:
   транспорт выглядит живым. Единственный след — WARNING в gateway.log. Вмешался
   сосед, не механизм.

## Что сделано (все проверки — канонический `scripts/run_tests.sh`)
- `cab008d9a4c` запушен в origin/main (`ls-remote` read-back = cab008d9a4c).
- Тот же фикс занесён на несущую линию `elk/fleet-maint` (cherry-pick = `87eb47a96d8`,
  конфликт в константах разрешён: fleet-`_MEDIA_FIELDS` без media_filenames + `_MATRIX_METADATA`),
  запушен; там 3/3 зелёные.
- **Механический deploy-gate** `scripts/deploy_gate.sh`: сравнение множеств
  `FAILED/ERROR` id канонического раннера candidate vs baseline (по умолчанию
  `candidate^1` = pre-merge дерево), exit 1 на новых падениях, exit 2 на отказе
  инфраструктуры. Живое доказательство на сегодняшнем инциденте: RED на
  `5a31ab98f31` (называет exact контракт-тест), GREEN на `cab008d9a4c` против того же
  baseline. Регресс: `tests/test_deploy_gate_sh.py` 3/3 (230 c).
- **Контур admission-deafness** (слой 3): ledger в `_refuse` (единственный choke point),
  `deafness_scan()` группирует refusals по чату, K=3 за 5 мин → один алерт
  (`ctl_alert_state` лестница 3600 с ×2, cap сутки) через `controller.alerts.deliver`
  **в оглохший чат** (там доставка работает — сломан вход, не выход); восстановление
  чистит ключ. Рестарт НЕ просит: причина — детерминированный код контракта, bounce
  его повторит. Registration: `_POST_RECONNECT_WATCHERS`, knob
  `gateway.admission_deafness_watchdog` (default true). Тесты: 4/4 зелёные,
  в combined-прогоне с admission/alerts соседями — 14/14.

## Остаток
- Контур deafness и gate — live только со следующего bounce гейтвея (правки в коде
  прода без рестарта = написаны, но не загружены).
- Пункт 3 NOTICE (Д7b: контракт-тесты в одном прогоне с кодом) закрыт deploy-gate’ом,
  не текстовой конвенцией.
- `reltime-mcp/`, `NOTICE-rtx5000-matrix-admission-fix-v1.md` — чужие untracked, не трогать.
