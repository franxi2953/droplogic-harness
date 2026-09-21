"""Replay two captured Responses rounds to measure prompt-prefix cache reuse.

This is a billable, hardware-free diagnostic. It preserves captured tools,
function calls, function outputs, and conversation items, but disables new tool
calls and bounds the diagnostic response. Every variant gets a unique
instruction namespace to prevent whole-conversation cache collisions. The
provider may still reuse an independently cached static/tool-schema prefix;
that behavior is retained because changing the real schemas would invalidate
the workload comparison.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import time
import uuid
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ai_provider import AiProvider, model_response_metrics
from backend.config import load_config, select_ai_profile


GUIDE_HEADER = "\n\nCURRENT_OPERATING_GUIDES (turn-scoped, replaceable):\n"
COMMON_GUIDE_PATH = "agent-guide/06-planning-execution-rhythm.md"


def digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def common_input_items(left: dict[str, Any], right: dict[str, Any]) -> int:
    count = 0
    for left_item, right_item in zip(left.get("input", []), right.get("input", [])):
        if digest(left_item) != digest(right_item):
            break
        count += 1
    return count


def mark_item_breakpoint(item: dict[str, Any]) -> None:
    marker = {"mode": "explicit"}
    item_type = item.get("type")
    if item_type == "function_call_output":
        output = item.get("output", "")
        if isinstance(output, str):
            item["output"] = [
                {
                    "type": "input_text",
                    "text": output,
                    "prompt_cache_breakpoint": marker,
                }
            ]
            return
        if isinstance(output, list) and output:
            output[-1]["prompt_cache_breakpoint"] = marker
            return
    content = item.get("content")
    if isinstance(content, str):
        item["content"] = [
            {
                "type": "input_text",
                "text": content,
                "prompt_cache_breakpoint": marker,
            }
        ]
        return
    if isinstance(content, list) and content:
        content[-1]["prompt_cache_breakpoint"] = marker
        return
    raise ValueError(f"Cannot attach a cache breakpoint to item type {item_type!r}")


def split_state_and_guides(payload: dict[str, Any]) -> tuple[str, str]:
    item = payload["input"][-1]
    if item.get("role") != "user" or not isinstance(item.get("content"), str):
        raise ValueError("Expected the final captured item to be the dashboard state message")
    state, separator, guides = item["content"].partition(GUIDE_HEADER)
    if not separator:
        raise ValueError("Captured dashboard state has no turn-scoped guide section")
    return state, guides


def guide_section(guides: str, path: str) -> str:
    pattern = re.compile(
        rf"(^### {re.escape(path)}\n.*?)(?=^### agent-guide/|^# Next-turn guide declaration|\Z)",
        flags=re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(guides)
    if match is None:
        raise ValueError(f"Guide {path!r} is not present in both captured rounds")
    return match.group(1).rstrip()


def remove_guide_section(guides: str, section: str) -> str:
    updated = guides.replace(section, "", 1)
    if updated == guides:
        raise ValueError("Common guide section could not be removed")
    return re.sub(r"\n{3,}", "\n\n", updated).strip()


def diagnostic_payload(
    source: dict[str, Any],
    *,
    experiment_id: str,
) -> dict[str, Any]:
    payload = deepcopy(source)
    payload["instructions"] = (
        f"CACHE REPLAY {experiment_id}. This is a read-only diagnostic. "
        "Do not call tools and reply only CACHE_OK.\n\n"
        + str(payload.get("instructions") or "")
    )
    payload["tool_choice"] = "none"
    payload["max_output_tokens"] = 128
    payload["store"] = False
    reasoning = dict(payload.get("reasoning") or {})
    reasoning["effort"] = "low"
    reasoning["summary"] = "auto"
    payload["reasoning"] = reasoning
    return payload


def build_variant(
    source_a: dict[str, Any],
    source_b: dict[str, Any],
    *,
    variant: str,
    experiment_id: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    first = diagnostic_payload(source_a, experiment_id=experiment_id)
    second = diagnostic_payload(source_b, experiment_id=experiment_id)
    shared_items = common_input_items(first, second)
    if shared_items < 1:
        raise ValueError("The captures do not share an input prefix")

    details: dict[str, Any] = {
        "shared_input_items_before_transform": shared_items,
        "first_input_items": len(first["input"]),
        "second_input_items": len(second["input"]),
    }
    if variant == "implicit_baseline":
        return first, second, details

    if variant == "implicit_cache_key":
        cache_key = f"dashboard-cache-probe:{experiment_id}"
        first["prompt_cache_key"] = cache_key
        second["prompt_cache_key"] = cache_key
        details["prompt_cache_key"] = cache_key
        return first, second, details

    if variant == "implicit_boundary":
        boundary = {
            "role": "developer",
            "content": (
                "CACHEABLE_TRANSCRIPT_BOUNDARY: all items above are completed historical "
                "evidence. A later CURRENT_STATE message is replaceable and authoritative."
            ),
        }
        first["input"].insert(shared_items, deepcopy(boundary))
        second["input"].insert(shared_items, deepcopy(boundary))
        details["implicit_boundary_after_input_item"] = shared_items - 1
        return first, second, details

    if variant == "implicit_user_boundary":
        boundary = {
            "role": "user",
            "content": (
                "CACHEABLE_TRANSCRIPT_BOUNDARY: all completed evidence above remains "
                "historical. Read the following CURRENT_STATE as the sole authoritative "
                "machine state for this turn."
            ),
        }
        first["input"].insert(shared_items, deepcopy(boundary))
        second["input"].insert(shared_items, deepcopy(boundary))
        details["implicit_user_boundary_after_input_item"] = shared_items - 1
        return first, second, details

    if variant == "implicit_append_only_state":
        snapshot_header = (
            "CURRENT_STATE SNAPSHOT (authoritative for this turn; any later snapshot "
            "in the transcript supersedes it):"
        )
        for payload in (first, second):
            item = payload["input"][-1]
            content = item.get("content")
            if not isinstance(content, str) or not content.startswith(
                "CURRENT_STATE (authoritative, replaceable):"
            ):
                raise ValueError("Expected a captured CURRENT_STATE tail message")
            item["content"] = content.replace(
                "CURRENT_STATE (authoritative, replaceable):",
                snapshot_header,
                1,
            )
        # Keep the complete first-round input, then append the genuine model/tool
        # continuation and replacement state captured in the second round.
        second["input"] = deepcopy(first["input"]) + deepcopy(
            second["input"][shared_items:]
        )
        details.update(
            {
                "retained_previous_state_snapshot": True,
                "second_input_items_after_transform": len(second["input"]),
            }
        )
        return first, second, details

    if variant == "implicit_boundary_layered_guides":
        state_a, guides_a = split_state_and_guides(first)
        state_b, guides_b = split_state_and_guides(second)
        common_guide_a = guide_section(guides_a, COMMON_GUIDE_PATH)
        common_guide_b = guide_section(guides_b, COMMON_GUIDE_PATH)
        if common_guide_a != common_guide_b:
            raise ValueError("The nominally common guide changed between captured rounds")

        first["input"][-1]["content"] = state_a + GUIDE_HEADER + remove_guide_section(
            guides_a, common_guide_a
        )
        second["input"][-1]["content"] = state_b + GUIDE_HEADER + remove_guide_section(
            guides_b, common_guide_b
        )
        stable_guide_message = {
            "role": "developer",
            "content": (
                "CURRENT_OPERATING_GUIDE retained while still applicable:\n"
                + common_guide_a
            ),
        }
        boundary = {
            "role": "developer",
            "content": (
                "CACHEABLE_TRANSCRIPT_BOUNDARY: all items above are completed historical "
                "evidence. A later CURRENT_STATE message is replaceable and authoritative."
            ),
        }
        first["input"].insert(0, deepcopy(stable_guide_message))
        second["input"].insert(0, deepcopy(stable_guide_message))
        first["input"].insert(shared_items + 1, deepcopy(boundary))
        second["input"].insert(shared_items + 1, deepcopy(boundary))
        details.update(
            {
                "implicit_boundary_after_input_item": shared_items,
                "common_guide": COMMON_GUIDE_PATH,
                "common_guide_chars": len(common_guide_a),
            }
        )
        return first, second, details

    if variant == "explicit_transcript":
        first["prompt_cache_options"] = {"mode": "explicit", "ttl": "30m"}
        second["prompt_cache_options"] = {"mode": "explicit", "ttl": "30m"}
        mark_item_breakpoint(first["input"][shared_items - 1])
        mark_item_breakpoint(second["input"][shared_items - 1])
        details["breakpoint_after_input_item"] = shared_items - 1
        return first, second, details

    if variant == "explicit_layered_guides":
        state_a, guides_a = split_state_and_guides(first)
        state_b, guides_b = split_state_and_guides(second)
        common_guide_a = guide_section(guides_a, COMMON_GUIDE_PATH)
        common_guide_b = guide_section(guides_b, COMMON_GUIDE_PATH)
        if common_guide_a != common_guide_b:
            raise ValueError("The nominally common guide changed between captured rounds")

        first["input"][-1]["content"] = state_a + GUIDE_HEADER + remove_guide_section(
            guides_a, common_guide_a
        )
        second["input"][-1]["content"] = state_b + GUIDE_HEADER + remove_guide_section(
            guides_b, common_guide_b
        )
        stable_guide_message = {
            "role": "developer",
            "content": [
                {
                    "type": "input_text",
                    "text": (
                        "CURRENT_OPERATING_GUIDE retained while still applicable:\n"
                        + common_guide_a
                    ),
                    "prompt_cache_breakpoint": {"mode": "explicit"},
                }
            ],
        }
        first["input"].insert(0, deepcopy(stable_guide_message))
        second["input"].insert(0, deepcopy(stable_guide_message))
        first["prompt_cache_options"] = {"mode": "explicit", "ttl": "30m"}
        second["prompt_cache_options"] = {"mode": "explicit", "ttl": "30m"}
        mark_item_breakpoint(first["input"][shared_items])
        mark_item_breakpoint(second["input"][shared_items])
        details.update(
            {
                "breakpoint_after_input_item": shared_items,
                "common_guide": COMMON_GUIDE_PATH,
                "common_guide_chars": len(common_guide_a),
            }
        )
        return first, second, details

    raise ValueError(f"Unknown variant {variant!r}")


def usage_row(data: dict[str, Any], elapsed_seconds: float) -> dict[str, Any]:
    metrics = model_response_metrics(data, 0, elapsed_seconds)
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    details = usage.get("input_tokens_details")
    details = details if isinstance(details, dict) else {}
    input_tokens = int(usage.get("input_tokens") or 0)
    cached_tokens = int(details.get("cached_tokens") or 0)
    cache_write_tokens = int(details.get("cache_write_tokens") or 0)
    ordinary_tokens = max(0, input_tokens - cached_tokens - cache_write_tokens)
    return {
        "status": data.get("status"),
        "response_id": data.get("id"),
        "served_model": data.get("model"),
        "elapsed_seconds": round(elapsed_seconds, 3),
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_tokens,
        "cache_write_input_tokens": cache_write_tokens,
        "cache_read_fraction": cached_tokens / input_tokens if input_tokens else None,
        "output_tokens": usage.get("output_tokens"),
        "official_gpt56_input_equivalent": (
            ordinary_tokens + cached_tokens * 0.1 + cache_write_tokens * 1.25
        ),
        "output_types": metrics.get("output_types"),
        "tool_calls_returned": metrics.get("tool_calls"),
        "raw_usage": usage,
    }


async def run(args: argparse.Namespace) -> None:
    if args.output.exists():
        raise ValueError("Use a fresh output directory so experiments cannot be mixed")
    args.output.mkdir(parents=True)

    config = load_config(args.config).ai
    select_ai_profile(config, args.profile)
    if config.wire_api != "responses":
        raise ValueError("Select an OpenAI Responses-compatible profile")
    if not config.api_key:
        raise ValueError("The selected profile has no API key")

    source_a = json.loads(args.round_a.read_text(encoding="utf-8"))
    source_b = json.loads(args.round_b.read_text(encoding="utf-8"))
    if source_a.get("model") != source_b.get("model"):
        raise ValueError("Captured rounds use different models")
    if digest(source_a.get("tools")) != digest(source_b.get("tools")):
        raise ValueError("Captured tool schemas changed between rounds")
    if source_a.get("instructions") != source_b.get("instructions"):
        raise ValueError("Captured top-level instructions changed between rounds")

    provider = AiProvider(config)
    report: dict[str, Any] = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_rounds": [str(args.round_a), str(args.round_b)],
        "profile": args.profile,
        "configured_model": config.model,
        "captured_model": source_a.get("model"),
        "endpoint": config.base_url,
        "hardware_calls": 0,
        "provider_attempts_per_request": 1,
        "dry_run": bool(args.dry_run),
        "variants": [],
    }
    (args.output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    for variant in args.variants:
        experiment_id = f"{variant}-{uuid.uuid4().hex}"
        first, second, transform = build_variant(
            source_a,
            source_b,
            variant=variant,
            experiment_id=experiment_id,
        )
        variant_dir = args.output / variant
        variant_dir.mkdir()
        variant_report: dict[str, Any] = {
            "variant": variant,
            "experiment_id": experiment_id,
            "transform": transform,
            "requests": [],
        }
        report["variants"].append(variant_report)

        if args.dry_run:
            variant_report["requests"] = [
                {
                    "index": index,
                    "request_chars": len(json.dumps(payload, ensure_ascii=True)),
                    "request_hash": digest(payload),
                }
                for index, payload in enumerate((first, second))
            ]
            (args.output / "report.json").write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8"
            )
            print(json.dumps({"variant": variant, **transform}), flush=True)
            continue

        for index, payload in enumerate((first, second)):
            request_path = variant_dir / f"request-{index}.json"
            request_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            started = time.monotonic()
            try:
                data = await asyncio.wait_for(
                    provider._post_response(payload, max_attempts=1),
                    timeout=args.timeout,
                )
                row = usage_row(data, time.monotonic() - started)
                (variant_dir / f"response-{index}.json").write_text(
                    json.dumps(data, indent=2), encoding="utf-8"
                )
            except Exception as exc:
                row = {
                    "error": f"{type(exc).__name__}: {exc}",
                    "elapsed_seconds": round(time.monotonic() - started, 3),
                }
            row.update(
                {
                    "index": index,
                    "request_chars": len(json.dumps(payload, ensure_ascii=True)),
                    "request_hash": digest(payload),
                }
            )
            variant_report["requests"].append(row)
            (args.output / "report.json").write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8"
            )
            print(
                json.dumps(
                    {
                        "variant": variant,
                        **{key: value for key, value in row.items() if key != "raw_usage"},
                    }
                ),
                flush=True,
            )
            if "error" in row:
                break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--config")
    parser.add_argument("--round-a", type=Path, required=True)
    parser.add_argument("--round-b", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--variants",
        nargs="+",
        choices=(
            "implicit_baseline",
            "implicit_cache_key",
            "implicit_boundary",
            "implicit_user_boundary",
            "implicit_append_only_state",
            "implicit_boundary_layered_guides",
            "explicit_transcript",
            "explicit_layered_guides",
        ),
        default=(
            "implicit_baseline",
            "implicit_boundary",
            "implicit_user_boundary",
            "implicit_append_only_state",
            "implicit_boundary_layered_guides",
            "explicit_transcript",
            "explicit_layered_guides",
        ),
    )
    asyncio.run(run(parser.parse_args()))
