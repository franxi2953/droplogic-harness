"""Billable, hardware-free cache diagnostics using a real dashboard run.

Reads saved prompts; never imports an MCP client or dispatches model tool calls.
Reports gateway usage verbatim. Recorded-workload replay tests prompt construction,
not autonomous completion, wet validation, or a provider invoice.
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
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.ai_provider import AiProvider, anthropic_model_response_metrics, model_response_metrics, uses_anthropic_messages
from backend.anthropic_cache import cached_messages_payload, compact_cached_transcript
from backend.config import load_config, select_ai_profile


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def strip_cache(value):
    if isinstance(value, dict):
        return {key: strip_cache(child) for key, child in value.items() if key != "cache_control"}
    if isinstance(value, list):
        return [strip_cache(child) for child in value]
    return value


def responses_baseline(payload):
    """Same text/schema workload, without transplanting Claude signatures."""
    items = []
    for message in payload["messages"]:
        for block in message["content"]:
            if block["type"] == "text":
                items.append({"role": message["role"], "content": block["text"]})
            elif block["type"] == "tool_use":
                items.append({"type": "function_call", "call_id": block["id"],
                              "name": block["name"], "arguments": json.dumps(block["input"])})
            elif block["type"] == "tool_result":
                items.append({"type": "function_call_output", "call_id": block["tool_use_id"],
                              "output": block["content"] if isinstance(block["content"], str) else json.dumps(block["content"])})
    return {"model": payload["model"], "instructions": "\n\n".join(b["text"] for b in payload["system"]),
            "input": items, "tools": [{"type": "function", "name": t["name"], "description": t.get("description", ""),
                                      "parameters": t["input_schema"]} for t in payload["tools"]],
            "tool_choice": "none", "max_output_tokens": 8192 if payload.get("thinking") else 256,
            "store": False}


def reconstruct(source, *, ttl, automatic, variant):
    payload = deepcopy(source)
    if variant == "original":
        return payload
    transcript = strip_cache(payload["messages"])
    tail = transcript[-1]["content"].pop()
    if tail.get("type") != "text" or not tail.get("text", "").startswith("CURRENT_STATE"):
        raise ValueError("Expected a captured bounded-state dashboard request")
    system = source["system"][0]["text"]
    guides = "\n\n".join(block["text"] for block in source["system"][1:])
    guides = guides.removeprefix("CURRENT_OPERATING_GUIDES (current selection):\n")
    system = system.replace("CURRENT_OPERATING_GUIDES in the system context", "CURRENT_OPERATING_GUIDES in the final user block")
    # This benchmark executes no tools. Requests remain representative in size
    # and structure while the output is bounded to reduce diagnostic expense.
    prior = next((i for i in range(len(transcript) - 2, -1, -1) if transcript[i].get("role") == "user"), None)
    result = cached_messages_payload(model=source["model"], system=system, tools=strip_cache(source["tools"]),
        transcript=transcript, volatile_text=tail["text"], guide_text=guides,
        previous_boundary=prior, ttl=ttl, automatic=automatic)
    return result


async def run(args):
    config = load_config(args.config).ai
    select_ai_profile(config, args.profile)
    provider = AiProvider(config)
    anthropic = uses_anthropic_messages(config)
    if not anthropic and config.wire_api != "responses":
        raise ValueError("Use a Claude Messages or an OpenAI Responses profile")
    captures = []
    for path in sorted((args.run / "artifacts/model_context/rounds").glob("*anthropic_messages*.json")):
        source = json.loads(path.read_text(encoding="utf-8"))
        if source.get("tools"):
            captures.append((path.name, source))
    if not captures:
        raise ValueError("Run must contain full Claude context captures")
    objective = next(json.loads(line)["objective"] for line in (args.run / "events.jsonl").read_text(encoding="utf-8").splitlines()
                     if json.loads(line).get("type") == "goal_set")
    report = {"timestamp": datetime.now(timezone.utc).isoformat(), "profile": args.profile,
              "model": config.model, "endpoint": config.base_url, "source_run": args.run.name,
              "goal": objective, "mode": args.mode, "variant": args.variant, "ttl": args.ttl,
              "hardware_calls": 0, "measurement": "provider_reported", "requests": [],
              "experiment_id": args.experiment_id, "thinking": args.thinking, "history": args.history,
              "limitations": "Recorded-workload replay, not an autonomous physical protocol. No tool calls dispatched."}
    if args.resume:
        saved = json.loads(args.output.read_text(encoding="utf-8"))
        for key in ("profile", "model", "source_run", "mode", "variant", "ttl", "thinking", "history"):
            if saved.get(key) != report.get(key):
                raise ValueError(f"Cannot resume an experiment with changed {key}")
        report = saved
        args.experiment_id = saved["experiment_id"]
        if report["requests"] and "error" in report["requests"][-1]:
            raise ValueError("Retain the failed experiment as evidence; start a separate retry experiment")
    completed_requests = len(report["requests"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    continuous = None
    for index in range(args.rounds):
        filename, source = captures[index % len(captures) if args.mode == "replay" else 0]
        source = deepcopy(source)
        if args.history == "append_only":
            if args.mode != "replay" or args.rounds > len(captures):
                raise ValueError("Append-only history requires replay without cycling captured rounds")
            tail = source["messages"][-1]["content"].pop()
            incoming = strip_cache(source["messages"])
            if continuous is None:
                continuous = incoming
            else:
                previous_last = digest(continuous[-1])
                matches = [i for i, message in enumerate(incoming) if digest(message) == previous_last]
                if not matches:
                    raise ValueError(f"Cannot prove causal overlap at {filename}; refusing to invent a continuation")
                continuous.extend(incoming[matches[-1] + 1:])
            source["messages"] = deepcopy(continuous)
            source["messages"][-1]["content"].append(tail)
        payload = reconstruct(source, ttl=args.ttl, automatic=args.automatic, variant=args.variant)
        # One fresh namespace PER EXPERIMENT, fixed across its requests, avoids
        # accidentally treating a prefix warmed by an earlier variant as cold.
        payload["system"][0]["text"] = (f"Cache experiment {args.experiment_id}.\n" + payload["system"][0]["text"]
            + "\nDIAGNOSTIC REPLAY ONLY: Do not execute tools. Reply only ACK.")
        payload["model"] = config.model
        payload["max_tokens"] = 8192 if args.thinking else 32
        payload["tool_choice"] = {"type": "none"}
        if args.thinking:
            for key in ("thinking", "output_config"):
                if key in source:
                    payload[key] = deepcopy(source[key])
        else:
            payload.pop("thinking", None)
            payload.pop("output_config", None)
        if args.mode == "changing_suffix":
            payload["messages"][-1]["content"][-1]["text"] += f"\nDiagnostic sequence {index}; reply ACK."
        if not anthropic:
            payload = responses_baseline(payload)
            if args.thinking:
                payload["reasoning"] = {"effort": config.reasoning_effort or "high"}
        char_limit = (config.max_context_tokens or 122000) * 2
        compaction = None
        if len(json.dumps(payload, ensure_ascii=True)) > char_limit:
            if args.history != "append_only" or not anthropic:
                raise ValueError("Replay exceeds conservative full-request budget")
            def rebuild(messages):
                candidate = deepcopy(payload)
                candidate["messages"] = deepcopy(messages)
                candidate["messages"][-1]["content"][-1]["cache_control"] = {"type": "ephemeral", "ttl": args.ttl}
                candidate["messages"][-1]["content"].append(deepcopy(payload["messages"][-1]["content"][-1]))
                return candidate
            before = len(json.dumps(payload))
            continuous, payload, kept = compact_cached_transcript(continuous, incoming[:1], rebuild,
                char_limit=char_limit, target_chars=int(char_limit * 0.70))
            compaction = {"before_chars": before, "after_chars": len(json.dumps(payload)),
                          "retained_exchanges": kept, "reason": "context_budget"}
        if index < completed_requests:
            if digest(payload) != report["requests"][index]["payload_hash"]:
                raise ValueError(f"Resumed request {index} changed; refusing to mix experiments")
            continue
        start = time.monotonic()
        try:
            post = provider._post_anthropic_message if anthropic else provider._post_response
            data = await asyncio.wait_for(post(payload, max_attempts=1), 120)
            metrics = (anthropic_model_response_metrics if anthropic else model_response_metrics)(data, index, time.monotonic() - start)
            if not anthropic:
                metrics["raw_usage"] = data.get("usage", {})
                metrics["total_input_tokens"] = metrics.get("input_tokens")
                metrics["cache_read_fraction"] = (metrics.get("cached_input_tokens") / metrics["input_tokens"]
                    if isinstance(metrics.get("cached_input_tokens"), (int, float)) and metrics.get("input_tokens") else None)
            row = {key: metrics.get(key) for key in ("round", "elapsed_seconds", "raw_usage", "total_input_tokens", "cache_read_fraction")}
            row.update({"id": data.get("id"), "served_model": data.get("model"), "response_hash": digest(data),
                        "payload_hash": digest(payload), "source_capture": filename, "request_chars": len(json.dumps(payload)),
                        "response_types": [b.get("type") for b in data.get("content", [])],
                        "response_chars": len(json.dumps(data.get("content", [])))})
            row["cached_input_tokens"] = metrics.get("cache_read_input_tokens") if anthropic else metrics.get("cached_input_tokens")
            row["compaction"] = compaction
            row["contract_warnings"] = []
            returned_calls = [b for b in data.get("content", []) if b.get("type") == "tool_use"] if anthropic else [
                b for b in data.get("output", []) if b.get("type") == "function_call"]
            if returned_calls:
                row["contract_warnings"].append("Provider returned tool calls despite tool_choice=none; none were executed")
            if anthropic and (data.get("usage", {}).get("output_tokens") or 0) > payload["max_tokens"]:
                row["contract_warnings"].append("Reported output_tokens exceeded requested max_tokens")
            artifact_dir = args.output.parent / args.output.stem
            artifact_dir.mkdir(exist_ok=True)
            (artifact_dir / f"{index:03d}.json").write_text(json.dumps({"request": payload, "response": data}, indent=2), encoding="utf-8")
        except Exception as exc:
            row = {"round": index, "error": str(exc), "elapsed_seconds": time.monotonic() - start}
        report["requests"].append(row)
        valid = [r for r in report["requests"][1:] if isinstance(r.get("cache_read_fraction"), (int, float))]
        report["warm_cache_read_fraction"] = (
            sum(r["cached_input_tokens"] for r in valid) /
            sum(r["total_input_tokens"] for r in valid) if valid else None)
        report["passes_70_percent_warm_reuse"] = bool(len(valid) == args.rounds - 1 and
            report["warm_cache_read_fraction"] >= 0.70 and not any("error" in r for r in report["requests"]))
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        # Complete raw usage is in the JSON report; large attribution maps need
        # not flood the console or make the diagnostic harder to monitor.
        print(json.dumps({key: value for key, value in row.items() if key != "raw_usage"}), flush=True)
        if "error" in row:
            break
    return report["passes_70_percent_warm_reuse"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--config")
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, choices=range(3, 121), default=12)
    parser.add_argument("--mode", choices=("identical", "changing_suffix", "replay"), default="replay")
    parser.add_argument("--variant", choices=("original", "candidate"), default="candidate")
    parser.add_argument("--ttl", choices=("5m", "1h"), default="1h")
    parser.add_argument("--automatic", action="store_true")
    parser.add_argument("--thinking", action="store_true", help="Preserve the actual captured reasoning configuration")
    parser.add_argument("--history", choices=("captured", "append_only"), default="captured",
                        help="Append-only stitches proven overlapping transcripts without replaying obsolete low-reuse compactions")
    parser.add_argument("--experiment-id", default=uuid.uuid4().hex)
    parser.add_argument("--resume", action="store_true", help="Resume an interrupted diagnostic only after its process has exited")
    raise SystemExit(0 if asyncio.run(run(parser.parse_args())) else 2)
