"""Turns the raw provider stream into text that is safe to show, while the model is still talking.

Two stages:

1. ReplyExtractor - the model answers with ONE JSON object ({"reply": "...", "memory_proposal": ...}).
   Only the decoded text of the "reply" string is ever passed on; the JSON syntax and the memory
   proposal never reach the client. If the model answers in plain text, that text is the reply.

2. StreamGuard - a hold-back buffer in front of the SAME output guards the graph applies to the
   final answer (agent.harness.output_guards.guard_output). Text is accumulated and the guards run
   on everything accumulated so far, but only the part older than SAFETY_WINDOW characters (cut at
   a whitespace boundary) is released. A guard pattern needs at most a few dozen characters to
   fire, so by the time a match completes its first character is still inside the window and was
   never sent. On a finding the stream stops and the caller sends a safe replacement.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from agent.harness.external_content import _ROLE_MARKER_RE, _WRAPPER_TAG_RE
from agent.harness.output_guards import _PROMPT_WINDOWS, MAX_ANSWER_CHARS, guard_output

_ZERO_WIDTH = re.compile("[​-‏‪-‮⁠﻿]")
_REPLY_KEY = re.compile(r'"reply"\s*:\s*"')
_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}

# Longest text a credential / PHI pattern needs before it fires is ~30 characters
# ("medical record number" + separators + a digit, "client_secret" + separator + 6 characters,
# a JWT prefix...). Tripled for margin. Runs of whitespace are squeezed to two characters by the
# guard, so separators inside a pattern cannot stretch it.
_PATTERN_WINDOW = 96
# A system-prompt leak is detected only once ALL words of an 8-word window are present, so the
# window must hold the longest one (x2: the original text may carry more punctuation than the
# normalized form the guard compares against).
_LEAK_WINDOW = 2 * max((len(w) for w in _PROMPT_WINDOWS), default=0) + 16
SAFETY_WINDOW = max(_PATTERN_WINDOW, _LEAK_WINDOW)

# An opener ("<" or "[") with no closer yet may be the start of a role marker / wrapper tag.
_MARKER_LOOKBACK = 200


class ReplyExtractor:
    """Incrementally decodes the "reply" string of the model's JSON output."""

    def __init__(self) -> None:
        self._mode: str | None = None  # None = undecided, "plain", "json"
        self._buf = ""
        self._in_string = False
        self._done = False
        self._pending = ""  # an escape sequence split between two deltas

    def feed(self, raw: str) -> str:
        if self._done:
            return ""
        if self._mode == "plain":
            return raw
        if self._mode is None:
            self._buf += raw
            head = self._buf.lstrip()
            if not head:
                return ""
            if head[0] not in "{`":
                self._mode = "plain"
                out, self._buf = self._buf, ""
                return out
            self._mode = "json"
            raw = ""
        if not self._in_string:
            self._buf += raw
            match = _REPLY_KEY.search(self._buf)
            if match is None:
                self._buf = self._buf[-24:]  # the key may be split across deltas
                return ""
            raw, self._buf = self._buf[match.end() :], ""
            self._in_string = True
        return self._decode(raw)

    def _decode(self, raw: str) -> str:
        data, self._pending = self._pending + raw, ""
        out: list[str] = []
        i = 0
        while i < len(data):
            ch = data[i]
            if ch == '"':
                self._done = True
                break
            if ch != "\\":
                out.append(ch)
                i += 1
                continue
            if i + 1 >= len(data):
                self._pending = data[i:]
                break
            nxt = data[i + 1]
            if nxt != "u":
                out.append(_ESCAPES.get(nxt, nxt))
                i += 2
                continue
            if i + 6 > len(data):
                self._pending = data[i:]
                break
            try:
                code = int(data[i + 2 : i + 6], 16)
            except ValueError:
                out.append("�")
                i += 6
                continue
            step = 6
            if 0xD800 <= code < 0xDC00:  # high surrogate: needs its low half
                if len(data) - i < 12:
                    self._pending = data[i:]
                    break
                try:
                    low = int(data[i + 8 : i + 12], 16) if data[i + 6 : i + 8] == "\\u" else -1
                except ValueError:
                    low = -1
                if 0xDC00 <= low < 0xE000:
                    code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
                    step = 12
                else:
                    code = 0xFFFD
            elif 0xDC00 <= code < 0xE000:
                code = 0xFFFD
            out.append(chr(code))
            i += step
        return "".join(out)


