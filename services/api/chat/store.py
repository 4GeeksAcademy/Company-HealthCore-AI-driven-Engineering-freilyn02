"""In-memory chat sessions and history (single API process, lost on restart).

Thread-safe: the agent runs in a worker thread and appends streamed text while the event loop
reads snapshots for reconnecting clients.
"""
from __future__ import annotations

import threading
import uuid

from .models import ChatMessage, ChatSession

MAX_MESSAGES_PER_SESSION = 200


class ChatStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, ChatSession] = {}
        self._messages: dict[str, list[ChatMessage]] = {}

    def create_session(self, agent_id: str, user_id: int) -> ChatSession:
        session = ChatSession(session_id=uuid.uuid4().hex, agent_id=agent_id, user_id=user_id)
        with self._lock:
            self._sessions[session.session_id] = session
            self._messages[session.session_id] = []
        return session

    def get_session(self, session_id: str) -> ChatSession | None:
        with self._lock:
            return self._sessions.get(session_id)

    def set_status(self, session_id: str, status: str) -> None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is not None:
                session.status = status

    def add_message(
        self, session_id: str, role: str, content: str, status: str, turn_id: str | None = None
    ) -> ChatMessage:
        message = ChatMessage(
            message_id=uuid.uuid4().hex[:12], role=role, content=content, status=status, turn_id=turn_id
        )
        with self._lock:
            history = self._messages[session_id]
            history.append(message)
            del history[:-MAX_MESSAGES_PER_SESSION]
        return message

    def append_to_message(self, session_id: str, message_id: str, text: str) -> int:
        """Appends streamed text and returns the offset where it starts."""
        with self._lock:
            message = self._find(session_id, message_id)
            offset = len(message.content)
            message.content += text
            return offset

    def finish_message(
        self, session_id: str, message_id: str, status: str, content: str | None = None
    ) -> ChatMessage:
        with self._lock:
            message = self._find(session_id, message_id)
            message.status = status
            if content is not None:
                message.content = content
            return message

    def snapshot(self, session_id: str) -> dict:
        with self._lock:
            return {
                "session": self._sessions[session_id].as_dict(),
                "messages": [m.as_dict() for m in self._messages[session_id]],
            }

    def _find(self, session_id: str, message_id: str) -> ChatMessage:
        for message in reversed(self._messages[session_id]):
            if message.message_id == message_id:
                return message
        raise KeyError(message_id)

