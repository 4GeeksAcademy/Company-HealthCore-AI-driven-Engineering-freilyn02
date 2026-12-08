// lib/chatSocket.ts
//
// Framework-free WebSocket client for the Knowledge Assistant chat (/ws/chat/{session_id}).
//
//  - Browsers cannot send an Authorization header on a WebSocket, so the JWT goes in the first
//    frame: {"event":"auth","data":{"token":"..."}}. The server answers with `session_snapshot`.
//  - Close code 4401 (missing / invalid / expired token) clears the token and goes to /login.
//  - 4403 / 4404 (not your session / unknown session) are final: onFatal lets the caller start a new one.
//  - Any other close reconnects with progressive backoff (1s, 2s, 4s ... capped at 30s) using the
//    SAME session_id; the server's session_snapshot then rehydrates the history.

import { clearToken, getToken } from "./auth";
import type { ChatConnectionStatus, ChatServerEvent } from "../types/chat";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "";

export const INITIAL_BACKOFF_MS = 1000;
export const MAX_BACKOFF_MS = 30_000;

// failures = consecutive failed attempts so far: 0 -> 1s, 1 -> 2s, 2 -> 4s ... never more than 30s.
export function backoffDelay(failures: number): number {
  return Math.min(MAX_BACKOFF_MS, INITIAL_BACKOFF_MS * 2 ** failures);
}

export function chatSocketUrl(sessionId: string): string {
  return `${API_URL.replace(/^http/, "ws")}/ws/chat/${encodeURIComponent(sessionId)}`;
}

export interface ChatSocketOptions {
  sessionId: string;
  onEvent: (event: ChatServerEvent) => void;
  onStatus: (status: ChatConnectionStatus) => void;
  onFatal: (code: number) => void;
}

export interface ChatSocket {
  send: (event: "user_message" | "interrupt_requested", data: Record<string, unknown>) => boolean;
  close: () => void;
}

export function connectChat(options: ChatSocketOptions): ChatSocket {
  const { sessionId, onEvent, onStatus, onFatal } = options;
  let socket: WebSocket | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let failures = 0;
  let stopped = false;
  let authenticated = false;

  function open() {
    const ws = new WebSocket(chatSocketUrl(sessionId));
    socket = ws;
    authenticated = false;

    ws.onopen = () => {
      const token = getToken();
      if (!token) {
        clearToken();
        window.location.assign("/login");
        stopped = true;
        ws.close();
        return;
      }
      ws.send(JSON.stringify({ event: "auth", data: { token } }));
    };

    ws.onmessage = (message: MessageEvent<string>) => {
      let frame: ChatServerEvent;
      try {
        frame = JSON.parse(message.data) as ChatServerEvent;
      } catch {
        return;
      }
      if (frame.event === "session_snapshot") {
        authenticated = true;
        failures = 0;
        onStatus("connected");
      }
      try {
        onEvent(frame);
      } catch (err) {
        // A bug in the handler must not drop the connection.
        console.error("Chat event handler failed", err);
      }
    };

    ws.onclose = (closeEvent: CloseEvent) => {
      if (socket === ws) socket = null;
      if (stopped) return;
      if (closeEvent.code === 4401) {
        clearToken();
        window.location.assign("/login");
        return;
      }
      if (closeEvent.code === 4403 || closeEvent.code === 4404) {
        stopped = true;
        onStatus("closed");
        onFatal(closeEvent.code);
        return;
      }
      // Failed before the snapshot counts as a failed attempt; a dropped good connection restarts at 1s.
      const delay = backoffDelay(authenticated ? 0 : failures);
      if (!authenticated) failures += 1;
      onStatus("reconnecting");
      timer = setTimeout(open, delay);
    };
  }

  onStatus("connecting");
  open();

  return {
    send(event, data) {
      if (!socket || socket.readyState !== WebSocket.OPEN || !authenticated) return false;
      socket.send(JSON.stringify({ event, data }));
      return true;
    },
    close() {
      stopped = true;
      clearTimeout(timer);
      socket?.close();
    },
  };
}
