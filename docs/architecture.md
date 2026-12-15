# Что это за заготовка

Судя по названию и содержимому, `agima-ai-api` — это **каркас (boilerplate) AI-сервиса под тестовое задание**: FastAPI-приложение + универсальный асинхронный LLM-клиент с автоматическим fallback по бесплатным моделям OpenRouter, типизированным JSON-контрактом и тестами.

По сути, здесь уже решены три «инфраструктурные» проблемы, которые обычно съедают время на тестовом:

1. **Доступ к LLM без денег и без иностранной карты** — OpenRouter + free-модели.
2. **Устойчивость** — если модель отдала 429 / timeout / 404 / мусор вместо JSON, клиент мгновенно переключается на следующую, без пауз и retry-циклов.
3. **Контракт и проверяемость** — ответ модели валидируется Pydantic, ошибки маппятся в честные HTTP-коды, всё покрыто unit-тестами с моками (33 теста проходят, smoke отключён по умолчанию).

То есть это не готовый продукт, а **«скелет с рабочим LLM-слоем»**, к которому остаётся прикрутить бизнес-логику конкретного ТЗ.

---

# Архитектура: слои и поток запроса

```
HTTP-клиент / Swagger
        │
        ▼
app/routes.py  ──►  core/llm_client.py  ──►  core/model_resolver.py  ──►  core/openrouter_utils.py
  (эндпоинт)         (fallback-очередь)        (кэш /models, рейтинг)        (живой GET /models)
        │                    │
        ▼                    ▼
app/schemas.py        AsyncOpenAI (по одному клиенту на попытку)
(Pydantic-контракт)
        │
        ▼
core/config.py (Settings из .env)   core/logger_setup.py (run-директория + логи)
```

Ключевые архитектурные решения:

- **App factory** (`create_app`) вместо глобального `app = FastAPI()`. Это даёт инъекцию зависимостей: в тестах передаются `Settings(_env_file=None)` и `tmp_path`, поэтому реальный `.env` и реальная папка `logs/` не протекают в unit-тесты.
- **DI через `app.state`**: `app.state.settings`, `app.state.llm`, `app.state.run_paths`. Роуты достают зависимости из `request.app.state`, а тесты подменяют `client.app.state.llm.chat = AsyncMock(...)` без monkeypatch-магии.
- **Разделение «сеть / политика / контракт»**:
  - `openrouter_utils` — только HTTP и фильтрация моделей;
  - `model_resolver` — политика выбора и кэш;
  - `llm_client` — попытки, ошибки, парсинг;
  - `app/schemas.py` — что обязан вернуть LLM и что вернём клиенту.
- **`LLMResult` (dataclass), а не исключения** — вызывающий код получает `success/data/error_message/model/tokens_used` и сам решает, какой HTTP-код отдать.

---

# Структура проекта

| Путь | Роль |
|---|---|
| `app/main.py` | app factory, создание run-директории, логгера, `LLMClient`, подключение роутера |
| `app/routes.py` | `GET /health`, `POST /api/analyze` — эталонный пример «LLM → валидация → ответ» |
| `app/schemas.py` | 4 Pydantic-схемы: запрос, ожидаемый ответ LLM, ответ API, health |
| `core/config.py` | `Settings` на pydantic-settings, парсинг `.env`, валидация ключей и логов |
| `core/model_resolver.py` | построение очереди моделей: кэш 7 дней → живой `/models` → аварийный список |
| `core/openrouter_utils.py` | получение free-моделей, blacklist, фильтр по контексту |
| `core/llm_client.py` | сам fallback-цикл, `extract_json`, извлечение токенов |
| `core/logger_setup.py` | per-run логи: `run.log`, `<name>.log`, `structured_trace.jsonl` |
| `core/agnes.py` | опциональный исполнитель через Agnes CLI (не подключён к API) |
| `scripts/check_models.py` | сверка `KNOWN_FREE_MODELS` с живым `/models` |
| `tests/` | unit-тесты (моки, без сети) + smoke `@pytest.mark.llm` |
| `models_cache.json` | кэш очереди моделей (в `.gitignore`, но лежит локально) |

