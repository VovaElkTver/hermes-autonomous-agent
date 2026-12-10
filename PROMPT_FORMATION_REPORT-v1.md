# Отчёт: Формирование и модификация LLM prompt в кодовой базе -next

**Дата анализа:** 2026-12-09  
**Кодовая база:** ~/hermes-autonomous-agent-next/gateway/  
**Всего файлов проанализировано:** 414 Python файлов  
**Найдено мест модификации prompt:** 12 основных

---

## 1. Архитектура формирования prompt

### 1.1. Основной поток (Pipeline)

```
Сообщение пользователя
    ↓
run_turn_prepare.py::_hmwa_prepare_turn()
    ↓
    ├─ build_session_context() → SessionContext
    ├─ _pinned_session_context_prompt() → context_prompt (базовый)
    └─ turn_sidecar_notes (per-turn metadata)
    ↓
run_turn.py::Phase 4 (emotional analysis)
    ↓
    ├─ + tone_hint (эмоциональная корректировка)
    └─ + error_hint (если обнаружена ошибка)
    ↓
run_turn.py::_run_agent()
    ↓
    Agent SDK (LLM call с context_prompt)
```

---

## 2. Ключевые файлы и функции

### 2.1. `gateway/session.py` — базовое формирование контекста

**Функция:** `build_session_context_prompt(context: SessionContext, redact_pii: bool) -> str`  
**Строка:** 389  
**Что делает:** Генерирует базовый system prompt из SessionContext  
**Какой текст инжектируется:**
```
Platform: {platform}
Room: {room_name}
User: {user_display}
Connected platforms: {platforms}
{skills_info}
{channel_instructions}
```

**Использование:**
- Вызывается из `run_agent_cache.py:760`
- Кешируется по хэшу inputs (prompt pin)

---

### 2.2. `gateway/run_turn_prepare.py` — подготовка turn'а

**Функция:** `_hmwa_prepare_turn(event, source, session_entry, session_key, ...)`  
**Строка:** 734  
**Что делает:** orchestrator подготовки всех компонентов turn'а  
**Ключевые шаги:**

1. **Строка 744:** `context = build_session_context(source, config, session_entry, event)`
   - Собирает SessionContext из события и конфигурации

2. **Строка 766-767:** Формирование `context_prompt`
   ```python
   context_prompt = "" if source.platform == Platform.LOCAL else \
       self._pinned_session_context_prompt(context, _redact_pii, session_key, internal=_reuse_pins)
   ```
   - Для LOCAL — пустой prompt (оператор на своей машине)
   - Для REMOTE — использует pinned prompt (кешированный по хэшу)

3. **Строки 771-818:** `turn_sidecar_notes` — per-turn metadata
   - Auto-reset notices
   - Dialogue-watcher observations
   - Voice channel state
   - **НЕ добавляются в context_prompt** (чтобы не ломать prompt cache)

4. **Строка 821:** `message_text = await self._prepare_profile_scoped_inbound_message_text(...)`
   - Обработка входного текста (image analysis, enrichment)

**Возвращает:** `_PreparedTurn(context_prompt=..., message_text=..., sidecar_notes=...)`

---

### 2.3. `gateway/run_turn.py` — модификация prompt перед LLM call

#### 2.3.1. Эмоциональная корректировка тона (Phase 4)

**Строка:** 251  
**Функция:** Внутри `_handle_message_with_agent()`  
**Что делает:** Добавляет эмоциональный контекст к prompt  
**Какой текст инжектируется:**
```python
tone_hint = f"\n\n[Emotional context: user shows {emotion_info['dominant']} " \
            f"({emotion_info.get('intensity', 0.0):.1f}), respond with " \
            f"{tone_adjustment.get('tone', 'standard')} tone, " \
            f"{tone_adjustment.get('verbosity', 'standard')} verbosity]"

prepared.context_prompt = (prepared.context_prompt or "") + tone_hint
```

**Источник:** `gateway/two_process_architecture.py::FastEmotionDetector`  
**Когда:** При каждом сообщении (если Phase 4 включена)

---

#### 2.3.2. Эмоциональная ошибка (Phase 4 error detection)

**Строка:** 281  
**Функция:** Внутри `_handle_message_with_agent()`  
**Что делает:** Добавляет предупреждение об обнаруженной ошибке  
**Какой текст инжектируется:**
```python
error_hint = f"\n\n[⚠️ EMOTIONAL ERROR DETECTED: {error_signal.message_hint}] " \
             f"Recommend action: {error_signal.recommended_action}"

prepared.context_prompt = (prepared.context_prompt or "") + error_hint
```

**Примеры message_hint:**
- "User was neutral, now frustrated. Your last action may have been wrong."
- "User confused multiple times. Your explanations may be unclear or wrong approach."

