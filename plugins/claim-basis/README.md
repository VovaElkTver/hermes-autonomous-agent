# claim-basis — evidence → claim граф

Инструмент для фиксации решений/утверждений со ссылкой на доказательства и их инвалидации.

## Тулзы (direct, всегда видны модели)

- `evidence_auto` — зафиксировать доказательство (замер/read-back) и получить `evidence_id`.
  Provenance захватывается автоматически: `container` (docker inspect: image/mounts) **или**
  `command` (shell read-back: `curl -s http://127.0.0.1:8102/health`, `test -e FILE`,
  `systemctl is-active UNIT`, `git rev-parse HEAD`). `rc==0` → `status: active`, иначе `unverified`.
  Без `container`/`command` запись создаётся как `unverified` (не годится как basis для confirmed).
- `claim_record` — зафиксировать решение/утверждение (`summary`) со ссылкой на `basis` (список
  `evidence_id` из `evidence_auto`). Возвращает `claim_id` и `status`: `confirmed`, если все
  basis active, иначе `under_review`.
- `claim_check` — сверить граф: confirmed-claims против статуса их evidence; помечает устаревшие
  `under_review`, возвращает `flagged`. Это read-back перед финальным отчётом.
- `claim_invalidate` — опровергнуть `evidence_id`: помечает его `invalidated` и переводит все claims
  на нём в `under_review`, возвращает `affected_claims`.

Хранилище: `HERMES_HOME/state/claim-basis/graph.json` (append-only, atomic replace).

## Пример сценария

1. Замерил/проверил факт: `evidence_auto({"command": "curl -s http://127.0.0.1:8102/health", "summary": "hy41 ctx=524288 live", "params": {"ctx": 524288}})` → `ev-ab12cd34`.
2. Зафиксировал решение: `claim_record({"basis": ["ev-ab12cd34"], "summary": "max-context 524288 включён на :8102"})` → `cl-...`, `confirmed`.
3. Факт изменился (перезапуск/конфиг): `claim_invalidate({"evidence_id": "ev-ab12cd34"})` → claims на нём уходят в `under_review`.
4. Перед финальным отчётом: `claim_check({})` → пусто «Все claims актуальны» или список `flagged`.

## Проверка после правок

- `pytest tests/plugins/test_claim_basis.py tests/test_claim_verify.py`
- startup-лог гейтвея: `claim-basis: registered 4 tools` (agent.log)
