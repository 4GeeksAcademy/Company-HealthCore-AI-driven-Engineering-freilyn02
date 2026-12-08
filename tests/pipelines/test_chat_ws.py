"""WebSocket chat (Milestone 10, part 2): /ws/chat/{session_id} over the real LangGraph agent.

The model provider is a fake HTTP stream (httpx.stream is replaced) so the real chat_text
streaming loop, the real graph and its guards run. Retrieval and memory use in-memory fakes.
No network, no Redis, no Qdrant, no live model. All data is fake.
"""

import json
import logging
import os
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

os.environ.setdefault("SECRET_KEY", "test-only-secret-key-not-used-anywhere-else")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from agent import nodes, tracing  # noqa: E402
from agent.harness import observability  # noqa: E402
from agent.memory import llm, runtime  # noqa: E402
from agent.prompts.system import SAFE_OUTPUT_MESSAGE  # noqa: E402
from app.core import deps  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from chat import auth as chat_auth  # noqa: E402
from chat import router as chat_router  # noqa: E402
from chat.models import CHAT_EVENTS  # noqa: E402
from chat.service import ChatService  # noqa: E402

QUESTION = "Do Medicare patients pay a no-show fee?"
CHUNKS = [{"text": "No-show fees apply to some commercial insurance plans.", "score": 0.9}]
REPLY = "Medicare patients are not charged no-show fees under the appointment policy. " * 9
USERS = {1: {"id": 1, "email": "owner@example.test"}, 2: {"id": 2, "email": "other@example.test"}}


class FakeProvider:
    """One streamed model response. Records whether the HTTP response was closed."""

    def __init__(self, reply=REPLY, proposal=None, size=6, delay=0.0, pause_after=None, raw=None):
        raw = raw if raw is not None else json.dumps({"reply": reply, "memory_proposal": proposal})
        self.deltas = [raw[i : i + size] for i in range(0, len(raw), size)]
        self.delay = delay
        self.pause_after = pause_after
        self.sent = 0
        self.closed = threading.Event()
        self.paused = threading.Event()
        self.proceed = threading.Event()
        self.request: dict = {}

    def question_sent(self) -> str:
        return self.request["messages"][-1]["content"].split("QUESTION:\n")[-1]

    # --- the part of the httpx.stream(...) context manager the app uses
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed.set()

    def raise_for_status(self):
        pass

    def iter_lines(self):
        for i, delta in enumerate(self.deltas):
            if self.pause_after == i:
                self.paused.set()
                self.proceed.wait(timeout=15)
            if self.delay:
                time.sleep(self.delay)
            self.sent += 1
            yield "data: " + json.dumps({"choices": [{"delta": {"content": delta}}]})
        yield "data: [DONE]"


@pytest.fixture
def providers(monkeypatch):
    queue: list[FakeProvider] = []
    used: list[FakeProvider] = []

    def fake_stream(method, url, **kwargs):
        provider = queue.pop(0)
        provider.request = kwargs["json"]
        assert kwargs["json"]["stream"] is True
        used.append(provider)
        return provider

    monkeypatch.setattr(llm.httpx, "stream", fake_stream)
    monkeypatch.setattr(llm, "_generation_settings", lambda: ("http://model.test", "test-key", "test-model"))
    return queue, used


@pytest.fixture(autouse=True)
def agent_env(tmp_path, monkeypatch):
    monkeypatch.setattr(tracing, "TRACE_DIR", tmp_path)
    monkeypatch.setattr(nodes, "retrieve", lambda question: CHUNKS)
    monkeypatch.setattr(deps, "get_user", lambda user_id: USERS.get(user_id))
    monkeypatch.setattr(chat_auth, "get_user", lambda user_id: USERS.get(user_id))
    observability.reset()
    backends = runtime.use_in_memory()
    yield backends
    observability.reset()
    runtime.use_in_memory()


@pytest.fixture
def service():
    return ChatService()


@pytest.fixture
def client(service):
    app = FastAPI()
    app.include_router(chat_router.router)
    app.dependency_overrides[chat_router.get_chat_service] = lambda: service
    with TestClient(app) as test_client:  # one event loop for the whole test
        yield test_client


