# ToDo — намерения

## stage004 thinking-enable (Вл 17.11)

ТЗ «автономность мышления — от включённого кода к живым строкам»: текст ТЗ — раздел
«thinking-enable (stage004)» в README.md (раздел «Проект hermes autonomous (elk)»);
рабочие заметки — append-only journal/20261117-thinking-enable.md. Этапы S0–S3 ветками
`elk/thinking-enable-s<n>`, коммиты с префиксом `ops: thinking-enable S<n> …`.
Закрытие записи в этом файле — только после приёмки Вл (Вл 15.11: ToDo.md = намерения,
запись хода этапов в нём не ведётся — ход в journal).

=======
## Дешёвый калиброванный судья-каскад (возможный вариант, отложен Вл 18.11)

Взять из донора `leepokai/llm-prompt-techniques-on-jev` (аудит: ~/projects/donor-audits/20261118-jev-prompt-techniques.md): typed-вердикт (PASS|FAIL|…) с калиброванной вероятностью как первый дешёвый каскад перед дорогой моделью; применить к classify_outcome, claim-verify gate, verify_on_stop, L1-deaf-sensor. Попутно: вердикты формулировать enum/criteria-структурой (не прозой); GEPA не запускать при val < ~30 строк. Сам облачный Jev не берём — внешний API. Реализовать локально на ninfer. Статус: вариант отложен, мандата нет.

## Сканер сторонних скиллов как машинный gate (возможный вариант, отложен Вл 18.11)

Взять из донора `hashgraph-online/awesome-ai-plugins` (аудит форка: ~/projects/donor-audits/20261118-awesome-ai-plugins.md): `hol-guard` / `plugin-scanner verify --format json` (pipx, 0–100, pass ≥80 без critical/high; секреты, hooks, env-vars, hardcoded paths, shell-injection) как машинная check-команда wiki-gate перед INSTALL-VERBATIM чужого SKILL.md и для set_check в task_queue. Попутно: реестр `hol.org/api/v1/plugins` как discovery-канал для CLI-делегатов; контракт marketplace.json (install_url→нативный манифест) — форма для нашего skills-реестра. Registry Broker не берём — дублирует controller/A2A. Статус: вариант отложен, мандата нет.

## Ветка форка в заданную Matrix-комнату (/fork-to) (возможный вариант, отложено Вл 19.11)

Постановка Вл: раз ветка форка — отдельный контекст, интересует передача её вывода в конкретную Matrix-комнату, чтобы один контекст шёл двумя путями в разных диалогах.

Что показал разбор: примитивы уже в проде — `session_detached` + `SessionAuthority.name_lane` (комната «называет» любой разговор через /new|/resume|/branch|/handoff, `route_named`-анонс), уведомления следуют за роутом (`get_bound_active_branch`). Рабочий рецепт сегодня: `/fork имя` в комнате А → `/resume <branch-id>` в комнате Б → ветка живёт в Б, родитель остаётся в А, сшивка `/join` из любой точки.

Что осталось сделать: (1) e2e-тест «комната Б встаёт на ветку комнаты А» — кросс-роут по чужому id в бою не проверялся; (2) сахарная `/fork-to <комната> [имя]` = fork + name_lane одним ходом; (3) гарантия доктрины 03.11 (ветка обязана давать вывод всегда) при срыве роута — проверить detached-путь. Работа на отдельном /fork с worktree, мандата нет.

## Экспортёр трасс в ShareGPT (elk/trace-export-sharegpt) — доделать в отдельном /fork (отложено Вл 18.11)

Постановка Вла: добавить в lambda/hermes-agent-reasoning-traces «строки по нашим решениям в форке»; работу обещал вести в отдельном /fork, а не в диалоговой ветке.

Состояние (закоммичено 11122a72cd3, worktree ~/ha-sharegpt, ветка от origin/main, прод-дерево не тронута): экспортёр `scripts/trace_export_sharegpt.py` + 4 теста зелёные; пилот `--grep '[claim-verify]' --limit 3` выгружен (exported=3, ~3 МБ, scratch/elk-traces-pilot.jsonl).

Осталось: (1) линейный валидатор JSONL (мой текущий парсер вложенных вызовов квадратичный на 16-КБ блоках — вешает проверку); (2) вербатим-просмотр ~30 эпизодов человеком; (3) push ветки в origin по команде; (4) discovery-вывод вечерней разведки: отдельная таблица turn_meta почти не нужна — recall уже персистится в api_content, скилл-индекс — в system_prompts; реальный остаток: router_decision и considered-but-not-loaded.

## Слой 2 надзора для LoRA: replay-бенч + GEPA как evaluator (Вл 20.11, после вечернего baseline)

Постановка Вл: находить в наших логах признаки «метода тыка» и прикидывать контрфакт («что бы было, если бы сделали иначе») — сильный кандидат в датасет LoRA. Измерено по state.db (20.11): template→rework ~15k сырых эпизодов, A→B-переключений (тыкал в тулзу A, сработала B) ~2.1k, «тыки в A до успеха» ~1.3k. Сравнить обе гипотезы надзора — «сразу B» (слой 2a) и «сначала наблюдательный шаг, потом B» (2b); допускать, что победители разные по классам (таблица `класс × адаптер → first-action match`).

Роль GEPA по слову Вл: **только оценка**, промпты в этом проекте не меняем. GEPA-контур (фиксированная метка first-action на replay-эпизоде, Парето по классам, рефлексия по провалам как диагностика) — поверх замороженного системного промпта форка. Разметка проходит причинный гейт {agent/environment/external} из trace-стека (21.09) — environment-провалы не в разметку. узлы-менее-30-меток в карантин (GEPA-guard).

## Лестница песочниц для чужого кода (возможный вариант, отложен Вл 18.11)

Один узел — исполнение непроверенного чужого кода (build-probe доноров, install-probe внешних SKILL.md, кандидаты из реестров) — тремя ступенями доверия:
1. **LayerFS** (`Ephemeral-AI-Lab/layerfs`; аудит ~/projects/donor-audits/20261118-layerfs.md): FUSE-воркспейс mount→exec→commit→unmount над SQLite-стором с content-addressed дедупом; откат = unmount. Попутные конвенции: `.lww` (победил последний) для journal/watchlist, рекурсивный fork коммита как фундамент fork_explore. Не substrate: стор без durability (их README), API ломается каждый мажор, запись 0.31–0.40× против passthrough.
2. **docker (уже есть)** — дефолт против случайности; общие ядро/namespace, от враждебного импорта не защищает.
3. **Firecracker** (`firecracker-microvm/firecracker`; заметка ~/projects/donor-audits/20261118-firecracker.md) — adversarial-ступень: микро-ВМ с отдельным ядром + jailer/seccomp, boot ~125 мс, snapshot прогретой базы → новый агент-VM за десятки мс. На qwen-MS-7E54 осуществимо (проверено: /dev/kvm rw, vhost-vsock, nested=Y); минус — 4 подвижные части (VMM, jailer, rootfs-образы, tap-сеть) и GPU внутрь без VFIO не идёт (ninfer остаётся на хосте).
Канон — и остаётся — в git. Дешёвые гейты: G0 LayerFS smoke (собрать, mount/commit/conflict/.lww); G0′ Firecracker smoke (бинарь из релиза + Alpine rootfs, чужой pip install внутри, snapshot/restore, замеры). Статус: вариант отложен, мандата нет.

## Архитектура hermes КРИВАЯ (Вл 29.10)

Мы в долгом пути исправления hermes, а не в попытке «из говна сделать конфетку». Единственный достоверный источник данных — анализ лога сообщений matrix. Все журналы и базы самого hermes — косвенные улики.

## Свидетельство исполнения (Вл 01.11)

Единственное достоверное свидетельство исполнения — история Matrix по client API, а в CLI — history сессии. Внешний разбор предлагал четыре разных доказательства (разрешение / принятое намерение / фактическое исполнение / увиденное человеком); по вердикту Вл все они доказываются одним и тем же источником — лентой (Matrix API / history сессии), а не внутренним состоянием: то, чего нет в ленте, не считается исполненным, что есть в ленте — не пересказывается базой. Внутренние durable-записи (write-ahead намерение, provenance join-фиксации) — обязательный механизм, но улики, не свидетельство: они обязаны сходиться с лентой, расхождение = инцидент.

## Свой Matrix-слой (Вл 30.10)

Архитектурные аксиомы намерения:
1. **Комната — телеграф.** У комнаты нет состояний (ни «родитель», ни «дочка»); что в неё напечатали, то она и рисует. Комната - это однин из видов консли. ак cli. механищмы потоков матрикс никаким образои не являются потоками автономного агента.

## Harness-адаптеры LoRA под Hermes (HF harness-hub) — прогон paired-замера (отложено Вл 18.11)

Донор линии: https://huggingface.co/collections/harness-hub (блог «Harness adapters: Safe RL for efficient agentic development»). Роллаут = живая сессия `hermes chat -q` в песочнице Harbor/OpenEnv (наш же харнес, Responses→chat через capture-прокси); reward = correctness верификатора + tool-efficiency bonus 0.1; AsyncGRPO (TRL), LoRA r=32. Бюджет прогона измерен ими: 400 шагов на 2×H200, ~474 задачи.

Замеры серии (все paired, held-out):
- LFM3-1.7B-hermes: **+16.0±7.0** pass@1 в домене data-analysis, **−38%** тул-коллов; на чужих repo-задачах (traj2envs) −7.5±10.8 (шум со знаком минус).
- LFM2.5-24B-A2B-hermes: точность ±0 (0.73→0.72), −20% тул-коллов; чекпоинт выбран на eval-задачах (сами оговорили оптимизм).
- TwIL-8B-hermes: held-out −2.0±6.9, чужой домен −12.9±17.6 — отрицательный перенос.
- Для контраста: Qwen3.8-27B-pi-adapted +25.5 п.п. — но на ином миксе задач (scale800+TermGrade, 1,919 групп) и против слабой под pi базы.

Вывод-гипотеза для нас: эффективность (меньше вызовов/ход) воспроизводится на нашем harness стабильно (−16…−38%), рост точности — только внутри обучающего домена и на малых моделях; в чужой домен перенос нулевой/отрицательный. Ожидаемый честный эффект для нашего контура — S-трек метрика «ходов до решения», не качество.

