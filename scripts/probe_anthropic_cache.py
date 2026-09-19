"""Three or five small, billable Claude requests using synthetic data and no hardware.

Run explicitly: py -3.13 scripts/probe_anthropic_cache.py --profile claude-opus-4-8
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.ai_provider import AiProvider, anthropic_model_response_metrics, uses_anthropic_messages
from backend.anthropic_cache import cached_messages_payload
from backend.config import load_config, select_ai_profile


async def probe(profile: str, mode: str = "automatic", rounds: int = 3) -> dict:
    config = load_config().ai
    select_ai_profile(config, profile)
    if not uses_anthropic_messages(config):
        raise ValueError("Choose a Claude Messages profile")
    if not config.api_key:
        raise ValueError("The selected profile has no API key")
    provider = AiProvider(config)
    # More than 4096 tokens, including a unique prefix for an unambiguous cold request.
    system = (
        f"Synthetic cache diagnostic {uuid.uuid4().hex}. Do not call tools. Reply only OK.\n"
        + "\n".join(f"Reference {index:04d}: sample chamber {index % 37}, reference temperature "
                    f"{20 + index % 12} degrees, immutable test record." for index in range(450))
    )
    tools = [{"name": "synthetic_status", "description": "Unused test-only schema.",
              "input_schema": {"type": "object", "properties": {}}}]
    transcript = [{"role": "user", "content": [{"type": "text", "text": "Acknowledge this synthetic diagnostic."}]}]
    rows = []
    previous_boundary = None
    for round_index in range(rounds):
        payload = cached_messages_payload(
            model=config.model, system=system, tools=tools, transcript=transcript,
            volatile_text=f"CURRENT_STATE (synthetic only): temperature={25 if mode == 'identical' else 25 + round_index}. Reply OK.",
            ttl=config.anthropic_cache_ttl, previous_boundary=previous_boundary,
            automatic=mode == "automatic",
        )
        payload["max_tokens"] = 24
        payload["tool_choice"] = {"type": "none"}
        started = time.monotonic()
        response = await asyncio.wait_for(provider._post_anthropic_message(payload, max_attempts=1), timeout=120)
        metrics = anthropic_model_response_metrics(response, round_index, time.monotonic() - started)
        rows.append({key: metrics[key] for key in (
            "round", "elapsed_seconds", "input_tokens", "cache_read_input_tokens",
            "cache_creation_input_tokens", "output_tokens", "total_input_tokens",
            "cache_read_fraction", "cache_usage_complete", "raw_usage",
        )})
        rows[-1]["payload_sha256"] = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        print(json.dumps({"model": config.model, **rows[-1]}), flush=True)
        if mode != "identical":
            previous_boundary = len(transcript) - 1
            if mode == "automatic":
                transcript[-1]["content"].append(deepcopy(payload["messages"][-1]["content"][-1]))
            transcript.extend([
                {"role": "assistant", "content": deepcopy(response.get("content", []))},
                {"role": "user", "content": [{"type": "text", "text": f"Acknowledged step {round_index}. Continue."}]},
            ])
    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(), "profile": profile,
        "model": config.model, "cache_ttl": config.anthropic_cache_ttl, "mode": mode,
        "synthetic_only": True, "hardware_calls": 0, "requests": rows,
        "substantial_cache_reuse": all((row.get("cache_read_fraction") or 0) >= 0.5 for row in rows[1:]),
        "note": "Gateway-reported usage; this diagnostic does not predict a full primitive's cost.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--mode", choices=("incremental", "identical", "automatic"), default="automatic")
    parser.add_argument("--rounds", type=int, choices=(3, 5), default=3)
    args = parser.parse_args()
    report = asyncio.run(probe(args.profile, args.mode, args.rounds))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if not report["substantial_cache_reuse"]:
        raise SystemExit("Less than 50% reuse on warm requests: investigate gateway routing or cache support before claiming savings.")


if __name__ == "__main__":
    main()