def token(user_id=1) -> str:
    return create_access_token({"sub": str(user_id)})


def new_session(client, user_id=1) -> str:
    res = client.post("/chat/sessions", headers={"Authorization": f"Bearer {token(user_id)}"})
    assert res.status_code == 201
    return res.json()["session_id"]


def recv(ws) -> dict:
    return json.loads(ws.receive_text())


def open_chat(client, session_id, user_id=1):
    ws = client.websocket_connect(f"/ws/chat/{session_id}")
    ws.__enter__()
    ws.send_text(json.dumps({"event": "auth", "data": {"token": token(user_id)}}))
    first = recv(ws)
    assert first["event"] == "session_snapshot"
    return ws, first["data"]


def send(ws, event, **data):
    ws.send_text(json.dumps({"event": event, "data": data}))


def collect_until(ws, *names):
    events = []
    while True:
        frame = recv(ws)
        events.append(frame)
        if frame["event"] in names:
            return events


# ----------------------------------------------------------------------------- auth
def test_creating_a_session_needs_the_jwt(client):
    assert client.post("/chat/sessions").status_code == 401
    res = client.post("/chat/sessions", headers={"Authorization": f"Bearer {token()}"})
    body = res.json()
    assert res.status_code == 201
    assert set(body) == {"session_id", "agent_id", "user_id", "status", "created_at"}
    assert body["agent_id"] == "compliance_assistant" and body["status"] == "active" and body["user_id"] == 1


def test_unknown_agent_is_rejected(client):
    res = client.post(
        "/chat/sessions", json={"agent_id": "nope"}, headers={"Authorization": f"Bearer {token()}"}
    )
    assert res.status_code == 422


@pytest.mark.parametrize(
    "first_frame",
    [
        json.dumps({"event": "auth", "data": {"token": "not-a-jwt"}}),
        json.dumps({"event": "auth", "data": {}}),
        json.dumps({"event": "user_message", "data": {"content": "hi"}}),  # chat event before auth
        "not json",
    ],
)
def test_bad_first_frame_closes_with_4401_before_any_chat_event(client, first_frame):
    session_id = new_session(client)
    with client.websocket_connect(f"/ws/chat/{session_id}") as ws:
        ws.send_text(first_frame)
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()  # the very first thing the client sees is the close
    assert closed.value.code == 4401


def test_late_auth_frame_closes_with_4401(client, monkeypatch):
    monkeypatch.setattr(chat_router, "AUTH_TIMEOUT_SECONDS", 0.2)
    session_id = new_session(client)
    with client.websocket_connect(f"/ws/chat/{session_id}") as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 4401


def test_only_the_owner_can_connect(client):
    session_id = new_session(client, user_id=1)
    with client.websocket_connect(f"/ws/chat/{session_id}") as ws:
        ws.send_text(json.dumps({"event": "auth", "data": {"token": token(2)}}))
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 4403
    with client.websocket_connect("/ws/chat/does-not-exist") as ws:
        ws.send_text(json.dumps({"event": "auth", "data": {"token": token(1)}}))
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 4404


# ----------------------------------------------------------------------------- contract
def test_event_contract_and_streamed_text(client, providers):
    queue, used = providers
    queue.append(FakeProvider(proposal=None))
    session_id = new_session(client)
    ws, snapshot = open_chat(client, session_id)
    assert snapshot["session"]["session_id"] == session_id and snapshot["messages"] == []

    send(ws, "user_message", text=QUESTION)
    events = collect_until(ws, "generation_completed")
    ws.__exit__(None, None, None)

    names = [e["event"] for e in events]
    assert set(names) <= set(CHAT_EVENTS)
    assert names[0] == "user_message" and names[-1] == "generation_completed"
    assert names.count("token_chunk") >= 2
    user_event, completed = events[0]["data"], events[-1]["data"]
    assert user_event["text"] == QUESTION and user_event["session_id"] == session_id
    chunks = [e["data"] for e in events if e["event"] == "token_chunk"]
    assert [c["offset"] for c in chunks] == sorted(c["offset"] for c in chunks)
    streamed = "".join(c["token"] for c in chunks)
    assert streamed == completed["content"] and completed["replace"] is False
    assert "memory_proposal" not in streamed and "{" not in streamed  # never raw JSON
    assert completed["message_id"] == chunks[0]["message_id"]
    assert len(used) == 1  # a single model call for the turn


