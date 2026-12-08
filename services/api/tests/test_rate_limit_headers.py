"""The real app (main.py) must deliver the Retry-After header of a 429 to the client."""

from fastapi.testclient import TestClient

from app.core import rate_limit
from app.core.deps import get_current_user
from main import app
from routers import agent as agent_router_module


def test_main_app_returns_429_with_retry_after(monkeypatch):
    monkeypatch.setattr(agent_router_module, "run_agent", lambda question, session_id=None: ("run-test", {"answer": "stub"}))
    monkeypatch.setenv("RATE_LIMIT_AGENT_PER_WINDOW", "1")
    rate_limit.reset()
    app.dependency_overrides[get_current_user] = lambda: {"id": 987654, "role": "user"}
    try:
        client = TestClient(app)
        body = {"question": "What is the no-show fee policy?"}
        assert client.post("/agent/query", json=body).status_code == 200
        blocked = client.post("/agent/query", json=body)
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        rate_limit.reset()
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1


def test_main_app_keeps_www_authenticate_on_401():
    response = TestClient(app).post("/agent/query", json={"question": "hello"})
    assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