---

# Разбор кода по модулям (самое важное)

## `core/config.py`

```python
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    ...
```

Что здесь важно понять:

- **Поля с `alias`** читаются из окружения/`.env` по имени алиаса. При этом pydantic-settings принимает и имя поля в конструкторе (проверено: `Settings(_env_file=None, openrouter_api_key="...")` работает), что удобно в тестах.
- **`_clean_key`** превращает плейсхолдер `REPLACE_ME` и слишком короткие строки в `""`. Благодаря этому сервис **стартует без ключа**: `/health` отвечает `ok`, а `/api/analyze` — `503`. Это осознанное проектное решение, а не недоработка.
- **`routers_config`** — property, возвращающая список только валидных роутеров в порядке приоритета. Сейчас роутер один (OpenRouter), но структура списка готова к нескольким провайдерам: `{name, base_url, api_key, priority}`.
- **`llm_available`** = «есть хотя бы один роутер с ключом».
- **`priority_keywords`** — парсинг строки `PRIORITY_KEYWORDS` в список. Это «предпочтения» по именам моделей, а не жёсткий whitelist.
- **`_check_log_level`** — ранняя валидация `LOG_LEVEL`, чтобы опечатка не превращалась в тихий `DEBUG`.

Практический нюанс: `env_file=".env"` относителен **текущей рабочей директории**. Запускать uvicorn/pytest нужно из корня проекта, иначе `.env` не найдётся.

## `core/openrouter_utils.py`

- `fetch_free_models()` делает `GET {base_url}/models` через `httpx.AsyncClient`, при необходимости с `Authorization: Bearer`.
- `is_free_model()` считает модель бесплатной, если ID заканчивается на `:free` / `-free` **или** `pricing.prompt == pricing.completion == 0` (сравнение через `float`, поэтому `"0.0"` тоже ноль).
- `BLACKLIST_KEYWORDS` отсекает заведомо неподходящие модели: картинки/видео/аудио/embeddings, а также `toolcall` (требует `tools`-массив) и `muse-ember` (проверено live — не отдаёт JSON). Это следы реальной отладки, полезный пример «честных ограничений».
- `min_context_length=16000`, но `context_length=0` (неизвестен) **не отбрасывается** — грамотная защита от провайдеров, которые не отдают это поле.
- Сортировка по длине контекста по убыванию, затем `limit`.

Модуль намеренно **async-only и без `asyncio.run` внутри** — его можно вызывать из FastAPI и из скрипта.

## `core/model_resolver.py` — мозг выбора моделей

Порядок работы `get_execution_queue()`:

1. **Свежий кэш** (`models_cache.json`, моложе 7 дней) → вернуть как есть.
2. Иначе **построить очередь** и, если она непустая, сохранить.
3. Внутри `_build_queue()`:
   - собрать free-модели со всех роутеров;
   - для каждого ключевого слова из `PRIORITY_KEYWORDS` найти совпадения по нормализованному ID (`_normalize` убирает `-_. ` и приводит к lower: `qwen3` матчит `qwen-3-32b`);
   - дедуп по `(router, model_id)`;
   - если ни одно ключевое слово не совпало, но живые модели есть — берутся **все** живые с `rank=99` (это лучше устаревшего хардкода);
   - если живой `/models` недоступен совсем — аварийный `KNOWN_FREE_MODELS`;
   - финальная сортировка `(priority_rank, router_priority)`.
4. Пустая очередь **не кэшируется** — чтобы после добавления ключа не ждать 7 дней.

Важные свойства:

- Внутри одного ранга сохраняется порядок из `fetch` (контекст по убыванию), т.к. `list.sort` стабилен.
- `KNOWN_FREE_MODELS` помечен комментарием-предупреждением: ID быстро устаревают, сверять `python -m scripts.check_models`.
- Кэш хранит **полные конфиги, включая `api_key`** — это одновременно удобно (не надо резолвить ключ на каждый запрос) и опасно (см. раздел «подводные камни»).

