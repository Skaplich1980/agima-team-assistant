from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from openai import APIError, APITimeoutError, RateLimitError

from core.llm_client import LLMClient, extract_json


@pytest.fixture
def client(settings):
    """LLMClient с замоканным логгером."""
    return LLMClient(settings, logger=MagicMock())


@pytest.fixture
def queue():
    """Очередь из двух конфигураций моделей для проверки fallback."""
    return [
        {"router": "openrouter", "model_id": "nvidia/nemotron-3-ultra-550b-a55b:free",
         "base_url": "https://openrouter.ai/api/v1", "api_key": "k1", "priority_rank": 0},
        {"router": "openrouter", "model_id": "google/gemma-4-31b-it:free",
         "base_url": "https://openrouter.ai/api/v1", "api_key": "k2", "priority_rank": 1},
    ]


def _mock_response(content: str = '{"ok": true}') -> MagicMock:
    """Создаёт мок ответа OpenAI-совместимого клиента с заданным контентом."""
    response = MagicMock()
    response.choices = [MagicMock()]
    response.choices[0].message.content = content
    response.usage.prompt_tokens = 10
    response.usage.completion_tokens = 5
    return response


def _patch_openai(create: AsyncMock):
    """Патчит ``AsyncOpenAI`` моком с ``create`` и awaitable ``close()``."""
    instance = MagicMock()
    instance.chat.completions.create = create
    instance.close = AsyncMock()
    return patch("core.llm_client.AsyncOpenAI", return_value=instance)


def _http_request() -> httpx.Request:
    """Создаёт минимальный HTTP-запрос для конструирования ошибок SDK."""
    return httpx.Request("POST", "https://api.test/v1/chat/completions")


def _rate_limit() -> RateLimitError:
    """Создаёт ``RateLimitError`` (HTTP 429) для тестов fallback."""
    return RateLimitError(
        "rate limit", response=httpx.Response(429, request=_http_request()), body=None
    )


class TestExtractJson:
    """Проверки извлечения JSON из ответа модели."""

    def test_markdown_fence(self):
        """JSON извлекается из markdown-обёртки."""
        assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}

    def test_array(self):
        """JSON-массив извлекается из текста с шумом вокруг."""
        assert extract_json('text [ {"step": 1} ] tail', "array") == [{"step": 1}]

    def test_wrong_type_raises(self):
        """JSON неверного типа вызывает ``ValueError``."""
        with pytest.raises(ValueError):
            extract_json("[1, 2]", "object")

    def test_no_json_raises(self):
        """Отсутствие JSON вызывает ``ValueError``."""
        with pytest.raises(ValueError):
            extract_json("no json here")


class TestFallback:
    """Проверки fallback-цикла по моделям."""

    async def test_first_config_succeeds(self, client, queue):
        """Первая конфигурация успешна — остальные не используются."""
        create = AsyncMock(return_value=_mock_response())
        with patch.object(client._resolver, "get_execution_queue", new=AsyncMock(return_value=queue)):
            with _patch_openai(create):
                result = await client.chat("sys", "user", json_kind="object")
        assert result.success is True
        assert result.data == {"ok": True}
        assert result.model == "nvidia/nemotron-3-ultra-550b-a55b:free"
        assert create.await_count == 1

    async def test_openrouter_headers_sent(self, client, queue):
        """Регрессия бага №1: default_headers реально передаётся в AsyncOpenAI."""
        create = AsyncMock(return_value=_mock_response())
        with patch.object(client._resolver, "get_execution_queue", new=AsyncMock(return_value=queue)):
            with _patch_openai(create) as mock_cls:
                await client.chat("sys", "user", json_kind="object")
        kwargs = mock_cls.call_args.kwargs
        assert "HTTP-Referer" in kwargs["default_headers"]
        assert kwargs["max_retries"] == 0

    async def test_rate_limit_fallback(self, client, queue):
        """Rate limit переключает на следующую модель."""
        create = AsyncMock(side_effect=[_rate_limit(), _mock_response()])
        with patch.object(client._resolver, "get_execution_queue", new=AsyncMock(return_value=queue)):
            with _patch_openai(create):
                result = await client.chat("sys", "user", json_kind="object")
        assert result.success is True
        assert result.router == "openrouter"
        assert result.model == "google/gemma-4-31b-it:free"
        assert create.await_count == 2

    async def test_timeout_fallback(self, client, queue):
        """Таймаут переключает на следующую модель."""
        create = AsyncMock(side_effect=[APITimeoutError(request=_http_request()), _mock_response()])
        with patch.object(client._resolver, "get_execution_queue", new=AsyncMock(return_value=queue)):
            with _patch_openai(create):
                result = await client.chat("sys", "user", json_kind="object")
        assert result.success is True
        assert result.router == "openrouter"
        assert result.model == "google/gemma-4-31b-it:free"

    async def test_404_fallback(self, client, queue):
        """Ошибка API (например, 404) переключает на следующую модель."""
        create = AsyncMock(side_effect=[
            APIError("model_not_found", request=_http_request(), body=None),
            _mock_response(),
        ])
        with patch.object(client._resolver, "get_execution_queue", new=AsyncMock(return_value=queue)):
            with _patch_openai(create):
                result = await client.chat("sys", "user", json_kind="object")
        assert result.success is True
        assert result.model == "google/gemma-4-31b-it:free"

    async def test_invalid_json_fallback(self, client, queue):
        """Невалидный JSON переключает на следующую модель."""
        create = AsyncMock(side_effect=[_mock_response("not json"), _mock_response()])
        with patch.object(client._resolver, "get_execution_queue", new=AsyncMock(return_value=queue)):
            with _patch_openai(create):
                result = await client.chat("sys", "user", json_kind="object")
        assert result.success is True
        assert result.model == "google/gemma-4-31b-it:free"
        assert create.await_count == 2

    async def test_all_fail(self, client, queue):
        """Если упали все модели — возвращается ``success=False``."""
        create = AsyncMock(side_effect=_rate_limit())
        with patch.object(client._resolver, "get_execution_queue", new=AsyncMock(return_value=queue)):
            with _patch_openai(create):
                result = await client.chat("sys", "user", json_kind="object")
        assert result.success is False
        assert "Все конфигурации недоступны" in result.error_message

    async def test_no_queue(self, client):
        """Пустая очередь моделей даёт ``success=False``."""
        with patch.object(client._resolver, "get_execution_queue", new=AsyncMock(return_value=[])):
            result = await client.chat("sys", "user")
        assert result.success is False

    async def test_text_mode(self, client, queue):
        """Без ``json_kind`` возвращается сырой текст ответа."""
        create = AsyncMock(return_value=_mock_response("plain answer"))
        with patch.object(client._resolver, "get_execution_queue", new=AsyncMock(return_value=queue)):
            with _patch_openai(create):
                result = await client.chat("sys", "user")
        assert result.success is True
        assert result.data == "plain answer"
