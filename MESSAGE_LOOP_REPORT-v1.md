# Отчёт: Loop обработки сообщений в Gateway

**Дата анализа:** 2026-12-09  
**Кодовая база:** ~/hermes-autonomous-agent-next/gateway/  
**Фокус:** Как устроен полный цикл обработки сообщения от receive до response

---

## 1. Архитектура loop'а

### 1.1. Высокоуровневый поток

```
Platform Adapter (Matrix/Telegram/CLI)
    ↓
MessageEvent (событие входящего сообщения)
    ↓
gateway/run.py::GatewayRunner._handle_message()
    ↓
gateway/run_inbound.py::_handle_message()
    ↓
    ├─ Session resolution (найти/создать сессию)
    ├─ Authorization (проверка доступа)
    ├─ Rate limiting (ограничение частоты)
    └─ Deduplication (защита от дублей)
    ↓
gateway/run_inbound.py::_hm_handle_running_session_message()
    ↓
    ├─ Turn lease (захват lease на обработку)
    └─ Durable active turn (отметка для recovery)
    ↓
gateway/run_turn_prepare.py::_hmwa_prepare_turn()
    ↓
    ├─ build_session_context()
    ├─ context_prompt generation
    ├─ sidecar_notes collection
    ├─ transcript load + hygiene
    └─ message_text preparation
    ↓
gateway/run_turn.py::_handle_message_with_agent()
    ↓
    ├─ Phase 4: Emotional analysis
    │   ├─ FastEmotionDetector.detect()
    │   ├─ tone_hint → context_prompt
    │   └─ EmotionalErrorDetector.check_for_error()
    │       └─ error_hint → context_prompt (если ошибка)
    └─ Agent SDK call
        ↓
    LLM (context_prompt + message + history)
        ↓
    Response streaming
        ↓
    Response filters (display_kind, metadata)
        ↓
    Platform adapter (отправка ответа)
```

---

## 2. Ключевые этапы loop'а

### 2.1. Entry point: `_handle_message()`

**Файл:** `gateway/run.py` (abstract) → `gateway/run_inbound.py:1328`  
**Функция:** `_handle_message(self, event: MessageEvent) -> Optional[str]`

**Что делает:**
1. Проверяет тип события (MessageEvent, ControlEvent, etc.)
2. Маршрутизирует на правильный handler
3. Возвращает `Optional[str]` — если строка, то это готовый ответ (не запускать agent)

**Код:**
```python
async def _handle_message(self, event: MessageEvent) -> Optional[str]:
    # Session resolution
    session_entry = await self._resolve_session(event)
    
    # Authorization check
    if not await self._authorize_message(event, session_entry):
        return "Access denied"
    
    # Rate limiting
    if await self._check_rate_limit(event):
        return "Rate limit exceeded"
    
    # Deduplication
    if await self._is_duplicate(event):
        return None  # Drop silently
    
    # Handle running session
    return await self._hm_handle_running_session_message(event, session_entry)
```

---

### 2.2. Running session handler

**Файл:** `gateway/run_inbound.py:805`  
**Функция:** `_hm_handle_running_session_message(event, session_entry)`

**Что делает:**
1. **Turn lease** — захват exclusive lease на обработку
   - Предотвращает конкурентную обработку одного session
   - Timeout: `DEFAULT_LEASE_WAIT` (секунды)
   
2. **Durable active turn** — помечает turn как "durable" для recovery
   - Если gateway упадёт во время обработки — turn можно reprise

3. **Вызов prepare_turn** — подготовка всех компонентов

**Код:**
```python
async def _hm_handle_running_session_message(self, event, session_entry):
    # Acquire turn lease
    async with self._acquire_turn_lease(session_entry.session_key) as lease:
        if not lease:
            return "Session busy, try again later"
        
        # Mark as durable active turn
        await self._mark_durable_active_turn(event, session_entry.session_key)
        
        # Prepare turn
        prepared, env_tokens = await self._hmwa_prepare_turn(
            event, source, session_entry, session_key, ...
        )
        
        # If prepared is str — это готовый ответ
        if isinstance(prepared, str):
            return prepared
        
        # Run agent
        return await self._handle_message_with_agent(event, prepared, ...)
```