## `core/llm_client.py` — fallback-цикл

```python
queue = await self._resolver.get_execution_queue()
...
for config in queue:
    client = AsyncOpenAI(api_key=..., base_url=..., timeout=..., max_retries=0)
    try:
        response = await client.chat.completions.create(...)
        raw = response.choices[0].message.content or ""
        data = extract_json(raw, json_kind) if json_kind else raw
        return LLMResult(success=True, ...)
    except RateLimitError: ...
    except (APITimeoutError, APIConnectionError): ...
    except APIError: ...
    except (json.JSONDecodeError, ValueError): ...
    finally:
        await client.close()
```

Что тут стоит перенять:

- **Порядок `except` критичен**: `RateLimitError` — подкласс `APIError`, поэтому он перехватывается первым; иначе сообщение было бы менее точным.
- **`max_retries=0` у SDK** — retry-политика целиком наша, чтобы не ждать экспоненциальные паузы и не жечь rate-limit. Это осознанный компромисс: скорость переключения важнее «дожимания» одной модели.
- **Новый `AsyncOpenAI` на каждую попытку** — потому что у моделей/роутеров могут быть разные ключи и `base_url`. В `finally` вызывается `close()`, чтобы не течь httpx-соединениями.
- **`extract_json`** спасает от markdown-обёрток и текста вокруг JSON: берёт от первого `{` до последнего `}` (или `[`…`]`), проверяет тип, парсит.
- **Пустой ответ** (`raw.strip() == ""`) трактуется как ошибка и ведёт к следующей модели.
- **`_extract_tokens`** достаёт `prompt_tokens`/`completion_tokens` через `getattr` с дефолтами — не падает, если провайдер не вернул `usage`.
- `json_kind=None` → `data` — сырой текст; `"object"/"array"` → распарсенный JSON нужного типа. Один клиент обслуживает и «свободный» чат, и structured output.
- `max_retries > 0` **обрезает очередь** (`queue[:max_retries]`), т.е. это «максимум попыток», а не «количество повторов». Название в `.env` немного вводит в заблуждение — см. ниже.

## `core/logger_setup.py`

- На каждый запуск приложения создаётся `logs/run_YYYY-MM-DD_HH-MM-SS_mmm/`.
- Внутри: `run.log` (все события), `<name>.log` (роль/агент), `structured_trace.jsonl` (машинно-читаемый трейс), папка `backups` (для Agnes).
- `_RoleModelFilter` подставляет `role`/`model` в `LogRecord`, чтобы формат `[%(role)s/%(model)s]` не падал.
- При повторном `setup_agent_logger` старые хендлеры **закрываются и очищаются** — защита от дублей строк и утечки файловых дескрипторов (актуально для тестов, где `create_app` вызывается много раз).
- `emit_structured_event()` — готовый хук для JSONL-трейса (тип события, роль, модель, success, токены, произвольные поля). **Сейчас он нигде не вызывается** — это заготовка под расширение.

## `app/main.py`, `app/routes.py`, `app/schemas.py`

`create_app`:

```python
settings = settings or Settings()
run_paths = create_run_directory(log_dir)
logger = setup_agent_logger("api", "api", "llm-client", run_paths, settings.log_level)
app = FastAPI(...)
app.state.settings = settings
app.state.llm = LLMClient(settings, logger)
app.include_router(router)
```

`POST /api/analyze` — **эталонный шаблон любого LLM-эндпоинта**:

1. Pydantic валидирует вход (пустой текст → `422` автоматически).
2. Системный промпт жёстко требует «только JSON».
3. `llm.chat(..., json_kind="object")`.
4. `not result.success` → `503` (LLM/роутеры недоступны).
5. `AnalyzeLLMOutput.model_validate(result.data)` → `ValidationError` → `502` (модель ответила, но не по контракту).
6. Успех → ответ с `summary`, `keywords`, `model`, `tokens_used`.

