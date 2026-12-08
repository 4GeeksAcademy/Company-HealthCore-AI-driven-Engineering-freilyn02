import { apiFetch } from "../lib/api";
import type { ChatSession } from "../types/chat";

// POST /chat/sessions -> the session this user owns (agent_id defaults to "compliance_assistant")
export function createChatSession(): Promise<ChatSession> {
  return apiFetch<ChatSession>("/chat/sessions", {
    method: "POST",
    body: JSON.stringify({ agent_id: "compliance_assistant" }),
  });
}
