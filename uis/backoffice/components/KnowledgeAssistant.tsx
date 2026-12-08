"use client";

import { useEffect, useRef, useState } from "react";
import { applyChatEvent, isGenerating } from "../lib/chatState";
import { connectChat, type ChatSocket } from "../lib/chatSocket";
import { createChatSession } from "../services/chat";
import { MAX_CHAT_MESSAGE_CHARS } from "../types/chat";
import type { ChatConnectionStatus, ChatMessage } from "../types/chat";

const SESSION_KEY = "knowledge_chat_session_id";

const EXAMPLE_QUESTIONS = [
  "Will I be charged a no-show fee if I am on Medicare?",
  "Do you accept Humana?",
  "What documents should I bring to my first appointment?",
];

const CONNECTION_LABEL: Record<ChatConnectionStatus, string> = {
  connecting: "Connecting...",
  connected: "Connected",
  reconnecting: "Reconnecting...",
  closed: "Disconnected",
};

export default function KnowledgeAssistant() {
  const [sessionId, setSessionId] = useState<string | null>(null);
  // Bumped to throw the current session away (the server said it is not ours / not found).
  const [sessionRound, setSessionRound] = useState(0);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [connection, setConnection] = useState<ChatConnectionStatus>("connecting");
  const [question, setQuestion] = useState("");
  const [errorMessage, setErrorMessage] = useState("");
  const socketRef = useRef<ChatSocket | null>(null);

  const generating = isGenerating(messages);
  const connected = connection === "connected";

  // 1. Reuse the stored session (reconnect after a reload) or create one.
  useEffect(() => {
    let cancelled = false;
    async function init() {
      const stored = sessionStorage.getItem(SESSION_KEY);
      if (stored) {
        if (!cancelled) setSessionId(stored);
        return;
      }
      try {
        const session = await createChatSession();
        sessionStorage.setItem(SESSION_KEY, session.session_id);
        if (!cancelled) setSessionId(session.session_id);
      } catch {
        if (!cancelled) setErrorMessage("Could not start the assistant. Please try again in a moment.");
      }
    }
    void init();
    return () => {
      cancelled = true;
    };
  }, [sessionRound]);

  // 2. One socket per session. Reconnects (same session_id) are handled by the client; the
  // server's session_snapshot rehydrates the conversation.
  useEffect(() => {
    if (!sessionId) return;
    const socket = connectChat({
      sessionId,
      onStatus: setConnection,
      onEvent: (frame) => {
        if (frame.event === "error") {
          setErrorMessage(frame.data.message);
          return;
        }
        if (frame.event === "session_snapshot") setErrorMessage("");
        setMessages((current) => applyChatEvent(current, frame));
      },
      onFatal: () => {
        sessionStorage.removeItem(SESSION_KEY);
        setSessionId(null);
        setMessages([]);
        setSessionRound((round) => round + 1);
      },
    });
    socketRef.current = socket;
    return () => {
      socket.close();
      socketRef.current = null;
    };
  }, [sessionId]);

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = question.trim();
    if (!trimmed) {
      setErrorMessage("Please type a question first.");
      return;
    }
    // While an answer is streaming, the text is sent as an interruption: the assistant stops and
    // answers with both the previous question and this one in mind.
    const sent = generating
      ? socketRef.current?.send("interrupt_requested", { new_input: trimmed })
      : socketRef.current?.send("user_message", { text: trimmed });
    if (!sent) {
      setErrorMessage("Not connected yet. Please wait a moment and try again.");
      return;
    }
    setErrorMessage("");
    setQuestion("");
  }

  function handleStop() {
    socketRef.current?.send("interrupt_requested", {});
  }

  return (
    <section className="max-w-2xl">
      <h2 className="mb-1 font-[family-name:var(--font-space-grotesk)] text-2xl tracking-[-0.03em]">
        Knowledge Assistant
      </h2>
      <p className="mb-2 text-sm text-[#5f5a54]">
        Ask about insurance coverage, appointments, referrals or what new patients need to bring.
        Answers come only from HealthCore&apos;s internal documents.
      </p>
      <p className="mb-6 text-xs text-[#5f5a54]" aria-live="polite">
        Live connection: {CONNECTION_LABEL[connection]}
      </p>

      <form
        onSubmit={handleSubmit}
        className="mb-6 rounded-[28px] border border-[rgba(16,16,16,0.06)] bg-white p-6 shadow-[0_14px_30px_rgba(16,16,16,0.05)]"
      >
        <label htmlFor="knowledge-question" className="mb-1 block text-sm text-[#5f5a54]">
          Your question
        </label>
        {/* Same rule as the incident form: no patient-identifying data in free text */}
        <p className="mb-1.5 rounded-lg border border-[#b3261e]/20 bg-[#b3261e]/5 px-3 py-1.5 text-xs font-semibold text-[#b3261e]">
          ⚠ Do not enter any patient-identifying information (name, date of birth, medical
          record number, member ID or contact details).
        </p>
        <textarea
          id="knowledge-question"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          maxLength={MAX_CHAT_MESSAGE_CHARS}
          rows={3}
          className="w-full rounded-xl border border-[rgba(16,16,16,0.14)] px-4 py-2 outline-none transition focus:border-[#ff6a3d] focus:ring-2 focus:ring-[#ff6a3d]/20"
        />
        <div className="mt-1 text-right text-xs text-[#5f5a54]">
          {question.length}/{MAX_CHAT_MESSAGE_CHARS}
        </div>

        <div className="mb-4 flex flex-wrap gap-2">
          {EXAMPLE_QUESTIONS.map((example) => (
            <button
              key={example}
              type="button"
              disabled={generating}
              onClick={() => setQuestion(example)}
              className="rounded-full border border-[rgba(16,16,16,0.14)] px-3 py-1 text-xs text-[#5f5a54] transition hover:border-[#ff6a3d] hover:text-[#ff6a3d] disabled:opacity-50"
            >
              {example}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap gap-2">
          <button
            type="submit"
            disabled={!connected}
            className="rounded-full bg-[#ff6a3d] px-5 py-3 font-extrabold text-white transition hover:-translate-y-0.5 hover:bg-[#e4542c] disabled:opacity-50"
          >
            {generating ? "Stop and send" : "Ask"}
          </button>
          {generating && (
            <button
              type="button"
              onClick={handleStop}
              className="rounded-full border border-[rgba(16,16,16,0.14)] px-5 py-3 font-extrabold text-[#5f5a54] transition hover:border-[#ff6a3d] hover:text-[#ff6a3d]"
            >
              Stop
            </button>
          )}
        </div>
      </form>

      {/* Conversation: announced to screen readers when it changes */}
      <div aria-live="polite" className="space-y-3">
        {messages.length === 0 && !errorMessage && (
          <p className="text-sm text-[#5f5a54]">Type a question or pick an example, then press Ask.</p>
        )}

        {messages.map((message) =>
          message.role === "user" ? (
            <p
              key={message.message_id}
              className="ml-8 rounded-[20px] bg-[#ff6a3d]/10 px-4 py-2 text-sm whitespace-pre-wrap"
            >
              {message.content}
            </p>
          ) : (
            <div
              key={message.message_id}
              className="rounded-[28px] border border-[rgba(16,16,16,0.06)] bg-white p-6 shadow-[0_14px_30px_rgba(16,16,16,0.05)]"
            >
              <h3 className="mb-2 font-[family-name:var(--font-space-grotesk)] text-lg tracking-[-0.03em]">
                Answer
              </h3>
              <p className="whitespace-pre-wrap">
                {message.content || (message.status === "streaming" ? "Searching the knowledge base..." : "")}
              </p>
              {message.status === "interrupted" && (
                <p className="mt-2 text-xs font-semibold text-[#5f5a54]">Interrupted</p>
              )}
            </div>
          ),
        )}

        {errorMessage && (
          <p className="rounded-xl border border-[#b3261e]/20 bg-[#b3261e]/5 px-3 py-2 text-sm font-semibold text-[#b3261e]">
            {errorMessage}
          </p>
        )}
      </div>
    </section>
  );
}
