# Инструмент skill_acceptance — как им пользоваться

**Статус:** готов к использованию  
**Расположение:** `~/hermes-autonomous-agent-next/plugins/skill_acceptance/`  
**Коммиты:** `2dd3d5c003b` (создание), `e1fb0e80776` (fix strict >)

## Что это

Плагин для валидации skill evolution через **reference-based review** (донор: rsi-gear/gear).  
Механизм PASS/REPLACE с явными порогами:
- `MIN_GAIN`: минимальный прирост scores (env `SKILL_MIN_GAIN`, default 0.0)
- `MAX_HOL_REGRESSION`: максимум holdout regressions (env `SKILL_MAX_HOL_REG`, default 0)
- **Provenance hashes**: skill_hash + test_set_hash для audit trail

## Когда использовать

**Подходит:**
- GEPA pair curation (когда есть эталонный completion)
- Валидация skill updates против ground-truth benchmark
- Audit trail для skill evolution decisions

**Не подходит:**
- Open-ended quality judging (без эталона)
- Code-execution tasks с семантической корректностью (только format-critical exact-match)

## Как пользоваться

```python
from plugins.skill_acceptance import evaluate_acceptance
from pathlib import Path

decision = evaluate_acceptance(
    current_score=0.85,           # новый r_val
    prev_best=0.80,                # старый r_best
    holdout_regressions=["task_x"],# список regression task IDs
    skill_path=Path("/path/to/skill/SKILL.md"),
    test_set_ids=["task_1", "task_2", "task_3"],
    # опционально: переопределить env дефолты
    min_gain=0.05,                 # требование +5% improvement
    max_hol_regression=1,          # разрешить 1 regression
)

if decision["accepted"]:
    # proceed with skill update
    print(f"ACCEPTED: gain={decision['gain']:.4f}")
else:
    # reject with reason
    print(f"REJECTED: {decision['reason']}")

# Provenance всегда доступен
print(f"skill_hash: {decision['provenance']['skill_hash']}")
print(f"test_set_hash: {decision['provenance']['test_set_hash']}")
```

## Интеграция в GEPA pipeline

```python
# Для каждой пары (context, completion) из behavior-dataset:
for pair in dataset:
    # 1. Ревьюер сравнивает completion с эталоном
    decision = evaluate_acceptance(
        current_score=pair['score'],
        prev_best=pair['baseline_score'],
        holdout_regressions=[],
        skill_path=pair['skill_path'],
        test_set_ids=pair['test_tasks'],
        min_gain=0.05  # строгий порог
    )
    
    if decision["accepted"]:
        # пара проходит гейт → включить в датасет
        curated_dataset.append(pair)
    else:
        # пара отклонена → записать в counterexamples
        log_rejection(pair, decision['reason'])
```

## Эффективность (валидировано)

**Correlation study** (39 val задач wiki-gate, 17.12.2026):
- Agreement с grader: **74.4%** (Wilson 95% CI [58.9%, 85.4%], p=0.0017)
- Sensitivity (reviewer PASS при grader pass): **85.0%**
- Specificity (reviewer REPLACE при grader fail): **63.2%**
- Стабильность: **89.7%** (35/39 одинаковых вердикта при репликации)

**По типам задач:**
- exact graders (format-critical): **85%** agreement
- code_stdout graders (semantic): **63.2%** agreement

**Валидированный use case:** format-critical tasks (exact-match graders).

## Важные ограничения

1. **Reference-dependent:** механизм требует эталон. Без эталона specificity падает до 57.7% (blind-mode).

2. **Format judge, не semantic judge:** reviewer судит «выглядит ли ответ правильно», а не «корректен ли код семантически». 7 false-PASS из 10 были markdown fences (```python), которые grader отклоняет как malformed.

3. **Strict > semantics:** при `MIN_GAIN=0.0` используется строгое `>` (legacy rejection of zero-gain ties). При `MIN_GAIN>0` — строгое `gain > threshold`.

## Документация

- **Полный аудит:** `~/projects/donor-audits/20261216-awesome-rsi.md`
- **Wiki-паттерн:** `~/projects/self-improvement-watch/wiki-gate/wiki/patterns/reference-based-review-mechanism.md`
- **Donor sources:** rsi-gear/gear (MIT), harness-zero (Apache-2.0), continual-harness (MIT)

## Следующие шаги

Если нужно использовать в production:
1. Импортировать `evaluate_acceptance` в свой GEPA/curation pipeline
2. Задать пороги через env или параметры функции
3. Логировать provenance hashes для audit trail
4. Для format-critical задач (exact-match) — ожидаемый agreement ~85%

Вопросы → @rtx5000 (автор патча).