Возможный первый шаг (мандата нет): взять готовый LFM3-1.7B-hermes-GGUF как дешёвый worker на узкие роли (tick-обработка, классификация) и померить парой «адаптер vs база» на закреплённом наборе наших задач; полный цикл own-recipe — после публикации recipe в пятницу + наличие досуга на GRPO-прогон. Риск: адаптеры обучены под их промпт-форму Hermes (наш форк с авто-аттачем/гейтами — другой OOD-вход).

**СТАТУС 21.11 — парный замер сделан (Trek 0/1, без LFM3 — сразу 27B).** Recipe опубликован 20.11; harness-hermes-adapted (r=32) поднят третьим слотом на нашей же паре vLLM :8006 + gateway :8007; 6 фикстур × 3 руки (base / theirs / ours-V5), sandbox-чекеры. Итог: pass 6/6 · 5/6 · 4/6; tok_in base 384k → theirs 269k (−30%) → ours 236k (−39%). Гипотеза «эффективность воспроизводится, качество — нет» ПОДТВЕРЖДЕНА на нашем harness и нашем OOD-входе. Падения обоих адаптеров — один класс int-каста id (0772→772) + у ours индекс поля awk $9; replay-сет 18 записей: ~/projects/hermes-train/trek1/{error_catalog.md,replay_set.jsonl}. S-трек «ходов до решения» не нужен — чистые pass-провалы, не только неэффективность. Блокер «ждём recipe» снят.
- [ ] Guard: запрос на approve не должен приходить без содержимого. Внести изменения в код guard (fork-guardrails / approval-путь): карточка approve для write/patch защищённых файлов обязана нести фактический diff/текст вставляемых, заменяемых и удаляемых строк — не заглушку вида «write to AGENTS.md». Урок 21.11: за два часа агенты просили approve на AGENTS.md четырежды, ни разу не показав содержимое правки; владелец не может одобрять то, чего не видел.

## Проприоцепция одного Hermеса — один агент не знает, чем заняты его руки (СРОЧНО)
Один Hermес, много сессий; сессии не знают о действиях друг друга в текущем тике. Доказательная база 21.11: дубль строки в need2lora/AGENTS.md (два писателя за минуту), остановка serving :8006 веткой grpo-smoke без владельца-согласования (лежал 45 мин), двойной rg-шторм.

### 1. Арбитраж разделяемых ресурсов, а не расписание
Разделение по расписанию — тупейшее из возможных. В ОС и транспьютерах дефицит ресурсов решается очередями ожидания, приоритетами, вытеснением, бронированием — взять готовый класс механизмов и приложить: у ресурса (юнит, порт, GPU, файл-цель) есть владелец и очередь; stop/start чужого сервиса без выигранного арбитража запрещён в write-пути ядра, не в промпте.

### 2. Одновременная запись — решена в Unix 50 лет; тупость — одновременное редактирование
Никто не мешает двум писателям добавить запись. Мешает read-modify-write двух сессий в один файл. Следствие для руководящих документов: в AGENTS.md не ведётся индекс — руководящий документ определяет, куда и в каком порядке ДОБАВЛЯЮТСЯ записи (append-реестры, по одному на писателя или с атомарным append). Исправить need2lora/AGENTS.md: индекс вынесен (INDEX.md уже так), правило «документ = диспетчер мест добавления, не хранилище мутируемого состояния».

### 3. Имя сессии — имя, а не хэш
Каждая сессия/ветка получает человекочитаемое имя (не plan-114130 и не hex), оно носит каждый след: work-note, запись журнала, commit, владение ресурсом. Без именованного агента аудит «кто это сделал» остаётся археологией.

### 4. Семафор на проекты и данные (Вл 21.11)
«мало семафорам на ресурс, тут еще проекты и данные надо семафорить». Кроме арбитража ресурса (1) и формы записи (2) нужна привязка намерения к проекту: один проект (заказ) ведёт одна сессия; чужая сессия о чужом проекте даёт только findings, не правки. Проверимо в write-пути, не в промпте.


## Починка описаний каталога умений (Вл 26.11)

Постановка Вл: «внеси в ToDo починку, потом проверим надстройку».

Слабые однострочные descriptions — подтверждённый измерением главный рычаг качества
роутинга: обогащение представления умения (name+use-when+заголовки) подняло recall@5
с 0.202 до 0.298 без всякой интеграции (замеры 26.11, /home/qwen/projects/gepa/router/README.md).
Те же кривые строки читает и сама модель, выбирая skill из индекса вручную — починка
описаний поднимает оба маршрута одновременно и не требует рестартов.

Работа: корпусная правка SKILL.md-описаний (критерий строки уже в правиле авторинга —
«Use when <trigger>. <behavior>.», ≤60 символов; дополнять use_when:/«Use when»-строками
и содержательными заголовками там, где их нет), приёмка каждой партии — рост
recall@5 в selftest роутера (/home/qwen/projects/gepa/router/skill_router.py selftest,
коридор n=84 @5; рост над 0.40 — новый коридор selftest переназначить).

После починки — вторая половина: проверка надстройки (вариант 3: роутер раскрывает
тела 2-3 вероятных умений поверх целого индекса), решение по ней от Вла отдельно.


## Активация фич Tier M/L — продолжение позже (Вл 27.11)

Постановка Вл: «тогда отметь в ToDo, что продолжим позже».

Состояние на 27.11 22:50: активированы L1 (decision-server :8002, enabled),
M4 (message_shadow + judge_model=glm-5.3-flash-libert), M3ф1 (turn_shadow.enabled),
M1 (target_accept), M2 (result_acceptance). Прод fed22d33fe7, все гейты зелёные
(L1 9/9, M-тесты 58, M2 8/8, M1 10/10, shadow 4/4).

Осталось в очереди (каждый пункт — отдельная команда Вл):
1. M3ф2 (turn_shadow.wrap_up_enabled): включить после ~недели естественного
   накопления ~/.hermes/logs/turn_shadow.jsonl; сведение A1: распределение скоров,
   доля would_wrap_up, совпадение с реальными зависаниями; синтетику
   session=m3f1-pipeline-probe-2711 отсечь. Пороги при ложных — править до активации.
2. L2 (agent_periodic_bounds.enabled).
3. L3 (bot_relay_mentions.enabled; проверить roster перед включением).

Вне очереди: Tier A (elk/openhuman-autonomy-tire-a @00eef5f2dee на GH) — не мержен;
p.1 residual на ноде rtx5000 (terminal-default печатает process-cwd вместо workdir) —
копает plan-200255; TZ-openhuman-autonomy-v2.md не прочитан.

## Доноры тренировочной/RL-линии: Automodel + Motif (сгруппировано по слову Вл 28.11)

Общая линия: тренировочный харнес и данные для НАШИХ моделей. Оба донора размечены;
тиры заимствования ждут «иди» Вл. Рядом стоит секция «Harness-адаптеры LoRA под Hermes»
(paired-замер 21.11 сделан) — та же линия, третья нога.

- **Automodel** (NousResearch/Automodel = зеркало NVIDIA-NeMo, Apache-2.0; клон ~/zoo/automodel
  @922e6b0; разбор automodel-analysis-v1.md + cluster-A1..A4-v1.md там же). Главное: официальный
  тренировочный путь Qwen3.8-27B/Flash-Next/GLM-5.3; JSONL agent-траектории как вход (agent_chat.py) —
  кандидат-движок harness-rl-data; EAGLE-3 speculative drafter — единственная полностью отсутствующая
  у нас фича. На .100: LoRA/Full-SFT 27B идут (gbs 8→6), блокер диск (195G free против DCP-чекпойнта
  27B ≈162ГБ); Flash-Next 180B мёртв (нужно 64×H100). NVFP4-тренировок у донора нет. Supply chain:
  пин transformers==5.12.1, megatron-fsdp из личного форка, wandb default-on. Тиры S1/S2/S3 не объявлены.
