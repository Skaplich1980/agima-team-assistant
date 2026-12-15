from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from app.main import create_app
from app.prompts import PRESETS
from core.config import Settings
from core.llm_client import LLMResult


def _client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    settings = Settings(_env_file=None)
    return TestClient(create_app(settings=settings, log_dir=tmp_path / "logs"))


def _ok(answer: str = "Ответ", points: list[str] | None = None) -> LLMResult:
    return LLMResult(
        success=True,
        data={"answer": answer, "key_points": points or ["п1"]},
        model="m",
        tokens_used={"input": 10, "output": 20},
    )


def test_health_without_keys(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["llm_configured"] is False


def test_presets_list(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    resp = client.get("/api/presets")
    assert resp.status_code == 200
    data = resp.json()
    assert {p["id"] for p in data} == set(PRESETS)
    assert all(p["title"] and p["description"] and p["placeholder"] for p in data)


def test_every_preset_has_json_rules(tmp_path, monkeypatch):
    for p in PRESETS.values():
        assert "key_points" in p.system_prompt
        assert "JSON" in p.system_prompt


def test_ask_empty_question_422(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    assert client.post("/api/ask", json={"question": "   "}).status_code == 422


def test_ask_unknown_preset_422(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    resp = client.post("/api/ask", json={"question": "q", "preset": "nope"})
    assert resp.status_code == 422


def test_ask_success_uses_preset_prompt(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    mock = AsyncMock(return_value=_ok())
    client.app.state.llm.chat = mock
    resp = client.post("/api/ask", json={"question": "q", "preset": "decompose"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["answer"] == "Ответ"
    assert body["preset"] == "decompose"
    assert body["model"] == "m"
    assert body["tokens_used"] == {"input": 10, "output": 20}
    assert mock.await_args.kwargs["system_prompt"] == PRESETS["decompose"].system_prompt


def test_ask_default_preset(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    client.app.state.llm.chat = AsyncMock(return_value=_ok())
    resp = client.post("/api/ask", json={"question": "q"})
    assert resp.json()["preset"] == "free"


def test_ask_llm_down_503(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    client.app.state.llm.chat = AsyncMock(
        return_value=LLMResult(success=False, error_message="all down")
    )
    assert client.post("/api/ask", json={"question": "q"}).status_code == 503


def test_ask_bad_shape_502(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    client.app.state.llm.chat = AsyncMock(
        return_value=LLMResult(success=True, data={"wrong": "shape"}, model="m")
    )
    assert client.post("/api/ask", json={"question": "q"}).status_code == 502


def test_ask_empty_answer_502(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    client.app.state.llm.chat = AsyncMock(return_value=_ok(answer="   "))
    assert client.post("/api/ask", json={"question": "q"}).status_code == 502


def test_ask_key_points_sanitized(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    client.app.state.llm.chat = AsyncMock(
        return_value=_ok(points=[" a ", "", "b", "c", "d", "e", "f"])
    )
    resp = client.post("/api/ask", json={"question": "q"})
    assert resp.json()["key_points"] == ["a", "b", "c", "d", "e"]


def test_ask_writes_structured_trace(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    client.app.state.llm.chat = AsyncMock(return_value=_ok())
    client.post("/api/ask", json={"question": "q"})
    lines = client.app.state.run_paths.jsonl_path.read_text(
        encoding="utf-8"
    ).strip().splitlines()
    assert lines
    assert '"event": "ask"' in lines[-1]
