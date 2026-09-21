"""Small, hardware-free cache contract probe for Responses and Claude Messages.

The probe deliberately avoids dashboard tools.  Each variant uses a fresh
namespace, makes exactly two provider requests, and records raw usage so cache
creation and reads are not inferred from request size.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import uuid
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ai_provider import AiProvider
from backend.config import load_config, select_ai_profile


def _responses_usage(data: dict[str, Any]) -> dict[str, Any]:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    details = usage.get("input_tokens_details")
    details = details if isinstance(details, dict) else {}
    input_tokens = int(usage.get("input_tokens") or 0)
    cached = int(details.get("cached_tokens") or 0)
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached,
        "cache_write_input_tokens": int(details.get("cache_write_tokens") or 0),
        "cache_read_fraction": cached / input_tokens if input_tokens else None,
        "output_tokens": usage.get("output_tokens"),
        "raw_usage": usage,
    }


def _claude_usage(data: dict[str, Any]) -> dict[str, Any]:
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    ordinary = int(usage.get("input_tokens") or 0)
    read = int(usage.get("cache_read_input_tokens") or 0)
    created = int(usage.get("cache_creation_input_tokens") or 0)
    total = ordinary + read + created
    return {
        "input_tokens": ordinary,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": created,
        "total_input_tokens": total,
        "cache_read_fraction": read / total if total else None,
        "output_tokens": usage.get("output_tokens"),
        "raw_usage": usage,
    }


def _stable_text(namespace: str) -> str:
    paragraph = (
        "This is stable read-only laboratory context used only to measure prompt "
        "cache behavior. It contains no instruction to call tools or operate hardware. "
        "Preserve this text exactly between the two diagnostic turns. "
    )
    return f"CACHE PROBE {namespace}.\n" + paragraph * 120


async def _post(
    provider: AiProvider,
    payload: dict[str, Any],
    *,
    anthropic: bool,
) -> tuple[dict[str, Any], float]:
    started = time.monotonic()
    if anthropic:
        data = await provider._post_anthropic_message(payload, max_attempts=1)
    else:
        data = await provider._post_response(payload, max_attempts=1)
    return data, time.monotonic() - started


async def probe_responses(
    provider: AiProvider,
    *,
    variant: str,
) -> dict[str, Any]:
    namespace = f"responses-{variant}-{uuid.uuid4().hex}"
    instructions = _stable_text(namespace)
    cache_key = (
        f"dashboard-cache-probe:{namespace}"
        if variant in {"append_with_key", "previous_response_id_with_key"}
        else None
    )
    first: dict[str, Any] = {
        "model": provider.config.model,
        "instructions": instructions,
        "input": [{"role": "user", "content": "Diagnostic turn one. Reply only OK."}],
        "max_output_tokens": 128,
        "reasoning": {"effort": "low", "summary": "auto"},
        "store": variant in {"previous_response_id", "previous_response_id_with_key"},
    }
    if cache_key:
        first["prompt_cache_key"] = cache_key
    first_data, first_elapsed = await _post(provider, first, anthropic=False)

    if variant in {"previous_response_id", "previous_response_id_with_key"}:
        second = {
            "model": provider.config.model,
            "instructions": instructions,
            "input": [{"role": "user", "content": "Diagnostic turn two. Reply only OK."}],
            "previous_response_id": first_data.get("id"),
            "max_output_tokens": 128,
            "reasoning": {"effort": "low", "summary": "auto"},
            "store": False,
        }
        if cache_key:
            second["prompt_cache_key"] = cache_key
    else:
        second = deepcopy(first)
        second["store"] = False
        second["input"].extend(deepcopy(first_data.get("output") or []))
        second["input"].append(
            {"role": "user", "content": "Diagnostic turn two. Reply only OK."}
        )
    second_data, second_elapsed = await _post(provider, second, anthropic=False)
    return {
        "variant": variant,
        "namespace": namespace,
        "requests": [
            {"elapsed_seconds": first_elapsed, **_responses_usage(first_data)},
            {"elapsed_seconds": second_elapsed, **_responses_usage(second_data)},
        ],
        "response_ids": [first_data.get("id"), second_data.get("id")],
        "served_models": [first_data.get("model"), second_data.get("model")],
    }


async def probe_claude(provider: AiProvider) -> dict[str, Any]:
    namespace = f"claude-explicit-{uuid.uuid4().hex}"
    control = {"type": "ephemeral", "ttl": "1h"}
    system = [{"type": "text", "text": _stable_text(namespace), "cache_control": control}]
    first = {
        "model": provider.config.model,
        "system": system,
        "messages": [{"role": "user", "content": "Diagnostic turn one. Reply only OK."}],
        "max_tokens": 64,
    }
    first_data, first_elapsed = await _post(provider, first, anthropic=True)
    second = deepcopy(first)
    second["messages"].append(
        {"role": "assistant", "content": deepcopy(first_data.get("content") or [])}
    )
    second["messages"].append(
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "Diagnostic turn two. Reply only OK.",
                    "cache_control": control,
                }
            ],
        }
    )
    second_data, second_elapsed = await _post(provider, second, anthropic=True)
    return {
        "variant": "explicit_append",
        "namespace": namespace,
        "requests": [
            {"elapsed_seconds": first_elapsed, **_claude_usage(first_data)},
            {"elapsed_seconds": second_elapsed, **_claude_usage(second_data)},
        ],
        "response_ids": [first_data.get("id"), second_data.get("id")],
        "served_models": [first_data.get("model"), second_data.get("model")],
    }


async def run(args: argparse.Namespace) -> None:
    if args.output.exists():
        raise ValueError("Use a fresh output path")
    config = load_config(args.config).ai
    report: dict[str, Any] = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "hardware_calls": 0,
        "provider_attempts_per_request": 1,
        "results": [],
    }
    profile_variants = [(args.responses_profile, tuple(args.responses_variants))]
    if not args.skip_claude:
        profile_variants.append((args.claude_profile, ("claude",)))
    for profile, variants in profile_variants:
        select_ai_profile(config, profile)
        provider = AiProvider(config)
        for variant in variants:
            started = time.monotonic()
            try:
                result = (
                    await probe_claude(provider)
                    if variant == "claude"
                    else await probe_responses(provider, variant=variant)
                )
            except Exception as exc:
                result = {
                    "variant": variant,
                    "error": f"{type(exc).__name__}: {exc}",
                    "elapsed_seconds": time.monotonic() - started,
                }
            result.update(
                {
                    "profile": profile,
                    "configured_model": config.model,
                    "wire_api": config.wire_api,
                    "endpoint": config.base_url,
                }
            )
            report["results"].append(result)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            printable = deepcopy(result)
            for request in printable.get("requests", []):
                request.pop("raw_usage", None)
            print(json.dumps(printable), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    parser.add_argument("--responses-profile", default="gpt-5-6-sol")
    parser.add_argument("--claude-profile", default="claude-opus-4-8")
    parser.add_argument(
        "--responses-variants",
        nargs="+",
        choices=(
            "append",
            "append_with_key",
            "previous_response_id",
            "previous_response_id_with_key",
        ),
        default=("append", "append_with_key", "previous_response_id"),
    )
    parser.add_argument("--skip-claude", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(run(parser.parse_args()))
