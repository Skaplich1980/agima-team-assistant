import pytest

from core.config import Settings
from core.llm_client import LLMClient

pytestmark = pytest.mark.llm


async def test_real_llm_json():
    """Smoke-тест реального запроса к LLM; пропускается без ключей."""
    settings = Settings()  # реальный .env
    if not settings.llm_available:
        pytest.skip("Нет ключей в .env — smoke пропущен")
    client = LLMClient(settings)
    result = await client.chat(
        system_prompt='Return ONLY a JSON object: {"pong": true}. No markdown.',
        user_prompt="ping",
        max_tokens=50,
        json_kind="object",
    )
    assert result.success, result.error_message
    assert isinstance(result.data, dict)
