# FLEET-FEATURES — что нового во флоте (для агентов)

*Файл читается автоматически: после `hermes update` печатается свежая секция.
Правило ведения: новое сверху; одна секция `## <дата> <тема>`; в секции —
что умеет, как включить, как проверить, как откатить. Пиши для агента,
который этого не знает.*

## 24.12 steering + config features

- **Steering / system-reminders**: harness вставляет короткие пометки
  (`<system-reminder>…[hermes-steer …]…</system-reminder>`) в диалог между шагами:
  реестр правил `условие(state) → текст` с cooldown/fingerprint (антидубли, урок issue #32057),
  швы post-tool-batch и pre-API, seed-правило `repeat-failure` (3 одинаковых фейла тула).
  Мягкие вставки не блокируют вызовы — жёсткие запреты живут в guardrails как раньше.
- **Включение/выключение одним словом**:
  `hermes config features steering on` (+ `off`, `status`; без аргументов — список бандлов).
  Бандл = группа конфиг-флагов. Новый бандл = запись в `hermes_cli/feature_bundles.py`.
- **Проверка**: `tests/agent/test_steering_rules.py`, `tests/e2e/core/providers/test_steering_shadow.py`
  (реальный цикл `hermes -z` против loopback-фейка).
- **Логи срабатываний**: строки `steer rule … fired/suppressed` в журнале гейтвея;
  ход несёт `result["steering"]`.
- **Откат**: те же флаги в `false` (не требует рестарта), либо revert до `481028a5add`.

## 24.12 config default backfill

После апдейта `config.yaml` автоматически дополняется ВСЕМИ ключами из DEFAULT_CONFIG
(OFF-значениями) — новые фичи всегда видны в конфиге и их можно просто перевернуть
(`hermes_cli/config.py::backfill_missing_config_defaults`, вызывается из update-флоу).