---

### 2.3. Turn preparation

**Файл:** `gateway/run_turn_prepare.py:734`  
**Функция:** `_hmwa_prepare_turn(event, source, session_entry, session_key, ...)`

**Что делает:**
1. **Session context** — собирает контекст сессии
2. **Context prompt** — генерирует/восстанавливает prompt
3. **Sidecar notes** — собирает per-turn метаданные
4. **Transcript load** — загружает историю + hygiene
5. **Message text** — готовит текст сообщения (image analysis, enrichment)

**Возвращает:** `_PreparedTurn` или `str` (если ошибка)

**Код:**
```python
async def _hmwa_prepare_turn(self, event, source, session_entry, session_key, ...):
    # Open session (создать если новой)
    _was_auto_reset, _is_new_session = await self._hmwa_open_session(...)
    
    # Build context
    context = build_session_context(source, self.config, session_entry, event)
    
    # Generate context prompt
    context_prompt = self._pinned_session_context_prompt(context, ...)
    
    # Collect sidecar notes
    turn_sidecar_notes = []
    if _was_auto_reset:
        await self._hmwa_deliver_auto_reset_notice(...)
    
    # Load transcript
    history = await self.async_session_store.load_transcript(session_entry.session_id)
    history = await self._hmwa_run_session_hygiene(...)
    
    # Prepare message text
    message_text = await self._prepare_profile_scoped_inbound_message_text(...)
    
    # Return prepared turn
    return _PreparedTurn(
        context_prompt=context_prompt,
        message_text=message_text,
        sidecar_notes=turn_sidecar_notes,
        history=history
    ), env_tokens
```

---

### 2.4. Agent execution with Phase 4

**Файл:** `gateway/run_turn.py`  
**Функция:** `_handle_message_with_agent(event, prepared, ...)`

**Что делает:**
1. **Phase 4: Emotional analysis**
   - FastEmotionDetector.detect() → emotion_info
   - tone_hint → добавляется к context_prompt
   - EmotionalErrorDetector.check_for_error() → error_signal
   - error_hint → добавляется к context_prompt (если ошибка)

2. **Agent SDK call**
   - Вызов `_run_agent(message, context_prompt, history, ...)`
   - Streaming response

3. **Response processing**
   - Response filters (display_kind, metadata)
   - Отправка через platform adapter

**Код:**
```python
async def _handle_message_with_agent(self, event, prepared, ...):
    # Phase 4: Emotional analysis
    try:
        from gateway.two_process_architecture import FastEmotionDetector
        
        detector = FastEmotionDetector()
        emotion_info = detector.detect(prepared.message_text)
        
        # Add tone hint to context
        tone_adjustment = detector.get_tone_adjustment(emotion_info['dominant'])
        tone_hint = f"\n\n[Emotional context: user shows {emotion_info['dominant']}...]"
        prepared.context_prompt = (prepared.context_prompt or "") + tone_hint
        
        # Check for errors
        from gateway.emotional_error_detector import EmotionalErrorDetector
        
        error_detector = EmotionalErrorDetector()
        error_detector.record_emotion(session_key, emotion_info, prepared.message_text[:100])
        
        error_signal = error_detector.check_for_error(session_key, emotion_info)
        if error_signal:
            error_hint = f"\n\n[⚠️ EMOTIONAL ERROR DETECTED: {error_signal.message_hint}]"
            prepared.context_prompt += error_hint
            
    except Exception as e:
        logger.warning(f"Phase 4 failed (non-blocking): {e}")
    
    # Run agent
    result = await self._run_agent(
        message=prepared.message_text,
        context_prompt=prepared.context_prompt,
        history=prepared.history,
        source=source,
        ...
    )
    
    return result
```