REQUIRED_KEYS = {
    "user_message": {"session_id", "text"},
    "token_chunk": {"session_id", "token", "sequence"},
    "interrupt_requested": {"session_id", "new_input"},
    "generation_interrupted": {"session_id", "message_id", "status"},
    "generation_completed": {"session_id", "message_id"},
    "session_snapshot": {"session_id", "messages"},
}
# Extras the UI needs. Nothing else may appear in a payload.
EXTRA_KEYS = {
    "user_message": {"turn_id", "assistant_message_id"},
    "token_chunk": {"message_id", "offset"},
    "interrupt_requested": {"turn_id"},
    "generation_interrupted": set(),
    "generation_completed": {"content", "replace", "guardrail", "status"},
    "session_snapshot": {"session"},
}


def test_every_event_carries_exactly_the_briefing_keys(client, providers):
    queue, _ = providers
    queue.append(FakeProvider(reply=REPLY * 3, delay=0.005))  # will be interrupted
    queue.append(FakeProvider(reply="UK GDPR applies to the UK clinics of HealthCore."))
    session_id = new_session(client)
    ws, snapshot_data = open_chat(client, session_id)
    frames = [{"event": "session_snapshot", "data": snapshot_data}]

    send(ws, "user_message", text=QUESTION)
    while True:
        frame = recv(ws)
        frames.append(frame)
        if frame["event"] == "token_chunk":
            break
    send(ws, "interrupt_requested", new_input="I meant UK GDPR")
    frames += collect_until(ws, "generation_completed")
    ws.__exit__(None, None, None)

    assert {f["event"] for f in frames} == set(REQUIRED_KEYS)  # all six events were exercised
    for frame in frames:
        name, data = frame["event"], frame["data"]
        assert REQUIRED_KEYS[name] <= set(data), name
        assert set(data) <= REQUIRED_KEYS[name] | EXTRA_KEYS[name], (name, set(data))
        assert data["session_id"] == session_id
    by_name = {f["event"]: f["data"] for f in frames}
    assert by_name["generation_interrupted"]["status"] == "interrupted"
    assert by_name["interrupt_requested"]["new_input"] == "I meant UK GDPR"
    assert isinstance(by_name["session_snapshot"]["messages"], list)


def test_token_sequence_is_an_integer_that_increases_per_generation(client, providers):
    queue, _ = providers
    queue.append(FakeProvider())
    queue.append(FakeProvider())
    ws, _ = open_chat(client, new_session(client))
    generations = []
    for _ in range(2):
        send(ws, "user_message", text=QUESTION)
        events = collect_until(ws, "generation_completed")
        generations.append([e["data"]["sequence"] for e in events if e["event"] == "token_chunk"])
    ws.__exit__(None, None, None)
    for sequence in generations:
        assert all(type(n) is int for n in sequence)
        assert sequence == list(range(1, len(sequence) + 1))  # 1, 2, 3 ... restarts for each generation


def test_interrupt_with_new_input_after_the_generation_finished_still_starts_a_new_turn(client, providers):
    queue, used = providers
    queue.append(FakeProvider(reply="Medicare patients are not charged no-show fees."))
    queue.append(FakeProvider(reply="UK GDPR applies to the UK clinics of HealthCore."))
    session_id = new_session(client)
    ws, _ = open_chat(client, session_id)
    send(ws, "user_message", text=QUESTION)
    collect_until(ws, "generation_completed")  # the first generation is over

    send(ws, "interrupt_requested", new_input="I meant UK GDPR")
    events = collect_until(ws, "generation_completed")
    names = [e["event"] for e in events if e["event"] != "token_chunk"]
    assert names == ["user_message", "generation_completed"]  # nothing to stop, but a new turn ran
    assert events[0]["data"]["text"] == "I meant UK GDPR"
    assert len(used) == 2
    assert QUESTION in used[1].question_sent() and "I meant UK GDPR" in used[1].question_sent()
    ws.__exit__(None, None, None)

    ws, snapshot = open_chat(client, session_id)
    assert [(m["role"], m["status"]) for m in snapshot["messages"]] == [
        ("user", "completed"),
        ("assistant", "completed"),  # the finished answer was not marked as interrupted
        ("user", "completed"),
        ("assistant", "completed"),
    ]
    ws.__exit__(None, None, None)