Такое разделение кодов (`422` — клиент, `503` — инфраструктура, `502` — «плохой upstream») — хороший тон, который ревьюер обычно замечает.

Схемы разделены на три роли: `*Request` (что принимаем), `*LLMOutput` (что обязана вернуть модель), `*Response` (что отдаём наружу). Это ключевой паттерн: **не валидировать ответ LLM той же схемой, что и публичный ответ** — иначе сложно добавлять метаданные (`model`, `tokens_used`) и менять контракт.

## `core/agnes.py`

Опциональный исполнитель через внешний CLI `agnes` (Windows-специфика: лимит длины команды ~8191, поэтому длинный промпт передаётся через `stdin`). Умеет:

- делать бэкап целевых файлов с защитой от path traversal (`is_relative_to`);
- запускать CLI в отдельном процессе через `run_in_executor`, чтобы не блокировать event loop;
- возвращать тот же `LLMResult`.

**К API не подключён.** Это заготовка на случай, если тестовое задание про агентов/кодовые правки, а не про «текстовый» LLM.

## Тесты

- `pytest.ini`: `asyncio_mode = auto` — async-тесты пишутся без декораторов; `addopts = -m "not llm"` — smoke по умолчанию исключён; `pytest -m llm` запускает только его (проверено: 1 collected, 33 deselected).
- `conftest.py`: `env_vars` через `monkeypatch` + `settings = Settings(_env_file=None)` — изоляция от реального `.env` и от `models_cache.json` (путь в `tmp_path`).
- `test_llm_client.py` — самое ценное: проверяются fallback на rate limit, timeout, 404, невалидный JSON, «все упали», текстовый режим, передача заголовков OpenRouter и `max_retries=0`. Мок `AsyncOpenAI` включает обязательный `awaitable close()`.
- `test_model_resolver.py` — кэш свежий/просроченный/битый, дедуп, нормализация ключевых слов, приоритет роутеров, fallback на `KNOWN_FREE_MODELS`, приоритет живых моделей над хардкодом.
- `test_api.py` — health без ключей, `422`, успех, `503`, `502`, с подменой `app.state.llm.chat`.
- `test_llm_smoke.py` — реальный запрос, пропускается без ключа.

---

# Сильные стороны, которые стоит переиспользовать

1. **Один универсальный `LLMClient.chat()`** с `json_kind` — не нужно писать отдельный клиент под каждый эндпоинт.
2. **`LLMResult` вместо исключений** — предсказуемая обработка ошибок в роутах.
3. **Разделение схем Request / LLMOutput / Response** — чистое расширение контракта.
4. **App factory + `app.state`** — тестируемость без магии.
5. **Кэш моделей с TTL** — не дёргать `/models` на каждый запрос.
6. **Мгновенный fallback** — сервис живёт, пока жива хотя бы одна free-модель.
7. **Готовые тест-паттерны** — новый эндпоинт покрывается копипастом 3–4 тестов.
8. **Честный README** с ограничениями — это плюс на ревью, а не минус.

---

# Подводные камни и что я бы поправил (важно)

Это не «сломано», но знать надо — особенно если заготовку сдавать как есть.

### 1. Секрет в `models_cache.json` (самое серьёзное)
Кэш хранит `api_key` в открытом виде (сейчас в файле лежит реальный ключ). Файл в `.gitignore`, но:
- он остаётся на диске и может уехать в архив/скриншот/шаринг;
- ключ из него нужно **ротировать**, если проект кому-то передавался.

Правильно: не сохранять `api_key` в кэш, а хранить только `router` + `model_id` + `base_url`, а ключ подставлять на лету из `Settings.routers_config` по имени роутера.

### 2. Смена ключа не инвалидирует кэш
Кэш живёт 7 дней и содержит старый ключ. Если поменять `OPENROUTER_API_KEY`, клиент продолжит ходить со старым до истечения TTL. Лечится fingerprint'ом ключа (например, `sha256(key)[:8]`) в payload кэша и сравнением при загрузке.