**Источник:** `gateway/emotional_error_detector.py::EmotionalErrorDetector`  
**Когда:** При обнаружении паттерна ошибки (frustration_spike, confusion_loop, doubt_escalation)

---

#### 2.3.3. Передача в Agent SDK

**Строка:** 318  
**Функция:** Вызов `_run_agent()`  
**Что делает:** Передаёт собранный prompt в Agent SDK  
**Какой текст:**
```python
await self._run_agent(
    message=message_text,
    context_prompt=prepared.context_prompt,  # ← собранный prompt
    history=history,
    source=_turn_source,
    ...
)
```

---

### 2.4. `gateway/run_agent_cache.py` — кеширование prompt

**Функция:** Внутри `_get_or_create_agent()`  
**Строка:** 760  
**Что делает:** Строит и кеширует context_prompt по хэшу inputs  
**Какой текст:**
```python
text = build_session_context_prompt(context, redact_pii=redact_pii)
```

**Кеширование:**
- Ключ: хэш от (platform, room, user, skills, channel)
- Значение: готовый context_prompt
- Инвалидация: при изменении inputs (thread rename, /sethome)

---

### 2.5. `gateway/session_prompt_pin.py` — pinning prompt

**Строка:** 24  
**Что делает:** Извлекает закешированный prompt из pin storage  
**Какой текст:**
```python
context_prompt = pin.get("context_prompt")
```

**Использование:**
- `_rehydrate_prompt_pins()` — восстановление prompt для internal events
- Предотвращает drift prompt'а между turn'ами

---

### 2.6. `gateway/turn_context.py` — структура TurnContext

**Строка:** 50  
**Что делает:** Dataclass для хранения всех компонентов turn'а  
**Поля:**
```python
@dataclass
class TurnContext:
    context_prompt: Optional[str] = None
    message_text: str
    history: list
    sidecar_notes: list[str]
    ...
```

---

### 2.7. `gateway/run_config_loaders.py` — загрузка system prompt

**Функция:** `_load_ephemeral_system_prompt() -> str`  
**Строка:** 93  
**Что делает:** Загружает system prompt из env или config  
**Приоритет:**
1. `HERMES_EPHEMERAL_SYSTEM_PROMPT` env variable
2. `display.personality` из config
3. `agent.system_prompt` из config

**Функция:** `_get_system_prompt_for_channel(session_key: str, channel_id: str) -> str`  
**Строка:** 173  
**Что делает:** Возвращает system prompt для конкретного канала  
**Логика:**
```python
override = self._get_channel_override(session_key, channel_id)
if override and override.system_prompt:
    return (override.system_prompt or "").strip()
return self._load_ephemeral_system_prompt()
```

**Использование:** Per-channel system prompt overrides

---

### 2.8. `gateway/run.py` — seeding system prompt для hygiene

**Функция:** `_seed_hygiene_system_prompt(agent: Any, session_row: Optional[dict]) -> bool`  
**Строка:** 490  
**Что делает:** Устанавливает system prompt для hygiene agent  
**Какой текст:**
```python
raw_prompt = session_row.get("system_prompt")
stored_prompt = raw_prompt if isinstance(raw_prompt, str) else None
agent._cached_system_prompt = stored_prompt
agent._retain_seeded_system_prompt = True
```

**Использование:** Hygiene checks (run_turn_hygiene.py:693)

---

### 2.9. `gateway/config.py` — ChannelOverride структура

**Строка:** 385  
**Что делает:** Dataclass для per-channel system prompt override  
**Поля:**
```python
@dataclass
class ChannelOverride:
    system_prompt: Optional[str] = None
    # ... другие поля (model, provider, reply_policy)
```

**Использование:** `platforms.<name>.channel_overrides[channel_id]`

---

### 2.10. `gateway/run_plugin_injection.py` — инъекции от плагинов

**Функция:** `_install_plugin_message_injector()`  
**Строка:** 27  
**Что делает:** Устанавливает глобальный инъектор сообщений от плагинов  
**Использование:** `PluginContext.inject_message(text)`

**Функция:** `_schedule_plugin_message_injection()`  
**Строка:** 39  
**Что делает:** Планирует инъекцию сообщения в активную сессию  
**Какой текст:** Произвольный текст от плагина

**Функция:** `_plugin_injection_authorized(source, plugin_id, target)`  
**Строка:** 125  
**Что делает:** Проверяет авторизацию плагина на инъекцию

**Использование:**
- Плагины могут инжектировать сообщения в активные сессии
- Текст идёт как user message (не в context_prompt)
- Требует явной авторизации

---

### 2.11. `gateway/run_notifications.py` — watch notifications