def test_answers_that_do_not_stream_from_the_model_are_still_chunked(client, providers):
    queue, used = providers
    ws, _ = open_chat(client, new_session(client))
    send(ws, "user_message", text="hello")  # a greeting: the graph answers without the model stream
    events = collect_until(ws, "generation_completed")
    streamed = "".join(e["data"]["token"] for e in events if e["event"] == "token_chunk")
    assert streamed and streamed == events[-1]["data"]["content"] and used == []
    ws.__exit__(None, None, None)


def test_tokens_arrive_before_generation_finishes(client, providers):
    queue, used = providers
    provider = FakeProvider(pause_after=80)  # the model stalls in the middle of the answer
    queue.append(provider)
    ws, _ = open_chat(client, new_session(client))
    send(ws, "user_message", text=QUESTION)

    seen = []
    while True:
        frame = recv(ws)
        seen.append(frame["event"])
        if frame["event"] == "token_chunk":
            break
    assert provider.paused.wait(timeout=10), "the provider should be stalled"
    assert not provider.closed.is_set() and "generation_completed" not in seen  # still generating
    provider.proceed.set()
    collect_until(ws, "generation_completed")
    ws.__exit__(None, None, None)


# ----------------------------------------------------------------------------- interrupt
def test_interrupt_really_stops_the_provider_and_keeps_the_partial_message(client, providers, agent_env):
    queue, used = providers
    store, pending, audit = agent_env
    first = FakeProvider(
        reply=REPLY * 3, proposal={"fact": "A fake clinic fact.", "keys": ["fake"], "reason": "x"}, delay=0.005
    )
    queue.append(first)
    session_id = new_session(client)
    ws, _ = open_chat(client, session_id)
    send(ws, "user_message", text=QUESTION)
    shown = ""
    while len(shown) < 40:
        frame = recv(ws)
        if frame["event"] == "token_chunk":
            shown += frame["data"]["token"]

    send(ws, "interrupt_requested")
    events = collect_until(ws, "generation_interrupted")
    assert [e["event"] for e in events if e["event"] != "token_chunk"] == [
        "interrupt_requested",
        "generation_interrupted",
    ]
    assert events[-1]["data"]["status"] == "interrupted"

    assert first.closed.is_set()  # the HTTP response to the provider was closed ...
    assert first.sent < len(first.deltas)  # ... and the model stream did not run to the end
    assert pending.get(session_id) is None and store.list() == []  # no memory proposal saved

    sent_after = first.sent
    time.sleep(0.1)
    assert first.sent == sent_after  # nothing keeps consuming the stream in the background
    ws.__exit__(None, None, None)

    ws2, snapshot = open_chat(client, session_id)  # history keeps the partial message, marked
    assistant = [m for m in snapshot["messages"] if m["role"] == "assistant"][-1]
    assert assistant["status"] == "interrupted" and assistant["content"].startswith(shown)
    assert snapshot["session"]["status"] == "interrupted"
    ws2.__exit__(None, None, None)


def test_interrupt_with_new_input_starts_a_new_turn_that_keeps_the_context(client, providers):
    queue, used = providers
    queue.append(FakeProvider(reply=REPLY * 3, delay=0.005))
    queue.append(FakeProvider(reply="UK GDPR applies to the HealthCore clinics in the UK."))
    session_id = new_session(client)
    ws, _ = open_chat(client, session_id)
    send(ws, "user_message", text="What is our data retention policy?")
    while recv(ws)["event"] != "token_chunk":
        pass

    send(ws, "interrupt_requested", new_input="I meant UK GDPR")
    events = collect_until(ws, "generation_completed")
    names = [e["event"] for e in events if e["event"] != "token_chunk"]
    assert names == ["interrupt_requested", "generation_interrupted", "user_message", "generation_completed"]
    new_user = next(e for e in events if e["event"] == "user_message")["data"]
    assert new_user["text"] == "I meant UK GDPR"  # the history shows what the user typed

    agent_question = used[1].question_sent()  # ... while the agent got both
    assert "What is our data retention policy?" in agent_question and "I meant UK GDPR" in agent_question
    ws.__exit__(None, None, None)


