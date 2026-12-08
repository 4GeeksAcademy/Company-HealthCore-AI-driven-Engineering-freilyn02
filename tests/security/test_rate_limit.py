"""Per-user rate limiting on the routes that spend model or pipeline budget.

HTTP routes answer 429 with a Retry-After header. The limits come from environment variables.
The chat WebSocket is covered in tests/pipelines/test_chat_ws.py, next to its fixtures.
"""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("SECRET_KEY", "test-only-secret-key-not-used-anywhere-else")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

REPO_ROOT = Path(__file__).resolve().parents[2]
API_DIR = REPO_ROOT / "services" / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.append(str(REPO_ROOT))

from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core import rate_limit  # noqa: E402
from app.core.deps import get_current_user  # noqa: E402
from database import get_db  # noqa: E402
from routers import agent as agent_router_module  # noqa: E402
from routers import knowledge as knowledge_router_module  # noqa: E402
from routers import rfp as rfp_router_module  # noqa: E402

QUESTION = "What is the no-show fee policy?"


class _NoTickets:
    """Stands in for the database session: no ticket exists, so generate answers 404 fast."""

    def get(self, *args, **kwargs):
        return None


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(agent_router_module, "run_agent", lambda question, session_id=None: ("run-test", {"answer": "stub"}))
    monkeypatch.setattr(knowledge_router_module, "rag_query", lambda question: "stub")
    app = FastAPI()
    for module in (agent_router_module, knowledge_router_module, rfp_router_module):
        app.include_router(module.router)

    @app.exception_handler(HTTPException)
    async def keep_headers(request, exc):  # same behaviour as main.py: headers reach the client
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    app.dependency_overrides[get_current_user] = lambda: {"id": 1, "role": "user"}
    app.dependency_overrides[get_db] = lambda: _NoTickets()
    return app


def _calls(client):
    return {
        "agent": lambda: client.post("/agent/query", json={"question": QUESTION}),
        "knowledge": lambda: client.post("/knowledge/query", json={"question": QUESTION}),
        # a non-PDF upload is rejected with 400 before anything is written: the attempt still counts
        "rfp_upload": lambda: client.post("/rfp/tickets", files={"file": ("rfp.txt", b"not a pdf")}),
        "rfp_generate": lambda: client.post("/rfp/tickets/999/generate"),
    }


@pytest.mark.parametrize("scope", ["agent", "knowledge", "rfp_upload", "rfp_generate"])
def test_the_request_over_the_limit_gets_429_with_retry_after(app, monkeypatch, scope):
    env_name, _ = rate_limit.DEFAULTS[scope]
    monkeypatch.setenv(env_name, "3")
    call = _calls(TestClient(app))[scope]

    within_limit = [call().status_code for _ in range(3)]
    assert 429 not in within_limit

    blocked = call()
    assert blocked.status_code == 429
    assert 1 <= int(blocked.headers["Retry-After"]) <= rate_limit.DEFAULT_WINDOW_SECONDS


def test_the_limit_is_per_user(app, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AGENT_PER_WINDOW", "1")
    client = TestClient(app)
    current = {"id": 1}
    app.dependency_overrides[get_current_user] = lambda: current

    assert client.post("/agent/query", json={"question": QUESTION}).status_code == 200
    assert client.post("/agent/query", json={"question": QUESTION}).status_code == 429
    current["id"] = 2  # another user has their own window
    assert client.post("/agent/query", json={"question": QUESTION}).status_code == 200


def test_the_window_slides(app, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AGENT_PER_WINDOW", "1")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "10")
    now = [1000.0]
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: now[0])
    client = TestClient(app)

    assert client.post("/agent/query", json={"question": QUESTION}).status_code == 200
    blocked = client.post("/agent/query", json={"question": QUESTION})
    assert blocked.status_code == 429 and blocked.headers["Retry-After"] == "10"
    now[0] += 10
    assert client.post("/agent/query", json={"question": QUESTION}).status_code == 200


def test_zero_disables_a_limit(app, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AGENT_PER_WINDOW", "0")
    client = TestClient(app)
    assert all(client.post("/agent/query", json={"question": QUESTION}).status_code == 200 for _ in range(30))


def test_the_default_limits_leave_normal_use_untouched(app):
    client = TestClient(app)
    assert all(client.post("/knowledge/query", json={"question": QUESTION}).status_code == 200 for _ in range(10))


def test_an_unauthenticated_request_is_rejected_before_it_counts(app):
    app.dependency_overrides.pop(get_current_user)
    client = TestClient(app)
    assert client.post("/agent/query", json={"question": QUESTION}).status_code == 401
    assert rate_limit._hits == {}
