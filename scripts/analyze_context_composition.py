"""Measure stable and volatile sections in saved dashboard model requests."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


CURRENT_STATE_PREFIX = "CURRENT_STATE (authoritative, replaceable):"
GUIDE_MARKERS = (
    "\n\nCURRENT_OPERATING_GUIDES (turn-scoped, replaceable):\n",
    "\n\nCURRENT_OPERATING_GUIDES (current selection):\n",
)


def size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=True, separators=(",", ":"), default=str))


def text_size(value: Any) -> int:
    if isinstance(value, str):
        return len(value)
    return size(value)


def split_volatile_text(text: str) -> tuple[int, int]:
    for marker in GUIDE_MARKERS:
        state, separator, guides = text.partition(marker)
        if separator:
            return len(state), len(guides)
    return len(text), 0


def is_current_state_content(content: Any) -> bool:
    if isinstance(content, str):
        return content.startswith(CURRENT_STATE_PREFIX)
    if isinstance(content, list):
        return any(
            isinstance(block, dict)
            and str(block.get("text") or "").startswith(CURRENT_STATE_PREFIX)
            for block in content
        )
    return False


def content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        str(block.get("text") or "")
        for block in content
        if isinstance(block, dict) and block.get("type") in {"text", "input_text"}
    )


def response_parts(payload: dict[str, Any]) -> dict[str, int]:
    items = list(payload.get("input") or [])
    volatile_indices = [
        index
        for index, item in enumerate(items)
        if isinstance(item, dict) and is_current_state_content(item.get("content"))
    ]
    volatile_index = volatile_indices[-1] if volatile_indices else None
    volatile_text = (
        content_text(items[volatile_index].get("content"))
        if volatile_index is not None
        else ""
    )
    state_chars, guide_chars = split_volatile_text(volatile_text)
    stable_items = [
        item for index, item in enumerate(items) if index != volatile_index
    ]
    return {
        "instructions_chars": text_size(payload.get("instructions") or ""),
        "tools_chars": size(payload.get("tools") or []),
        "stable_transcript_chars": size(stable_items),
        "current_state_chars": state_chars,
        "turn_guides_chars": guide_chars,
    }


def anthropic_parts(payload: dict[str, Any]) -> dict[str, int]:
    messages = list(payload.get("messages") or [])
    volatile_text = ""
    stable_messages = json.loads(json.dumps(messages))
    if stable_messages:
        content = stable_messages[-1].get("content")
        if isinstance(content, list) and content:
            final = content[-1]
            if isinstance(final, dict) and str(final.get("text") or "").startswith(
                CURRENT_STATE_PREFIX
            ):
                volatile_text = str(final.get("text") or "")
                content.pop()
    state_chars, guide_chars = split_volatile_text(volatile_text)
    return {
        "instructions_chars": size(payload.get("system") or ""),
        "tools_chars": size(payload.get("tools") or []),
        "stable_transcript_chars": size(stable_messages),
        "current_state_chars": state_chars,
        "turn_guides_chars": guide_chars,
    }


def chat_parts(payload: dict[str, Any]) -> dict[str, int]:
    messages = list(payload.get("messages") or [])
    system = [item for item in messages if item.get("role") == "system"]
    non_system = [item for item in messages if item.get("role") != "system"]
    volatile_indices = [
        index
        for index, item in enumerate(non_system)
        if is_current_state_content(item.get("content"))
    ]
    volatile_index = volatile_indices[-1] if volatile_indices else None
    volatile_text = (
        content_text(non_system[volatile_index].get("content"))
        if volatile_index is not None
        else ""
    )
    state_chars, guide_chars = split_volatile_text(volatile_text)
    stable_messages = [
        item for index, item in enumerate(non_system) if index != volatile_index
    ]
    return {
        "instructions_chars": size(system),
        "tools_chars": size(payload.get("tools") or []),
        "stable_transcript_chars": size(stable_messages),
        "current_state_chars": state_chars,
        "turn_guides_chars": guide_chars,
    }


def latest_usage(run_dir: Path) -> dict[str, Any]:
    path = run_dir / "events.jsonl"
    latest: dict[str, Any] = {}
    if not path.exists():
        return latest
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "agent_model_response":
            latest = event
    return latest


def analyze(run_dir: Path) -> dict[str, Any] | None:
    captures = sorted((run_dir / "artifacts/model_context/rounds").glob("*.json"))
    if not captures:
        return None
    path = captures[-1]
    payload = json.loads(path.read_text(encoding="utf-8"))
    if "_responses_" in path.name:
        transport = "responses"
        parts = response_parts(payload)
    elif "_anthropic_messages_" in path.name:
        transport = "anthropic_messages"
        parts = anthropic_parts(payload)
    else:
        transport = "chat_completions"
        parts = chat_parts(payload)
    total_chars = size(payload)
    stable_prefix_chars = (
        parts["instructions_chars"]
        + parts["tools_chars"]
        + parts["stable_transcript_chars"]
    )
    usage = latest_usage(run_dir)
    input_tokens = usage.get("input_tokens")
    if transport == "anthropic_messages":
        values = [
            usage.get("input_tokens"),
            usage.get("cache_read_input_tokens"),
            usage.get("cache_creation_input_tokens"),
        ]
        known = [value for value in values if isinstance(value, (int, float))]
        input_tokens = sum(known) if known else None
    result = {
        "run_id": run_dir.name,
        "transport": transport,
        "model": payload.get("model"),
        "capture": path.name,
        "total_chars": total_chars,
        **parts,
        "instructions_percent": round(parts["instructions_chars"] * 100 / total_chars, 2),
        "tools_percent": round(parts["tools_chars"] * 100 / total_chars, 2),
        "stable_transcript_percent": round(parts["stable_transcript_chars"] * 100 / total_chars, 2),
        "stable_prefix_percent": round(stable_prefix_chars * 100 / total_chars, 2),
        "current_state_percent": round(parts["current_state_chars"] * 100 / total_chars, 2),
        "turn_guides_percent": round(parts["turn_guides_chars"] * 100 / total_chars, 2),
        "measured_input_tokens": input_tokens,
    }
    if isinstance(input_tokens, (int, float)):
        result["estimated_instruction_tokens"] = round(
            input_tokens * parts["instructions_chars"] / total_chars
        )
        result["estimated_stable_prefix_tokens"] = round(
            input_tokens * stable_prefix_chars / total_chars
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs_dir", type=Path)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    run_dirs = sorted(
        (path for path in args.runs_dir.iterdir() if path.is_dir()), reverse=True
    )[: args.limit]
    rows = [row for run in run_dirs if (row := analyze(run)) is not None]
    result = {"measurement": "serialized_character_share", "runs": rows}
    encoded = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")


if __name__ == "__main__":
    main()
