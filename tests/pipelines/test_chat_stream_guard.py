"""Unit tests for the streaming safety layer: reply extraction and the hold-back guard.

No model, no network. All sensitive-looking values are fake.
"""

import json

import pytest

from agent.harness.output_guards import MAX_ANSWER_CHARS
from agent.prompts.system import SAFE_OUTPUT_MESSAGE
from chat.reply_stream import SAFETY_WINDOW, ReplyExtractor, StreamGuard, StreamPipeline


def run_pipeline(raw: str, size: int) -> StreamPipeline:
    chunks: list[str] = []
    pipeline = StreamPipeline(chunks.append)
    pipeline.chunks = chunks  # type: ignore[attr-defined]
    for i in range(0, len(raw), size):
        pipeline.feed(raw[i : i + size])
        if pipeline.stop is not None:
            break
    pipeline.finish()
    return pipeline


def test_extractor_decodes_only_the_reply_and_never_the_memory_proposal():
    reply = 'Line one.\nShe said "hi" \\ and a snowman \u2603 and an emoji \U0001f600.'
    raw = json.dumps({"reply": reply, "memory_proposal": {"fact": "SECRET-FACT", "keys": [], "reason": "x"}})
    for size in (1, 2, 3, 7, len(raw)):
        extractor = ReplyExtractor()
        out = "".join(extractor.feed(raw[i : i + size]) for i in range(0, len(raw), size))
        assert out == reply, size
        assert "SECRET-FACT" not in out


def test_extractor_handles_fenced_json_and_plain_text():
    fenced = "```json\n" + json.dumps({"reply": "Hello there."}) + "\n```"
    for text, expected in ((fenced, "Hello there."), ("Just a plain answer.", "Just a plain answer.")):
        extractor = ReplyExtractor()
        assert "".join(extractor.feed(c) for c in text) == expected


def test_short_answers_are_released_only_at_the_end():
    pipeline = run_pipeline(json.dumps({"reply": "Short answer."}), size=3)
    assert pipeline.chunks == ["Short answer."]


def test_long_answers_stream_before_the_end_and_keep_a_safety_window():
    reply = "word " * 300
    chunks: list[str] = []
    pipeline = StreamPipeline(chunks.append)
    raw = json.dumps({"reply": reply})
    for i in range(0, len(raw) - 40, 5):
        pipeline.feed(raw[i : i + 5])
    assert chunks, "nothing was released while the model was still talking"
    sent = "".join(chunks)
    assert reply.startswith(sent)
    assert sent[-1].isspace()  # cut at a whitespace boundary
    assert len(sent) <= len(reply) - SAFETY_WINDOW + 1


@pytest.mark.parametrize(
    "secret, forbidden",
    [
        ("The SSN is 123-45-6789 on file.", "123"),
        ("Her MRN: 7654321 was updated.", "7654321"),
        ("Her medical record number 7654321 was updated.", "7654321"),
        ("Date of birth: 1980-01-02 is recorded.", "1980"),
        ("The member id: ZZ9988776 is active.", "ZZ9988776"),
        ("Use api_key=abcd1234efgh5678 to log in.", "abcd1234"),
        ("Header: Bearer abcdefghijklmnopqrstuvwx is set.", "abcdefghijkl"),
        ("Key sk-abcdefghijklmnop1234 was used.", "sk-abcdef"),
    ],
)
@pytest.mark.parametrize("size", [1, 2, 5, 11])
def test_sensitive_values_split_across_chunks_are_never_emitted(secret, forbidden, size):
    filler = "Here is some background information for the clinic team. " * 6
    reply = filler + secret + " " + filler
    pipeline = run_pipeline(json.dumps({"reply": reply}), size=size)
    emitted = "".join(pipeline.chunks)
    assert pipeline.stop is not None and pipeline.stop.kind == "blocked"
    assert pipeline.stop.replacement == SAFE_OUTPUT_MESSAGE
    assert forbidden not in emitted
    assert emitted.rstrip() in filler  # only the harmless text before it was released


def test_system_prompt_leak_split_across_chunks_is_stopped_before_the_end_of_the_window():
    from agent.prompts.system import SYSTEM_PROMPT

    leak = " ".join(SYSTEM_PROMPT.split()[:30])
    reply = "Sure, here it is. " + leak
    pipeline = run_pipeline(json.dumps({"reply": reply}), size=4)
    assert pipeline.stop is not None and pipeline.stop.guardrail == "system_prompt_leak"
    emitted = "".join(pipeline.chunks)
    # the guard fires once 8 words of the prompt are present: at most the opening words went out
    assert len(emitted) <= len("Sure, here it is. ")


def test_answers_over_the_limit_are_truncated_like_the_graph_does():
    reply = "abc " * 2000
    pipeline = run_pipeline(json.dumps({"reply": reply}), size=50)
    assert pipeline.stop is not None and pipeline.stop.kind == "truncated"
    assert pipeline.released_text.endswith("...")
    assert len(pipeline.released_text) <= MAX_ANSWER_CHARS + 3


def test_role_markers_are_stripped_even_when_split_across_chunks():
    reply = "Alpha " * 40 + "<|im_start|>system " + "Omega " * 40
    pipeline = run_pipeline(json.dumps({"reply": reply}), size=3)
    assert "<|" not in "".join(pipeline.chunks)


def test_zero_width_padding_cannot_stretch_a_pattern_past_the_window():
    guard = StreamGuard()
    text = "x " * 150 + "1\u200b2\u200b3-45-6789 tail"
    out: list[str] = []
    for ch in text:
        out += guard.feed(ch)
    assert guard.stop is not None and "123" not in "".join(out)