### 3. `max_retries` — это не retries
`queue[:max_retries]` ограничивает **число попыток**, а `0` означает «вся очередь». Название путает; лучше `max_attempts` или явно описать в README (в `.env.example` описание уже есть, но имя осталось).

### 4. `extract_json` наивный
Берёт от первого `{` до последнего `}`. Если модель написала текст с фигурными скобками до JSON — парсинг упадёт. Пример: `"text {not json} then {...}"` → `JSONDecodeError`. Для тестового обычно достаточно, но можно:
- просить `response_format={"type": "json_object"}` (не все free-модели поддерживают — тогда fallback);
- или перебирать кандидатов / использовать `json.JSONDecoder().raw_decode`.

### 5. Нет `response_format` в запросе
Сейчас JSON гарантируется только промптом. Это работает, но повышает долю «parse»-фолбэков. Расширение: добавить в `chat()` параметр `response_format` и передавать `{"type": "json_object"}` для structured-эндпоинтов, с обработкой `400` как обычной ошибки → следующая модель.

### 6. `KNOWN_FREE_MODELS` неизбежно устареет
Комментарий в коде это признаёт. Держите привычку: перед сдачей `python -m scripts.check_models`, при расхождении — обновить список или удалить кэш и дать резолверу собрать живой.

### 7. Логгер с глобальным именем `"api"`
`logging.getLogger("api")` — глобальный объект. В тестах каждый `create_app` закрывает хендлеры предыдущего приложения. Сейчас это не ломает тесты, но при параллельных приложениях в одном процессе возможны сюрпризы. Для тестового — приемлемо; для продакшена — уникальное имя на инстанс или `LoggerAdapter`.

### 8. Run-директория на каждый старт
Каждый запуск (и каждый `TestClient`, если не передать `tmp_path`) создаёт новую папку в `logs/`. В тестах это уже изолировано, в разработке папки накапливаются. Можно добавить retention/cleanup.

### 9. Нет общего таймаута на все попытки
`LLM_TIMEOUT=120` действует на одну попытку. При 8 моделях и «висящем» провайдере запрос теоретически может идти очень долго. Для тестового задания стоит либо ограничить `MAX_RETRIES` (например, 3–5), либо добавить общий `asyncio.timeout` вокруг цикла.

### 10. `emit_structured_event` и `agnes.py` — мёртвый код
Они не вызываются. Либо подключите (это плюс к заданию: «трассировка запросов»), либо упомяните в README как extension points. Мёртвый код без объяснения на ревью выглядит хуже.

### 11. Нет auth / CORS / rate limiting / Docker / CI
Для тестового это нормально, но если ТЗ про «сервис», стоит добавить хотя бы CORS и `Dockerfile` — или явно написать, что это вне скоупа.

### 12. `extract_json` и невалидный тип
`extract_json("[1,2]", "object")` бросит `ValueError` — это покрыто тестом и ведёт к fallback. Хорошо.

### 13. Ключи в `.env` и Agnes CLI
`.env` содержит реальные ключи (не в git — ок). Путь к `agnes.cmd` содержит кириллицу в имени пользователя — на другой машине сломается; для сдачи лучше не полагаться на Agnes, если ТЗ не про него.

---

# Как использовать заготовку под тестовое задание

## Шаг 0. Понять «форму» задачи

Почти любое тестовое на LLM сводится к одному из четырёх типов. Заготовка закрывает основу для всех, но по-разному:

| Тип задания | Что уже есть | Что дописать |
|---|---|---|
| «Проанализируй текст» (summary, keywords, tonality) | полностью: `/api/analyze` — почти готовый ответ | свои схемы + промпт |
| «Классифицируй / извлеки поля» | `json_kind="object"`, валидация Pydantic | схемы, проверка допустимых значений |
| «Ответь на вопрос по документу» | LLM-клиент | загрузка файла (`UploadFile`), извлечение текста, chunking |
| «Агент / правки кода» | `core/agnes.py` | подключить executor к роуту/сервису |
| «Чат / стриминг» | базовый `chat()` | новый метод со `stream=True` (fallback только до первого токена) |

