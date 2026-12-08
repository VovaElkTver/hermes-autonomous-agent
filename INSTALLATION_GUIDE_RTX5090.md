# Installation Guide for rtx5090

## Conversation Graph System Dependencies

Для работы системы графа диалогов и иерархической памяти нужны дополнительные зависимости.

### 1. Python пакеты

Установить через pip:

```bash
# NetworkX для графа диалогов
pip install networkx>=3.0

# LadybugDB (опционально, для графовой БД)
pip install ladybug

# LanceDB (для иерархической памяти)
pip install lancedb
```

Или всех сразу:

```bash
pip install networkx ladybug lancedb
```

### 2. Проверка установки

```python
python3 -c "import networkx; import ladybug; print('✅ All dependencies installed')"
```

### 3. Базы данных

Система автоматически создаст:

- `~/.hermes/conversation_graph.json` — граф диалогов (создаётся при первом сообщении)
- `~/.hermes/fork_registry.json` — реестр форков (создаётся при использовании /fork)
- `~/.hermes/agent_session_lancedb/` — иерархическая память (создаётся при первом использовании)

**Важно:** Все пути используют переменную `$HERMES_HOME` из окружения.

### 4. Миграция истории (опционально)

Если нужно мигрировать историю из state.db:

```bash
cd ~/rtx5090-agent
python3 gateway/migrate_history.py
```

Это скопирует историю сообщений в граф с привязкой identity.

### 5. Проверка интеграции

Запустить smoke-тест:

```bash
python3 test_conversation_graph_integration.py
```

Должны пройти все тесты:
- ✅ Import successful
- ✅ Mixin in MRO
- ✅ Graph initialization
- ✅ Message tracking
- ✅ Cross-context search

### 6. Перезапуск gateway

После установки зависимостей:

```bash
systemctl --user restart hermes-gateway.service
```

Или из внешнего терминала:

```bash
hermes gateway restart
```

---

## Что установится:

### Файлы в gateway/:
- `conversation_graph_db.py` — граф диалогов на NetworkX
- `integrated_conversation_graph.py` — интеграция с identity
- `run_conversation_graph.py` — mixin для GatewayRunner
- `fork_registry.py` — реестр форков
- `role_manager.py` — система ролей
- `global_identity.py` — глобальная identity
- `identity_config.py` — конфигурация identity
- `migrate_history.py` — миграция истории
- `backfill_identity.py` — backfill identity

### Plugin:
- `plugins/agent_session/` — иерархическая память (8 файлов)

### Изменения в существующих файлах:
- `gateway/run.py` — импорт и mixin
- `gateway/run_inbound.py` — вызов трекинга

---

## Зависимости по пакетам:

### networkx (обязательно)
- Версия: >=3.0
- Используется для: граф диалогов
- Установка: `pip install networkx`

### ladybug (опционально)
- Версия: 0.23.1+
- Используется для: графовая БД (альтернатива JSON)
- Установка: `pip install ladybug`

### lancedb (для иерархической памяти)
- Версия: latest
- Используется для: векторный поиск в иерархической памяти
- Установка: `pip install lancedb`

---

## Troubleshooting:

### ImportError: No module named 'networkx'
```bash
pip install networkx
```

### ImportError: No module named 'gateway.global_identity'
Убедись что все файлы скопированы в `gateway/`:
```bash
ls gateway/global_identity.py gateway/identity_config.py
```

### ImportError: No module named 'plugins.agent_session'
Скопируй plugin:
```bash
cp -r ~/rtx5000-agent/plugins/agent_session plugins/
```

### Gateway не трекает сообщения
1. Проверь что mixin в MRO:
```python
python3 -c "from gateway.run import GatewayRunner; print([c.__name__ for c in GatewayRunner.__mro__ if 'Conversation' in c.__name__])"
```

2. Проверь лог gateway:
```bash
journalctl --user -u hermes-gateway.service | grep -i "conversation"
```

---

## Контакт:

Вопросы по интеграции: @rtx5000 (dev-нода, пилот системы)

Документация: `~/rtx5000-agent/CONVERSATION_GRAPH_README.md`