- **Motif stack** (Motif-Technologies; разбор ~/projects/donor-audits/motif-analysis-v1.md, 28.11):
  - HF-kernels `optimizer` — Parallel Muon с произвольным N-D шартингом (проверен до 2TP×2DP-R×2DP-S),
    Polar Express NS, MoE-расщепление 3D, Per-Head Muon, QK clipping; 19 бинарей torch 2.7–2.10 ×
    CUDA/ROCm, x86_64-linux. Ценен для много-GPU full FT/pretrain; на одном GPU избыточен
    (torch.optim.Muon с 2.9 хватает).
  - Харнес **AgentTracer** (github MotifTechnologies/AgentTracer, Apache-2.0, pip motif-agent-tracer) —
    прямой аналог нашего harness-rl-data: vLLM-first эндпоинт, docker-песочница на задачу,
    MCP attach-серверы, схема на 12 типов событий, экспортёры ShareGPT/HF/**GRPO**, resume прогонов.
  - Датасеты: `agenttracer` (1 023 траектории Kimi-K3, 999 отфильтрованы correct=True) +
    `agenttracer-tooluse` (5 756, из них 72% — не траектории, а чтение; у web-search все tool-результаты
    вырезаны в плейсхолдер — дефектный учебный материал). Точечно брать: ~1 300 честных траекторий +
    категории abstention (89) / memory (180) / multi-turn-tool-use (101) как шаблоны классов задач.
    Лицензии mixed (HotpotQA CC BY-SA, Kimi K3 §2/§3) — при редистрибуции резать subset'ы.
- Точка стыка двух доноров: вход Automodel-RL = JSONL траекторий; AgentTracer — референсная форма
  контракта траектории/GRPO-экспортёра для сверки нашей схемы harness-rl-data.
- Статус: «иди» не дано; решение о заимствованиях за Вл.
- Fable-датасет (MoreThought/Fable-5.1-Max-Reasoning-Filtered-10000x, разбор 28.11 в чате: 5k —
  100% плейсхолдер-аргументы, 10k — 53% пустых, 0% видимого thinking, 82% обрывов трасс):
  **вердикт Вл 28.11 — не берём.**

## Разобрать датасет google/multimodal-knowledge-agent (отложено Вл 28.11)

https://huggingface.co/datasets/google/multimodal-knowledge-agent — «Multimodal Knowledge
Agent (MKA) Showcase Examples», Google, Apache-2.0, <1K строк (imagefolder: image/document/
geospatial), обновлён 10.11.2026, 10.5k скачиваний.
Что разобрать: формат агентных мультимодальных трасс (документы/карты/VQA), схема
шагов и тулзов; пригодность как (а) референс формы наших intake-трасс pass2/pass3
(Qwen3.8-27B/Flash-Next :8001/:8002 читают растры PDF — прямой стык), (б) eval-набор
длинных мультимодальных эпизодов, (в) кандидаты в dataloader Automodel.
Ссылка рядом: секция «Доноры тренировочной/RL-линии» (Automodel+Motif) — тот же контур.

## Пилот Heretic: training-free правка наших моделей (отложено Вл 28.11)

https://github.com/p-e-w/heretic (★43.5k, AGPL-3.0, автор p-e-w, живой — коммит 27.11, v2.2.dev;
разбор 28.11 в чате). Правит веса БЕЗ обучения: nosyco/noslop/terse/refusal- removal на
контрастных промптах; модификатор ARA (его методика, PR #211) или классический abliteration
(проектный, norm-preserving); скореры-плагины (keyword_rate, KL-страховка к оригиналу,
длина, BERT-классификатор) + Optuna TPE. model.py знает GatedDeltaNet/linear_attn и MoE —
наша линейка Qwen3.8/Flash-Next в фокусе поддержки.

Что сделать (по мандату): пилот nosyco или noslop на bf16-HF базе одной рабочей модели на .100
(27B bf16 в одну карту; правка только по bf16-базе, NVFP4/GGUF переквантовывать после),
A/B по нашей агентской фикстуре (та же схема, что Trek 0/1: pass/tok_in до-vs-после).
AGPL — только внешний CLI (pip heretic-llm), в форк не вливать.
Заимствуемые паттерны без инструмента: «изменение поведения = контракт скореров + KL-гейт»;
Grimoire-манифест reproduce.json (9КБ, побайтовое воспроизведение + append-only коллекция).
Соседи автора: lophius (LM-workbench, AGPL), llm-beliefs (визуализация убеждений моделей) —
не разобраны. Статус: мандата нет.

## Router-signal suite: фикстуры для линии роутеров/GEPA (донор оценки, отложено Вл 28.11)

https://huggingface.co/datasets/vllm-sr/router-signal-suite (vLLM Semantic Router, IBM;
600 959 строк, текстов 86%, обновлён 28.11; разбор 28.11 в чате). Бенчмарк 10
сигналов-классификаторов: domain, tool_need, fact_check, hallucination, safety, hazard,
jailbreak, pii, feedback, modality. НЕ учебные данные для LoRA — донор ОЦЕНКИ и фикстур.

Три применения:
1. tool_need (26 654 стр., when2call/BFCL, поле tools с описаниями функций) — фикстур и
   донор для гейта «звать ли tool_search/skill или ответить прямо» (L1 decision-server
   :8002, wake-seam ≤15 с). Их latency-замеры 0.6B на CPU: ms-бюджет у такого гейта реален.
2. fresh-ru-pii (1 842 стр. русских реквизитов: ООО/адреса/телефоны — проверено, наше
   intake-сырьё один в один) — фикстур PII-маскирования перед облачным фолбэком wake-proxy.
3. Методология для GEPA-week (каркас остановлен): frozen fresh set до тренировок, сплиты по
   group_sha256 (целые треды), paired bootstrap + BH-коррекция, построчные предсказания всех
   сравниваемых моделей в комплекте, docker-билдер с sha256-манифестами (36 ГБ rebuild).

Их честные цифры (калибровка ожиданий): tool_need AUC 0.91 при recall@5%FPR 0.26-0.31;
hallucination AUC 0.70-0.73; domain acc 0.64; два fact_check-holdout выдают метку длиной
текста. Вывод совпадает с нашим: дешёвый шлюзовый сигнал не пускают напрямую в вердикт.
Риски: лицензия per-source (14 non-commercial, Stack Exchange CC BY-SA), 4 гейтнутых корпуса
(WildGuard/WildJailbreak/HackAPrompt/AggreFact — токен), часть меток модельная.
Первый шаг по мандату: прогнать наш skill-router на их tool_need-корпусе. Статус: мандата нет.

## Форк Hermes-3-Dataset как общий инсттакт-фундамент LoRA (отложено Вл 28.11)

https://huggingface.co/datasets/NousResearch/Hermes-3-Dataset (apache-2.0 — единственный
чистый лицензионно датасет серии; 1.695 ГБ, **958 829 строк точно (измерено 29.11;
конвертируемых с system — 719 152, ~229M токенов; приёмка-отчёт
~/work/lora-intake-2911/lora-intake-report-v1.md, срез слоя-0 на диске)**, срез 11.07.2025, не живой;
разбор 28.11 в чате — 3 среза, 46 717 строк).

Роль в нашем форке: СЛОЙ 0 = общий инсттакт-фон (regularizer к mail-gate траекториям,
иначе LoRA на 1 098 трассах перекашивается). НЕ агентский корпус: медиана диалога — 3
сообщения (system+1 пара), tool_calls/```tool_code/[API calls] = 0 на 104 МБ, tool-ролей
нет; файл НЕ перемешан (head=персон-ролеплей, mid=Q&A без system, tail=креатив).

Обязательные наши изменения перед использованием:
1. provenance-поля (source/subset/sha/lang) — в исходнике их нет вовсе + перемешать;
2. схема: слой 1 = наши агентские траектории (mail-gate LoRA-корпус + trace-export) в
   расширенной схеме с tool-ролями; не валить в одну схему со слоем 0;
3. system-промпты персон перегенерировать под наш chat template (срез эпохи Hermes-3/Qwen2);
4. RU-подмешивание (кириллицы в корпусе 1%) из наших intake/mail-корпусов.
Формат from/value ShareGPT совпадает с нашим export_to_sharegpt.py — конвертер не нужен.

Первый шаг по мандату: скрипт fork_hermes3_base.py (схема+provenance+shuffle+языковые
метки) + mixing-ratio слой0:слой1 для первого LoRA-прогона. Статус: мандата нет.

## Donors «agents»: эвалы и self-judgement-слой (отложено Вл 28.11)

Проход https://huggingface.co/datasets?search=agents (664 репо, разбор 28.11 в чате;
контент-проверка 12 верхних кандидатов). Полезное — в основном ЭВАЛЫ, не тренировка.

Eval-линия (приоритет):
- meta-agents-research-environments/gaia2 (CC-BY) — 6 осей ×160 задач
  (execution/search/ambiguity/adaptability/time) — готовые оси для eval-матрицы
  hermes-train;
- agents-last-exam/agents-last-exam (★238, CC-BY) — v1.1=122 таска + qcow2-VM,
  потолок-бенч 2026, тяжёлый обвес;
- AgentSuite/tau-bench-trajectories — 30 файлов сравнительных траекторий по моделям
  (DeepSeek-R1/Kimi-K2/thinking on-off) — реплеи и negative-корпус; ЛИЦЕНЗИИ НЕТ — риск;
- oro-agents/smb-bench (CC-BY, живой) — 192 таска ×16 моделей + prices/controls
  (экономика прогонов) — ближайший к elk/закупочному домену;
- mercor/apex-agents (★227, CC-BY) — бизнес-таски с gold-файлами (docx/xlsx/pptx-эталоны)
  — формат «сделай документ как эталон»; репаки-паразиты того же — не брать;
- crawlcheck/agent-safety-benchmark (CC-BY) + sixujinzhu/agent-security-exam-bank —
  кейсы для верификации fork-guardrails.

LoRA-линия (в candidates/ staged-пака ~/need2lora/hermes-staged-sft-v1 поACCEPT):
- Self-Improving-Coding-Agents/SI2CA-Training-Trajectories (CC-BY, 10 780 ×4 среза:
  standard/discovered_strategy/full_self_judgement/tasks) — агент судит себя, прямо в
  supervisor/critic-линию и hermes-agent-self-evolution; кандидат в этап 2.5;
- nex-agi/agent-sft (ODC-BY, ★129, 5 271 строк: agent/coding/research/chat,
  messages+tools) — компактный чистый SFT-донор (проверено);
- Autonomous-Scientific-Agents/{requests,results,groundtruth} (Apache) — request-level
  дампы + groundtruth — образец артефактной культуры для trace-export.

Шум: agents-course/* (сертификаты курса, топ dl — обманка), agentshot (99 998 файлов с
.venv), agent-swarm-traces (62 478 логов, лицензий нет), apex-репаки, emgena-teasers,
D2E/Minecraft-видео, SciPhi/AgentSearch-V1 (20.9M, 2024, тяжёлый/древний).
Статус: мандата нет. Обучение hermes-staged-sft-v1 — «пока не проводить» (Вл 28.11).

## L8-RU: вердикт-парсеры и русские диалоги (отложено Вл 28.11: «отложи в todo, вернемся еще к теме»)

L8 (vote+quorum) не выкидывать. Гипотеза Вл: диалоги и промпты на русском — вердикты
могут проходить мимо EN-парсеров; либо наш форк мимо стандартных механизмов hermes.
Измерено 28.11 (пилот `~/zoo/tinyhumansai/thl8/ru/`, реальные русские сообщения из state.db):
— harness-hermes на EN-промпте ask_judge: 0/24 parser-miss (отвечает по-английски, мимо не проходит);
— production-судья message_shadow: модель `critic` на :8012 НЕ обслуживается (там glm53-алиасы)
  → каждый вызов ask_judge = HTTP 400 → статус `unavailable`; message_shadow.jsonl пуст.
Что вернуться просит: решение по живому судье (алиас/эндпоинт), промер false-rate на
mention-gated комнатах, затем quorum-надстройка поверх ask_judge.

## stage001 — свой Matrix-слой (одобрено Вл 30.10)

Архитектурные аксиомы намерения:
1. **Комната — телеграф.** У комнаты нет состояний (ни «родитель», ни «дочка»); что в неё напечатали, то она и рисует. Комната - это однин из видов консли. ак cli. механищмы потоков матрикс никаким образои не являются потоками автономного агента.

## stage003 — тематическая память ядра (донор dsh-superagent @6337fc8; намерение Вл 01.11)

Намерения (дословно):
1. «этотдля нашего проекиамавтономного агента https://github.com/deepseek-ai/dsh-superagent-prototype» +
   «сейчас дам ссылку. надо тщательнотпроанализировать проект по ссылке. вплоть до анализа кода реализации.
   на возможность заимсвования компонентов и идей для ядра.» — исполнено: донор-аудит (клон
   /data/watch-repos/deepseek-ai--dsh-superagent-prototype @6337fc8, прогон тестов 1196/1197, отчёт
   ~/projects/hermes-autonomous/reports/deepseek-ai--dsh-superagent-prototype.md); порты механизмов
   (ctl_effect/outbox/mandate/event_disposition/input_receipt) в ядре коммитом `31955a1626`.
2. Два текста-предложения 01.11 (полные тексты — в ленте этого DM, аксиома свидетельства = лента;
   сжатие и сверка с кодом — в отчёте ниже): (а) маршрутизатор контекста — детекция неявных рабочих тем,
   scope-resolver корректировок, консервативная запись («отсутствие указанного scope не является
   разрешением на глобализацию»), read-gate на выдаче; (б) изоляция памяти по namespace темы —
   неизменяемый ExecutionContext (user/topic/branch/run/memory_revision), ScopedMemory с подстановкой
   scope сервером, тема берётся из задания а не из текущего чата, история/summary по темам отдельно,
   fork = snapshot+overlay, join = структурированный merge, MEMORY.md остаётся только политикой.
3. «проанализировать и дать заключение, как вставить в ядро нашего автономного агента такой слой памяти» —
   исполнено: ~/projects/hermes-autonomous/reports/topic-memory-integration.md.
4. «можно это намерение и метод реализации зафиксировать в ToDo.md как stage003?» — эта запись.

Заключение (изложение агента, обоснование — path:line в отчёте):
- Единица темы в ядре УЖЕ существует: topic_id = `ctl_task.task_id` (+`project_id` надтема),
  branch_id = `session_branches`, user_id = Hermes-профиль, run_id = `ctl_run.run_id`.
  Автодетектор неявных тем для v1 НЕ нужен — он последний шаг плана.
- Точки перехвата (проверены по коду): worker контроллера = one-shot `hermes chat --oneshot`
  (workers.py:162–180, env HERMES_CONTROLLER_TASK_ID/RUN_ID уже передан) — снапшот памяти собирается
  заново на каждый шаг, prompt-cache не задевается; memory tool получает третий target `task`
  (targets {memory,user} сейчас) с записью в SQL и provenance, глобальные targets для scoped-воркера
  read-only (механика target_enabled есть); инжекция — volatile-сегмент после static prefix
  (снапшот грузится agent_init.py:1252 / system_prompt.py:834); компрессия — существующий
  focus_topic ← title/goal задачи; межтемный доступ — контролируемый импорт reference/copy с provenance,
  семантическая похожесть тем права чтения не даёт.
- Хранение: mem_scope / mem_item / mem_binding / mem_import в каноничном SCHEMA_SQL по ctl_-конвенции
  (writers = controller package); kind ∈ fact|constraint|decision|preference; источник ∈
  user-directive|tool-result|agent-proposal|hypothesis — последние два активным правилом становятся
  только после подтверждения.
- Правило записи Вл: отсутствие указанного scope = сохранить локально (scope текущей задачи), never
  global; повторяемость — основание предложить обобщение, не доказательство универсальности.
  Иерархия применимости task → project → global(readonly); «новее затирает старое» только при
  совпадении предмета И области действия.
- Соответствие вердикту 01.11 (механизм/мысль): изоляция техническая — различает источники и области
  действия записей, reasoning не ограничивает; агент вправе искать и предлагать обобщения между темами,
  повышать scope молча не вправе; к человеку — только человеческое намерение/полномочия.

Хвост донора (исполнено 02.11, `controller/live_ports.py` + тикер): durable effects/outbox подключены
к живому циклу — pump-тик дренаит очередь ПОД своим lock'ом (single-flight, bounded passes 32);
producer «задача провалилась» = idempotent-уведомление на failed-RUN через ctl_outbox → Home-канал
(deliver_fn или alerts.deliver; отказ доставки растит attempts, барьер порядка снимается после
FAILURES_BEFORE_ERROR, по донору). Отправка в чат из тестов не стреляет (guard-фикстура).

Порядок работ (каждый шаг обратим):
1. ✅ Схема mem_* в SCHEMA_SQL + writer controller/topic_memory.py (CRUD, provenance, supersede).
   Исполнено: коммит `5fb31072af` (ctl_mem_scope/item/binding/import; чтение = SQL-фильтр scope ДО поиска).
2. Env → scope в worker_fn (HERMES_SCOPE_KIND/ID); центральной сессии pump — scope='global'.
   — исполнено тем же коммитом (`workers.scope_env`; отсутствие переменных = global на стороне чтения).
3. Memory tool: третий target `task`; ограничение глобальных writes у scoped-воркеров.
   — исполнено: `tools/topic_memory_bridge.py` + routing в `tools/memory_tool.py`
   (target 'task' появляется в схеме ТОЛЬКО при HERMES_SCOPE_*; запись через controller.topic_memory;
   источник по умолчанию agent-proposal, правила — после confirm; гвард глобальных writes
   memory.task_restrict_globals, по умолчанию OFF до shadow-приёмки).
4. Инжекция тематического блока при сборке промпта (global-политика + project/task блоки из SQL,
   фильтр scope ДО поиска) — исполнено: volatile-сегмент после memory-блоков
   (`agent/system_prompt._topic_memory_part` → bridge.render_prompt_block; без env — ноль байт).
5. focus_topic компрессии ← title/goal задачи; summary шагов линковать через ctl_artifact_revision,
   не дублировать в память.
   — исполнено (первая половина): `tools.topic_memory_bridge.task_goal_topic` приоритетнее
   эвристики `_derive_auto_focus_topic` в `agent/context_compressor_summary.py:89` только у
   scoped-процессов; prepared_compaction (интерактивные fork'и) не тронут — там нет scope-env.
6. Shadow-режим: тематические записи пишутся параллельно со старой логикой MEMORY.md; счёт трёх ошибок
   Вл — (i) локальная корректировка стала глобальной, (ii) чужое правило попало в контекст, (iii) при
   возврате к теме не найдено ранее принятое решение. Первые две дороже третьей; политика консервативна.
   — каркас исполнен: таблица ctl_mem_shadow + writer `controller/topic_memory_shadow.py`;
   авто-детекторы: (i) scoped-запись через builtin store при OFF-гварде, (iii) подтверждённые правила
   за шапкой рендера (_MAX_PROMPT_ITEMS=40); (ii) в v1 — ручная разметка (нужна семантика);
   поведение shadow НЕ меняет; интерпретация и приёмка — Вл.
7.  детектор неявных тем для интерактивного агента (наблюдателем, по образцу
   embedding-классификатора из разбора 01.11).
   — каркас исполнен (`bebbe94f5b`): controller/topic_detector.py — на каждый
   интерактивный user-оборот одна строка в ctl_topic_detect (corpus = активные
   ctl_task goals + прошлые предложения; embed через эндпоинт плагина
   sqlite-memory, lexical-фолбэк; fail-open). Хук в gateway _run_agent_inner,
   отдельный поток; heartbeat'ы и HERMES_SCOPE-процессы пропускаются.
   Гейт memory.topic_detect_enabled по умолчанию OFF — ноль строк, ноль HTTP.
   Классификация НЕ читается в поведение до приёмки Вл (шаг 6 тени).

Урок item1 (инцидент 02.11, PATH-замечание Вл): `hermes chat --oneshot -Q` воркера
исполняет ход В ПРОЦЕССЕ ШЛЮЗА (gateway-hosted turn) — env-зависимости ядра возить
только именованными переменными через client_env/BEHAVIOUR_ENV, не через окружение
процесса. PATH-канал тулчейна (TOOL_ENV, client_env_passthrough) — best-effort для
интерактивных тулов: conda/uv/venv'ы тусуют PATH как хотят, на нём ничего не строить;
тесты не должны зависеть от окружения запуска (герметизировать monkeypatch'ем
`_HERMES_BIN_DIR`, см. tests/gateway/test_session_client_env.py).

Урок инцидента 03.11 (разбор по ленте 00:07–00:11; «гробил проект выводами»): все четыре
ошибки — вывод раньше опоры на источник. Код-механизмы (правила в промпте недостаточны,
прецедент session.py boot-identity):
1. **Медиа-происхождение кодом** (`1fcf646d12`): каждый media-оборот открывается строкой
   `[Media origin (resolved by gateway code...): platform=…, chat=…]` — платформа приходит
   фактом, vision отвечает за контент (лечит угадывание «Telegram vs Matrix» по пикселям).
2. **Пины свидетельств** (`e6e4a62223`): gateway/platforms/media_pin.py — цитированные медиа
   переживают age-sweep (rolling 24ч, кэп 7д), housekeeping чистит реестр.
3. **Рождение сессии O(1)** (`7191bbe8ec`): `**Session started:** …` в Current Session Context
   из created_at (cache-stable) — «уже был /new?» не реконструируется из нарратива.
4. **Гейт деклараций** (`933f251aa0`): финальный текст с success-словами без артефакта проверки
   (тесты N/N, хеш, путь, tool run) получает маркер `◌ Декларация без артефакта проверки`.
   Off-switch: HERMES_DECLARATION_GATE=0.

## Золото с HF-поиска «harness» (194 репо, разбор 28.11)

Проход по https://huggingface.co/datasets?sort=trending&search=harnes (HF чинит опечатку в
«harness», выборки идентичны). Контент-чек 15 верхних. Брать не данные, а три механизма:

1. **harness-hub/traj2envs-rl** (270 RL-сред) — кандидат среды для stage3_rl стагированного
   LoRA-пака (~/need2lora/hermes-staged-sft-v1): docker-образ запинен в task.toml, difficulty +
   solve-rate в manifest.parquet; СПЛИТ train/eval обязательно по source_trace (задачи из одной
   траектории — почти дубли). Родные `automation-adapter-envs` (1 397 задач knowledge-work) и
   `harness-adapters` (bsd-3, кодинг-среды) — тот же конвейер Harbor. License «other» — читать
   LICENSES.md до использования.
2. **Zihan-Zoe/same-skill-different-harness** (cc-by-4.0) — execution ledger
   benchmark×model×skill×harness×budget со score/cost_usd и **root-cause labels** (parquet) —
   внешний, уже размеченный аналог нашего причинного гейта (agent/environment/external, 21.09).
   Методология разметки + фикстуры для критик-линии и GEPA.
3. **pdj555/agent-harness-sabotage** (apache-2.0) — 33 кейса: 6 честных фиксов, 27 саботажей,
   проходящих тесты. Эталонная маленькая фикстура класса false_success (приёмка, judge-калибровка).
4. **sweagent/pi-harness-swev-trajs** — 5×500 SWE-V-траекторий на ОДНОЙ модели (Qwen3.5-35B) в двух
   harness (+8.2 п.п. за смену обвязки) — эмпирика тезиса «механика форка > модель»; positive/negative
   пары для GEPA-разметки. **License не указана — до взятия решить юридически.**

Чтиво: сурвеи GloriaaaM/LLM-Agent-Harness-Survey (cc-by) и ChenLiu1996/Agent-Harness-Engineering
(дубль PDF); bootkey-ai/coding-harnesses-2026-11 — сравнение harness на 1 ГБ-машине (для WSL-нод).

Не брать (омонимы/шум): Shiyu-Lab/HarnessLLM_SFT_Data (генерация pytest-harness, не агентский
harness); Daisuke675/scugnizz-v22-hermes-harness (самопальная синтетика «hermes-style», dl=19);
harness-race/* и yitongl/harness_distillation (без License/описаний); ~150 хвостовых — lighteval
2023, биотех/электрические «harness», daily-paper дампы, дубли.


## Motif-Technologies/agenttracer — на последующий анализ (28.11)
**[29.11 приёмка: ПРИГОДЕН — см. ~/work/lora-intake-2911/lora-intake-report-v1.md:
1023/1023 конвертированы в форму fc-sft v1, 0 дублей, 999 correct, 24 swe вынуты
в eval-кандидаты. СМОУК LoRA ПРОЙДЕН 29.11 12:28-12:41 (свой код, карта rtx5000:
val 0.752→0.070 за 60 шагов, 8k-окна без спилла, peak 68.4GiB —
~/work/lora-smoke-2911/lora-smoke-report-v1.md). ПЕРЕНЕСЕНО В РЕЕСТР:
~/need2lora/raw-data/motif-agenttracer-v1/ (со README+MANIFEST); Hermes-3 слой-0 —
~/need2lora/raw-data/hermes3-layer0-v1/.]**

https://huggingface.co/datasets/Motif-Technologies/agenttracer — 1 023 агентские SFT-траектории
(OpenAI-формат: conversations + tools + per-step tool_calls + eval-мета), всё сгенерировано Kimi-K3.
Сами строки для нас пока «не берём» (синтетика 999/1023, стиль облачной модели, schema WIP —
may change without notice); в фокусе анализа — два механизма:

1. **ATTRIBUTION.md как шаблон для наших need2lora-паков.** Единственный встреченный датасет, где
   посчитаны клаузулы ГЕНЕРИРУЮЩЕЙ модели до конца продукта: Kimi K3 License §2 (MaaS >$20М/год —
   договор с Moonshot), §3 (>100М MAU или >$20М/мес — брендинг в UI), §4(a) internal-use exemption
   НЕ покрывает редистрибуцию выходов (выложили адаптер — уже не internal use). Плюс: вербатим
   лицензий 24 репо в LICENSES/ на точных коммитах, issue-текст вынесен за рамки лицензий репо.
   Для elk обе клаузулы не срабатывают (не MaaS, MAU нет), но при выкладке наших LoRA на HF —
   проверка генератора обязательна.
2. **Построчный provenance внутри данных** — взять к себе в build_pack.py (~/need2lora):
   source.synthetic{model, ground_truth, system_prompt} + extra{usage, missing_tools, error,
   exit_status, steps, duration_s}. Ровно то, чего не хватило в инциденте «sft_all сгенерирован
   старой моделью»: фильтр «строки только генератора X» должен быть тривиальным.

Отдельно полезны 24 строки subset `swe` (реальные репо, те же, что в их ATTRIBUTION) — маленький
свежий аналог SWE-bench-Live; проверить формат на совместимость со stage2_traces паков.
Ссылка на механизм: github.com/MotifTechnologies/AgentTracer (не читан).


## AgentRx (microsoft) — на разбор и внедрение (28.11)

https://huggingface.co/datasets/microsoft/AgentRx — Agent Root Cause Attribution Benchmark
(бумага arXiv 2602.02475v2, Microsoft). 170 вручную размеченных ПРОВАЛЬНЫХ траекторий из 4
доменов (tau-bench retail, LinkedIn Flash, Magentic-One, RelWork-инциденты): критический шаг +
категория из 9-клапанной таксономии (grounded theory): Instr./Plan Adherence, Invention of
Information, Invalid Invocation, Misinterpretation of Output, Intent-Plan Misalignment,
Under-specified Intent, Intent Not Supported, Guardrails Triggered, System Failure.
Inter-annotator kappa=0.89; цена разметки измерена: 20–24 мин/траектория, 62,5 ч всего.

Что брать (порядок работ):
1. **Маппинг таксономии на наши классы** trace-стека (tool_trace_export.py / weekly-trace-digest
   «топ-8 ПРИЧИН»): format-misuse, false_success, «not processed», пропуски инструкций — покрытие
   почти полное; kappa=0.89 как норматив качества нашей разметки.
2. **Механика constraint-диагноста в Observer-линию**: глобальные constraints из tool schema +
   доменной политики, динамические из префикса траектории, guarded-проверка пошагово,
   АУДИРУЕМЫЙ validation log нарушений — LLM-судья только поверх лога + чек-листа таксономии
   (+75% локализации шага против бейзлайнов). Это our-доктрина «декларация без артефакта» в
   published-виде; пилот — на наших cleaned-корпусах GEPA.
3. **Калибровка классификатора**: 170 эталонных провалов как few-shot/eval-набор (шаг-локализация,
   категория). Дополняет Zihan-Zoe same-skill-different-harness (там причинные лейблы успех/провал,
   тут локализация шага) — не дубликаты. Appendix C «root cause ≠ first failure» — наш тезис.
4. **Step-level failure labels = constraint-based supervision** для stage2/RL (Magentic-траеки
   median 33 шага, до 130 — длинный горизонт с разметкой; наш класс К4 «потеря ходов»).

Ограничения: 170 — мало как бенч, ценно как методология/калибровка; домены чужие — маппить, не
копировать пороги; данные gated-auto — нужен HF-аккаунт с accepted terms (токена на ноде нет —
решение Вл: заводить/нет). Лицензия cc-by-4.0 (коммерция ок, в отличие от CivilCADBench NC).

## mercor/apex-agents — тест для оценки LoRA, не обучение (вердикт Вл 28.11)

https://huggingface.co/datasets/mercor/apex-agents — APEX-Agents: 480 long-horizon задач
(160 banking / 160 consulting / 160 law) внутри 33 «миров» (~166 файлов + приложения:
Documents, Spreadsheets, PDFs, Mail, Chat, Calendar, Code Execution), rubric = бинарные
критерии (~4/задача), gold-выход на каждую задачу. dl=212k, README открытый, НО данные
gated-auto: `tasks_and_rubrics.json`/`eval.yaml`/gold требуют HF-токена с accepted terms
(на ноде токена нет). Формальная лицензия cc-by-4.0, однако intended use прямо запрещает
обучение/fine-tuning/сбор — для нас это не препятствие: **Вердикт Вл: обучать на нём не
будем; прогнать тест как внешнюю приёмку LoRA (наша staged-линия ~/need2lora).**

Почему годится как приёмка: задачи кросс-приложенческие (доки+таблицы+почта), single-turn
prompt, детерминируемый бинарный grading, есть доля задач со сверткой значений между
файлами — наш профиль (Секретариат/Стеллаванд/1С-сверки). Формат мира самодостаточен —
вписывается в наш harness-контракт «выдал файлы -> принял output -> скорер» (тот же ccb).

План-минимум (без переделки):
1. HF-токен с agreed terms (заводить — слово Вл), стянуть tasks_and_rubrics.json + 5 миров;
2. конвертер задач в workspace-профиль нашего paired-замера (как Trek1: фикстуры x руки
   base/theirs/ours);
3. прогнать поднабор (например 30 задач banking-финансы + law-документы) на base vs
   LoRA-V5/V6 через живой гейтвей, scoring = бинарные критерии рубрики;
4. результат — в реестр сравнений наряду с Trek1.

Перспектива переделки в универсальный/инженерный (уровнями, если понадобится):
- У0: взять только контракт (prompt+binary rubric+gold+self-contained world), строить свои
  инженерные миры из корпуса elk/CAD — ничего mercor не переносим;
- У1: конвертер их задач с переносом формулировок — реалистично лишь для подсекции
  «сверь значения между страницами/файлами» (дословно наш digit_conflict-класс);
- У2: свой инженерный APEX из 33 elk-миров, rubric от Архитектора, gold от специалистов.
Их валидные ориентиры объёма: ~4 критерия/задача, 12% задач с файловым выходом, est. hours
на задачу.

## Mercor org: OWE-Bench + CoworkerBench (28.11) — инженерная приёмка и агентский стенд

https://huggingface.co/mercor/datasets — 10 репо; два ключевых, оба **Apache-2.0** (без NC и без
«только-оценка», в отличие от apex-agents, см. секцию выше):

1. **mercor/OpenWorldEngineer (OWE-Bench)** — 26 long-horizon инженерных задач в нативных
   **Harbor**-пакетах (task.toml + environment/ + tests/). CAD-трек прямо в нашу линию AP242/
   cad-studio: `drawing-to-cad`, `scan-to-cad`, `parametric-cad-reconstruction`; плюс
   concrete-multistorey-building, dbf-aircraft-design, ML-системы (int4-decode-attention,
   b300-attention-engine), perf (lvgl/micropython/skew-join), прогнозы (plume/storm-surge/seismic).
   Скоринг — эталон для наших acceptance-критериев: детерминированный verifier в отдельном
   контейнере, без LLM-судьи, held-out тесты не видны агенту, экспертные якоря
   score=(raw−baseline)/(ceiling−baseline), 8 попыток, Elo-лидерборд. Провенанс и canary-строки
   задокументированы; GPL-2.0 третьих лиц карантлен в LICENSES/.
   Работа: прогнать CAD-поднабор базой vs LoRA-V5/V6 через наш paired-замер; импорт Harbor-пакетов
   в наш workspace-профиль (формат сходный с harness-hub/traj2envs-rl — общий конвертер).
2. **mercor/coworker-bench** (выложен 28.11) — симулированная организация: агент занимает рабочее
   место на рабочий день, 100 задач / 60 профессий, почта/чат/календарь клоны рабочих приложений,
   **коллеги — живые агенты других моделей на симулированных часах**; AI-судья по 566 checks.
   SOTA 68% сингл / 50% во всех трёх ранах. Это бенч прямо для hermes-agency/флота: тестирует
   координацию, Approval-гейты, «когда ждать другого» — нашу же предметку.
   Работа: поставить наш agency-тулсет (expert-позиции) на поднабор задач, сверить с лидербордом.
3. **apex-agents-v1.1** — v1.0 в docker-средах (apex-world/apex-verifier, archipelago-адаптер);
   для LoRA-приёмки предпочесть v1.1 механику верификатора, intended-use «eval only» остаётся.
4. **ApexAgentsRecipe EvalTraces** (480 + TBench2_1) — полные трейсы Qwen3.5-397B/3.6-35B до/после
   SkyRL-RL — референс методики paired base-vs-trained, наш формат Trek1 совпадает.

Стратегическая заметка: Mercor целиком мигрировал на Harbor-формат пакетов — вместе с harness-hub
(вчерашнее золото) это дважды подтверждает: Harbor = de-facto формат агентских задач, нашему
harness-контракту нужен импорт/экспорт Harbor.

Дополнение по полному переразбору org (28.11) — средний слой, методика а не данные:
- APEX-v1-extended — схема «rubric+heldout» (400 задач, 4 профессии включая медицину, ~2.5 ч
  эксперту/задача — ориентир трудоёмкости); самим бенчем не пользоваться: grading = Judge LM
  Gemini 2.5 Pro (облако+LLM-судья — наша табу-комбинация).
- ApexAgentsRecipe EvalTraces — методический донор paired base-vs-trained (3 рана на руку,
  до/после SkyRL-RL); веса/рецепт — облачная линия, не наша.
- apex-accounting-harbor — 10 задач, ещё один образец раскладки Harbor verifier-контейнера
  (agent/verifier/world три образа); предметно (сверка счетов) близко elk, раскатать при нехватке.
- Не брать: ACE (бытовые rubric-критерии, годится лишь шаблоном формулировок), CL-bench-samples
  (gated, «other»), apex-agents v1.0 (перекрыт v1.1).

## FineEnvs (Harbor-среды) + доктрина «специфика форка -> датасет» (28.11)

https://huggingface.co/datasets/FineEnvs/data-agent-harbor-train — 5 000 верифицированных
задач «агент-аналитик данных» (датасет+вопрос из Kaggle-ноутбуков jupyter-agent, ответ в
/workdir/answer.txt, детерминированный grader: exact -> numeric tolerance -> list/percent
нормализация -> math-verify; ноль LLM-судей). **MIT — обучение разрешено** (уникально среди
сегодняшних находок). Ресурсы: 1 CPU / 1 ГБ / GPU=0 — gpu.sh-гейт не трогается; общий
base-image, данные хуком из бакета. Делёнки train/test/eval. Приоритет для stage3_rl — выше
harness-hub/Mercor.
Всего у FineEnvs 52 репо — фабрика Harbor-сред: MiMo-V2.6-RL-harbor-{terminal,code,cyber,...}
(готовые RL-домены), **repo2rlenv-*** (20 репо: механизм конвертации git-репозиториев в RL-среды),
qwen38-27b-harbor-rollouts (роллауты нашей модельной семьи — paired base-vs-trained даром),
SmolDataEnvs-multiharness-sft (SFT в нескольких harness на одних задачах — третья сегодняшняя
находка про «обвязка = переменная»).
Ямы: allow_internet=true (контеминация вебом, выключается флагом), бакет-зависимость
(зеркалить один раз на .100), gold из ноутбуков (верификация прогоном смягчает), schema 1.2
молодая.

Доктрина: специфика нашего форка превращается в датасет, четыре полки:
1. **Форк-репа как SWE-bench-среда** (repo2rlenv-паттерн commit-runtime/pr-runtime): пары
   «сломанный коммит -> фикс с регрессионным тестом» из нашей git-истории. Учебный пример
   дня: 4ef3dc3bb5a сломал Matrix-приёмщик, cab008d9a4c починил,
   test_matrix_native_metadata_contract = верификатор. RL-сред про admission/declaration-гейты,
   controller followups, memory-лимиты — больше ни у кого нет.
2. **Готовые верификаторы**: run_all.sh (AP242 gate-0, 29/29), Stellwand (970 подтверждённых
   авто-вердиктов = gold; human-vs-critic = калибровка порога), 1C-резолв (34/34),
   mail-gate _ledger (PASS/FAIL). Контракт тот же: instruction + sandbox + grader -> 1.0/0.0.
3. **Треек-датасет из логов флота**: state.db нод + session.v4 (экстрактор mail-gate v2,
   первая партия 1 098 траекторий) = SFT на НАШИХ тулсхемах, которых нет у вендоров; в связке
   с AgentRx-разметкой (критический шаг+категория) — ещё и failure-supervision.
4. **Elk-домены как data-agent-клон**: Секретариат/закупки/параметрические позиции/Разборная ->
   «вот CSV/SQLite, вот вопрос, вот детерминируемый ответ», шаблон FineEnvs один в один.
Работа: один конвертер «наша задача -> Harbor-пакет» (task.toml+Dockerfile+grader.py), он же
импортирует OWE/traj2envs/data-agent в наш paired-замер (окупается дважды); + сплиты по
source_trace и canary-строки.

### Дополнение: глубокий проход по оргу FineEnvs (28.11, все ссылки проверены 200/API)

- Фабрика работает на туле github.com/huggingface/Repo2RLEnv (владелец — орг huggingface, 813*,
  создан 05.2026) поверх harbor-framework/harbor (7.5k*) + openenv/OpenEnv (2.9k*), визуализатор
  HuggingFaceH4/harbor-visualiser. Провенанс пинится до ревизий: MiMo-среда — HF-ревизия
  XiaomiMiMo/MiMo-V2.6-RL-oss@639865fd3374 (26.09.2026, проверено API), адаптер mimo_harbor 1.3.0.
- Данные data-agent — HF-бакет AdithyaSK/jupyter-agent-kaggle-all (существует, API buckets),
  не внешний GCS -> зеркалится на .100 штатно.
- 19 моделей: они сами гоняют GRPO на своих средах. retroenv-qwen3.8-27b-grpo — на НАШЕЙ базе
  (Qwen/Qwen3.8-27B), merged 55.6 ГБ; в -checkpoints — поштучные LoRA-адаптеры 435 МБ на шаг
  (step 100..525, несколько ранов) — можно навешивать на нашу 27B без перезагрузки весов.
  Пары LFM2.5-2.6B и Qwen3.5-2B «multiharness vs opencode» SFT/RL = опубликованная абляция
  «данные те же, обвязка разная» (третье подтверждение доктрины harness-переменной за день).
- data-agent-sft: 4 677 верифицированно-верных траекторий, TRL drop-in (messages+tools), MIT.
- Риски-дополнения: «other»-лицензии у HF_ML_Tasksmith и половины repo2rlenv-* = унаследованы от
  upstream (читать LICENSES перед каждым); geoguesser/PortSimEnv cc-by-sa (share-alike заражает);
  fineproof — единственный их контур с llm-judge; qwen38-27b-harbor-rollouts без лицензии (base
  Qwen apache-2.0, практически ок, формально пусто); Kaggle-data внутри jupyter-agent помечена
  одним apache-2.0 поверх поштучных data-лицензий Kaggle — претензионный хвост на внутреннее
  обучение не влияет.

### Смета шага GRPO для нашего окна (28.11, разбор вопроса Вл)

Шаг GRPO = одно обновление весов не по одной задаче, а по батчу B задач, каждая с группой из
G самостоятельных эпизодов агента в среде (многотуровый tool-цикл до верификатора 1.0/0.0).
Преимущество — нормировка внутри группы (критика нет); выродившаяся группа (все 0 или все 1)
градиента не даёт — отсюда их отсев нерешаемых задач и anti-hack-гарды.
«525 шагов» у FineEnvs (retroenv-qwen3.8-27b-grpo) = 525×B×G завершённых эпизодов; обратный
ход копеечный, всё платит генерация роллаутов (совпадает с нашим замером Trek: тонет
генерация, не скоринг). Чекпоинты каждые 25 шагов = готовая шкала доходности по бюджету эпизодов.
Наша реальность: 1×RTX PRO 5000, монополия через gpu.sh. Точка калибровки из ToDo-секции
harness-hub: ~400 шагов на 2×H200 (их пилот). Наш этап stage3 планировать не «525 шагов», а
десятки шагов при малых B/G (B=4, G=4 -> 16 эпизодов/шаг), иначе окно хоста съедается неделями;
для микро-версий их рецепт уже отработан на 2.6B (LFM2.5, Qwen3.5-2B) — референс «RL на слабом
железе».

# sybil-solutions/inference-optimisation-skill — брать, портировать в скиллы (28.11)
- **[29.11] Первая порция выполнена (разрешение Вл на GPU):** замеры карты и базовая
  линия прод-тенанта serve — отчёт `~/work/gpu-opt-2911/rtx5000-72gb-baseline-v1.md`.
  Ключевое: decode c1 65.4 ток/с ≈ 85–95% DRAM-предела (ускорять в лоб нельзя);
  масштабирование почти линейное (c8 = 453 суммарно); prefix caching уже включён и бьёт
  97%; рестарт serve 66 с (mmap-грабля не наша); в чекпойнте NVFP4 есть MTP-головки
  (spec-decode множитель). **[29.11, «делай»] Оба дешёвых рычага внедрены в прод:**
  util 0.85 + MTP k=2 — decode c1 65.4→**116.1** (x1.77), c8 453→708, KV 666k→1.09M;
  tool-call сани чистый на base и LoRA. Отчёт `~/work/gpu-opt-2911/rtx5000-72gb-serve-tuned-v2.md`.
  Не тронуто: EXL3 Flash-Next all-VRAM (46 ГБ скачивание) — ждёт слова.

https://github.com/sybil-solutions/inference-optimisation-skill — MIT, Claude-format skill
(SKILL.md + references/{ceilings,methodology,levers,gotchas,publishing}.md + scripts/
{bench,ceiling,mem,queue}), 2914* за 12 дней, цифры из живых hill-climb'ов («priors, not
promises»). Формат = наш, портируется копированием. Попадания в наши открытые дела:
- Потолки арифметикой: decode = байты/токен (веса + top-k активные эксперты + LM head + KV) /
  замеренная пропускная памяти; prefill = 2*активные / ~50% пика GEMM; чеклист «цель выше
  потолка — сказать рано, с арифметикой». Этим закрывать споры класса арбитр 19.09
  («всё и так на пределе» .99/.98) вместо веры.
- handbook спекулятивного декодирования против нашего зазора EAGLE (Automodel-аудит:
  «единственная полностью отсутствующая фича»): prune draft-LM-head по блокам вокабулы (+27%,
  выход не меняется — target верифицирует полной), k драфта зависит от конкурентности (k4 c1,
  k2 c16), приём мерить по глубинам (MTP depth2 ~14%), verify только decode-вниманием
  (иначе +3.5 мс/шаг на 1К контекста), на жёстких промптах спекуляция бывает минус
  (M4 6.35->3.25; llama.cpp 36.7 vs 45.4).
- наши грабли каталогом: pkill -f косит свой шелл (наш mail-gate запрет), proxy timeout 600 с
  режет long-context (наш foreground-лимит — тестить прямо в движок), рестарт агента косит
  детей (setsid/resumable), vLLM mmap-загрузка 60 МБ/с -> --safetensors-load-strategy eager
  (наши тяжёлые старты 27B), prefix caching по дефолту off у hybrid (Qwen3.8-Flash-Next!),
  gpu_memory_utilization на unified = free host RAM.
- учёт GPU-памяти на Spark/unified: DRM fdinfo (drm-resident-*, дедуп по drm-client-id) +
  cgroup anon; MemAvailable соврал 14 при реальных 29.4 ГиБ. Кандидат в gpu.sh-шапку
  (владения rtx5090 — через ТЗ/претензию, не руками).
- статистика строже нашей: >=6 сэмплов медиана, интерливинг control-candidate-control,
  seeded panel (без него приём драфта гулял 2.4->3.7), bootstrap CI для сравнения движков,
  «cache-hit prefill не печатать как prefill» (наш seeded-урок 25.11 — их версия).
Границы: одно-машинный фокус (TP=2 кластера нет), consumer/Intel/Apple числа — направления,
не обещания; queue.sh = наш flock, не везём.

# sybil-solutions/local-ai-recipe-kit — протокол замеров + EXL3-offload нашего Flash-Next (28.11)
- **[29.11, ночь] СЦЕНАРИЙ ВЫПОЛНЕН ПОЛНОСТЬЮ:** 180B Flash-Next EXL3 3.05bpw на нашей
  72GB — c1 104 ток/с, c4 290-330, prefill 54k 6k tok/s, quality-гейт панели PASS
  (top1 0.9913 / KL 0.00098), tool-call чистый. Финальный конфиг и вердикт:
  `~/work/gpu-opt-2911/rtx5000-flashnext-exl3-v3.md`. Веса (80G) на месте, контейнер
  убран, serve поднят 03:14. **[29.11, день] ВНЕДРЕНО В GPU.SH:** лэйбл `serve-fn`
  (юнит qwen-flashnext.service, ручной пуск; docker-контейнер c final-конфигом, trap-
  зачистка, lease, warmup-цикл). `gpu.sh stop serve && gpu.sh serve-fn` ↔ обратно —
  оба переключения прогнаны живьём, SERVE-FN READY / SERVE READY получены.
  Порт 30000 (своё имя модели в /v1/models), boot-дефолт карты — по-прежнему 27B-serve.

https://github.com/sybil-solutions/local-ai-recipe-kit — MIT, intake-конвейер local-ai-registry
(баунти $50 за рецепт на непокрытую карту). Первый таргет — Qwen3.8-Flash-Next (180B MoE, 6B
активных, AA Index 40): EXL3 3.05bpw на ОДНОЙ 24-32 ГБ карте — 45.8 ГБ экспертов в pinned RAM за
GPU-кэшем, n-gram таблица 32.6 ГБ рандомно читается с NVMe (8 ГБ row-cache). Референс на 3090
(EPYC, PCIe4, 990 Pro): decode c1 62.7 / c3 84.8 агрегат, prefill ~2800-2850 на 8k-64k,
контекст 200k. Движок: SGLang 0.5.20 + плагин trellis-serve (github.com/0xSero/trellis-serve),
пинен image sha + revision весов (turboderp/Qwen3.8-Flash-Next-exl3, branch 3.05bpw_h5_ng5).

Что берём:
1. Quality-гейт квантизации: reference/qwen3.8-flash-next-exl3-ref-panel.json (1.6 МБ
   teacher-forced top-20 logprobs с exllamav3) + tools/score_ref_panel.py — регресс-тест
   «не та ли модель / не съехал ли квант» по логпробам, а не по названию. Прививка против
   инцидента «sft_all от старой модели»; применить к нашим NVFP4-квантам до выкладки.
2. PROTOCOL.md как наш стандарт замеров: prefill 8k/16k/32k/64k уникальными промптами (nonce
   против prefix-cache, SHA-256 в evidence), decode 1-4 юзера без max_tokens до естественного
   конца, усреднение мощности nvidia-smi 0.25 c, early-exit <95% от best_known, «needs» с
   memwatch.sh а не из размеров файлов. probe.py проверяет models-dir реально на NVMe сквозь
   dm-crypt/LVM/btrfs — актуально WSL-нодам (virtio-диски).
3. PCIe как измерямая переменная: hw_bw.py; арендная 3090 на 14-16 ГБ/с против эталонных 26-28
   ГБ/с = -15% decode. Чек для spark-пары .99/.98 и WSL-passthrough прежде чем объяснять
   тормоза софтом.
4. Заявка на рецепт RTX PRO 5000 (карта у них непокрыта): на 72 ГБ все эксперты влезают в VRAM,
   offload не нужен — сравнить их EXL3-конфиг с нашим vLLM NVFP4 по их протоколу (окно через
   gpu.sh, разрешение Вл). Побочно: апгрейд-трек слабых флот-нод (24 ГБ GPU + >=75 ГБ RAM +
   локальный NVMe -> флагманская flashnext в 60+ ток/с).

Осторожности: плагин молодой (SGLang 0.5.20, trellis-serve сторонний); 32.6 ГБ случайных чтений
= износ NVMe; pinned RAM 55+ ГБ вытесняет чужие процессы; их числа — EXL3, не наш NVFP4.
Ветки репо содержат рецепты DeepSeek-V4.1 на 4x RTX PRO 6000 и GLM-5.3-flash offload — глянуть
при случае (наша же GLM-пара !63).

# Google EGM (Elephant-Goldfish Model) — уделяем внимание: 3 прививки в наш пайплайн (28.11)

Первоисточник проверен: Google Open Source Blog 22.10.2026 (Suchy, Quinn, Ewing, Newth, Rensin);
репо github.com/google/elephant-goldfish-model — 23619*, Apache-2.0, создан 13.09, жив (push
25.11), 291 файл. Reddit-тред r/ClaudeAI 1xkn61s (801*, 31.10, через Wayback 08.11 — Reddit режет
и curl, и браузер) — вторичка, цифры блога («тысячи гугловцев») непроверяемы, берём методику.
Суть: «Слон» = длинная дизайн-сессия с жёстким No Code rule, пишет Markdown-спеку; «Золотые
рыбки» = stateless zero-context субагенты, трёхшаговый протокол: Comprehension -> Antagonistic
Review -> Implementation Readiness. Плагин нативен Antigravity, но репо уже несёт .claude-plugin/,
.codex-plugin/, .cursor/.windsurf/.gemini/opencode адаптеры — персоны лежат отдельными
markdown-файлами (agents/*.md), съёмными без плагина.

Что уже ВСТРОЕНО у нас (не копировать, сверка): delegate_task-дети по определению zero-context
= золотые рыбки; plan_multistage + brainstorming + скилл plan = слон; critic-as-advisor/
critic-queue = antagonistic review; merge-reconciler = рыбка-третий судья; drift-check = наш
claim-verify (сегодня дважды резал) + ctl_step_done с verification; acceptance в ctl-шагах.

ПРИВИТЬ (приоритет, «стоит уделить внимание» Вл 28.11):
1. Implementation Readiness Check как ФИНАЛЬНЫЙ гейт plan_multistage перед делегированием
   кодерам: прагматичный техлид отвечает «знаю ли я ровно что/где/как кодить по этому тексту»;
   любая инструкция, оставляющая имплементеру независимый дизайн-выбор (тип БД, сигнатура API,
   стратегия обработки ошибок) = дефект спеки, не «детали на месте». Go/no-go, чеклист
   пути/структуры/сигнатуры. Наш план сейчас может быть «принят» и всё ещё не транскрибируем.
2. Comprehension-check отдельным примитивом ПЕРЕД критикой: «Paraphrase First» — холодный
   пересказ секции своими словами; не можешь пересказать = blocker. Их формулировка золота:
   «список неопределённых терминов не найдёт документ, где все термины определены, но части не
   связываются — пересказ найдёт». Дёшево ловит двусмысленность до дорогостоящего ревью.
3. Pack персонажей в данные: agents/{comprehension,design_critic,implementation_readiness,
   structural,style,codebase_details,inventive_catalyst,synthesizer,zoom_out,
   bootstrap_orchestrator}.md — каждый с Universal Goldfish Context (read-only, stateless,
   no-chitchat) + двухрежимный Mode: BRAINSTORM (upstream-риски: миграция схем, rollout/rollback
   безопасность, эргономика API) / REVIEW (аудит файл+диапазон строк). Готовые context-блоки для
   delegate_task; наш critic-queue заигрывает мульти-персонно (сейчас один критик).
Мелочи к переносу: No Code rule как блокирующая привилегия в дизайн-режиме (у нас мягкая);
pr-scope-advisory CI-адвайзор (их .github/scripts/review_pr.py) — идея для наших PR-ритуалов.
Границы: формат плагина под Antigravity/Claude — в Hermes ложатся только персоны/правила;
полный EGM-lifecycle (bootstrap, resolve, review-loop, drift-report workflow'ы windsurf/*.md)
разобрать при переносе отдельно.

# MCP ext-events (SEP-3415) — следить, пилот poll на agency-mcp (28.11)

https://github.com/modelcontextprotocol/ext-events — рабочая группа Tasks & Events MCP,
beta-спека extension `io.modelcontextprotocol/events` (SEP-3415), Apache-2.0, лиды AWS/Microsoft
(C. Liguori, C. McCaffrey и др.), push 25.11, reference-имплементаций ещё нет. Смысл: сервер MCP
сам пушит клиенту состояние, три режима на выбор типа события: **poll** (events/poll по
курсорам, первый null-курсор сам создаёт подписку, сервер stateless), **push** (долгий
events/stream; на stdio — нотификации в stdout), **webhook** (events/subscribe с callback-URL +
secret, POST с подписью Standard Webhooks, TTL+refresh как рычаг ресурсов). Плюс: capability
через extensions-блок, notifications/events/list_changed, курсоры с truncated, упорядоченность
сквозь транспорты, forward-proxy паттерн (хук != клиент, отдаёт дальше poll/push), threat model
взрослый: payload события = untrusted (prompt injection как у tool results), минимальность
нагрузки, SSRF/секреты в webhook.

Почему следить (вердикт Вл 28.11):
1. Это стандартизация того, что у нас уже自建: elk.a2a RabbitMQ + forward-приёмник + wake-доктрина
   (ctl_followup, wake-seam <=15 с). Наш a2a-контракт можно со временем выставить шлюзом в
   events вместо самоподписных подписок; не изобретать несовместимое с SEP-1686 (Tasks
   completion) — он пересекается с task_queue JOIN/fanout.
2. Пилот-кандидат — наш же agency-mcp (.100): позиция approved / mandate выдан / ответ эксперта =
   событие. Режим **poll** первый: stateless-курсоры работают в любом сетевом положении, без
   входящего URL и без держания коннектов (наши stdio-юниты долгой подписки не умеют).
3. Режим poll закрывает нашу периодическую доктрину честнее: событийный маркер становится
   штатным источником, ticker 1 Гц перестаёт имитировать события опросом.

Триггеры пересмотра: появление reference-реализаций в репо; поддержка в Python MCP SDK (наш
1.x); принятие SEP-3415 из beta. Проверять раз в неделю репо+spec (ctl_followup review, не cron).

## Дополнение: второй проход по ext-events (28.11, вечером того же дня)
- SEP-3415 сменил статус на **Final** (автор/спонсор P. Alexander @poita, создан 05.10). Beta-спека
  в репо = зеркало финала. Реальный трафик уже есть: ChatGPT принимает webhook-события от
  официального Python-сервера (#8), почта через stdio на macOS/Courier (#16), OpenAI-гайд сервер,
  календарные review-дедлайны (#20), purchase-intents (#18).
- **evdock (MIT, github.com/loveaihq/evdock)** — самая конкретная штука: демон со своим
  Streamable HTTP MCP-клиентом (2026-07-28) — подписки+refresh по TTL, проверка Standard Webhooks
  подписей по сырым байтам, дедуп по eventId, SQLite-входящие, и по прилёте событий **запускает
  configured command, передавая батч на stdin — будит ЛЮБОЙ CLI-агент, которому сам протокол
  Events не нужен**. Опциональный relay (Cloudflare Worker + Durable Object SQLite, free) для
  клиентов без публичного адреса = ровно наша NAT-топология. Кандидат в приёмник wake-событий
  вместо самописного: evdock -> hermes CLI (наш wake-seam), сначала прочитать код.
- «What is NOT in v1» подтверждает НАШУ архитектуру как каноническую: no MQ bindings — их рецепт
  «MCP-прокси получает poll/push/webhook и пишет в очную MQ, клиент читает нативным клиентом
  очереди» = дословно наш elka2a RabbitMQ + relay. Нет durable-replay до момента подписки, нет
  cross-server routing, доставка максимум at-least-once (эмит-онли типы — at-most-once через
  рестарт сервера), дедуп по eventId на приложении, order-guarantees на уровне протокола нет —
  только cursor+eventId. Никаких MQ-иллюзий ждать не от кого.
- Живые баги спеки для нашего future poll-пилота: #9 — при простое приёмника дольше retry-окна
  сервера (3-5 попыток за <=15 мин) но короче TTL события теряются МОЛЧА (репрод есть);
  #21/#22 — расхождения с Standard Webhooks (семантика 410 Gone, верификация эндпоинта); #26 —
  state-style события без текущего значения после разрыва. Poll-режим с курсором эти дыры
  обходит — ещё аргумент «пилот = poll».
- Issue #14 (обновлён 28.11): как харнесс выставляет подписки МОДЕЛИ — глобальный tool vs per-
  server vs per-event-type (context cost, находимость, коллизии имён). Это нашенский ракур
  роутинга в профиль: кластерный анализ промахов роутера даёт нам право голоса; при решении
  помечать в апстрим — candidate.

# Орг modelcontextprotocol — обзор 49 репо (28.11, по просьбе Вл)

Находка уровня ext-events, но своя: **ext-skills** (io.modelcontextprotocol/skills, SEP-2640
FINAL с 13.09, beta) — транспортный биндинг ровно нашего формата скиллов (директория с
SKILL.md + YAML-frontmatter + progressive disclosure, делегирует agentskills.io): skills/list,
skills/get, resources/directory/read; файлы как skill:// ресурсы с дайджестами и проверкой
целостности при чтении. Значит наш дерево Hermes-скиллов можно отдавать флоту (rtx5090,
observer, win) одним MCP-скилл-сервером вместо копирования — кандидат в инфраструктуру флота.
Уже в TS/C#/Rust(rmcp)/Ruby SDK и FastMCP 4.2; Python SDK — статус проверить.

Слои обзора:
- ЗОЛОТО: ext-skills (выше); ext-tasks (SEP-2663, stable 2026-07-28, TS-пакет) — durable task
  handle call-now/fetch-later = наш task_queue/fanout JOIN, сверить семантику, не разъезжаться;
  inspector (11.4k*, «deterministic testing») + conformance — готовый стенд для agency-mcp /
  nextcloud-mcp / glmocr; python-sdk (25k*, push 11.17) — наша зависимость, ext-events в ней ещё
  нет (триггер fup-6417e8c132).
- СЛЕДИТЬ: progressive-disclosure-wg (Primitive Grouping IG) — flat-списки примитивов = context
  overload = наши кластерные промахи роутера скиллов (hermes-ops->hermes-agent 8x и др.); IG без
  власти, но наш кластер-анализ промахов — ценный experimental findings в апстрим; agents-ig
  (SEP-1686,Tasks-completion x events); ext-auth + access (IaC MCP access mgmt) + ext-server-card
  — к мандатной модели hermes-agency; transports-wg — упорядоченность событий (wake-seam);
  experimental-ext-interceptors — middleware/hooks.
- НЕЙТРАЛЬНО: registry (community-каталог), servers (92k* reference), mcpb (desktop one-click),
  example-remote-server (хостed Everything — для conformance), quickstart-resources, actions,
  dns/static/.github, SDK-и других языков (ts/go/java/rust/swift/kotlin/ruby/php — не наш путь),
  financial-services-interest-group (словарь для elk-закупок, позже), прочие experimental-*.
- НЕ ЧИТАТЬ: archived (docs, use-mcp, create-*, servers-archived).

Резюме: MCP-орг формализует ровно то, что у нас уже работает (скиллы — их формат = наш; tasks =
task_queue; events = elk.a2a/wake-seam). Появился процессный способ совмещаться со стандартом
вместо самописства. Первым шагом — проверить skills-поддержку Python SDK и поднять пилот
скилл-сервера для флота (по слову).

## Глубокий проход MCP-орга (28.11, второй заход, по файлам)
- ext-skills механика (specification/beta/skills.mdx): идентичность скилла = ПАРА (сервер,uri),
  host обязан кодировать id сервера в путях кэша, uri-одиночки запрещены; entry несёт verbatim
  frontmatter + полный манифест resources с size — реестр строится без чтения SKILL.md;
  лимиты 512 файлов / 16 MiB на скилл, проверяемы из entry ДО загрузки; acting window = held
  entry: чтение файла вне манифеста = failure на уровне digest-mismatch (у нас live-edit
  references/ во время работы —违反!); digests = консистентность, НЕ доверие (гейт может
  переписать и entry и контент вместе — наш lesson: подпись только на канале Matrix/E2EE);
  nested skills: вложенный SKILL.md = markdown, активация = СВЕЖЕЕ согласие пользователя
  (approval per-skill, «публикация плоская»).
- СТАТУС РЕАЛИЗАЦИЙ (docs/implementations.md): в проде TS SDK v2.4.0, C# 2.4.0, rmcp 3.9.0,
  Ruby 1.9.0, FastMCP 4.2.0; **Python SDK: merged, не релизнут**. Для нашего пилота скилл-сервера
  для флота → писать на FastMCP 4.2 (серверная сторона готова), не ждать Python SDK;
  Inspector core/extension/skills/schemas.ts = worked example с граблями (typescript-sdk#2789).
- ext-tasks (SEP-2663) schema/2026-07-28: статусы working/input_required/completed/failed/
  cancelled + ttlMs + taskIds-подписки-нотификации; TS пакет @modelcontextprotocol/ext-tasks
  (v1/v2 схемы, полная lifecycle-обвязка в src/client). Наш fanout/JOIN/именованные события/
  deliver-target в него НЕ ложатся — расхождение сознательное (фиксировать в доках hermes-agency).
- Inspector: CLI для CI/агентных циклов — npx @modelcontextprotocol/inspector --cli (и tui,
  mcpdo); conformance: npx @modelcontextprotocol/conformance server --url <http>/mcp (все
  сценарии), --scenario server-initialize, list, suite auth — готовый вечерний прогон по
  agency-mcp (.100 streamable HTTP) и nextcloud-mcp (:8061); client-тесты через --command.
- PD-wg: approaches.md и experimental-findings.md ПУСТЫЕ (навигация без контента, 273/258 байт)
  — IG на словах, данных нет; наша кластерная аналитика промахов роутера = дефицитный контент
  для них (кандидат PR с цифрами, когда/gepa-не-занято).
- access (31К README): Pulumi-IaC для GitHub-команд/репо/токенов орфа — их внутренний менеджмент,
  не протокол — МИМО; ext-server-card = SEP-2127 статик-описание remote-сервера (experimental,
  кандидат для реестра наших MCP-серверов на .100, следить); ext-auth = дополняющие авторизационные
  механизмы (per-extension), сверить с нашим T1/T2 tool-grant при случае; interceptors (SEP-2624)
  = экспериментальные перехватчики вызовов, мульти-lang — пересечение с нашими guard-хуками, следить.

СТАТУС 29.11: обе прививки (readiness-гейт в плановую пайплину + comprehension «Paraphrase
First») переданы Вл по egm-followups-rtx5090-v1.md, rtx5090 ПРИНЯЛ В РАБОТУ. @rtx5000 не
начинает, ждёт приёмки от rtx5090 (проверять по git log форка/коду пайплины, не по слову).

LORA-FULL 29.11 (rtx5000): полный прогон full1 PASS — 1074 шага, val 0.632->0.0981 best@570, reload+tool-call
генерация живые, пик 69.8GiB без спилла; отчёт ~/work/lora-smoke-2911/lora-full-report-v1.md.
За Вл: боевой тест adapter_best на :8006 lora-module / merge vs модуль. Живой S4-кейс для TZ wake-v4:
cancel followup fup-d0aaa70ae1 оставил тень task-6d5c00cd0c blocked (нет каскада).
