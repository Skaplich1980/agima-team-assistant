# app/schemas.py
from pydantic import BaseModel, Field, field_validator

from app.prompts import DEFAULT_PRESET, PRESETS


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    preset: str = Field(default=DEFAULT_PRESET)

    @field_validator("question")
    @classmethod
    def _strip_question(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Вопрос не может быть пустым")
        return v

    @field_validator("preset")
    @classmethod
    def _known_preset(cls, v: str) -> str:
        if v not in PRESETS:
            raise ValueError(f"Неизвестный пресет: {v}")
        return v


class AskLLMOutput(BaseModel):
    """Схема ответа LLM. Мягкие sanity-checks: мелочи чиним, а не роняем ответ."""

    answer: str = Field(min_length=1)
    key_points: list[str] = Field(default_factory=list)

    @field_validator("answer")
    @classmethod
    def _clean_answer(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Пустой ответ модели")
        return v

    @field_validator("key_points")
    @classmethod
    def _clean_points(cls, v: list[str]) -> list[str]:
        return [p.strip() for p in v if p.strip()][:5]


class AskResponse(BaseModel):
    answer: str
    key_points: list[str]
    preset: str
    model: str | None = None
    tokens_used: dict[str, int] | None = None


class PresetInfo(BaseModel):
    id: str
    title: str
    description: str
    placeholder: str


class HealthResponse(BaseModel):
    status: str
    llm_configured: bool
    routers: list[str]