---

## 3. Loop guards (защита от проблем)

### 3.1. Turn lease

**Файл:** `gateway/turn_lease.py`  
**Что делает:** Exclusive lock на обработку одного session  
**Зачем:** Предотвращает конкурентную обработку (два сообщения одновременно)

```python
async with self._acquire_turn_lease(session_key) as lease:
    if not lease:
        return "Session busy"
    # ... process turn
```

---

### 3.2. Bot loop guard

**Файл:** `gateway/bot_loop_guard.py`  
**Что делает:** Детектит циклы (bot ↔ bot, повторные сообщения)  
**Зачем:** Предотвращает бесконечные циклы в multi-bot сценариях

```python
# Проверка: не зациклился ли bot?
if await self._is_loop(event, session_entry):
    return "Loop detected, dropping message"
```

---

### 3.3. Rate limiting

**Файл:** `gateway/run_inbound.py`  
**Что делает:** Ограничивает частоту сообщений от одного пользователя  
**Зачем:** Защита от spam и abuse

```python
if await self._check_rate_limit(event):
    return "Rate limit exceeded, try later"
```

---

### 3.4. Deduplication

**Файл:** `gateway/run_inbound.py`  
**Что делает:** Отбрасывает дубликаты сообщений (по message_id)  
**Зачем:** Защита от повторной доставки (platform retries)

```python
if await self._is_duplicate(event):
    return None  # Drop silently
```

---

### 3.5. Session hygiene

**Файл:** `gateway/run_turn_hygiene.py`  
**Что делает:** Проверяет и чистит историю перед обработкой  
**Зачем:** Предотвращает corruption history, удаляет stale messages

```python
history = await self._hmwa_run_session_hygiene(
    event, source, session_entry, session_key, history, ...
)
```

**Hygiene checks:**
- System prompt seeding (run.py:490)
- Message deduplication
- Stale message cleanup
- Context window management

---

## 4. Error handling в loop'е

### 4.1. Non-blocking ошибки (Phase 4)

```python
try:
    # Phase 4 emotional analysis
    ...
except Exception as e:
    logger.warning(f"Phase 4 processing failed (non-blocking): {e}")
    # Continue without emotional context
```

**Принцип:** Phase 4 — опциональна, её сбой не блокирует обработку

---

### 4.2. Blocking ошибки (prepare_turn)

```python
try:
    history = await self.async_session_store.load_transcript(...)
except TranscriptReadError:
    # Cannot continue without history
    return record_unexecuted_failure("History unavailable")
```

**Принцип:** Критические ошибки (history unavailable) блокируют обработку

---

### 4.3. Timeout handling

```python
async with self._acquire_turn_lease(session_key, timeout=DEFAULT_LEASE_WAIT) as lease:
    if not lease:
        return "Session busy, try again later"
```

**Принцип:** Timeout на lease → graceful degradation

---

## 5. State management в loop'е

### 5.1. Session state

**Где хранится:** `gateway/session.py::SessionEntry`  
**Что содержит:**
- session_id
- session_key
- yolo (approval policy)
- metadata

**Жизненный цикл:**
1. Create (при первом сообщении)
2. Load (при каждом следующем сообщении)
3. Update (при изменении settings)
4. Persist (в state.db)

---

### 5.2. Turn state

**Где хранится:** `gateway/turn_context.py::TurnContext`  
**Что содержит:**
- context_prompt
- message_text
- history
- sidecar_notes

**Жизненный цикл:**
1. Prepare (в `_hmwa_prepare_turn`)
2. Modify (в `_handle_message_with_agent` — Phase 4)
3. Use (в `_run_agent`)
4. Discard (после обработки)

---

### 5.3. Env tokens

