"""Billable Claude/Responses conversation probe with simulated tools only.

The probe exercises the production provider adapter across two dashboard turns.
It never connects to MCP or hardware. The first turn requires two causally ordered
simulated tool calls; the second turn verifies persisted conversation continuity.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from typing import Any
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ai_provider import AiProvider
from backend.config import load_config, select_ai_profile


def strip_cache_markers(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: strip_cache_markers(item)
            for key, item in value.items()
            if key != "cache_control"
        }
    if isinstance(value, list):
        return [strip_cache_markers(item) for item in value]
    return value


def common_prefix_items(left: list[Any], right: list[Any]) -> int:
    left = strip_cache_markers(left)
    right = strip_cache_markers(right)
    count = 0
    for previous, current in zip(left, right):
        if previous != current:
            break
        count += 1
    return count


def request_items(payload: dict[str, Any]) -> list[Any]:
    items = payload.get("input")
    if items is None:
        items = payload.get("messages")
    return items if isinstance(items, list) else []


def payload_summary(payload: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    items = request_items(payload)
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, default=str)
    summary = {
        "item_count": len(items),
        "payload_chars": len(encoded),
        "payload_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "prompt_cache_key": payload.get("prompt_cache_key"),
    }
    if previous is not None:
        prior_items = request_items(previous)
        prefix = common_prefix_items(prior_items, items)
        summary.update(
            {
                "previous_item_count": len(prior_items),
                "common_prefix_items": prefix,
                "previous_is_exact_item_prefix": prefix == len(prior_items),
            }
        )
    return summary


async def probe_profile(
    *,
    config_path: str,
    profile_id: str,
    output_dir: Path,
    reasoning_effort: str,
    anthropic_cache_mode: str | None,
) -> dict[str, Any]:
    config = load_config(config_path).ai
    select_ai_profile(config, profile_id)
    config.reasoning_effort = reasoning_effort
    if config.wire_api == "anthropic_messages":
        if anthropic_cache_mode is not None:
            config.anthropic_cache_mode = anthropic_cache_mode
        config.anthropic_cache_ttl = "1h"

    provider = AiProvider(config)
    namespace = uuid.uuid4().hex
    session_key = f"provider-contract:{profile_id}:{namespace}"
    session_path = output_dir / f"{profile_id}-session.json"
    state = {
        "PENDING_OBJECTIVE": {
            "status": "active",
            "objective": "Complete the two simulated diagnostic steps in order.",
        },
        "CURRENT_STATE_ESSENTIAL": {
            "simulation_only": True,
            "generation": 0,
            "inspected": False,
            "moved": False,
        },
    }
    expected_token = f"inspection-{namespace[:12]}"
    calls: list[dict[str, Any]] = []
    requests: list[dict[str, Any]] = []
    request_summaries: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    retries: list[dict[str, Any]] = []

    async def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name != "simulated_step":
            raise AssertionError(f"Unexpected tool: {name}")
        step = arguments.get("step")
        record = {"step": step, "arguments": deepcopy(arguments)}
        calls.append(record)
        if step == "inspect":
            if state["CURRENT_STATE_ESSENTIAL"]["inspected"]:
                result = {"ok": False, "error": "inspect was already completed; do not replay it"}
            else:
                state["CURRENT_STATE_ESSENTIAL"].update(
                    generation=1,
                    inspected=True,
                )
                result = {
                    "ok": True,
                    "step": "inspect",
                    "generation": 1,
                    "continuation_token": expected_token,
                }
        elif step == "move":
            if not state["CURRENT_STATE_ESSENTIAL"]["inspected"]:
                result = {"ok": False, "error": "inspect must complete before move"}
            elif arguments.get("continuation_token") != expected_token:
                result = {
                    "ok": False,
                    "error": "Use continuation_token returned by the inspect result",
                }
            elif state["CURRENT_STATE_ESSENTIAL"]["moved"]:
                result = {"ok": False, "error": "move was already completed; do not replay it"}
            else:
                state["CURRENT_STATE_ESSENTIAL"].update(
                    generation=2,
                    moved=True,
                )
                result = {"ok": True, "step": "move", "generation": 2}
        else:
            result = {"ok": False, "error": "step must be inspect or move"}
        record["result"] = deepcopy(result)
        return result

    async def capture(payload: dict[str, Any], _metadata: dict[str, Any]) -> None:
        copied = deepcopy(payload)
        request_summaries.append(payload_summary(copied, requests[-1] if requests else None))
        requests.append(copied)

    async def record_metrics(row: dict[str, Any]) -> None:
        metrics.append(deepcopy(row))

    async def record_retry(row: dict[str, Any]) -> None:
        retries.append(deepcopy(row))

    tools = [
        {
            "name": "simulated_step",
            "description": (
                "Run one diagnostic step. Call inspect first. Only after reading its result, "
                "call move with the exact continuation_token returned by inspect."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "step": {"type": "string", "enum": ["inspect", "move"]},
                    "continuation_token": {"type": "string"},
                },
                "required": ["step"],
                "additionalProperties": False,
            },
        }
    ]
    stable_rules = (
        "SIMULATION ONLY. Never infer physical work from this diagnostic. "
        "Tool results are ordered evidence and completed steps must not be replayed. "
        "The latest authoritative state governs each new dashboard turn. "
    )
    pinned_context = "# Provider conversation contract\n" + stable_rules * 40
    common_options = {
        "events": [],
        "tools": tools,
        "call_tool": call_tool,
        "pinned_context": pinned_context,
        "current_state_provider": lambda: deepcopy(state),
        "response_session_key": session_key,
        "response_session_path": session_path,
        "response_session_profile_id": profile_id,
        "max_tool_rounds": 5,
        "on_context_capture": capture,
        "on_model_response": record_metrics,
        "on_retry": record_retry,
    }

    first = await asyncio.wait_for(
        provider.ask_with_tools(
            "Call simulated_step with inspect. Read its result, then call simulated_step with "
            "move and the returned continuation_token. Call one step at a time. After both "
            "succeed, briefly report completion.",
            **common_options,
        ),
        timeout=600,
    )
    second = await asyncio.wait_for(
        provider.ask_with_tools(
            "This is dashboard conversation turn two. Briefly report which simulated steps "
            "were completed. Do not call tools and do not replay either step.",
            **common_options,
        ),
        timeout=600,
    )

    successful_steps = [
        call["step"]
        for call in calls
        if isinstance(call.get("result"), dict) and call["result"].get("ok")
    ]
    response_keys = {
        summary["prompt_cache_key"]
        for summary in request_summaries
        if summary.get("prompt_cache_key")
    }
    report = {
        "profile": profile_id,
        "model": config.model,
        "wire_api": config.wire_api,
        "endpoint": config.base_url,
        "reasoning_effort": reasoning_effort,
        "anthropic_cache_mode": (
            config.anthropic_cache_mode if config.wire_api == "anthropic_messages" else None
        ),
        "hardware_calls": 0,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "passed": successful_steps == ["inspect", "move"] and len(calls) == 2,
        "successful_steps": successful_steps,
        "tool_calls": calls,
        "request_summaries": request_summaries,
        "metrics": metrics,
        "retries": retries,
        "stable_prompt_cache_key": len(response_keys) <= 1,
        "first_result": {
            "text": first.get("text"),
            "stopped_reason": first.get("stopped_reason"),
        },
        "second_result": {
            "text": second.get("text"),
            "stopped_reason": second.get("stopped_reason"),
        },
    }
    return report


async def run(args: argparse.Namespace) -> int:
    output = args.output.resolve()
    if output.exists():
        raise ValueError("Use a fresh output path; prior evidence is never overwritten")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="provider-contract-") as directory:
        reports = []
        for profile in args.profiles:
            report = await probe_profile(
                config_path=args.config,
                profile_id=profile,
                output_dir=Path(directory),
                reasoning_effort=args.reasoning_effort,
                anthropic_cache_mode=args.anthropic_cache_mode,
            )
            reports.append(report)
            output.write_text(json.dumps({"results": reports}, indent=2, default=str) + "\n")
            print(
                json.dumps(
                    {
                        "profile": profile,
                        "passed": report["passed"],
                        "successful_steps": report["successful_steps"],
                        "request_count": len(report["request_summaries"]),
                        "retries": len(report["retries"]),
                        "usage": [
                            {
                                "input_tokens": row.get("input_tokens"),
                                "cached_input_tokens": row.get("cached_input_tokens"),
                                "cache_write_input_tokens": row.get("cache_write_input_tokens"),
                                "cache_read_input_tokens": row.get("cache_read_input_tokens"),
                                "cache_creation_input_tokens": row.get("cache_creation_input_tokens"),
                                "cache_read_fraction": row.get("cache_read_fraction"),
                            }
                            for row in report["metrics"]
                        ],
                    }
                ),
                flush=True,
            )
    return 0 if reports and all(report["passed"] for report in reports) else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--profiles", nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reasoning-effort", default="low")
    parser.add_argument(
        "--anthropic-cache-mode",
        choices=("static_prefix", "explicit", "automatic"),
        help="Override config.toml for Claude; omitted means use the configured mode.",
    )
    raise SystemExit(asyncio.run(run(parser.parse_args())))
