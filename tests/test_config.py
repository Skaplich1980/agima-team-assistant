from core.config import Settings


def test_starts_without_keys(monkeypatch):
    """Без ключей приложение стартует: LLM недоступен, список роутеров пуст."""
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    s = Settings(_env_file=None)
    assert s.llm_available is False
    assert s.routers_config == []


def test_placeholder_key_ignored(monkeypatch):
    """Плейсхолдер ``REPLACE_ME`` трактуется как отсутствующий ключ."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-REPLACE_ME")
    s = Settings(_env_file=None)
    assert s.openrouter_api_key == ""


def test_router_order_openrouter_only(settings):
    """При наличии ключа конфигурируется только OpenRouter с приоритетом 0."""
    routers = settings.routers_config
    assert [r["name"] for r in routers] == ["openrouter"]
    assert [r["priority"] for r in routers] == [0]


def test_priority_keywords_parsing(settings):
    """``PRIORITY_KEYWORDS`` корректно разбирается в список."""
    assert settings.priority_keywords == ["nemotron", "gemma"]