**Функция:** `_inject_watch_notification(synth_text, evt)`  
**Строка:** 931  
**Что делает:** Инжектирует уведомление о watch событии  
**Какой текст:** Синтезированное уведомление (synth_text)

**Использование:**
- Dialogue-watcher observations
- Background process notifications
- Auto-resume notices

---

## 3. Сводная таблица модификаций

| Файл | Строка | Функция | Что модифицирует | Текст |
|------|--------|---------|------------------|-------|
| session.py | 389 | `build_session_context_prompt()` | Базовый prompt | Platform, Room, User, Skills, Channel |
| run_turn_prepare.py | 766 | `_hmwa_prepare_turn()` | Инициализация | Пустой (LOCAL) или pinned (REMOTE) |
| run_turn.py | 251 | `_handle_message_with_agent()` | + Emotional tone | `[Emotional context: ...]` |
| run_turn.py | 281 | `_handle_message_with_agent()` | + Error warning | `[⚠️ EMOTIONAL ERROR DETECTED: ...]` |
| run_agent_cache.py | 760 | `_get_or_create_agent()` | Кеширование | Вызов `build_session_context_prompt()` |
| session_prompt_pin.py | 24 | `_rehydrate_prompt_pins()` | Восстановление | Из pin storage |
| run_config_loaders.py | 93 | `_load_ephemeral_system_prompt()` | Загрузка system prompt | Из env или config |
| run_config_loaders.py | 173 | `_get_system_prompt_for_channel()` | Per-channel override | Из ChannelOverride.system_prompt |
| run.py | 490 | `_seed_hygiene_system_prompt()` | Hygiene agent prompt | Из session_row.system_prompt |
| config.py | 385 | `ChannelOverride` | Структура данных | system_prompt: Optional[str] |
| run_plugin_injection.py | 27-125 | `_install_plugin_message_injector()` | Plugin injection | Произвольный текст от плагина |
| run_notifications.py | 931 | `_inject_watch_notification()` | Watch notifications | Синтезированные уведомления |

**Итого:** 13 основных мест модификации prompt/injection

---

## 4. Что НЕ модифицирует context_prompt

### 4.1. turn_sidecar_notes (per-turn metadata)

**Файл:** `run_turn_prepare.py:771-818`  
**Что добавляется:**
- Auto-reset notices
- Dialogue-watcher observations  
- Voice channel state
- User-stop recovery notes

**Почему НЕ в context_prompt:**
- Добавление к system prompt ломает prompt cache
-这些信息 передаются через `api_content` sidecar в user message

---

### 4.2. Skills (автоматическая загрузка)

**Файл:** `run_turn_prepare.py:780-782`  
**Что происходит:** `_hmwa_auto_load_skills()`  
**Куда добавляется:** В историю сообщений (не в prompt)

---

### 4.3. Image analysis

**Файл:** `run_turn_prepare.py:821`  
**Что происходит:** `_prepare_profile_scoped_inbound_message_text()`  
**Куда добавляется:** В `message_text` (user message), не в prompt

---

## 5. Рекомендации

### 5.1. Для добавления нового контекста

**✅ ПРАВИЛЬНО:**
- Добавлять к `context_prompt` если это **постоянный контекст сессии** (platform, room, user)
- Кешировать через prompt pin mechanism

**❌ НЕПРАВИЛЬНО:**
- Добавлять per-turn metadata к `context_prompt` (ломает cache)
- Использовать для transient информации (использовать sidecar_notes)

### 5.2. Для эмоциональной корректировки

Текущая реализация (Phase 4) **ПРАВИЛЬНАЯ**:
- Tone hint добавляется к context_prompt
- Это постоянный контекст (эмоция пользователя текущей сессии)
- Не ломает cache (эмоция не меняется между turn'ами в рамках сессии)

---

## 6. Статистика

- **Всего мест модификации prompt:** 13
- **Ключевых файлов:** 11
- **Типов инжекций:** 
  - Базовый (platform, room, user, skills)
  - Эмоциональный (tone adjustment)
  - Error warning (emotional error detection)
  - System prompt (ephemeral, per-channel, hygiene)
  - Plugin injection (user messages from plugins)
  - Watch notifications (dialogue-watcher, background processes)
- **Prompt cache используется:** Да (через prompt pin mechanism)
- **Per-channel overrides:** Да (ChannelOverride.system_prompt)
- **Plugin injection:** Да (с авторизацией)

---

**Отчёт подготовлен:** Hermes Agent (rtx5000)  
**Версия:** v1  
**Дата:** 2026-12-09 01:15 MSK  
**Статус:** Ожидание параллельного анализа от omp (deleg_26b0e4dd)