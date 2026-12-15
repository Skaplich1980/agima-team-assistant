# scripts/check_models.py
"""Сверка KNOWN_FREE_MODELS с живым /models: python -m scripts.check_models"""
from __future__ import annotations

import asyncio

from core.config import Settings
from core.openrouter_utils import fetch_free_models


async def main() -> None:
    """Печатает бесплатные модели каждого роутера для сверки резервного списка.

    Если ключей нет — сообщает, что проверять нечего.
    """
    settings = Settings()
    if not settings.routers_config:
        print("Нет ключей в .env — нечего проверять.")
        return
    for router in settings.routers_config:
        models = await fetch_free_models(
            router["base_url"], router["api_key"], limit=200, min_context_length=0
        )
        print(f"\n=== {router['name']}: {len(models)} free-моделей ===")
        for m in models:
            print(f"  {m['id']}  (ctx={m['context_length']})")


if __name__ == "__main__":
    asyncio.run(main())
