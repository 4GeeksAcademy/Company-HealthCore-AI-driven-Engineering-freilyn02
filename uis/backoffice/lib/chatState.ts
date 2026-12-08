// lib/chatState.ts
//
// Pure reducer: applies one server event to the message list. Kept apart from React so the
// ordering rules (snapshot, duplicates, chunk offsets) are easy to reason about.

import type { ChatMessage, ChatServerEvent } from "../types/chat";

export function applyChatEvent(messages: ChatMessage[], frame: ChatServerEvent): ChatMessage[] {
  switch (frame.event) {
    case "session_snapshot":
      return frame.data.messages;

    case "user_message": {
      // The snapshot may already contain this turn (events are subscribed before it is read).
      if (messages.some((m) => m.role === "user" && m.turn_id === frame.data.turn_id)) return messages;
      const now = new Date().toISOString();
      return [
        ...messages,
        {
          message_id: `user-${frame.data.turn_id}`,
          role: "user",
          content: frame.data.text,
          status: "completed",
          turn_id: frame.data.turn_id,
          created_at: now,
        },
        {
          message_id: frame.data.assistant_message_id,
          role: "assistant",
          content: "",
          status: "streaming",
          turn_id: frame.data.turn_id,
          created_at: now,
        },
      ];
    }

    case "token_chunk":
      return messages.map((m) => {
        if (m.message_id !== frame.data.message_id) return m;
        const { offset, token } = frame.data;
        if (offset > m.content.length) return m; // a gap: the next snapshot repairs it
        if (offset + token.length <= m.content.length) return m; // already in the snapshot
        return { ...m, content: m.content.slice(0, offset) + token };
      });

    case "generation_interrupted":
      return messages.map((m) =>
        m.message_id === frame.data.message_id ? { ...m, status: "interrupted" } : m,
      );

    case "generation_completed":
      return messages.map((m) =>
        m.message_id === frame.data.message_id
          ? { ...m, content: frame.data.content, status: frame.data.status === "failed" ? "failed" : "completed" }
          : m,
      );

    default:
      return messages;
  }
}

export function isGenerating(messages: ChatMessage[]): boolean {
  return messages.some((m) => m.role === "assistant" && m.status === "streaming");
}
