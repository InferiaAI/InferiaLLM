"""Cohere v1 chat. Wire format and events at https://docs.cohere.com/v1/reference/chat-stream"""

import time
from typing import Any

from ..base import ProviderAdapter


def _usage(response: dict) -> dict | None:
    # billed_units can omit tokens. Quota accounting uses actual tokens.
    tokens = (response.get("meta") or {}).get("tokens") or {}
    prompt, completion = tokens.get("input_tokens"), tokens.get("output_tokens")
    if not all(type(n) is int and n >= 0 for n in (prompt, completion)):
        return None
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }


def _finish(reason: str | None) -> str:
    return {
        "MAX_TOKENS": "length",
        "ERROR_TOXIC": "content_filter",
        "TOOL_CALL": "tool_calls",
    }.get(reason, "stop")


def _error() -> dict:
    return {
        "error": {"type": "upstream_error", "message": "Upstream generation failed"}
    }


class CohereAdapter(ProviderAdapter):
    stream_is_openai_format = False
    stream_json_lines = True

    def get_chat_path(self) -> str:
        return "/v1/chat"

    def get_headers(self, api_key: str) -> dict[str, str]:
        # GatewayService reads raw bytes, so ask for uncompressed JSON.
        headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def transform_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Preserve turn order. Only the final user message belongs in message."""
        result = {"model": payload.get("model"), "message": ""}
        history = []
        for message in payload.get("messages", []):
            role = message.get("role")
            text = message.get("content", "")
            if role == "system":
                result["preamble"] = text
            elif role in ("user", "assistant"):
                history.append(
                    {"role": "USER" if role == "user" else "CHATBOT", "message": text}
                )
        if history and history[-1]["role"] == "USER":
            result["message"] = history.pop()["message"]
        if history:
            result["chat_history"] = history
        for key in ("stream", "temperature", "max_tokens"):
            if payload.get(key) is not None:
                result[key] = payload[key]
        return result

    def transform_response(self, response: dict[str, Any]) -> dict[str, Any]:
        result = {
            "id": response.get("generation_id", ""),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": response.get("model", ""),
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": response.get("text", ""),
                    },
                    "finish_reason": _finish(response.get("finish_reason")),
                }
            ],
        }
        if usage := _usage(response):
            result["usage"] = usage
        return result

    def transform_stream_event(self, event: dict, state: dict) -> list[dict]:
        if state.get("ended"):
            return []
        kind = event.get("event_type")
        if kind == "stream-start":
            state["id"] = event.get("generation_id", "")
            state["created"] = int(time.time())
        header = {
            "id": state.get("id", ""),
            "object": "chat.completion.chunk",
            "created": state.get("created", int(time.time())),
            "model": state.get("model", ""),
        }
        delta, finish, usage = {}, None, None
        if kind == "stream-start":
            delta = {"role": "assistant"}
        elif kind == "text-generation":
            delta = {"content": event["text"]}
        elif kind == "stream-end":
            # The final response repeats the entire text. Emit only the stop and usage.
            response = event.get("response") or {}
            reason = event.get("finish_reason") or response.get("finish_reason")
            if reason == "ERROR":
                state["ended"] = True
                return [_error()]
            finish, usage = _finish(reason), _usage(response)
            state["ended"] = True
        elif "error" in event or kind == "error":
            state["ended"] = True
            return [_error()]
        else:
            return []
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        chunks = [{**header, "choices": [choice]}]
        if usage:
            chunks.append({**header, "choices": [], "usage": usage})
        return chunks

    def finalize_stream(self, state: dict) -> list[Any]:
        # A truncated response must not look like a successful completion.
        return ["[DONE]"] if state.get("ended") else [_error(), "[DONE]"]
