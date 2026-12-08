"""Chat endpoints.

    POST /chat/sessions                    (JWT) create a session owned by the caller
    POST /chat/sessions/{id}/close         (JWT, owner) close it
    WS   /ws/chat/{session_id}             first frame MUST be {"event":"auth","data":{"token":"<JWT>"}}

The token is the same JWT as the rest of the backoffice API and the SSE stream. A browser cannot
send an Authorization header on a WebSocket, hence the first-frame handshake. Anything other than
a valid auth frame within AUTH_TIMEOUT_SECONDS closes the socket with 4401 BEFORE any chat event.
Other close codes: 4403 (not the session owner), 4404 (unknown session).
Rate limit: user messages and interrupts share one per-user window (RATE_LIMIT_CHAT_PER_WINDOW). Over it,
the connection stays open and gets {"event":"error","data":{"code":"rate_limited","retry_after":<seconds>}}.

Client frames after auth:
    {"event":"user_message","data":{"text":"..."}}
    {"event":"interrupt_requested","data":{"new_input":"..."}}      (new_input is optional)
Server frames: {"event": <one of CHAT_EVENTS>, "data": {...}} with the BRIEFING keys
(user_message {session_id,text}, token_chunk {session_id,token,sequence},
interrupt_requested {session_id,new_input}, generation_interrupted {session_id,message_id,status},
generation_completed {session_id,message_id}, session_snapshot {session_id,messages}) plus {"event":"error",
"data":{"code","message"}} sent only to the connection that caused it (never published).
The first server frame after auth is always `session_snapshot`.
"""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from app.core import rate_limit
from app.core.deps import get_current_user

from .auth import authenticate_token
from .models import AGENT_ID, CLIENT_AUTH, INTERRUPT_REQUESTED, SESSION_SNAPSHOT, USER_MESSAGE, channel_name
from .service import ChatError, ChatService

logger = logging.getLogger("chat")

router = APIRouter(tags=["chat"])

AUTH_TIMEOUT_SECONDS = 5.0
MAX_FRAME_BYTES = 8192
WS_UNAUTHORIZED = 4401
WS_FORBIDDEN = 4403
WS_NOT_FOUND = 4404

_service = ChatService()


def get_chat_service() -> ChatService:
    return _service


class CreateSessionRequest(BaseModel):
    agent_id: str = AGENT_ID


@router.post("/chat/sessions", status_code=201)
def create_session(
    body: CreateSessionRequest | None = None,
    current_user: dict = Depends(get_current_user),
    service: ChatService = Depends(get_chat_service),
):
    try:
        session = service.create_session((body or CreateSessionRequest()).agent_id, current_user["id"])
    except ChatError as exc:
        raise HTTPException(status_code=422, detail=exc.message)
    return session.as_dict()


@router.post("/chat/sessions/{session_id}/close")
def close_session(
    session_id: str,
    current_user: dict = Depends(get_current_user),
    service: ChatService = Depends(get_chat_service),
):
    session = service.store.get_session(session_id)
    if session is None or session.user_id != current_user["id"]:
        raise HTTPException(status_code=404, detail="Session not found.")
    service.close_session(session_id)
    return service.store.get_session(session_id).as_dict()


def _parse_frame(text: str) -> tuple[str, dict] | None:
    try:
        frame = json.loads(text)
    except ValueError:
        return None
    if not isinstance(frame, dict) or not isinstance(frame.get("event"), str):
        return None
    data = frame.get("data")
    return frame["event"], data if isinstance(data, dict) else {}


async def _authenticate(ws: WebSocket) -> dict | None:
    """Reads the auth frame. Closes with 4401 and returns None on any failure."""
    try:
        text = await asyncio.wait_for(ws.receive_text(), timeout=AUTH_TIMEOUT_SECONDS)
    except (TimeoutError, WebSocketDisconnect):
        await _close(ws, WS_UNAUTHORIZED)
        return None
    parsed = _parse_frame(text) if len(text) <= MAX_FRAME_BYTES else None
    token = parsed[1].get("token") if parsed and parsed[0] == CLIENT_AUTH else None
    user = authenticate_token(token) if isinstance(token, str) else None
    if user is None:
        await _close(ws, WS_UNAUTHORIZED)
    return user


async def _close(ws: WebSocket, code: int) -> None:
    try:
        await ws.close(code=code)
    except RuntimeError:  # already closed by the peer
        pass


@router.websocket("/ws/chat/{session_id}")
async def chat_socket(ws: WebSocket, session_id: str, service: ChatService = Depends(get_chat_service)):
    await ws.accept()
    user = await _authenticate(ws)
    if user is None:
        return
    session = service.store.get_session(session_id)
    if session is None:
        return await _close(ws, WS_NOT_FOUND)
    if session.user_id != user["id"]:
        return await _close(ws, WS_FORBIDDEN)

    channel = channel_name(session_id)
    send_lock = asyncio.Lock()

    async def send(event: str, data: dict) -> None:
        async with send_lock:
            await ws.send_text(json.dumps({"event": event, "data": data}))

    # Subscribe BEFORE reading the snapshot: an event published in between is delivered after
    # it, and token_chunk offsets let the client drop what the snapshot already contains.
    queue = service.pubsub.subscribe(channel)
    pump: asyncio.Task | None = None
    try:
        snapshot = service.snapshot(session_id)
        await send(SESSION_SNAPSHOT, {"session_id": session_id, **snapshot})

        async def pump_events() -> None:
            while True:
                event = await queue.get()
                await send(event.name, event.data)

        pump = asyncio.create_task(pump_events())
        while True:
            text = await ws.receive_text()
            parsed = _parse_frame(text) if len(text) <= MAX_FRAME_BYTES else None
            if parsed is None:
                await send("error", {"code": "bad_frame", "message": "Malformed frame."})
                continue
            event, data = parsed
            try:
                if event in (USER_MESSAGE, INTERRUPT_REQUESTED):
                    rate_limit.check("chat", user["id"])  # interrupts count: they can start a new turn
                if event == USER_MESSAGE:
                    await service.send_user_message(session_id, data.get("text"))
                elif event == INTERRUPT_REQUESTED:
                    await service.interrupt(session_id, data.get("new_input"))
                else:
                    raise ChatError("unknown_event", "Unknown event.")
            except rate_limit.RateLimitExceeded as exc:
                await send(
                    "error",
                    {"code": "rate_limited", "message": "Too many messages. Please wait.", "retry_after": exc.retry_after},
                )
            except ChatError as exc:
                await send("error", {"code": exc.code, "message": exc.message})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        if pump is not None:
            pump.cancel()
        service.pubsub.unsubscribe(channel, queue)
