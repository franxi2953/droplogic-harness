"""Cache policy and a streaming capability probe that never executes tools."""
from __future__ import annotations

from copy import deepcopy
import json
import uuid

import httpx


def responses_session_headers(payload: dict) -> dict[str, str]:
    """Send Codex's current and older header names with one stable identity."""
    key = payload.get("prompt_cache_key")
    return {"session-id": key, "session_id": key} if isinstance(key, str) and key else {}


def prompt_cache_mode(config) -> str:
    selected = getattr(config, "responses_cache_mode", None)
    if selected in {"implicit", "explicit"}:
        return selected
    # Compatibility for code constructing AiConfig directly, outside profiles.
    if getattr(config, "wire_api", "") == "anthropic_messages":
        return "explicit"
    if (getattr(config, "responses_explicit_cache_enabled", False)
            or getattr(config, "heap_responses_explicit_cache", False)):
        return "explicit"
    return "implicit"


async def test_explicit_cache_support(config) -> dict:
    """Require native evidence, not merely HTTP 200 or an implicit cache hit.

    Use a fresh prefix, then change only the uncached question. Neither request
    has tools. Bypass normal compatibility fallback so rejection stays visible.
    """
    transport = config.wire_api
    if transport not in {"responses", "anthropic_messages"}:
        raise ValueError("Explicit cache testing requires Responses or Claude Messages.")
    namespace = uuid.uuid4().hex
    paragraph = (
        "This is read-only laboratory reference material for a cache capability test. "
        "No hardware actions are requested. Preserve observations, coordinates, "
        "constraints and failure evidence when reasoning about experiments.\n"
    )
    # Exceed the documented Claude thresholds as well as Responses' 1024 tokens.
    text = f"CACHE SUPPORT TEST {namespace}\n" + paragraph * 160
    if transport == "responses":
        endpoint = "responses"
        payload = {"model": config.model, "stream": True, "store": False,
                   "max_output_tokens": 128,
                   "prompt_cache_key": "droplogic-cache-test:" + namespace,
                   "prompt_cache_options": {"mode": "explicit", "ttl": "30m"},
                   "input": [{"role": "developer", "content": [{"type": "input_text", "text": text,
                              "prompt_cache_breakpoint": {"mode": "explicit"}}]},
                             {"role": "user", "content": "Test one. Reply only OK."}]}
        if config.reasoning_effort:
            payload["reasoning"] = {"effort": "low"}
        if config.reasoning_context:
            payload.setdefault("reasoning", {})["context"] = config.reasoning_context
    else:
        endpoint = "messages"
        payload = {"model": config.model, "stream": True, "max_tokens": 64,
                   "system": [{"type": "text", "text": text,
                               "cache_control": {"type": "ephemeral", "ttl": config.anthropic_cache_ttl}}],
                   "messages": [{"role": "user", "content": "Test one. Reply only OK."}]}
    headers = {"Authorization": "Bearer " + config.api_key, "Content-Type": "application/json"}
    if transport == "responses":
        headers.update(responses_session_headers(payload))
    if transport == "anthropic_messages":
        headers.update({"anthropic-version": "2023-06-01", "x-api-key": config.api_key})
    samples = []
    applied = False
    async with httpx.AsyncClient(timeout=45, follow_redirects=False) as client:
        for index in range(2):
            body = deepcopy(payload)
            # Vary enough text after the requested breakpoint to reveal a
            # gateway that silently treats this as an implicit cache write.
            nonce = uuid.uuid4().hex
            question = f"Uncached probe {index + 1}. Reply only OK. Diagnostic nonce text to ignore:\n" + (nonce + " ") * 96
            body["input" if transport == "responses" else "messages"][-1]["content"] = question
            async with client.stream("POST", config.base_url.rstrip("/") + "/" + endpoint,
                                     headers=headers, json=body) as response:
                if not response.is_success:
                    await response.aread()
                    try:
                        error = response.json().get("error") or {}
                    except (ValueError, AttributeError):
                        error = {}
                    rejected = _explicit_rejection(error)
                    return {"ok": False, "supported": False if rejected else None,
                            "status": "unsupported" if rejected else "inconclusive",
                            "status_code": response.status_code, "samples": samples,
                            "message": "Explicit cache controls were rejected by this endpoint/model." if rejected
                            else "The API request failed; explicit support could not be determined."}
                usage, options, complete, stream_error = {}, {}, False, None
                if "text/event-stream" not in response.headers.get("content-type", "").lower():
                    await response.aread()
                    return {"ok": False, "supported": None, "status": "inconclusive", "samples": samples,
                            "message": "The endpoint did not return the requested stream; support is unverified."}
                async for line in response.aiter_lines():
                    if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                        continue
                    try:
                        event = json.loads(line[5:].strip())
                    except ValueError:
                        return {"ok": False, "supported": None, "status": "inconclusive", "samples": samples,
                                "message": "The endpoint returned an invalid stream; support is unverified."}
                    if not isinstance(event, dict):
                        continue
                    kind = event.get("type")
                    if kind == "message_start":
                        usage.update((event.get("message") or {}).get("usage") or {})
                    elif kind == "message_delta":
                        usage.update(event.get("usage") or {})
                    elif kind == "message_stop":
                        complete = True
                    elif kind == "response.completed":
                        result = event.get("response") or {}
                        usage = result.get("usage") or {}
                        options = result.get("prompt_cache_options") or {}
                        complete = True
                    elif kind in {"error", "response.failed", "response.incomplete"}:
                        stream_error = event.get("error") or (event.get("response") or {}).get("error") or {}
                if stream_error is not None or not complete:
                    rejected = _explicit_rejection(stream_error or {})
                    return {"ok": False, "supported": False if rejected else None,
                            "status": "unsupported" if rejected else "inconclusive", "samples": samples,
                            "message": "Explicit cache controls were rejected by this endpoint/model." if rejected
                            else "The stream did not complete; explicit support is unverified."}
            if transport == "responses":
                details = usage.get("input_tokens_details") or {}
                read, write = details.get("cached_tokens", 0), details.get("cache_write_tokens", 0)
                applied = applied or options.get("mode") == "explicit"
                total = usage.get("input_tokens", 0)
            else:
                read, write = usage.get("cache_read_input_tokens", 0), usage.get("cache_creation_input_tokens", 0)
                applied = applied or bool(write)
                total = usage.get("input_tokens", 0) + read + write
            samples.append({"input_tokens": total, "cache_read_tokens": read, "cache_write_tokens": write})
    reused = samples[-1]["cache_read_tokens"] > 0
    if transport == "responses":
        # Implicit mode also reports cache writes. With the same explicit
        # prefix and a changed suffix, the second request should reuse that
        # entire write and create no new write beyond the fixed breakpoint.
        native_boundary_confirmed = (samples[0]["cache_write_tokens"] > 0
            and samples[-1]["cache_read_tokens"] >= samples[0]["cache_write_tokens"]
            and samples[-1]["cache_write_tokens"] == 0)
        applied = applied or native_boundary_confirmed
    status = "supported" if applied else "unverified"
    message = ("Explicit caching supported; prefix reuse confirmed." if reused else
               "Explicit controls accepted; no cache reuse measured in this probe.") if applied else (
               "Request accepted, but explicit cache boundaries were not confirmed. Cache reads and writes may be implicit.")
    return {"ok": applied, "supported": True if applied else None, "status": status,
            "cache_reuse_confirmed": reused, "samples": samples, "message": message}


def _explicit_rejection(error: dict) -> bool:
    text = json.dumps(error).lower()
    return any(name in text for name in ("prompt_cache", "cache_control")) and any(
        word in text for word in ("not supported", "unsupported", "unknown", "unrecognized"))
