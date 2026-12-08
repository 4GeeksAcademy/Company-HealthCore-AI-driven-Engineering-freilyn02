"""Chat domain types and the WebSocket event contract.

Nothing in here (and nothing sent in an event) may carry patient data: user text only reaches a
ChatMessage after the agent's input guard accepted it, and assistant text only after the output
guards did.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

AGENT_ID = "compliance_assistant"

# Session status
ACTIVE = "active"
INTERRUPTED = "interrupted"
CLOSED = "closed"
SESSION_STATUSES = (ACTIVE, INTERRUPTED, CLOSED)

# Message status
STREAMING = "streaming"
COMPLETED = "completed"
MSG_INTERRUPTED = "interrupted"
FAILED = "failed"

# Events (envelope on the wire: {"event": <name>, "data": {...}})
USER_MESSAGE = "user_message"
TOKEN_CHUNK = "token_chunk"
INTERRUPT_REQUESTED = "interrupt_requested"
GENERATION_INTERRUPTED = "generation_interrupted"
GENERATION_COMPLETED = "generation_completed"
SESSION_SNAPSHOT = "session_snapshot"
CHAT_EVENTS = (
    USER_MESSAGE,
    TOKEN_CHUNK,
    INTERRUPT_REQUESTED,
    GENERATION_INTERRUPTED,
    GENERATION_COMPLETED,
    SESSION_SNAPSHOT,
)

# Frames sent by the client. "auth" must be the first one.
CLIENT_AUTH = "auth"

MAX_MESSAGE_CHARS = 500  # same limit as POST /knowledge/query


def channel_name(session_id: str) -> str:
    return f"chat.{session_id}"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class ChatSession:
    session_id: str
    agent_id: str
    user_id: int
    status: str = ACTIVE
    created_at: str = field(default_factory=utc_now_iso)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class ChatMessage:
    message_id: str
    role: str  # "user" | "assistant"
    content: str
    status: str = COMPLETED
    turn_id: str | None = None
    created_at: str = field(default_factory=utc_now_iso)

    def as_dict(self) -> dict:
        return asdict(self)
