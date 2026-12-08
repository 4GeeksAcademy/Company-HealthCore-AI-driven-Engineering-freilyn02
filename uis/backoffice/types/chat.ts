// Types for the Knowledge Assistant chat (WebSocket /ws/chat/{session_id}).
// Mirrors services/api/chat/models.py. No patient data ever travels in these events.

export const MAX_CHAT_MESSAGE_CHARS = 500;

export type ChatMessageStatus = "streaming" | "completed" | "interrupted" | "failed";

export interface ChatMessage {
  message_id: string;
  role: "user" | "assistant";
  content: string;
  status: ChatMessageStatus;
  turn_id: string | null;
  created_at: string;
}

export interface ChatSession {
  session_id: string;
  agent_id: string;
  user_id: number;
  status: "active" | "interrupted" | "closed";
  created_at: string;
}

// Required keys follow the company BRIEFING; the rest are extras the UI uses.
export type ChatServerEvent =
  | { event: "session_snapshot"; data: { session_id: string; messages: ChatMessage[]; session: ChatSession } }
  | {
      event: "user_message";
      data: { session_id: string; text: string; turn_id: string; assistant_message_id: string };
    }
  | {
      event: "token_chunk";
      data: { session_id: string; token: string; sequence: number; message_id: string; offset: number };
    }
  | { event: "interrupt_requested"; data: { session_id: string; new_input: string | null } }
  | {
      event: "generation_interrupted";
      data: { session_id: string; message_id: string; status: "interrupted" };
    }
  | {
      event: "generation_completed";
      data: { session_id: string; message_id: string; content: string; replace: boolean; status?: "failed" };
    }
  | { event: "error"; data: { code: string; message: string } };

export type ChatConnectionStatus = "connecting" | "connected" | "reconnecting" | "closed";
