from fastapi.testclient import TestClient
from app.main import create_app
from core.config import Settings


def test_root_serves_static(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    client = TestClient(create_app(settings=Settings(_env_file=None),
                                   log_dir=tmp_path / "logs"))
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")
