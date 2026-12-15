# app/routes.py
from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError

from app.prompts import PRESETS
from app.schemas import (
    AskLLMOutput,
    AskRequest,
    AskResponse,
    HealthResponse,
    PresetInfo,
)
from core.llm_client import LLMClient
from core.logger_setup import emit_structured_event

router = APIRouter()


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    settings = request.app.state.settings
    return HealthResponse(
        status="ok",
        llm_configured=settings.llm_available,
        routers=[r["name"] for r in settings.routers_config],
    )


@router.get("/api/presets", response_model=list[PresetInfo])
async def list_presets() -> list[PresetInfo]:
    """UI берёт пресеты с сервера — специализация описана в одном месте."""
    return [
        PresetInfo(
            id=p.id, title=p.title, description=p.description, placeholder=p.placeholder
        )
        for p in PRESETS.values()
    ]


@router.post("/api/ask", response_model=AskResponse)
async def ask(payload: AskRequest, request: Request) -> AskResponse:
    llm: LLMClient = request.app.state.llm
    preset = PRESETS[payload.preset]
    result = await llm.chat(
        system_prompt=preset.system_prompt,
        user_prompt=payload.question,
        temperature=0.3,
        max_tokens=900,
        json_kind="object",
    )
    emit_structured_event(
        request.app.state.logger,
        "ask",
        "api",
        result.model or "-",
        result.success,
        tokens_used=result.tokens_used,
        preset=preset.id,
    )
    if not result.success:
        raise HTTPException(status_code=503, detail=result.error_message)
    try:
        parsed = AskLLMOutput.model_validate(result.data)
    except ValidationError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"LLM вернул невалидную структуру: {exc.errors()[:3]}",
        )
    return AskResponse(
        **parsed.model_dump(),
        preset=preset.id,
        model=result.model,
        tokens_used=result.tokens_used,
    )
