"""Assemble provider SSE responses before releasing any tool calls.

Streaming changes transport only. Canonical messages retain exact thinking,
signatures, tool arguments, and provider usage for history and cache accounting.
"""
from __future__ import annotations

from copy import deepcopy
import json
from typing import Any, AsyncIterable


class ProviderStreamError(RuntimeError):
    def __init__(self, message: str, *, error: Any = None):
        super().__init__(message)
        self.error = error


def streamed_message_payload(payload: dict[str, Any], transport: str) -> dict[str, Any]:
    result = deepcopy(payload)
    result["stream"] = True
    if transport == "chat_completions":
        result["stream_options"] = {**(result.get("stream_options") or {}), "include_usage": True}
    return result


async def sse_events(lines: AsyncIterable[str]):
    data: list[str] = []
    async for line in lines:
        line = str(line).rstrip("\r\n")
        if not line:
            if data:
                yield "\n".join(data)
                data.clear()
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    if data:
        yield "\n".join(data)


def event_json(encoded: str) -> dict[str, Any]:
    try:
        result = json.loads(encoded)
    except ValueError as exc:
        raise ProviderStreamError("Provider returned invalid SSE JSON") from exc
    if not isinstance(result, dict):
        raise ProviderStreamError("Provider returned a non-object SSE event")
    if result.get("error") is not None:
        error = result["error"]
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise ProviderStreamError(f"Provider stream failed: {message or error}", error=error)
    return result


async def decode_anthropic_event_stream(lines: AsyncIterable[str]) -> dict[str, Any]:
    message: dict[str, Any] | None = None
    content: dict[int, dict[str, Any]] = {}
    argument_parts: dict[int, list[str]] = {}
    active: set[int] = set()
    async for encoded in sse_events(lines):
        if encoded == "[DONE]":
            break
        event = event_json(encoded)
        kind = event.get("type")
        if kind == "message_start":
            if message is not None or not isinstance(event.get("message"), dict):
                raise ProviderStreamError("Invalid Claude message_start")
            message = deepcopy(event["message"])
            message["usage"] = deepcopy(message.get("usage") or {})
        elif kind == "content_block_start":
            index = event.get("index")
            block = event.get("content_block")
            if message is None or not isinstance(index, int) or index in content or not isinstance(block, dict):
                raise ProviderStreamError("Invalid Claude content_block_start")
            content[index] = deepcopy(block)
            active.add(index)
        elif kind == "content_block_delta":
            index = event.get("index")
            delta = event.get("delta") or {}
            if index not in active:
                raise ProviderStreamError("Claude delta has no active content block")
            block = content[index]
            field = {"text_delta": "text", "thinking_delta": "thinking", "signature_delta": "signature"}.get(delta.get("type"))
            if field:
                block[field] = str(block.get(field) or "") + str(delta.get(field) or "")
            elif delta.get("type") == "input_json_delta":
                argument_parts.setdefault(index, []).append(str(delta.get("partial_json") or ""))
            elif delta.get("type") == "citations_delta":
                block.setdefault("citations", []).append(deepcopy(delta.get("citation")))
        elif kind == "content_block_stop":
            index = event.get("index")
            if index not in active:
                raise ProviderStreamError("Claude stopped an unknown content block")
            if index in argument_parts:
                try:
                    arguments = json.loads("".join(argument_parts[index]))
                except ValueError as exc:
                    raise ProviderStreamError("Claude tool argument stream is incomplete") from exc
                if not isinstance(arguments, dict):
                    raise ProviderStreamError("Claude tool arguments must be an object")
                content[index]["input"] = arguments
            if content[index].get("type") == "thinking" and not content[index].get("signature"):
                raise ProviderStreamError("Claude thinking stream ended without its signature")
            active.remove(index)
        elif kind == "message_delta":
            if message is None:
                raise ProviderStreamError("Claude message_delta has no message")
            message.update(deepcopy(event.get("delta") or {}))
            message["usage"].update(deepcopy(event.get("usage") or {}))
        elif kind == "message_stop":
            if message is None or active or not message.get("stop_reason"):
                raise ProviderStreamError("Claude stream stopped before a complete response")
            message["content"] = [content[i] for i in sorted(content)]
            return message
    raise ProviderStreamError("Claude stream ended before message_stop")


async def decode_chat_event_stream(lines: AsyncIterable[str]) -> dict[str, Any]:
    result: dict[str, Any] = {"choices": []}
    choices: dict[int, dict[str, Any]] = {}
    calls: dict[int, dict[int, dict[str, Any]]] = {}
    async for encoded in sse_events(lines):
        if encoded == "[DONE]":
            if not choices or any(not choice.get("finish_reason") for choice in choices.values()):
                raise ProviderStreamError("Chat stream ended without a finish reason")
            for index, choice in choices.items():
                if calls.get(index):
                    tool_calls = [calls[index][i] for i in sorted(calls[index])]
                    for call in tool_calls:
                        function = call["function"]
                        if not call.get("id") or not function.get("name"):
                            raise ProviderStreamError("Chat stream ended with an incomplete tool identity")
                        try:
                            arguments = json.loads(function.get("arguments") or "{}")
                        except ValueError as exc:
                            raise ProviderStreamError("Chat tool argument stream is incomplete") from exc
                        if not isinstance(arguments, dict):
                            raise ProviderStreamError("Chat tool arguments must be an object")
                    choice["message"]["tool_calls"] = tool_calls
            result["choices"] = [choices[i] for i in sorted(choices)]
            return result
        chunk = event_json(encoded)
        for key in ("id", "model", "created", "system_fingerprint", "service_tier"):
            if key in chunk: result[key] = deepcopy(chunk[key])
        if isinstance(chunk.get("usage"), dict): result["usage"] = deepcopy(chunk["usage"])
        for part in chunk.get("choices") or []:
            index = part.get("index", 0)
            choice = choices.setdefault(index, {"index": index, "message": {"role": "assistant", "content": ""}, "finish_reason": None})
            delta = part.get("delta") or {}
            message = choice["message"]
            for key in ("content", "reasoning_content", "reasoning", "refusal"):
                if isinstance(delta.get(key), str): message[key] = str(message.get(key) or "") + delta[key]
            if delta.get("role"): message["role"] = delta["role"]
            if isinstance(delta.get("reasoning_details"), list):
                message.setdefault("reasoning_details", []).extend(deepcopy(delta["reasoning_details"]))
            for fragment in delta.get("tool_calls") or []:
                tool_index = fragment.get("index", 0)
                call = calls.setdefault(index, {}).setdefault(tool_index, {"type": "function", "function": {"name": "", "arguments": ""}})
                if fragment.get("id"): call["id"] = fragment["id"]
                if fragment.get("type"): call["type"] = fragment["type"]
                function = fragment.get("function") or {}
                for key in ("name", "arguments"):
                    if function.get(key): call["function"][key] += function[key]
            if part.get("finish_reason") is not None: choice["finish_reason"] = part["finish_reason"]
    raise ProviderStreamError("Chat stream ended before [DONE]")
