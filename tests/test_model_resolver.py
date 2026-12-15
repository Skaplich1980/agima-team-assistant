from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from core.model_resolver import ModelResolver


@pytest.fixture
def resolver(settings):
    """Резолвер с настройками из тестового окружения."""
    return ModelResolver(settings)


def _write_cache(path: Path, queue: list, age_days: int = 0) -> None:
    """Записывает кэш моделей с заданным возрастом в днях."""
    payload = {
        "last_updated": (datetime.now() - timedelta(days=age_days)).isoformat(),
        "execution_queue": queue,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _fake_fetch(models_by_router: dict[str, list[str]]):
    """Возвращает подмену ``_fetch_models_from_router`` по словарю моделей."""
    async def fetch(router):
        return models_by_router.get(router["name"], [])
    return fetch


class TestCache:
    """Проверки работы кэша очереди моделей."""

    async def test_fresh_cache_used(self, resolver, env_vars):
        """Свежий кэш используется без пересбора очереди."""
        expected = [{"router": "openrouter", "model_id": "nvidia/nemotron-3-ultra-550b-a55b:free"}]
        _write_cache(Path(env_vars["MODELS_CACHE_PATH"]), expected, age_days=3)
        with patch.object(resolver, "_build_queue", new=AsyncMock()) as mock_build:
            assert await resolver.get_execution_queue() == expected
            mock_build.assert_not_awaited()

    async def test_stale_cache_ignored(self, resolver, env_vars):
        """Устаревший кэш игнорируется — очередь строится заново."""
        _write_cache(Path(env_vars["MODELS_CACHE_PATH"]), [{"old": 1}], age_days=10)
        with patch.object(
            resolver, "_build_queue", new=AsyncMock(return_value=[{"new": 1}])
        ) as mock_build:
            assert await resolver.get_execution_queue() == [{"new": 1}]
            mock_build.assert_awaited_once()

    async def test_corrupted_cache(self, resolver, env_vars):
        """Повреждённый кэш игнорируется без падения."""
        Path(env_vars["MODELS_CACHE_PATH"]).write_text("{bad json", encoding="utf-8")
        with patch.object(resolver, "_build_queue", new=AsyncMock(return_value=[])):
            assert await resolver.get_execution_queue() == []

    async def test_cache_saved(self, resolver, env_vars):
        """Непустая очередь сохраняется в кэш."""
        with patch.object(
            resolver, "_build_queue", new=AsyncMock(return_value=[{"x": 1}])
        ):
            await resolver.get_execution_queue()
        data = json.loads(Path(env_vars["MODELS_CACHE_PATH"]).read_text(encoding="utf-8"))
        assert data["execution_queue"] == [{"x": 1}]

    async def test_empty_queue_not_cached(self, resolver, env_vars):
        """Пустая очередь не кэшируется."""
        with patch.object(resolver, "_build_queue", new=AsyncMock(return_value=[])):
            await resolver.get_execution_queue()
        assert not Path(env_vars["MODELS_CACHE_PATH"]).exists()


class TestMatching:
    """Проверки подбора и ранжирования моделей."""

    async def test_keyword_normalization(self, resolver):
        """Ключевое слово матчит модель с разделителями в ID."""
        fake = {"openrouter": ["nvidia/nemotron-3-ultra-550b-a55b:free"]}
        with patch.object(resolver, "_fetch_models_from_router", side_effect=_fake_fetch(fake)):
            queue = await resolver._build_queue()
        assert queue[0]["model_id"] == "nvidia/nemotron-3-ultra-550b-a55b:free"
        assert queue[0]["priority_rank"] == 0

    async def test_router_priority_same_rank(self, resolver):
        """Внутри одного ранга сохраняется порядок роутера."""
        fake = {
            "openrouter": ["nvidia/nemotron-3-ultra-550b-a55b:free", "google/gemma-4-31b-it:free"],
        }
        with patch.object(resolver, "_fetch_models_from_router", side_effect=_fake_fetch(fake)):
            queue = await resolver._build_queue()
        assert queue[0]["router"] == "openrouter"
        assert queue[1]["router"] == "openrouter"

    async def test_rank_order(self, resolver):
        """Модели выстраиваются в порядке ключевых слов."""
        fake = {"openrouter": ["nvidia/nemotron-3-ultra-550b-a55b:free", "google/gemma-4-31b-it:free"]}
        with patch.object(resolver, "_fetch_models_from_router", side_effect=_fake_fetch(fake)):
            queue = await resolver._build_queue()
        assert queue[0]["priority_rank"] == 0  # nemotron
        assert queue[1]["priority_rank"] == 1  # gemma

    async def test_dedup(self, resolver):
        """Дубликаты ``(router, model_id)`` схлопываются."""
        fake = {"openrouter": ["nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia/nemotron-3-ultra-550b-a55b:free"]}
        with patch.object(resolver, "_fetch_models_from_router", side_effect=_fake_fetch(fake)):
            queue = await resolver._build_queue()
        assert len(queue) == 1

    async def test_fallback_to_known(self, resolver, monkeypatch):
        """При недоступном ``/models`` используется резервный список."""
        monkeypatch.setattr(
            "core.model_resolver.KNOWN_FREE_MODELS",
            {"openrouter": ["test/model:free"]},
        )
        with patch.object(resolver, "_fetch_models_from_router", side_effect=_fake_fetch({})):
            queue = await resolver._build_queue()
        assert [e["model_id"] for e in queue] == ["test/model:free"]

    async def test_live_models_preferred_over_known(self, resolver):
        """Живые модели приоритетнее устаревшего ``KNOWN_FREE_MODELS``."""
        # Keywords не совпали, но живые модели есть → они, а не устаревший KNOWN
        fake = {"openrouter": ["some/unknown-model:free"]}
        with patch.object(resolver, "_fetch_models_from_router", side_effect=_fake_fetch(fake)):
            queue = await resolver._build_queue()
        assert queue[0]["model_id"] == "some/unknown-model:free"
        assert queue[0]["priority_rank"] == 99
