# core/model_resolver.py
"""Подбор бесплатных моделей: живой /models → кэш 7 дней → fallback-список."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from core.config import Settings
from core.openrouter_utils import fetch_free_model_ids

logger = logging.getLogger(__name__)

CACHE_MAX_AGE_DAYS = 7

# ⚠ Кандидаты, НЕ сверены с живым /models. Обновить: python -m scripts.check_models
# Используются ТОЛЬКО если /models недоступен на всех роутерах.
KNOWN_FREE_MODELS: dict[str, list[str]] = {
    "openrouter": [
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "nvidia/nemotron-3.5-super-vl:free",
        "google/gemma-4-31b-it:free",
        "recursive/flint-v1.1:free",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    ],
}


def _normalize(s: str) -> str:
    """'qwen3' матчит 'qwen-3-32b': убираем разделители, lower."""
    return re.sub(r"[-_.\s]", "", s.lower())


class ModelResolver:
    """Выбирает бесплатные модели и строит очередь fallback для LLM-клиента."""

    def __init__(self, settings: Settings) -> None:
        """Сохраняет настройки и путь к файлу кэша моделей.

        Args:
            settings: Конфигурация приложения с путём кэша и списком роутеров.
        """
        self.settings = settings
        self.cache_path = Path(settings.models_cache_path).expanduser().resolve()

    async def get_execution_queue(self) -> list[dict[str, Any]]:
        """Возвращает очередь моделей для fallback-запросов.

        Сначала пытается использовать свежий кэш (моложе 7 дней). Если кэша
        нет или он устарел, строит очередь заново и сохраняет её. Пустую очередь
        не кэширует, чтобы новые ключи подхватились сразу.

        Returns:
            Список конфигураций моделей, отсортированный по приоритету.
        """
        cache = self._load_cache()
        if cache is not None:
            logger.info("Кэш моделей: %s", self.cache_path)
            return cache
        queue = await self._build_queue()
        if queue:  # пустую очередь не кэшируем: ключи могут появиться позже
            self._save_cache(queue)
        return queue

    def _load_cache(self) -> list[dict[str, Any]] | None:
        """Читает кэш очереди моделей с диска.

        Returns:
            Список конфигураций, если кэш существует, не устарел и корректен;
            иначе ``None`` (повреждённый кэш логируется и игнорируется).
        """
        if not self.cache_path.exists():
            return None
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            last_updated = datetime.fromisoformat(data["last_updated"])
            if datetime.now() - last_updated > timedelta(days=CACHE_MAX_AGE_DAYS):
                return None
            queue = data.get("execution_queue")
            return queue if isinstance(queue, list) and queue else None
        except (json.JSONDecodeError, ValueError, KeyError, TypeError, OSError):
            logger.warning("Кэш моделей повреждён — пересканирование.")
            return None

    def _save_cache(self, queue: list[dict[str, Any]]) -> None:
        """Сохраняет очередь моделей в кэш с отметкой времени.

        Args:
            queue: Очередь конфигураций для сохранения.
        """
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "last_updated": datetime.now().isoformat(),
                "execution_queue": queue,
            }
            self.cache_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            logger.warning("Не удалось сохранить кэш моделей: %s", exc)

    async def _build_queue(self) -> list[dict[str, Any]]:
        """Собирает очередь моделей по приоритетам из живого ``/models``.

        Для каждого ключевого слова ``PRIORITY_KEYWORDS`` подбирает модели по
        нормализованному ID, дедуплицирует по ``(router, model_id)`` и сортирует
        по рангу ключевого слова и приоритету роутера. Если ключевые слова не
        совпали, берёт все живые модели; если живой список недоступен —
        аварийный ``KNOWN_FREE_MODELS``.

        Returns:
            Отсортированный список конфигураций моделей с полем ``priority_rank``.
        """
        raw: list[dict[str, Any]] = []
        for router in self.settings.routers_config:
            for model_id in await self._fetch_models_from_router(router):
                raw.append({
                    "router": router["name"],
                    "model_id": model_id,
                    "base_url": router["base_url"],
                    "api_key": router["api_key"],
                    "router_priority": router["priority"],
                })

        queue: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()

        def _add(entry: dict[str, Any], rank: int) -> None:
            key = (entry["router"], entry["model_id"])
            if key in seen:
                return
            seen.add(key)
            queue.append({**entry, "priority_rank": rank})

        for rank, keyword in enumerate(self.settings.priority_keywords):
            norm = _normalize(keyword)
            matched = [m for m in raw if norm in _normalize(m["model_id"])]
            matched.sort(key=lambda m: m["router_priority"])
            for m in matched:
                _add(m, rank)

        if not queue and raw:
            # Живые free-модели лучше устаревшего KNOWN-списка
            for m in sorted(raw, key=lambda m: m["router_priority"]):
                _add(m, 99)

        if not queue:
            logger.warning("/models недоступен — fallback KNOWN_FREE_MODELS (сверь скриптом)")
            for router in self.settings.routers_config:
                for model_id in KNOWN_FREE_MODELS.get(router["name"], []):
                    _add({
                        "router": router["name"],
                        "model_id": model_id,
                        "base_url": router["base_url"],
                        "api_key": router["api_key"],
                        "router_priority": router["priority"],
                    }, 99)

        queue.sort(key=lambda e: (e["priority_rank"], e["router_priority"]))
        return queue

    async def _fetch_models_from_router(self, router: dict[str, Any]) -> list[str]:
        """Получает ID бесплатных моделей у одного роутера.

        Args:
            router: Конфигурация роутера (``name``, ``base_url``, ``api_key``).

        Returns:
            Список ID моделей; пустой список при любой ошибке сети/парсинга
            (сбой одного роутера не должен ломать весь подбор).
        """
        try:
            return await fetch_free_model_ids(
                base_url=router["base_url"],
                api_key=router["api_key"],
                limit=50,
                min_context_length=16000,
            )
        except Exception as exc:  # noqa: BLE001 — сетевой слой не должен ронять подбор
            logger.warning("Роутер %s: сбой получения моделей: %s", router["name"], exc)
            return []