**Где хранится:** Task-local context vars  
**Что содержит:**
- Session ID
- Session key
- Platform info
- Approval policy

**Жизненный цикл:**
1. Set (в `_set_session_env`)
2. Use (tools читают через context vars)
3. Clear (в `_clear_session_env` — finally block)

---

## 6. Performance considerations

### 6.1. Prompt caching

**Механизм:** `_pinned_session_context_prompt()`  
**Что кеширует:** context_prompt по хэшу inputs  
**Зачем:** Избегает пересборки prompt при каждом сообщении

```python
# Pin hash = hash(platform, room, user, skills, channel)
# Если inputs не изменились — переиспользуем prompt
context_prompt = self._pinned_session_context_prompt(context, ...)
```

---

### 6.2. Sidecar notes (не в prompt)

**Проблема:** Добавление per-turn metadata к context_prompt ломает cache  
**Решение:** Передаём через `api_content` sidecar в user message

```python
# НЕ делаем:
context_prompt += f"[Auto-reset notice: ...]"  # Ломает cache

# ДЕЛАЕМ:
turn_sidecar_notes.append("[Auto-reset notice: ...]")
# Передаём в message_text как sidecar
```

---

### 6.3. History hygiene

**Проблема:** Большая история → медленная обработка  
**Решение:** `_hmwa_run_session_hygiene()` чистит stale messages

```python
history = await self._hmwa_run_session_hygiene(
    event, source, session_entry, session_key, history, ...
)
```

---

## 7. Отличия LOCAL vs REMOTE

### 7.1. LOCAL platform

**Особенности:**
- `context_prompt = ""` (пустой)
- Оператор на своей машине
- Messaging block не нужен

**Код:**
```python
context_prompt = "" if source.platform == Platform.LOCAL else \
    self._pinned_session_context_prompt(context, ...)
```

---

### 7.2. REMOTE platform

**Особенности:**
- Полный context_prompt (platform, room, user, skills)
- Prompt pinning для cache
- Per-channel overrides

---

## 8. Monitoring и debugging

### 8.1. Logging

**Ключевые точки:**
- `_handle_message()` — entry point
- `_hmwa_prepare_turn()` — подготовка
- `_handle_message_with_agent()` — agent call
- Phase 4 — emotional analysis

```python
logger.info(f"Processing message from {source.platform}")
logger.debug(f"Context prompt: {context_prompt[:100]}...")
logger.warning(f"Emotional error detected: {error_signal.pattern}")
```

---

### 8.2. Metrics

**Что мерить:**
- Time to first token (TTFT)
- Total turn duration
- Phase 4 overhead
- Lease acquisition time
- History load time

---

## 9. Ключевые файлы

| Файл | Строки | Ответственность |
|------|--------|-----------------|
| run.py | ~500 | GatewayRunner (abstract) |
| run_inbound.py | ~2000 | Entry point, session resolution |
| run_turn_prepare.py | ~900 | Turn preparation |
| run_turn.py | ~2300 | Agent execution, Phase 4 |
| turn_lease.py | ~100 | Lease management |
| bot_loop_guard.py | ~150 | Loop detection |
| run_turn_hygiene.py | ~700 | History cleanup |

---

## 10. Частые проблемы и решения

### 10.1. "Session busy"

**Причина:** Concurrent message для той же сессии  
**Решение:** Turn lease waiting или rejection

---

### 10.2. "History unavailable"

**Причина:** Transcript read error (corruption, disk full)  
**Решение:** Return error, не запускать agent

---

### 10.3. "Loop detected"

**Причина:** Bot ↔ bot цикл  
**Решение:** Drop message, логировать

---

### 10.4. "Rate limit exceeded"

**Причина:** Слишком частые сообщения  
**Решение:** Return error, клиент должен retry

---

**Отчёт подготовлен:** Hermes Agent (rtx5000)  
**Версия:** v1  
**Дата:** 2026-12-09 01:25 MSK