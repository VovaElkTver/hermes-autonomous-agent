# Аддендум к замечаниям форка от 10.12.2026 (2026-12-11)

**К файлу:** `reports/fork-remarks-2026-12-10.md` (оригинал замечаний — на инстансе ps; в репозитории лежит
этот аддендум, решение Вл 11.12).
**Источник статусов:** отчёт исследования schaefer+omp от 10.12 (§4), дерево `cbdecb6012`; перепроверка по
дереву `556a208a5d7` + коммиты ветки исполнения 11.12.

---

## Замечание 3 — judged-гейт смонтирован с заглушкой судьи: КОД-РАЗРЕШЁН 11.12

**Было (отчёт §4.3, пин cbdecb6012):** диспетч и гейт в проде, судья — заглушка
(`ttsr_judged.py:168-177`, обе ветки возвращают mock all-"no") → ложная уверенность «P1 закрыт»,
guardrail молча не срабатывает. Предложение отчёта: заглушку не монтировать (или явно логировать INERT
при каждом ходу) либо подключить aux judge-client.

**Стало (дерево 11.12, коммит `73fb2c30a16` «feat(ttsr): wire real judge client into judged gate (replace INERT stub)»):**

- `agent/ttsr_judge_client.py` — 121 строка: реальный judge-client из конфига.
- `agent/ttsr_judged.py` — 254 строки; stub-маркеры (`TODO: implement actual judge client call`,
  `Judge client not implemented, using mock`, `No judge client available`) — grep=0 по дереву 11.12.
- Предложение «явно логировать INERT» исполнено: при отсутствии judge-клиента гейт логирует INERT
  ОДИН раз на процесс (`agent/ttsr_judged.py:21-22` — флаг однократности; `:181-186` — формулировка
  «TTSR judged gate INERT: no judge client (set ttsr.judge.enabled=true to activate)»).
- Диспетч: `agent/turn_stop_gates.py:247-287` (:250 бюджет `_ttsr_judged_nudges < 1`, :252-253 импорт
  `TtsrJudgedGate` + `judge_client_from_config`, :260 «Build judged gate with the configured judge client
  (None = INERT)»).
- **Гейт остаётся off by default:** judge-клиент строится только из явной конфигурации; пример
  `ttsr-config-example.yaml:12` — `enabled: false`. До явного включения judged-слой не задвинет ни одного
  nudge (INERT), но теперь это ЧЕСТНЫЙ инерт с логом, а не замаскированный mock.

**Статус замечания 3:** закрыто в коде (11.12); эксплуатационное действие — включить judge явно, когда
экосистема готова (иначе P1 остаётся «реализован, но инертен»).

## Замечание 1 — дефолты MoA = внешние провайдеры: ЗАКРЫТО в коде (пункт 1 брифа 11.12)

**Было:** `hermes_cli/moa_config.py:14-19` (пин cbdecb6012) — reference gpt-5.5 (openai-codex) +
deepseek/deepseek-v4-pro (openrouter), агрегатор claude-opus-4.8 (openrouter) при local-first директиве;
включение advisor = egress транскрипта внешним провайдерам. На ps нейтрализовано 10.12 перезаписью пресета
(local8101 → :8101) — instance-side обход, дефолты репозитория оставались внешними.

**Стало (коммит `8a27d95fad4`, дерево 11.12):** дефолты MoA = локальный эндпоинт
`http://192.168.9.100:8012/v1` / `glm-5.3-flash-libert` (директива Вл 11.12 «дефолтом MoE ставим
192.168.9.100:8012»); константы одного имени `MOA_LOCAL_PROVIDER/MOA_LOCAL_BASE_URL/MOA_LOCAL_MODEL`
(`hermes_cli/moa_config.py:26-34`); сид `DEFAULT_CONFIG["moa"]` (`hermes_cli/config_defaults.py`) — те же
константы; схема слота получила явный `base_url` (резолв через bare-custom direct-alias rung — ноль
конфигурации провайдеров); внешние провайдеры — только явный opt-in; egress-документация в докстринге модуля.
Примечание: дефолты репозитория (.100:8012) и instance-side пресет ps (:8101) — разные эндпоинты; директива
11.12 зафиксировала .100:8012 как дефолт репозитория.

**Статус замечания 1:** закрыто в коде (11.12); предложение «локальные дефолты + явный opt-in +
egress-документация» исполнено полностью.

## Замечание 2 — вывод shadow-advisor не ограничен advisory-текстом: ЗАКРЫТО в коде (пункт 2 брифа 11.12)

**Было:** боевой тик №1 на ps положил в aside-queue сырой tool-call-текст модели-советника; вырожденная
заметка доставляется в контекст как «совет» без гейта (пин cbdecb6012: turn_request_assembly.py:205-216 —
delivery без валидации содержимого). Предложение: sanitiser/валидатор заметок перед доставкой;
документировать «passive ≠ filtered».

**Стало (коммит `407dcc9db57`, дерево 11.12):** новый модуль `agent/advisor_note_gate.py` —
`validate_advisor_note(text) → (ok, reason)`: критерии отказа not-text / empty / too-long (>8192 символов) /
control-chars / no-content / mush / tool-call-text (XML-обёртки вызовов + call-envelope JSON) / broken-json /
json-blob. Гейты на ДВУХ сторонах очереди: producer — `agent/moa_shadow.py:append_aside_note` (вход в queue),
delivery — `agent/turn_request_assembly.py` aside-путь (`filter_deliverable_notes` перед форматированием).
Отвергнутая заметка отбрасывается + `logger.warning` (label + reason-код; содержимое заметки НЕ логируется —
PII). Контент-валидация НЕ смешана с кодировочными санитайзерами (`_sanitize_api_messages` /
`_sanitize_messages_surrogates`). Тесты: `tests/agent/test_advisor_note_gate.py` — 18 known-bad фикстур +
6 чистых advisory-заметок, вердикт заявлен для каждой. Формулировка «passive ≠ filtered» снята: passive =
filtered (с явными критериями и логом отказов).

**Статус замечания 2:** закрыто в коде (11.12).

---

## Сводка статусов замечаний 1-3 (11.12)

| # | Замечание | Статус | Evidence |
|---|---|---|---|
| 1 | MoA внешние дефолты | закрыто в коде | `8a27d95fad4`; `hermes_cli/moa_config.py:26-34` |
| 2 | shadow-advisor без валидации | закрыто в коде | `407dcc9db57`; `agent/advisor_note_gate.py` |
| 3 | judged-гейт с заглушкой | закрыто в коде, гейт off by default | `73fb2c30a16`; `agent/ttsr_judged.py:181-186` |

Полный реестр намерений v3 (12 пунктов §7 + 9 позиций §3 + раздел F, все пины перепроверены grep'ом):
`reports/fork-intent-registry-v3-2026-12-11.md`.