"""Token accounting, timing and passthrough of streaming completions."""

import json
import time

import pytest

from inference.core.stream_processor import StreamProcessor


async def _process(chunks, tracker, **options):
    async def upstream():
        for chunk in chunks:
            yield chunk

    return [
        piece
        async for piece in StreamProcessor.process_stream(
            upstream(), time.time(), tracker, **options
        )
    ]


class TestStreamProcessor:
    """Verify SSE stream processing logic."""

    @pytest.mark.asyncio
    async def test_sse_usage_parsed_from_chunk(self):
        """Provider-reported usage extracted from SSE chunk."""
        tracker = {}
        chunk = b'data: {"usage": {"prompt_tokens": 10, "completion_tokens": 5}}\n\n'
        assert await _process([chunk], tracker) == [chunk]
        assert tracker["prompt_tokens"] == 10
        assert tracker["completion_tokens"] == 5

    @pytest.mark.asyncio
    @pytest.mark.parametrize("model", [None, "public-name"])
    @pytest.mark.parametrize("space", ["", " "])
    async def test_split_content_counts_once(self, monkeypatch, model, space):
        """A token split inside its UTF-8 encoding is still one observation."""
        tracker = {}
        seen = []

        def estimate(text, _tracker):
            seen.append(text)
            return 1

        monkeypatch.setattr(StreamProcessor, "_estimate_tokens", estimate)
        event = {"model": "private", "choices": [{"delta": {"content": "好"}}]}
        data = f"data:{space}{json.dumps(event, ensure_ascii=False)}\r\n\r\n".encode()
        cut = data.index("好".encode()) + 1
        chunks = [data[:cut], data[cut:]]
        output = await _process(chunks, tracker, rewrite_model=model)
        assert tracker["ttft_ms"] >= 0
        assert tracker["completion_tokens"] == 1
        assert seen == ["好"]
        if model:
            assert json.loads(b"".join(output)[5:]) == {**event, "model": model}
        else:
            assert output == chunks

    @pytest.mark.asyncio
    async def test_partial_chunk_buffered(self):
        """Incomplete SSE line stays in buffer until next chunk."""
        tracker = {}
        chunk = b'data: {"choices": [{"delta": {"content'
        assert await _process([chunk], tracker, rewrite_model="m") == [chunk]
        assert tracker == {}
        # Flush the final complete event even without a trailing newline.
        tail = b'":"Hello"}}],"usage":{"completion_tokens":5}}'
        assert await _process([chunk, tail], tracker) == [chunk, tail]
        assert tracker["ttft_ms"] >= 0
        assert tracker["completion_tokens"] == 5

    @pytest.mark.asyncio
    async def test_done_marker_ignored(self):
        """Comments, roles and [DONE] carry no content or error."""
        tracker = {}
        sink = {}
        chunks = [
            b":keep-alive\r\n",
            b'data: {"choices":[{"delta":{"role":"assistant"}}],"error":null}\n\n',
            b"data: [DONE]\n\n",
        ]
        assert await _process(chunks, tracker, error_sink=sink) == chunks
        assert tracker == sink == {}

    def test_estimate_prompt_tokens_empty_messages(self):
        """Empty message list returns 0."""
        result = StreamProcessor.estimate_prompt_tokens([], "gpt-3.5-turbo")
        assert result == 0

    def test_estimate_prompt_tokens_includes_overhead(self):
        """Token count includes per-message overhead."""
        messages = [{"role": "user", "content": "Hello"}]
        result = StreamProcessor.estimate_prompt_tokens(messages, "gpt-3.5-turbo")
        # Should include content tokens + 4 overhead per message
        assert result > 4
