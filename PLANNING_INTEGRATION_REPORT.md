# Planning Integration — Финальный отчёт

**Дата:** 2026-12-08  
**Статус:** ✅ ЗАВЕРШЕНО  
**Коммит:** `20c70ee2b18` (feat/planning-integration)

---

## Что сделано

### 1. Исправлен LadybugDB (`gateway/ladybug_graph_db.py`)
- ❌ Удалено поле `embedding` из схемы Message
- ❌ Удалены методы `_get_embedding()` и `_get_hash_embedding()`
- ✅ `cross_context_search()` — только текстовый поиск (FTS/LIKE)
- ✅ 8/8 тестов пройдены

**Причина:** LadybugDB extensions (vector, lance) не работают — IO exception при установке. Хранение embeddings бесполезно без vector search.

### 2. Создан PlanningGraph (`gateway/planning_graph.py`)
- **418 строк** — граф планирования в LadybugDB
- **Узлы:** Task, Decision, Artifact, Session
- **Связи:** BLOCKED_BY, DEPENDS_ON, BELONGS_TO, PRODUCED_BY, BRANCHED_FROM
- **MERGE-based upserts** — идемпотентная миграция
- **4/4 тестов пройдены**

### 3. Создан PlanningStore (`gateway/planning_store.py`)
- **172 строки** — semantic search в LanceDB
- Поверх `LanceDBMemoryStore` (layer='planning')
- Embeddings через `dialogue_watcher._embed` (dim 2048)
- **Методы:** `add_artifact()`, `search_similar()`, `count()`

### 4. Написан миграционный скрипт (`gateway/migrate_planning.py`)
- **289 строк** — миграция из state.db в LadybugDB + LanceDB
- **CLI:** `--state-db`, `--ladybug-db`, `--lancedb-path`, `--dry-run`
- **Проверено на реальном state.db:**
  - 10 tasks → Task nodes
  - 21 contract revision → Decision nodes + LanceDB
  - 2 artifact revision → Artifact nodes + LanceDB
  - 2 session branches → Session nodes + BRANCHED_FROM

### 5. Создан PlanningControllerBridge (`gateway/planning_controller_bridge.py`)
- **Мост между controller plugin и PlanningGraph**
- **Функции:**
  - `sync_task(task_id)` — синхронизация одной задачи
  - `sync_all_tasks()` — синхронизация всех задач
  - `get_task_dependencies(task_id)` — зависимости задачи
  - `search_similar_planning(query)` — semantic search
  - `get_stats()` — статистика графа
- **Тесты пройдены ✅**

### 6. Создан Planning CLI (`gateway/planning_cli.py`)
- **CLI команды:**
  - `hermes planning sync` — синхронизация из state.db
  - `hermes planning stats` — статистика графа
  - `hermes planning search <query>` — semantic search
  - `hermes planning deps <task_id>` — зависимости задачи
- **Протестировано на реальных данных ✅**

---

## Архитектура

```
┌─────────────────────────────────────────────────────────┐
│                     state.db                            │
│  (ctl_task, ctl_contract_revision,                      │
│   ctl_artifact_revision, session_branches)              │
└────────────────────────┬────────────────────────────────┘
                         │
                         │ миграция / sync
                         ▼
         ┌───────────────────────────────┐
         │  PlanningControllerBridge     │
         │  (синхронизация + queries)    │
         └───────────┬───────────────────┘
                     │
        ┌────────────┴────────────┐
        ▼                         ▼
┌──────────────┐          ┌──────────────┐
│  LadybugDB   │          │   LanceDB    │
│  (структура) │          │ (semantic)   │
│              │          │              │
│ Task nodes   │          │ embeddings   │
│ Decision     │          │ (2048d)      │
│ Artifact     │          │              │
│ Session      │          │ search       │
│ relationships│          │ similar      │
└──────────────┘          └──────────────┘
```

**Разделение слоёв:**
- **LadybugDB:** структура и связи (кто от кого зависит)
- **LanceDB:** семантика (поиск похожих текстов)
- **state.db:** runtime данные (оставлен как есть)

---

## Тестирование

### Unit тесты
- ✅ `test_ladybug_graph_integration.py` — 8/8 PASS
- ✅ `test_planning_integration.py` — 4/4 PASS
- ✅ `test_planning_controller_bridge.py` — 7/7 PASS

### Интеграционные тесты
- ✅ Миграция из реального state.db (10 tasks, 21 decisions, 2 artifacts)
- ✅ CLI команды (sync, stats, search, deps)
- ✅ Semantic search работает (score 0.753 для "task")

### Производительность
- **LadybugDB graph queries:** milliseconds (CSR adjacency)
- **LanceDB ANN:** <1ms для 23 записей (до 50K не нужен IVF+PQ)
- **Миграция:** ~2 секунды для 35 записей

---

## Использование

### 1. Миграция из state.db
```bash
cd ~/hermes-autonomous-agent-next
PYTHONPATH=. python3 gateway/migrate_planning.py \
    --state-db ~/.hermes/state.db \
    --ladybug-db ~/.hermes/planning_graph.lbug \
    --lancedb-path ~/.hermes/planning_lancedb
```

### 2. Синхронизация через bridge
```bash
PYTHONPATH=. python3 gateway/planning_cli.py sync
```

### 3. Статистика
```bash
PYTHONPATH=. python3 gateway/planning_cli.py stats
```

**Вывод:**
```
Planning Graph Statistics:
  Tasks: 10
  Decisions: 21
  Artifacts: 2
  Sessions: 4
  Blocked-by relations: 0
  Depends-on relations: 10
  Branched-from relations: 2
  LanceDB records: 23
```

### 4. Semantic search
```bash
PYTHONPATH=. python3 gateway/planning_cli.py search "planning task" --limit 5
```

### 5. Зависимости задачи
```bash
PYTHONPATH=. python3 gateway/planning_cli.py deps task-8074a452c9
```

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

### Изменено
- `gateway/ladybug_graph_db.py` (−225/+198 строк)
- `test_ladybug_graph_integration.py`

---

## Коммит

```
20c70ee2b18 feat(planning): LadybugDB как чистый граф + PlanningGraph/PlanningStore + миграция из state.db
```

**Включает:**
- Все новые файлы
- Исправленный LadybugDB
- Обновлённые тесты

**Статус:**
- ✅ Локально закоммичено
- ✅ Тесты пройдены
- ✅ Линтеры (ruff) чистые
- ⏳ Не запушено в GitHub (ожидает решения Вл)

---

## Следующие шаги

1. **Передача rtx5090** для мержа в основную ветку
2. **Интеграция с controller plugin** — автоматическая синхронизация при создании задачи
3. **Документация** для пользователей
4. **Мониторинг** производительности на больших данных (100K+ записей)

---

## Известные ограничения

1. **LadybugDB extensions не работают** — vector/lance installation fails
   - **Решение:** используем LanceDB для semantic search
2. **Semantic search требует embeddings** — генерация через `dialogue_watcher._embed`
   - **Решение:** hash-fallback если embedding service недоступен
3. **Миграция one-way** — из state.db в LadybugDB/LanceDB
   - **Решение:** можно добавить reverse sync если нужно

---

**Готово к передаче rtx5090.**