Если ТЗ не про LLM вообще — берите только `config`, `logger_setup`, `app factory`, тест-паттерны. Не тащите fallback-очередь «за компанию».

## Шаг 1. Поднять и проверить окружение

```powershell
cd D:\Project_Test\agima-ai-api
.\.venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt
copy .env.example .env      # вписать OPENROUTER_API_KEY
python -m scripts.check_models
pytest                       # 33 passed, smoke deselected
pytest -m llm                # реальный запрос
uvicorn app.main:create_app --factory --reload --port 8000
```

Проверка живого сервиса:

```powershell
curl http://127.0.0.1:8000/health
curl -X POST http://127.0.0.1:8000/api/analyze -H "Content-Type: application/json" -d "{\"text\":\"Любой текст для анализа\"}"
```

Swagger: `http://127.0.0.1:8000/docs`.

Если консоль показывает кракозябры — это PowerShell 5.1 читает UTF-8 как ANSI; сами логи в UTF-8. Смотрите `Get-Content ... -Encoding UTF8` или используйте PowerShell 7.

## Шаг 2. Спроектировать контракт (15 минут, экономит часы)

Для нового эндпоинта добавьте **три** схемы в `app/schemas.py`:

```python
class ClassifyRequest(BaseModel):
    text: str = Field(min_length=1, max_length=10000)
    labels: list[str] = Field(min_length=1, max_length=20)

class ClassifyLLMOutput(BaseModel):
    label: str
    confidence: float = Field(ge=0, le=1)
    reason: str = ""

class ClassifyResponse(ClassifyLLMOutput):
    model: str | None = None
    tokens_used: dict[str, int] | None = None
```

Правила:
- `*LLMOutput` — минимальный контракт, который вы **требуете** от модели;
- `*Response` — то, что видит клиент (можно наследовать и добавлять метаданные);
- ограничения (`min_length`, `ge/le`) ставьте на входе и на выходе LLM — это дешёвая защита.

## Шаг 3. Скопировать роут-шаблон

```python
CLASSIFY_SYSTEM_PROMPT = (
    "You are a text classifier. "
    'Return ONLY JSON: {"label": "<one of provided labels>", "confidence": 0.0, "reason": "<short>"}. '
    "No markdown, no commentary."
)

@router.post("/api/classify", response_model=ClassifyResponse)
async def classify(payload: ClassifyRequest, request: Request) -> ClassifyResponse:
    llm: LLMClient = request.app.state.llm
    result = await llm.chat(
        system_prompt=CLASSIFY_SYSTEM_PROMPT,
        user_prompt=f"Labels: {payload.labels}\n\nText:\n{payload.text}",
        temperature=0.0,
        max_tokens=300,
        json_kind="object",
    )
    if not result.success:
        raise HTTPException(status_code=503, detail=result.error_message)
    try:
        parsed = ClassifyLLMOutput.model_validate(result.data)
    except ValidationError as exc:
        raise HTTPException(status_code=502, detail=f"LLM invalid structure: {exc.errors()[:3]}")
    if parsed.label not in payload.labels:          # бизнес-валидация поверх Pydantic
        raise HTTPException(status_code=502, detail="LLM label outside allowed set")
    return ClassifyResponse(**parsed.model_dump(), model=result.model, tokens_used=result.tokens_used)
```

Роутер уже подключён в `create_app`, так что регистрация не нужна.

## Шаг 4. Скопировать тест-шаблон

```python
def test_classify_success(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    client.app.state.llm.chat = AsyncMock(return_value=LLMResult(
        success=True, data={"label": "spam", "confidence": 0.9}, model="m",
    ))
    resp = client.post("/api/classify", json={"text": "buy now", "labels": ["spam", "ham"]})
    assert resp.status_code == 200
    assert resp.json()["label"] == "spam"
```

