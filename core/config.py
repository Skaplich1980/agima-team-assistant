# core/config.py
"""Конфигурация. Ключи опциональны: приложение стартует без LLM."""
from __future__ import annotations

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки приложения, читаемые из окружения и ``.env``.

    Все ключи опциональны: без них сервис стартует, но LLM-эндпоинты
    отвечают ошибкой доступности.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Роутеры: OpenRouter ---
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1", alias="OPENROUTER_BASE_URL"
    )

    # --- LLM ---
    priority_keywords_str: str = Field(
        default="qwen3, deepseek-v3, qwen-2.5-72b, deepseek-r1",
        alias="PRIORITY_KEYWORDS",
    )
    models_cache_path: str = Field(default="./models_cache.json", alias="MODELS_CACHE_PATH")
    llm_timeout: float = Field(default=120.0, gt=0, alias="LLM_TIMEOUT")
    max_retries: int = Field(default=0, ge=0, alias="MAX_RETRIES")

    # --- Agnes CLI (опционально) ---
    agnes_api_key: str = Field(default="", alias="AGNES_API_KEY")
    agnes_cli_path: str = Field(default="agnes", alias="AGNES_CLI_PATH")
    agnes_model: str = Field(default="agnes/agnes-2.5-flash", alias="AGNES_MODEL")
    agnes_timeout: int = Field(default=300, gt=0, alias="AGNES_TIMEOUT")

    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    @field_validator("openrouter_api_key", "agnes_api_key")
    @classmethod
    def _clean_key(cls, v: str) -> str:
        """Нормализует API-ключ: убирает пробелы и отсекает плейсхолдеры.

        Плейсхолдер ``REPLACE_ME`` и строки короче 10 символов считаются
        отсутствующим ключом.

        Args:
            v: Сырое значение ключа из окружения.

        Returns:
            Очищенный ключ либо ``""``, если ключ невалиден.
        """
        v = v.strip()
        # Плейсхолдер из .env.example и мусор считаем отсутствующим ключом
        if "REPLACE_ME" in v.upper() or len(v) < 10:
            return ""
        return v

    @field_validator("log_level")
    @classmethod
    def _check_log_level(cls, v: str) -> str:
        """Приводит уровень логирования к верхнему регистру и валидирует его.

        Args:
            v: Уровень из окружения (например, ``debug``).

        Returns:
            Уровень в верхнем регистре.

        Raises:
            ValueError: Если уровень не входит в список поддерживаемых.
        """
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        v = v.upper()
        if v not in allowed:
            raise ValueError(f"LOG_LEVEL '{v}' недопустим: {sorted(allowed)}")
        return v

    @property
    def priority_keywords(self) -> list[str]:
        """Разбирает строку ``PRIORITY_KEYWORDS`` в список ключевых слов.

        Returns:
            Список непустых ключевых слов в порядке приоритета.
        """
        return [k.strip() for k in self.priority_keywords_str.split(",") if k.strip()]

    @property
    def routers_config(self) -> list[dict]:
        """Возвращает только роутеры с валидным ключом, в порядке приоритета.

        Returns:
            Список конфигураций ``{name, base_url, api_key, priority}``.
        """
        routers: list[dict] = []
        if self.openrouter_api_key:
            routers.append({
                "name": "openrouter",
                "base_url": self.openrouter_base_url,
                "api_key": self.openrouter_api_key,
                "priority": 0,
            })
        return routers

    @property
    def llm_available(self) -> bool:
        """Показывает, есть ли хотя бы один роутер с валидным ключом.

        Returns:
            ``True``, если LLM доступен, иначе ``False``.
        """
        return bool(self.routers_config)
