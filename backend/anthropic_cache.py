"""Claude cache boundaries separating the reusable transcript from volatile state.

https://platform.claude.com/docs/en/build-with-claude/prompt-caching
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import tempfile
from typing import Any
from .context_transfer import redact_provider_opaque
from .transcript import exchange_groups


CACHE_POLICY = "stable_transcript_suffix_v4"
VOLATILE_GUIDE_HEADING = re.compile(
    r"^# (?:Turn-Scoped Detailed Guide Expansions|Next-turn guide declaration)\s*$",
    re.MULTILINE,
)


def split_pinned_context(text: str) -> tuple[str, str]:
    """Keep the always-pinned operating rules before the turn-scoped guides."""
    match = VOLATILE_GUIDE_HEADING.search(text)
    if match is None:
        return text.strip(), ""
    return text[:match.start()].strip(), text[match.start():].strip()


def split_turn_guides(text: str) -> tuple[str, str]:
    """Guide contents are reusable; declaration feedback is per-request state."""
    match = re.search(r"^# Next-turn guide declaration\s*$", text, re.MULTILINE)
    if match is None:
        return text.strip(), ""
    return text[:match.start()].strip(), text[match.start():].strip()


def remove_historical_state_copies(messages: list[dict[str, Any]]) -> int:
    """Migrate v1 transcripts, without changing assistant/tool-result blocks."""
    removed = 0
    for message in messages:
        if message.get("role") != "user" or not isinstance(message.get("content"), list):
            continue
        blocks = message["content"]
        kept = [block for block in blocks if not (
            block.get("type") == "text"
            and str(block.get("text", "")).startswith("CURRENT_STATE (authoritative, replaceable):\n")
        )]
        removed += len(blocks) - len(kept)
        message["content"] = kept
    return removed


def cached_messages_payload(
    *,
    model: str | None,
    system: str,
    tools: list[dict[str, Any]],
    transcript: list[dict[str, Any]],
    volatile_text: str,
    guide_text: str = "",
    ttl: str = "1h",
    previous_boundary: int | None = None,
    automatic: bool = False,
    static_prefix: bool = False,
    cache_enabled: bool = True,
) -> dict[str, Any]:
    """Cache conversation evidence, never accumulate state/guide snapshots.

    Static-prefix mode: tools / static rules only; transcript remains untouched.
    Explicit mode: tools / static rules / previous transcript / transcript.
    Selected guides are replaceable suffix data, not part of the cached prefix.
    Automatic compatibility mode uses tools / static rules / transcript / tail;
    guides are included once but have no separate breakpoint (4-slot limit).
    State is appended only to this wire copy, never the persisted transcript.
    """
    if ttl not in {"5m", "1h"}:
        raise ValueError("anthropic_cache_ttl must be '5m' or '1h'")
    if static_prefix and automatic:
        raise ValueError("Static-prefix and automatic caching are mutually exclusive")
    if not transcript:
        raise ValueError("Claude transcript must contain a user message")
    control = {"type": "ephemeral", "ttl": ttl}
    copied_tools = deepcopy(tools)
    # Only strip protocol markers, never a schema property named cache_control.
    for tool in copied_tools:
        tool.pop("cache_control", None)
    if copied_tools and cache_enabled:
        copied_tools[-1]["cache_control"] = dict(control)
    # Curated history must be portable across provider requests. Anthropic
    # thinking signatures authenticate the original response and are not part
    # of the evidence the next request needs.
    messages = redact_provider_opaque(deepcopy(transcript), "anthropic_messages")
    for message in messages:
        if isinstance(message.get("content"), list):
            for block in message["content"]:
                block.pop("cache_control", None)
    boundaries = ([] if not cache_enabled or static_prefix else [len(messages) - 1] if automatic
                  else sorted({len(messages) - 1, previous_boundary} - {None}))
    for index in boundaries:
        if not 0 <= index < len(messages):
            continue
        message = messages[index]
        if message.get("role") != "user":
            raise ValueError("Claude cache boundaries must end at a user/tool-result message")
        content = message["content"]
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
            message["content"] = content
        if not content or content[-1].get("type") not in {"text", "tool_result"}:
            raise ValueError("Claude transcript boundary must be text or a tool result")
        content[-1]["cache_control"] = dict(control)
    if isinstance(messages[-1]["content"], str):
        messages[-1]["content"] = [{"type": "text", "text": messages[-1]["content"]}]
    messages[-1]["content"].append({
        "type": "text",
        "text": "CURRENT_OPERATING_GUIDES (current selection, replaceable):\n" + (guide_text or "(none)"),
    })
    messages[-1]["content"].append({"type": "text", "text": volatile_text})
    system_blocks = [{"type": "text", "text": system}]
    if cache_enabled:
        system_blocks[0]["cache_control"] = dict(control)
    payload = {
        "tools": copied_tools,
        "model": model,
        "system": system_blocks,
        "messages": messages,
        "max_tokens": 8192,
    }
    if automatic and cache_enabled:
        payload["cache_control"] = dict(control)
    return payload


def cache_usage_metrics(usage: dict[str, Any]) -> dict[str, Any]:
    """Expose actual provider fields, retaining unknowns instead of inventing hits."""
    fields = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    complete = all(isinstance(usage.get(key), (int, float)) for key in fields)
    total = sum(usage[key] for key in fields) if complete else None
    creation = usage.get("cache_creation")
    creation = creation if isinstance(creation, dict) else {}
    return {
        "raw_usage": deepcopy(usage),
        "total_input_tokens": total,
        "cache_read_fraction": usage["cache_read_input_tokens"] / total if total else None,
        "cache_creation_5m_input_tokens": creation.get("ephemeral_5m_input_tokens"),
        "cache_creation_1h_input_tokens": creation.get("ephemeral_1h_input_tokens"),
        "cache_usage_complete": complete,
    }


def cache_prefix_metrics(payload: dict[str, Any]) -> dict[str, Any]:
    """Fingerprint the reusable prefix, never infer billed tokens from bytes."""
    static = {key: payload[key] for key in ("model", "tools", "system", "thinking", "output_config", "tool_choice") if key in payload}
    encoded = json.dumps(static, ensure_ascii=True, sort_keys=True, default=str)
    suffixes = payload["messages"][-1]["content"][-2:]
    return {"static_prefix_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
            "static_prefix_chars": len(encoded), "replaceable_suffix_chars": sum(len(s.get("text", "")) for s in suffixes),
            "reuse_source": "provider_usage_only",
            "prefix_note": "Matching hashes show static request stability, not a provider cache hit."}


def compact_cached_transcript(original, head, make_payload, *, char_limit, target_chars):
    """Rebuild at a budget boundary, retaining the latest complete exchanges.

    Shared by the production adapter and the recorded-workload benchmark.
    The caller supplies compact historical memory; fresh state/guides/schema
    remain in make_payload and cannot be removed by this routine.
    """
    retained = exchange_groups(original[1:])[-5:]
    while True:
        messages = head + [message for group in retained for message in group]
        payload = make_payload(messages)
        after = len(json.dumps(payload, ensure_ascii=True, default=str))
        if after <= target_chars or not retained:
            break
        if len(retained) == 1 and any(
            block.get("type") in {"tool_use", "tool_result"}
            for message in retained[0] for block in message.get("content", [])
        ):
            break
        retained.pop(0)
    if after > char_limit:
        raise RuntimeError("Claude context budget cannot fit instructions, tools, current state, "
                           "request and the latest complete tool exchange. Increase the configured "
                           "budget or reduce detailed guides.")
    return messages, payload, len(retained)


def complete_transcript(messages: Any) -> bool:
    """Never restore unanswered tool calls (and never replay hardware actions)."""
    if not isinstance(messages, list) or not messages:
        return False
    pending: set[str] = set()
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in {"user", "assistant"}:
            return False
        blocks = message.get("content")
        if not isinstance(blocks, list) or not all(isinstance(block, dict) for block in blocks):
            return False
        if message["role"] == "assistant":
            if pending:
                return False
            calls = [block.get("id") for block in blocks if block.get("type") == "tool_use"]
            if any(not isinstance(call, str) or not call for call in calls) or len(set(calls)) != len(calls):
                return False
            pending = set(calls)
        else:
            results = [block.get("tool_use_id") for block in blocks if block.get("type") == "tool_result"]
            if set(results) != pending or len(set(results)) != len(results):
                return False
            pending.clear()
    return not pending and messages[0]["role"] == "user"


class AnthropicTranscript:
    """A run/profile-scoped client transcript, not a provider cache identifier."""

    def __init__(self, identity: dict[str, Any], path: Path | None):
        self.identity = identity
        self.path = path
        self.messages: list[dict[str, Any]] = []
        self.turn_index = 0
        self.loaded_from_disk = False
        self.reset_reason: str | None = None
        self.persistence_error: str | None = None
        self.history_cursor: float | None = None
        self.represented_call_ids: list[str] = []
        if path is None or not path.exists():
            return
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(record, dict):
                self.turn_index = max(0, int(record.get("turn_index") or 0))
            if not isinstance(record, dict) or record.get("version") != 1 or record.get("identity") != identity:
                self.reset_reason = "session_identity_changed"
            elif not record.get("complete") or not complete_transcript(record.get("messages")):
                self.reset_reason = "incomplete_tool_exchange"
            else:
                self.messages = record["messages"]
                self.history_cursor = record.get("history_cursor")
                self.represented_call_ids = record.get("represented_call_ids", [])
                self.loaded_from_disk = True
        except (OSError, ValueError, TypeError):
            self.reset_reason = "unreadable_session"

    def save(self, messages: list[dict[str, Any]], *, complete: bool = True) -> None:
        # Invalidate before executing tools: if interrupted, the next turn must
        # rebuild from the recorded run/current state, never replay pending calls.
        valid = complete and complete_transcript(messages)
        self.messages = deepcopy(messages) if valid else []
        self.reset_reason = None if valid else "incomplete_tool_exchange"
        if self.path is None:
            return
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=self.path.name + ".", suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                json.dump({"version": 1, "identity": self.identity, "complete": valid,
                           "turn_index": self.turn_index, "messages": self.messages,
                           "history_cursor": self.history_cursor,
                           "represented_call_ids": self.represented_call_ids},
                          handle, ensure_ascii=True, separators=(",", ":"))
            temporary.replace(self.path)
            self.persistence_error = None
        except OSError as exc:
            self.persistence_error = f"{type(exc).__name__}: {exc}"
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink(missing_ok=True)
