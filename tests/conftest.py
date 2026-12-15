from __future__ import annotations

import pytest

from core.config import Settings


@pytest.fixture
def env_vars(monkeypatch, tmp_path):
    """Задаёт тестовые переменные окружения и путь кэша в ``tmp_path``."""
    env = {
        "OPENROUTER_API_KEY": "sk-or-test-key-1234567890",
        "PRIORITY_KEYWORDS": "nemotron, gemma",
        "MODELS_CACHE_PATH": str(tmp_path / "models_cache.json"),
        "MAX_RETRIES": "0",
        "LOG_LEVEL": "DEBUG",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return env


@pytest.fixture
def settings(env_vars) -> Settings:
    """Создаёт настройки из тестового окружения без реального ``.env``."""
    # _env_file=None — реальный .env не протекает в unit-тесты
    return Settings(_env_file=None)