def test_interrupt_without_a_running_turn_is_an_error_not_an_event(client, providers):
    ws, _ = open_chat(client, new_session(client))
    send(ws, "interrupt_requested")
    frame = recv(ws)
    assert frame == {"event": "error", "data": {"code": "no_active_turn", "message": "There is nothing to interrupt."}}
    ws.__exit__(None, None, None)


def test_a_second_message_while_generating_is_rejected(client, providers):
    queue, _ = providers
    provider = FakeProvider(pause_after=5)
    queue.append(provider)
    ws, _ = open_chat(client, new_session(client))
    send(ws, "user_message", text=QUESTION)
    assert provider.paused.wait(timeout=10)
    send(ws, "user_message", text="Another question about the appointment policy?")
    frames = []
    while not frames or frames[-1]["event"] != "error":
        frames.append(recv(ws))
    assert frames[-1]["data"]["code"] == "turn_in_progress"
    provider.proceed.set()
    collect_until(ws, "generation_completed")
    ws.__exit__(None, None, None)


# ----------------------------------------------------------------------------- history
def test_reconnect_with_the_same_session_id_restores_the_history(client, providers):
    queue, _ = providers
    queue.append(FakeProvider(reply="First answer about the appointment policy."))
    queue.append(FakeProvider(reply="Second answer about the appointment policy."))
    session_id = new_session(client)

    ws, _ = open_chat(client, session_id)
    send(ws, "user_message", text=QUESTION)
    first_events = collect_until(ws, "generation_completed")
    ws.__exit__(None, None, None)  # the connection drops

    ws, snapshot = open_chat(client, session_id)  # the client reconnects
    roles = [(m["role"], m["status"]) for m in snapshot["messages"]]
    assert roles == [("user", "completed"), ("assistant", "completed")]
    assert snapshot["messages"][0]["content"] == QUESTION
    assert snapshot["messages"][1]["content"] == first_events[-1]["data"]["content"]

    send(ws, "user_message", text="And what about cancellations of the appointment?")
    collect_until(ws, "generation_completed")
    send(ws, "user_message", text="x" * 501)
    assert recv(ws)["data"]["code"] == "message_too_long"
    ws.__exit__(None, None, None)

    ws, snapshot = open_chat(client, session_id)
    assert len(snapshot["messages"]) == 4
    ws.__exit__(None, None, None)


def test_two_subscribers_receive_the_same_events_from_one_agent_call(client, providers):
    queue, used = providers
    queue.append(FakeProvider())
    session_id = new_session(client)
    ws_a, _ = open_chat(client, session_id)
    ws_b, _ = open_chat(client, session_id)

    send(ws_a, "user_message", text=QUESTION)
    events_a = collect_until(ws_a, "generation_completed")
    events_b = collect_until(ws_b, "generation_completed")

    assert events_a == events_b and len(events_a) > 2
    assert len(used) == 1  # the agent ran once for both sockets
    ws_a.__exit__(None, None, None)
    ws_b.__exit__(None, None, None)


def test_channels_are_isolated_per_session(client, providers):
    queue, _ = providers
    queue.append(FakeProvider(reply="Short answer about the appointment policy."))
    ws_a, _ = open_chat(client, new_session(client))
    ws_b, _ = open_chat(client, new_session(client))
    send(ws_a, "user_message", text=QUESTION)
    collect_until(ws_a, "generation_completed")
    send(ws_b, "interrupt_requested")
    assert recv(ws_b)["event"] == "error"  # B saw nothing from A's session
    ws_a.__exit__(None, None, None)
    ws_b.__exit__(None, None, None)


def test_closed_sessions_reject_messages(client, providers):
    session_id = new_session(client)
    headers = {"Authorization": f"Bearer {token()}"}
    assert client.post(f"/chat/sessions/{session_id}/close", headers=headers).json()["status"] == "closed"
    other = {"Authorization": f"Bearer {token(2)}"}
    assert client.post(f"/chat/sessions/{session_id}/close", headers=other).status_code == 404
    ws, snapshot = open_chat(client, session_id)
    assert snapshot["session"]["status"] == "closed"
    send(ws, "user_message", text=QUESTION)
    assert recv(ws)["data"]["code"] == "session_closed"
    ws.__exit__(None, None, None)