@dataclass(frozen=True)
class StreamStop:
    kind: str  # "blocked" (a guard fired) | "truncated" (answer longer than the limit)
    replacement: str | None = None  # safe text that replaces the whole answer when blocked
    guardrail: str | None = None


def _squeeze(text: str, run: int) -> tuple[str, int]:
    """Drops zero-width characters and collapses whitespace runs to at most two characters."""
    out: list[str] = []
    for ch in _ZERO_WIDTH.sub("", text):
        if ch.isspace():
            run += 1
            if run > 2:
                continue
        else:
            run = 0
        out.append(ch)
    return "".join(out), run


def _strip_markers(text: str) -> str:
    return _ROLE_MARKER_RE.sub("", _WRAPPER_TAG_RE.sub("", text))


class StreamGuard:
    def __init__(self, window: int = SAFETY_WINDOW) -> None:
        self._window = window
        self._acc = ""
        self._released = 0
        self._ws_run = 0
        self.stop: StreamStop | None = None

    def feed(self, text: str) -> list[str]:
        if self.stop is not None or not text:
            return []
        clean, self._ws_run = _squeeze(text, self._ws_run)
        self._acc += clean
        if self._check():
            return []
        if len(self._acc) > MAX_ANSWER_CHARS:
            chunk = self._take(MAX_ANSWER_CHARS)
            self.stop = StreamStop("truncated")
            return [c for c in (chunk, "...") if c]
        return [c for c in (self._take(self._cut_point()),) if c]

    def finish(self) -> list[str]:
        """Called when the model stopped on its own: releases whatever is still held back."""
        if self.stop is not None:
            return []
        if self._check():
            return []
        chunk = self._take(len(self._acc))
        return [chunk] if chunk else []

    def _check(self) -> bool:
        """Runs the output guards on everything accumulated. True = stopped."""
        if not self._acc.strip():
            return False
        verdict = guard_output(self._acc)
        for finding in verdict.findings:
            if finding.action == "replace":
                self.stop = StreamStop("blocked", verdict.answer, finding.guardrail)
                return True
        return False

    def _cut_point(self) -> int:
        limit = len(self._acc) - self._window
        for opener, closer in (("<", ">"), ("[", "]")):
            start = self._acc.rfind(opener)
            if start != -1 and closer not in self._acc[start:] and len(self._acc) - start <= _MARKER_LOOKBACK:
                limit = min(limit, start)
        if limit <= self._released:
            return self._released
        for i in range(limit - 1, self._released - 1, -1):
            if self._acc[i].isspace():
                return i + 1
        return self._released

    def _take(self, end: int) -> str:
        if end <= self._released:
            return ""
        chunk, self._released = self._acc[self._released : end], end
        return _strip_markers(chunk)


class StreamPipeline:
    """raw provider deltas -> reply text -> guarded chunks passed to `emit`."""

    def __init__(self, emit: Callable[[str], None]) -> None:
        self._extractor = ReplyExtractor()
        self._guard = StreamGuard()
        self._emit = emit
        self.released_text = ""

    @property
    def stop(self) -> StreamStop | None:
        return self._guard.stop

    def feed(self, raw: str) -> None:
        self._push(self._guard.feed(self._extractor.feed(raw)))

    def finish(self) -> None:
        self._push(self._guard.finish())

    def _push(self, chunks: list[str]) -> None:
        for chunk in chunks:
            self.released_text += chunk
            self._emit(chunk)
