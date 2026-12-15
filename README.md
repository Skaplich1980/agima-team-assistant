# AI Team Assistant

Мини-дашборд: AI-ассистент проектной команды. Вопрос → ответ специализированной
LLM → аккуратный вывод с ключевыми тезисами, история последних 5 запросов,
копирование ответа. Тестовое задание AI Developer Intern (AGIMA).

## Быстрый старт (Windows)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
copy .env.example .env   # вписать OPENROUTER_API_KEY (достаточно бесплатного ключа)
.\.venv\Scripts\python.exe -m uvicorn app.main:create_app --factory --reload --port 8000
```

- Дашборд: http://127.0.0.1:8000/
- Swagger: http://127.0.0.1:8000/docs
- Без ключа сервис стартует: /health → ok, /api/ask → 503 с понятной ошибкой.

## Что умеет

- 4 пресета — специализация под задачи проектной команды (декомпозиция задачи,
  письмо клиенту, объяснение технологии, свободный вопрос).
  Пресет = настроенный system-промт (app/prompts.py).
- Structured-ответ: модель обязана вернуть только JSON {answer, key_points};
  ответ валидируется Pydantic (sanity-checks: непустой answer, не более 5 тезисов).
- История последних 5 запросов — localStorage, переживает перезагрузку страницы.
- Копирование ответа (clipboard API + fallback для http без secure context).
- Crashed-flow: 422 (валидация вопроса), 503 (LLM недоступен), 502 (модель вернула
  битый JSON), сетевые ошибки — в UI человекочитаемые сообщения, спиннер с таймером.
- Каждый запрос трассируется: logs/run_*/structured_trace.jsonl
  (событие "ask": модель, токены, пресет, успех).

## Стек и почему он

- Python 3.12+, FastAPI, Pydantic v2, openai (AsyncOpenAI) — бэкенд и API.
- Фронтенд: статика (index.html + vanilla JS) + Pico.css локально, без CDN и без
  сборки. Не React: таймбокс 2 часа, ноль новых зависимостей, same-origin — нет CORS.
- LLM: бесплатные модели OpenRouter (доступно без иностранных карт).
  Плоская очередь fallback: RateLimit / Timeout / API-ошибка / битый JSON →
  мгновенное переключение модели без retry-пауз. Подбор: живой /models →
  кэш 7 дней → резервный список.
- Тесты: pytest — 41 unit с моками (без сети) + 1 smoke к реальной LLM (маркер llm).

## Структура

- core/ — config (.env), LLM-клиент с очередью fallback, подбор моделей, логи
- app/ — FastAPI factory, роуты (/api/ask, /api/presets, /health), схемы, пресеты
- static/ — UI дашборда (html/js/css + локальный Pico.css)
- tests/ — unit + smoke
- scripts/check_models.py — сверка списка free-моделей с живым /models

## Команды

```powershell
.\.venv\Scripts\python.exe -m pytest -q         # unit, без сети
.\.venv\Scripts\python.exe -m pytest -m llm -q  # smoke: реальный запрос
```

## Принятые решения и трейд-офы

- Специализация через пресеты, а не один общий промт: один вопрос под разными
  пресетами даёт структурно разные ответы (требование «не ChatGPT без специализации»).
- История на клиенте (localStorage), не в БД: по ТЗ нужны последние 5 запросов
  пользователя; 0 зависимостей, чужие данные не хранятся на сервере.
  Серверная история (SQLite) — см. «Идеи для развития».
- Модель возвращает строго JSON: ответ валидируется и аккуратно отображается;
  extract_json защищает от markdown-обёрток и болтовни вокруг JSON.
- Fallback без retry-пауз: free-тир нестабилен (латентность 1.7–30 с, 429),
  мгновенная смена модели быстрее повторной попытки на той же.

## Идеи для развития (после конкурсной сборки)

- Server-side история запросов в SQLite (stdlib sqlite3, без новых зависимостей):
  таблица ask_log(ts, preset, question, answer, model, tokens) + страница
  статистики. Сейчас: история = 5 запросов клиента (localStorage), сервер
  пишет JSONL-трейс logs/run_*/structured_trace.jsonl.
- Переключатель тёмной/светлой темы (сейчас — системная).
- Стриминг ответа модели (SSE) для ощущения скорости.
