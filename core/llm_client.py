# core/llm_client.py
"""Универсальный LLM-клиент: плоская очередь fallback по роутерам/моделям."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Literal

from openai import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AsyncOpenAI,
    RateLimitError,
)

from core.config import Settings
from core.model_resolver import ModelResolver

JsonKind = Literal["object", "array"]


@dataclass
class LLMResult:
    """Результат одной операции LLM: успех, данные, ошибка и метаданные."""

    success: bool
    data: Any = None
    error_message: str | None = None
    model: str | None = None
    router: str | None = None
    tokens_used: dict[str, int] | None = None


def extract_json(text: str, kind: JsonKind = "object") -> Any:
    """Вырезает и парсит JSON из ответа модели.

    Терпит markdown-обёртки и текст вокруг: берёт от первого открывающего
    до последнего закрывающего символа (``{}`` или ``[]``).

    Args:
        text: Сырой ответ модели.
        kind: Ожидаемый тип JSON — ``"object"`` или ``"array"``.

    Returns:
        Распарсенный ``dict`` или ``list`` в зависимости от ``kind``.

    Raises:
        ValueError: Если JSON не найден, не парсится или имеет другой тип.
    """
    open_ch, close_ch = ("{", "}") if kind == "object" else ("[", "]")
    start, end = text.find(open_ch), text.rfind(close_ch)
    if start == -1 or end <= start:
        raise ValueError(f"JSON {kind} not found in response")
    parsed = json.loads(text[start:end + 1])
    expected = dict if kind == "object" else list
    if not isinstance(parsed, expected):
        raise ValueError(f"Expected JSON {kind}, got {type(parsed).__name__}")
    return parsed


class LLMClient:
    """Универсальный клиент LLM с fallback по очереди роутеров/моделей."""

    def __init__(self, settings: Settings, logger: logging.Logger | None = None) -> None:
        """Создаёт клиент и резолвер очереди моделей.

        Args:
            settings: Конфигурация приложения.
            logger: Логгер; по умолчанию — модульный.
        """
        self._settings = settings
        self._logger = logger or logging.getLogger(__name__)
        self._resolver = ModelResolver(settings)

    async def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.2,
        max_tokens: int = 2000,
        json_kind: JsonKind | None = None,
    ) -> LLMResult:
        """Отправляет запрос в LLM с последовательным fallback по моделям.

        Перебирает очередь моделей, пока какая-нибудь не ответит успешно.
        При rate limit, сетевой ошибке, ошибке API или невалидном JSON
        мгновенно переключается на следующую конфигурацию.

        Args:
            system_prompt: Системная инструкция для модели.
            user_prompt: Пользовательский запрос.
            temperature: Температура генерации.
            max_tokens: Ограничение длины ответа в токенах.
            json_kind: ``None`` — вернуть сырой текст; ``"object"``/``"array"`` —
                распарсить JSON соответствующего типа.

        Returns:
            ``LLMResult`` с флагом ``success``, данными, моделью/роутером и
            токенами; при полном провале — ``success=False`` и текст последней
            ошибки.
        """
        queue = await self._resolver.get_execution_queue()
        if not queue:
            return LLMResult(
                success=False, error_message="Нет доступных моделей: проверь ключи в .env"
            )
        if self._settings.max_retries > 0:
            queue = queue[: self._settings.max_retries]

        last_error = "unknown"
        for config in queue:
            model, router = config["model_id"], config["router"]
            self._logger.info("LLM попытка: %s (%s)", model, router)
            headers: dict[str, str] = {}
            if router == "openrouter":
                headers = {
                    "HTTP-Referer": "https://github.com/Skaplich1980",
                    "X-Title": "AGIMA AI test task",
                }
            client = AsyncOpenAI(
                api_key=config["api_key"],
                base_url=config["base_url"],
                timeout=self._settings.llm_timeout,
                max_retries=0,  # retry управляем вручную: мгновенное переключение
                default_headers=headers,
            )
            try:
                response = await client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                raw = response.choices[0].message.content or ""
                if not raw.strip():
                    raise ValueError("Пустой ответ модели")
                data = extract_json(raw, json_kind) if json_kind else raw
                return LLMResult(
                    success=True, data=data, model=model, router=router,
                    tokens_used=self._extract_tokens(response),
                )
            except RateLimitError as exc:
                last_error = f"rate limit: {exc}"
            except (APITimeoutError, APIConnectionError) as exc:
                last_error = f"network: {exc}"
            except APIError as exc:
                last_error = f"api: {exc}"
            except (json.JSONDecodeError, ValueError) as exc:
                last_error = f"parse: {exc}"
            finally:
                await client.close()  # не течём httpx-соединениями
            self._logger.warning(
                "%s (%s): %s — следующая конфигурация", model, router, last_error
            )

        return LLMResult(
            success=False,
            error_message=f"Все конфигурации недоступны. Последняя ошибка: {last_error}",
        )

    @staticmethod
    def _extract_tokens(response: Any) -> dict[str, int] | None:
        """Извлекает число входных и выходных токенов из ответа SDK.

        Args:
            response: Объект ответа OpenAI-совместимого клиента.

        Returns:
            Словарь ``{"input": int, "output": int}`` или ``None``, если
            провайдер не вернул ``usage``.
        """
        usage = getattr(response, "usage", None)
        if usage is None:
            return None
        try:
            return {
                "input": int(getattr(usage, "prompt_tokens", 0) or 0),
                "output": int(getattr(usage, "completion_tokens", 0) or 0),
            }
        except (TypeError, ValueError):
            return None
