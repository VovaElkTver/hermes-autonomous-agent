---
title: "Office Corpus Indexing — Index office docs (РЭ pdf, СО xlsx) into structural graphs"
sidebar_label: "Office Corpus Indexing"
description: "Index office docs (РЭ pdf, СО xlsx) into structural graphs"
---

{/* This page is auto-generated from the skill's SKILL.md by website/scripts/generate-skill-docs.py. Edit the source SKILL.md, not this page. */}

# Office Corpus Indexing

Index office docs (РЭ pdf, СО xlsx) into structural graphs.

## Skill metadata

| | |
|---|---|
| Source | Bundled (installed by default) |
| Path | `skills/productivity/office-corpus-indexing` |
| Version | `0.1.0` |
| Author | VovaElkTver (vovak), Hermes Agent |
| License | MIT |
| Platforms | linux, windows |
| Tags | `office`, `documents`, `indexing`, `graphify`, `nextcloud` |
| Related skills | [`pdf`](../../bundled/productivity/productivity-pdf.md) |

## Reference: full SKILL.md

:::info
The following is the complete skill definition that Hermes loads when this skill is triggered. This is what the agent sees as instructions when the skill is active.
:::

# Office Corpus Indexing

Индексация офисных документов (руководства по эксплуатации pdf, листы согласования
СО xlsx) в структурный граф для агентов: разделы/пункты и замечания как узлы,
типовые рёбра (addresses/amends/agrees/rejects/responds_to/contains_section).
Не про клон/визуальное сходство документов — там `pdf`. Зависимость: пакет
`graphifyy` (внешний), всё остальное — stdlib.

## When to Use

- Корпус РЭ/паспортов/СО-протоколов нужно сделать индексируемым: запросы по графу
  вместо перечитывания файлов, междокументные связи, экономия токенов.
- СО-таблицы (xlsx) — только детерминированным экстрактором (семантический проход
  graphify на табличных sidecar'ах нестабилен, см. Pitfalls 1).
- Don't use for: legacy .xls/.doc (graphify не берёт), калькуляции с формулами
  (sidecar теряет формулы), документы без текстового слоя (нужен OCR-путь).

## Prerequisites

- venv с пакетом: `uv venv <venv> && uv pip install --python <venv>/bin/python "graphifyy[office,pdf,openai]"`
  (openpyxl/pypdf приходят с extra office/pdf; pytest-окружение форка openpyxl НЕ
  содержит — смоук-тесты экстрактора на нём skip'аются штатно).
- Бэкенд: кастомный провайдер в `~/.graphify/providers.json` (глобальный каталог —
  trusted; проектный `./.graphify/` игнорируется без `GRAPHIFY_ALLOW_LOCAL_PROVIDERS=1`),
  с placeholder'ами вместо ключей:
  `{"<name>": {"base_url": "<openai-compat endpoint>/v1", "default_model": "<model>", "env_key": "<KEY_ENV>", "extra_body": {"chat_template_kwargs": {"enable_thinking": false}}, "temperature": 0, "max_tokens": 131072}}`
- Выходной каталог graphify — ВНЕ scan-root корпуса (Pitfalls 3).

## How to Run

1. Composer (pdb-правка промпта graphify; всегда от pristine-бэкапа):
   `terminal(command="<venv>/bin/python skills/productivity/office-corpus-indexing/scripts/compose_prompt.py --profile skills/productivity/office-corpus-indexing/profiles/re.md --llm <venv>/lib/.../graphify/llm.py")`
   Откат: тот же скрипт с `--restore`.
2. РЭ/pdf-путь: graphify extract по корпусу pdf с `--token-budget 30000` и собранным
   промптом; профиль `profiles/re.md`.
3. СО/xlsx-путь: `terminal(command="<venv>/bin/python scripts/so_extractor.py --corpus <dir> --out <fragment>.json")`
   (без LLM; строка таблицы = узел-замечание, пункт = stub, статусы в rationale).
4. Merge: `graphify merge-graphs` фрагментов в один граф.
5. Eval (см. Verification).

## Pitfalls

1. graphify `_call_openai_compat` на табличных sidecar'ах (xlsx→md) отдаёт hollow-
   ответы (0 узлов) при корректном прямом клиенте —tables только через so_extractor.
2. Имя файла профиля НЕ должно попадать в текст промпта как «PROFILE (name):» —
   модель атрибутирует узлы фиктивному source_file; composer использует нейтральный
   заголовок «ADDITIONAL PROFILE RULES».
3. GRAPHIFY_OUT внутри scan-root → артефакты тула индексируются как источники
   (шум +33 узла); выходной каталог выносить из корня корпуса.
4. max_tokens провайдера 8192 обрезает структурную экстракцию (finish=length →
   truncated/hollow); рабочий потолок 131072. На sglang/vLLM — thinking off.
5. NC-синк на Windows (wincfapi): сторонние тулы не пишут в дерево синка (WinError 5)
   — индексировать копии в рабочей директории.
6. Профили держать в git вне site-packages: патч llm.py затирается обновлением
   пакета; composer всегда стартует от pristine-бэкапа (`.bak-pre-struct-prompt`).
7. Legacy .xls/.doc graphify не берёт (OFFICE_EXTENSIONS = .docx/.xlsx); xlsx-
   конвертация graphify идёт data_only=True (формулы теряются).

## Verification

`terminal(command="<venv>/bin/python scripts/eval_structure.py --graph <graph.json> --corpus <dir>")` —
мера без LLM: section recall по «Содержанию» pdf, remark coverage по xlsx,
addresses links, статусы в rationale, шум (артефакты тула). Эталон корпуса ВСМ
(6 pdf + 6 xlsx): sections 126/126, remarks 84/84, links 86 EXTRACTED, шум 0.