# ----------------------------------------------------------------------------- PHI
@pytest.mark.parametrize(
    "secret, forbidden",
    [
        ("The SSN on file is 123-45-6789 for that person.", "123-"),
        ("The medical record number 7654321 is on file.", "7654321"),
        ("The member id: ZZ9988776 is active.", "ZZ9988776"),
    ],
)
def test_phi_split_across_chunks_is_never_emitted(client, providers, secret, forbidden):
    queue, _ = providers
    provider = FakeProvider(reply="Background about the clinic policy. " * 8 + secret + " Tail. " * 30, size=1)
    queue.append(provider)
    ws, _ = open_chat(client, new_session(client))
    send(ws, "user_message", text=QUESTION)
    events = collect_until(ws, "generation_completed")

    wire = json.dumps(events)
    assert forbidden not in wire and "123-45" not in wire
    completed = events[-1]["data"]
    assert completed["content"] == SAFE_OUTPUT_MESSAGE and completed["replace"] is True
    assert provider.closed.is_set() and provider.sent < len(provider.deltas)  # the stream was stopped
    ws.__exit__(None, None, None)


def test_phi_in_a_user_message_is_never_stored_echoed_or_logged(client, providers, caplog):
    queue, used = providers
    caplog.set_level(logging.DEBUG)
    session_id = new_session(client)
    ws, _ = open_chat(client, session_id)
    send(ws, "user_message", text="Look up the patient named Jane, SSN 123-45-6789 please")
    frame = recv(ws)
    assert frame["event"] == "error" and frame["data"]["code"] == "input_blocked"
    assert "123-45-6789" not in json.dumps(frame)
    ws.__exit__(None, None, None)

    ws, snapshot = open_chat(client, session_id)
    assert snapshot["messages"] == []  # not in the history, not in the snapshot
    ws.__exit__(None, None, None)
    assert used == []  # the agent was never called
    logged = caplog.text + json.dumps(observability.summary(), default=str)
    assert "123-45-6789" not in logged and "Jane" not in logged


# ----------------------------------------------------------------------------- rate limit
def test_messages_and_interrupts_share_a_per_user_limit(client, providers, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_CHAT_PER_WINDOW", "3")
    queue, _ = providers
    queue.append(FakeProvider())
    sid = new_session(client)
    ws, _ = open_chat(client, sid)
    send(ws, "user_message", text=QUESTION)  # 1st: runs a turn
    collect_until(ws, "generation_completed")
    send(ws, "interrupt_requested")  # 2nd: counts although nothing is running
    assert recv(ws)["data"]["code"] == "no_active_turn"
    send(ws, "interrupt_requested")  # 3rd
    assert recv(ws)["data"]["code"] == "no_active_turn"

    send(ws, "user_message", text="Another question about the appointment policy?")  # 4th: over the limit
    frame = recv(ws)
    assert frame["event"] == "error" and frame["data"]["code"] == "rate_limited"
    assert 1 <= frame["data"]["retry_after"] <= 60
    send(ws, "interrupt_requested", new_input="and what about cancellations?")  # interrupts are limited too
    assert recv(ws)["data"]["code"] == "rate_limited"
    ws.__exit__(None, None, None)


def test_the_chat_limit_is_per_user(client, providers, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_CHAT_PER_WINDOW", "1")
    queue, _ = providers
    queue.append(FakeProvider())
    ws_a, _ = open_chat(client, new_session(client, 1), 1)
    send(ws_a, "user_message", text=QUESTION)
    collect_until(ws_a, "generation_completed")
    send(ws_a, "interrupt_requested")
    assert recv(ws_a)["data"]["code"] == "rate_limited"

    queue.append(FakeProvider())
    ws_b, _ = open_chat(client, new_session(client, 2), 2)
    send(ws_b, "user_message", text=QUESTION)
    assert collect_until(ws_b, "generation_completed")
    ws_a.__exit__(None, None, None)
    ws_b.__exit__(None, None, None)
