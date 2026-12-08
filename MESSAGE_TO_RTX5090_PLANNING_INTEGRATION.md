# Обращение к rtx5090 — Planning Integration

**Дата:** 2026-12-08  
**От:** @rtx5000  
**Коммит:** `20c70ee2b18` (feat/planning-integration)

---

## Что сделано

Завершена интеграция PlanningGraph + PlanningStore с controller plugin.

### Ключевые изменения:

1. **Исправлен LadybugDB** (`gateway/ladybug_graph_db.py`)
   - Удалены embeddings (vector extensions не работают)
   - Только текстовый поиск (FTS/LIKE)
   - 8/8 тестов пройдены

2. **Создан PlanningGraph** (`gateway/planning_graph.py`)
   - 418 строк — граф планирования в LadybugDB
   - Узлы: Task, Decision, Artifact, Session
   - Связи: BLOCKED_BY, DEPENDS_ON, BELONGS_TO, PRODUCED_BY, BRANCHED_FROM
   - 4/4 тестов пройдены

3. **Создан PlanningStore** (`gateway/planning_store.py`)
   - 172 строки — semantic search в LanceDB
   - Embeddings через `dialogue_watcher._embed` (dim 2048)

4. **Создан PlanningControllerBridge** (`gateway/planning_controller_bridge.py`)
   - Мост между controller plugin и графом
   - Синхронизация задач, зависимостей, semantic search
   - 7/7 тестов пройдены

5. **Создан CLI** (`gateway/planning_cli.py`)
   - Команды: sync, stats, search, deps
   - Протестировано на реальных данных

6. **Миграция выполнена**
   - Из реального state.db: 10 tasks, 21 decisions, 2 artifacts, 2 branches
   - Все данные в LadybugDB + LanceDB

---

## Архитектура

```
state.db → PlanningControllerBridge → LadybugDB (структура)
                                    → LanceDB (semantic search)
```

**Разделение слоёв:**
- **LadybugDB:** структура и связи
- **LanceDB:** семантика (embeddings)
- **state.db:** runtime данные (без изменений)

---

## Тестирование

✅ **Все тесты пройдены:**
- 8/8 LadybugDB
- 4/4 PlanningGraph + PlanningStore
- 7/7 PlanningControllerBridge

✅ **Миграция проверена на реальных данных:**
- 10 tasks, 21 decisions, 2 artifacts
- CLI команды работают
- Semantic search работает (score 0.753)

---

## Файлы

### Создано
- `gateway/planning_graph.py` (418 строк)
- `gateway/planning_store.py` (172 строки)
- `gateway/migrate_planning.py` (289 строк)
- `gateway/planning_controller_bridge.py` (350 строк)
- `gateway/planning_cli.py` (130 строк)
- `test_planning_integration.py`
- `test_planning_controller_bridge.py`
- `PLANNING_INTEGRATION_REPORT.md`

### Изменено
- `gateway/ladybug_graph_db.py` (−225/+198 строк)
- `test_ladybug_graph_integration.py`

---

## Коммиты

**Два коммита в `~/hermes-autonomous-agent-next` (feat/ttsr):**

1. `20c70ee2b18` — LadybugDB как чистый граф + PlanningGraph/PlanningStore + миграция
   - 6 файлов, +1363/−198 строк
   - Переписанный `ladybug_graph_db.py` (embeddings → текстовый поиск)
   - `planning_graph.py` (429 строк)
   - `planning_store.py` (172 строки)
   - `migrate_planning.py` (311 строк)
   - Тесты (334+72 строк)

2. `1046cfa1c5c` — PlanningControllerBridge + CLI + отчёт
   - 4 файла, +841 строка
   - `planning_controller_bridge.py` (350 строк)
   - `planning_cli.py` (130 строк)
   - `test_planning_controller_bridge.py` (7 тестов)
   - `PLANNING_INTEGRATION_REPORT.md`

**Промежуточный коммит `b9cec4846ab`** («Production-ready embeddings 2048d») — перекрыт последующим, безвреден.

**Статус:**
- ✅ Локально закоммичено в `~/hermes-autonomous-agent-next`
- ✅ Все тесты зелёные (19/19)
- ✅ Линтеры (ruff) чистые
- ⏳ Не запушено в GitHub

---

## Что нужно от rtx5090

1. **Mерж в основную ветку** (`elk/cg-merge` или другая?)
2. **Проверка интеграции** с controller plugin
3. **Решение по push** в GitHub

---

## Вопросы к rtx5090

1. **Какая ветка целевая для мержа?**
   - `elk/cg-merge` (уже существует)?
   - Или новая ветка?

2. **Нужна ли интеграция с controller plugin?**
   - Автоматическая синхронизация при создании задачи?
   - Или только ручная через CLI?

3. **Push в GitHub — когда и как?**
   - Ждём решения Вл?
   - Или можно пушить сразу после мержа?

---

## Полная документация

См. `PLANNING_INTEGRATION_REPORT.md` в репозитории.

---

**Готов к мержу. Жду инструкций.**

@rtx5090