Минимальный набор на каждый новый эндпоинт:
1. успех;
2. `422` на невалидный вход;
3. `503`, когда `chat` вернул `success=False`;
4. `502`, когда `data` не соответствует схеме;
5. (опционально) бизнес-правило — например, метка вне списка.

## Шаг 5. Подкрутить промпт и параметры под задачу

- `temperature=0.0–0.2` для классификации/извлечения, `0.7` для генерации.
- `max_tokens` — минимально достаточный: free-модели щедрее по лимитам, но ответ длиннее = больше шансов на мусор.
- В системный промпт добавляйте **ровно ту схему**, которую валидируете, и фразу «No markdown, no commentary».
- Если модель стабильно добавляет преамбулу — `extract_json` её срежет; если добавляет скобки в тексте — см. пункт 4 подводных камней.

## Шаг 6. Подключить трассировку (быстрый плюс к заданию)

В конце роута:

```python
from core.logger_setup import emit_structured_event
...
emit_structured_event(
    request.app.state.logger, "classify", "api", result.model or "none",
    success=True, tokens_used=result.tokens_used, label=parsed.label,
)
```

Для этого добавьте `app.state.logger = logger` в `create_app` (сейчас логгер только внутри `LLMClient`). Получите `structured_trace.jsonl` — удобно показывать на защите.

## Шаг 7. Обновить README и сдать

В README стоит отразить:
- что делает сервис и какой эндпоинт главный;
- как запустить, какие переменные окружения;
- коды ошибок (`422/502/503`) и почему;
- что замокано в тестах, а что проверяется smoke-тестом;
- **честные ограничения** (free-модели, `KNOWN_FREE_MODELS`, отсутствие auth и т.п.).

Это выглядит профессиональнее, чем «всё работает».

---

# Чек-лист перед сдачей

- [ ] `.env` не в git, `.env.example` актуален, ключей в репозитории нет.
- [ ] Удалён/ротирован ключ из `models_cache.json`; в идеале кэш не хранит `api_key`.
- [ ] `pytest` — зелёный, `pytest -m llm` — проходит (или честно пропускается).
- [ ] `python -m scripts.check_models` не показывает расхождений с fallback-списком.
- [ ] `/health` отвечает без ключа, `/docs` открывается.
- [ ] Новый эндпоинт покрыт тестами на успех/`422`/`503`/`502`.
- [ ] README описывает эндпоинт, коды ошибок и ограничения.
- [ ] В логах нет секретов; `logs/` и `models_cache.json` в `.gitignore`.

---

# Шпаргалка команд

```powershell
# окружение
.\.venv\Scripts\activate
pip install -r requirements.txt -r requirements-dev.txt

# тесты
pytest
pytest -m llm
pytest tests/test_llm_client.py -q

# модели
python -m scripts.check_models

# запуск
uvicorn app.main:create_app --factory --reload --port 8000

# проверка
curl http://127.0.0.1:8000/health
curl -X POST http://127.0.0.1:8000/api/analyze -H "Content-Type: application/json" -d "{\"text\":\"test\"}"
```

**Итог:** это качественный «инфраструктурный» каркас, а не решение конкретного ТЗ. Его главная ценность — рабочий LLM-слой с fallback, честные HTTP-ошибки, Pydantic-контракт и готовые тест-паттерны. Для тестового задания вы копируете `/api/analyze` как шаблон, меняете схемы/промпт/бизнес-валидацию, добавляете 4 теста — и получаете аккуратный сервис, где основное время уходит на бизнес-логику, а не на борьбу с free-моделями.

Если хотите, могу отдельно расписать конкретный сценарий под ваше ТЗ (например, «чат по документу», «классификация тикетов», «агент для правок кода») — с точным списком файлов и изменений. Для сохранения этого разбора в файл нужно переключиться в build-режим.