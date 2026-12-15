# core/openrouter_utils.py
"""Получение только бесплатных моделей роутера. Async-only, без asyncio.run внутри."""
from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

BLACKLIST_KEYWORDS: list[str] = [
    "thinkingmachines", "lyria",
    "image", "video", "audio", "music", "tts", "whisper", "embedding", "moderation",
    "toolcall",    # specialty tool-calling, требует tools-массив (проверено live)
    "muse-ember",  # не возвращает валидный JSON (проверено live)
]


def _price_is_zero(pricing: dict[str, Any] | None) -> bool:
    """Проверяет, что цены за prompt и completion равны нулю.

    Args:
        pricing: Словарь цен из ответа ``/models`` (строки или числа).

    Returns:
        ``True``, если обе цены нулевые; ``False`` при отсутствии цен или ошибке
        преобразования.
    """
    if not pricing:
        return False
    try:
        # float, а не сравнение строк: "0.0" тоже ноль
        return (
            float(pricing.get("prompt", "1")) == 0.0
            and float(pricing.get("completion", "1")) == 0.0
        )
    except (TypeError, ValueError):
        return False


def is_free_model(model_id: str, pricing: dict[str, Any] | None = None) -> bool:
    """Определяет, является ли модель бесплатной.

    Модель считается бесплатной, если ID оканчивается на ``:free``/``-free``
    или цены за prompt и completion равны нулю.

    Args:
        model_id: Идентификатор модели.
        pricing: Необязательный словарь цен из ``/models``.

    Returns:
        ``True`` для бесплатной модели.
    """
    mid = model_id.lower()
    return mid.endswith(":free") or mid.endswith("-free") or _price_is_zero(pricing)


def _is_blacklisted(model_id: str) -> bool:
    """Проверяет ID модели по чёрному списку неподходящих категорий.

    Args:
        model_id: Идентификатор модели.

    Returns:
        ``True``, если ID содержит одно из запрещённых ключевых слов.
    """
    mid = model_id.lower()
    return any(kw in mid for kw in BLACKLIST_KEYWORDS)


async def fetch_free_models(
    base_url: str,
    api_key: str | None = None,
    limit: int = 50,
    min_context_length: int = 16000,
) -> list[dict[str, Any]]:
    """Загружает список бесплатных text-моделей с роутера.

    Делает ``GET {base_url}/models``, отбрасывает чёрный список, не-бесплатные
    модели и модели со слишком коротким контекстом, сортирует по длине контекста
    по убыванию и ограничивает ``limit``.

    Args:
        base_url: Базовый URL OpenAI-совместимого роутера.
        api_key: Необязательный ключ для заголовка ``Authorization``.
        limit: Максимальное число моделей в результате.
        min_context_length: Минимальная длина контекста; значение ``0`` у модели
            (контекст неизвестен) не отбрасывается.

    Returns:
        Список словарей ``{"id", "context_length", "name"}``; пустой список
        при сетевой ошибке или некорректном ответе.
    """
    url = f"{base_url.rstrip('/')}/models"
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Не удалось получить /models с %s: %s", base_url, exc)
        return []

    free: list[dict[str, Any]] = []
    for model in data.get("data", []):
        model_id = str(model.get("id", ""))
        if not model_id or _is_blacklisted(model_id):
            continue
        if not is_free_model(model_id, model.get("pricing")):
            continue
        try:
            context_length = int(model.get("context_length") or 0)
        except (TypeError, ValueError):
            context_length = 0
        # context_length=0 = неизвестен: не отбрасываем (роутер может не отдавать поле)
        if context_length and context_length < min_context_length:
            continue
        free.append({
            "id": model_id,
            "context_length": context_length,
            "name": model.get("name", ""),
        })

    free.sort(key=lambda m: m["context_length"], reverse=True)
    return free[:limit]


async def fetch_free_model_ids(
    base_url: str,
    api_key: str | None = None,
    limit: int = 50,
    min_context_length: int = 16000,
) -> list[str]:
    """Возвращает только идентификаторы бесплатных моделей с роутера.

    Args:
        base_url: Базовый URL роутера.
        api_key: Необязательный API-ключ.
        limit: Максимальное число моделей.
        min_context_length: Минимальная длина контекста.

    Returns:
        Список ID моделей.
    """
    models = await fetch_free_models(base_url, api_key, limit, min_context_length)
    return [m["id"] for m in models]
