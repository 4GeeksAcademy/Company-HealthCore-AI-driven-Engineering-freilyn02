"""Chat orchestration: sessions, turns, streaming, interrupts.

The compliance assistant is the existing LangGraph agent, called once per turn through
`run_agent` in a worker thread. The graph is NOT modified: the only hook is a token sink (a
contextvar read by agent.memory.llm.chat_text) that receives the provider's raw deltas, and a
threading.Event that aborts the provider stream.

Events are published on the session channel `chat.<session_id>`; every subscribed socket gets
them, and the agent runs once per turn no matter how many sockets watch the session.

Privacy: user text enters history/events only after the agent's input guard accepted it;
assistant text only after the output guards did. Logs carry ids and types, never message text.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from agent.harness import observability
from agent.harness.input_guards import check_input
from agent.memory import llm
from agent.memory.llm import GenerationCancelled

from .models import (
    ACTIVE,
    AGENT_ID,
    CLOSED,
    COMPLETED,
    FAILED,
    GENERATION_COMPLETED,
    GENERATION_INTERRUPTED,
    INTERRUPT_REQUESTED,
    INTERRUPTED,
    MAX_MESSAGE_CHARS,
    MSG_INTERRUPTED,
    STREAMING,
    TOKEN_CHUNK,
    USER_MESSAGE,
    ChatSession,
    channel_name,
)
from .pubsub import ChatPubSub
from .reply_stream import StreamPipeline, StreamStop
from .store import ChatStore

logger = logging.getLogger("chat")

FAILURE_MESSAGE = "I couldn't complete that answer. Please try again in a moment."
_REMAINDER_CHUNK_CHARS = 48
_MAX_CONTEXT_CHARS = 1500

AgentRunner = Callable[[str, str], tuple[str, dict]]  # (question, session_id) -> (run_id, state)


class ChatError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def default_agent_runner(question: str, session_id: str) -> tuple[str, dict]:
    from agent.graph import run_agent  # imported lazily: it builds the graph and needs the RAG stack

    return run_agent(question, session_id=session_id)


@dataclass
class Turn:
    turn_id: str
    session_id: str
    question: str  # what the agent receives (may carry the interrupted question)
    message_id: str  # the assistant message being streamed
    cancel: threading.Event = field(default_factory=threading.Event)
    task: asyncio.Task | None = None
    sequence: int = 0  # token_chunk counter, restarts at 1 for every generation

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


@dataclass
class TurnResult:
    state: dict | None = None
    cancelled: bool = False
    failed: bool = False
    stop: StreamStop | None = None  # set when the STREAM GUARD (not the user) ended the stream


class ChatService:
    def __init__(
        self,
        store: ChatStore | None = None,
        pubsub: ChatPubSub | None = None,
        agents: dict[str, AgentRunner] | None = None,
    ) -> None:
        self.store = store or ChatStore()
        self.pubsub = pubsub or ChatPubSub()
        self._agents = agents or {AGENT_ID: default_agent_runner}
        self._turns: dict[str, Turn] = {}
        self._last_question: dict[str, str] = {}  # what the agent last received, per session
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------ sessions
    def create_session(self, agent_id: str, user_id: int) -> ChatSession:
        if agent_id not in self._agents:
            raise ChatError("unknown_agent", "Unknown agent.")
        return self.store.create_session(agent_id, user_id)

    def close_session(self, session_id: str) -> None:
        self.store.set_status(session_id, CLOSED)
        turn = self._turns.get(session_id)
        if turn is not None and turn.running:
            turn.cancel.set()

    def snapshot(self, session_id: str) -> dict:
        return self.store.snapshot(session_id)

    # ------------------------------------------------------------------ client actions
    async def send_user_message(self, session_id: str, content: str) -> None:
        async with self._lock(session_id):
            session = self._open_session(session_id)
            turn = self._turns.get(session_id)
            if turn is not None and turn.running:
                raise ChatError("turn_in_progress", "Wait for the answer or interrupt it first.")
            text = self._accept_input(content)
            self._start_turn(session, text, text)

    async def interrupt(self, session_id: str, new_input: str | None = None) -> None:
        """Stops the running generation. With `new_input`, starts a new turn whose question is
        composed from the interrupted question plus the new input, so the context is kept."""
        async with self._lock(session_id):
            session = self._open_session(session_id)
            text = self._accept_input(new_input) if new_input is not None else None
            turn = self._turns.get(session_id)
            if turn is None or not turn.running:
                # The generation already finished: nothing to stop, but new_input still starts a
                # new turn, with the previous question as context.
                if text is None:
                    raise ChatError("no_active_turn", "There is nothing to interrupt.")
                self._start_turn(session, self._compose(self._last_question.get(session_id), text), text)
                return
            self.pubsub.publish(
                channel_name(session_id),
                INTERRUPT_REQUESTED,
                {"session_id": session_id, "new_input": text, "turn_id": turn.turn_id},
            )
            turn.cancel.set()
            await turn.task  # the provider stream is closed and the partial message saved
            if text is not None:
                self._start_turn(session, self._compose(turn.question, text), text)

    @staticmethod
    def _compose(previous: str | None, new_input: str) -> str:
        if not previous or len(previous) > _MAX_CONTEXT_CHARS:
            return new_input
        return f"{previous}\n\nThe user interrupted the previous answer and adds: {new_input}"

    # ------------------------------------------------------------------ internals
    def _lock(self, session_id: str) -> asyncio.Lock:
        return self._locks.setdefault(session_id, asyncio.Lock())

    def _open_session(self, session_id: str) -> ChatSession:
        session = self.store.get_session(session_id)
        if session is None:
            raise ChatError("unknown_session", "Unknown session.")
        if session.status == CLOSED:
            raise ChatError("session_closed", "This session is closed.")
        return session

    @staticmethod
    def _accept_input(content: str) -> str:
        """Validates a user message BEFORE it is stored, echoed or sent to the agent."""
        text = (content or "").strip() if isinstance(content, str) else ""
        if not text:
            raise ChatError("empty_message", "The message cannot be empty.")
        if len(text) > MAX_MESSAGE_CHARS:
            raise ChatError("message_too_long", f"The message must be at most {MAX_MESSAGE_CHARS} characters.")
        decision = check_input(text)
        if decision.action == "block":
            observability.record_event(
                decision.guardrail or "input_guard", decision.failure_type or "content", "block", text, sensitive=True
            )
            raise ChatError("input_blocked", decision.message or "That message was blocked.")
        return text

    def _start_turn(self, session: ChatSession, question: str, user_text: str) -> None:
        sid = session.session_id
        turn_id = uuid.uuid4().hex[:12]
        self.store.add_message(sid, "user", user_text, COMPLETED, turn_id)
        assistant = self.store.add_message(sid, "assistant", "", STREAMING, turn_id)
        self.store.set_status(sid, ACTIVE)
        turn = Turn(turn_id=turn_id, session_id=sid, question=question, message_id=assistant.message_id)
        self._turns[sid] = turn
        self._last_question[sid] = question
        self.pubsub.publish(
            channel_name(sid),
            USER_MESSAGE,
            {
                "session_id": sid,
                "text": user_text,
                "turn_id": turn_id,
                "assistant_message_id": assistant.message_id,
            },
        )
        logger.info("chat turn started session=%s turn=%s", sid, turn_id)
        turn.task = asyncio.create_task(self._run(turn, self._agents[session.agent_id]))

    async def _run(self, turn: Turn, runner: AgentRunner) -> None:
        try:
            result = await asyncio.to_thread(self._execute, turn, runner)
            self._finalize(turn, result)
        except Exception:  # never leave a turn hanging: the client is told it failed
            logger.exception("chat turn crashed session=%s turn=%s", turn.session_id, turn.turn_id)
            self._finalize(turn, TurnResult(failed=True))
        finally:
            if self._turns.get(turn.session_id) is turn:
                del self._turns[turn.session_id]

    def _execute(self, turn: Turn, runner: AgentRunner) -> TurnResult:
        """Worker thread: runs the (synchronous) graph with the streaming hooks installed."""
        pipeline = StreamPipeline(lambda text: self._emit_chunk(turn, text))

        def sink(raw: str) -> None:
            if turn.cancel.is_set():
                raise GenerationCancelled()
            pipeline.feed(raw)
            if pipeline.stop is not None:
                raise GenerationCancelled()

        sink_token = llm.token_sink.set(sink)
        cancel_token = llm.cancel_event.set(turn.cancel)
        try:
            _, state = runner(turn.question, turn.session_id)
            if not state.get("error"):
                pipeline.finish()
            return TurnResult(state=state, stop=pipeline.stop)
        except GenerationCancelled:
            return TurnResult(cancelled=True, stop=pipeline.stop)
        except Exception as exc:
            logger.warning(
                "chat turn failed session=%s turn=%s error=%s", turn.session_id, turn.turn_id, type(exc).__name__
            )
            return TurnResult(failed=True)
        finally:
            llm.token_sink.reset(sink_token)
            llm.cancel_event.reset(cancel_token)

    def _emit_chunk(self, turn: Turn, text: str) -> None:
        if turn.cancel.is_set():
            return
        offset = self.store.append_to_message(turn.session_id, turn.message_id, text)
        turn.sequence += 1
        self.pubsub.publish(
            channel_name(turn.session_id),
            TOKEN_CHUNK,
            {
                "session_id": turn.session_id,
                "token": text,
                "sequence": turn.sequence,
                "message_id": turn.message_id,
                "offset": offset,  # character position, lets a reconnecting client drop duplicates
            },
        )

    def _finalize(self, turn: Turn, result: TurnResult) -> None:
        sid, mid = turn.session_id, turn.message_id
        channel = channel_name(sid)
        stop = result.stop

        if result.cancelled and stop is None:  # interrupted by the user (or the session closed)
            self.store.finish_message(sid, mid, MSG_INTERRUPTED)
            session = self.store.get_session(sid)
            if session is not None and session.status != CLOSED:
                self.store.set_status(sid, INTERRUPTED)
            self.pubsub.publish(
                channel,
                GENERATION_INTERRUPTED,
                {"session_id": sid, "message_id": mid, "status": MSG_INTERRUPTED},
            )
            logger.info("chat turn interrupted session=%s turn=%s", sid, turn.turn_id)
            return

        data = {"session_id": sid, "message_id": mid, "replace": False}
        state = result.state or {}
        if stop is not None and stop.kind == "blocked":
            final, status = stop.replacement or FAILURE_MESSAGE, COMPLETED
            data.update(replace=True, guardrail=stop.guardrail)
        elif stop is not None:  # truncated at the answer limit: the streamed text IS the answer
            final, status = self._streamed(sid, mid), COMPLETED
        elif result.failed or state.get("error") or not isinstance(state.get("answer"), str):
            final, status = FAILURE_MESSAGE, FAILED
            data.update(replace=True, status=FAILED)
        else:
            final, status = state["answer"], COMPLETED
            streamed = self._streamed(sid, mid)
            if final.startswith(streamed):
                self._emit_remainder(turn, final[len(streamed) :])
            else:  # the graph's final answer differs from what streamed (scrubbed, memory notice...)
                data["replace"] = True
        self.store.finish_message(sid, mid, status, final)
        data["content"] = final
        self.pubsub.publish(channel, GENERATION_COMPLETED, data)
        logger.info("chat turn %s session=%s turn=%s", status, sid, turn.turn_id)

    def _streamed(self, session_id: str, message_id: str) -> str:
        for message in reversed(self.store.snapshot(session_id)["messages"]):
            if message["message_id"] == message_id:
                return message["content"]
        return ""

    def _emit_remainder(self, turn: Turn, text: str) -> None:
        """Answers that did not stream from the model (tools, casual, memory notices) have already
        passed the graph's own output guard as a whole, so they are sent as-is in small chunks."""
        while text:
            cut = min(len(text), _REMAINDER_CHUNK_CHARS)
            if cut < len(text):
                space = text.rfind(" ", 0, cut)
                cut = space + 1 if space > 0 else cut
            self._emit_chunk(turn, text[:cut])
            text = text[cut:]
