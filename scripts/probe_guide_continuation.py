"""Billable regression of the recorded metadata-only stall; NO hardware dispatch.

The original full goal, schemas, transcript and running-operation snapshot are
restored into the real adapter. Only dashboard_wait_for_event is simulated. This
tests the decision to arm a continuation, not the rest of the physical protocol.
"""
import argparse
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.ai_provider import AiProvider, DASHBOARD_CURRENT_STATE_PREFIX
from backend.anthropic_cache import AnthropicTranscript
from backend.config import load_config, select_ai_profile
from scripts.benchmark_context_cache import strip_cache


async def run(args):
    sources = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((args.run / "artifacts/model_context/rounds").glob("*anthropic_messages*.json"))]
    source = [p for p in sources if p.get("tools")][-1]
    suffix = source["messages"][-1]["content"][-1]["text"]
    state, _ = json.JSONDecoder().raw_decode(suffix.removeprefix(DASHBOARD_CURRENT_STATE_PREFIX))
    prompt = state["PENDING_OBJECTIVE"]["objective"]
    # Keep the actual pinned safety/goal/schema context but replace the old
    # agent instructions and the defective metadata-only correction.
    pinned = source["system"][0]["text"].split("\n\n", 1)[1].split("\n\nClaude context layout:", 1)[0]
    guides = "\n\n".join(b["text"] for b in source["system"][1:]).removeprefix("CURRENT_OPERATING_GUIDES (current selection):\n")
    pinned += "\n\n" + guides + "\n\n# Next-turn guide declaration\nThe previous response omitted NEXT_GUIDES. "
    pinned += "Include one corrected standalone NEXT_GUIDES JSON array line in assistant text ALONGSIDE normal task work. "
    pinned += "Do not reply with only metadata; arm an event wait before yielding if the current operation is running."
    tools = [{"name": t["name"], "description": t.get("description", ""), "inputSchema": t["input_schema"]} for t in source["tools"]]
    report = {"source_run": args.run.name, "goal": prompt, "hardware_calls": 0, "trials": [],
              "context_limit": args.context_limit, "followups": args.followups}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for trial in range(args.trials):
        config = load_config().ai
        select_ai_profile(config, args.profile)
        if args.context_limit:
            config.max_context_tokens = args.context_limit
        provider = AiProvider(config)
        current = deepcopy(state)
        identity = {"session_key": f"simulation-{uuid.uuid4().hex}", "profile": config.active_profile,
                    "model": config.model, "base_url": config.base_url, "cache_mode": config.anthropic_cache_mode}
        session = AnthropicTranscript(identity, None)
        session.messages = strip_cache(deepcopy(source["messages"]))
        session.messages[-1]["content"].pop()
        provider._anthropic_transcripts[identity["session_key"]] = session
        record = {"trial": trial, "calls": [], "metrics": [], "retries": [], "captures": [], "compactions": []}
        async def call(name, arguments):
            record["calls"].append({"tool": name, "arguments": arguments})
            if name == "dashboard_wait_for_event":
                operations = current.get("OBSERVED_OPERATIONS") or []
                expected = {o.get("operation_id") for o in operations if o.get("operation_id")}
                if not arguments.get("event_types") or not arguments.get("instruction"):
                    return {"ok": False, "error": "Supply event_types and a verification instruction."}
                selected = (arguments.get("filter") or {}).get("operation_id")
                if expected and selected not in expected:
                    return {"ok": False, "error": "Use the running operation_id from current state.", "available": sorted(expected)}
                current["ACTIVE_EVENT_WAITS"] = {"count": 1, "waits": [{"subscription_id": "simulation-wake", "filter": arguments.get("filter")}]}
                return {"ok": True, "armed": True, "subscription_id": "simulation-wake", "simulation_only": True}
            return {"ok": False, "isError": True, "simulation_only": True,
                    "error": "This focused simulation supports only arming the running operation's event wait; no hardware call was executed."}
        async def metrics(row): record["metrics"].append(row)
        async def retry(row): record["retries"].append(row)
        async def compact(row): record["compactions"].append(row)
        async def capture(payload, metadata):
            path = args.output.parent / f"{args.output.stem}-trial{trial}-round{len(record['captures'])}.json"
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            record["captures"].append(str(path))
            return {"path": str(path), **metadata}
        try:
            result = await asyncio.wait_for(provider.ask_with_tools(prompt, [], tools, call, pinned_context=pinned,
                current_state_provider=lambda: current, response_session_key=identity["session_key"],
                response_session_profile_id=config.active_profile, max_tool_rounds=6,
                on_model_response=metrics, on_retry=retry, on_context_capture=capture,
                on_context_compacted=compact), 240)
            record["result"] = result
            for followup in range(args.followups):
                # A user status question during the SAME simulated operation,
                # not a fake completion event or an instruction to redo work.
                answer = await asyncio.wait_for(provider.ask_with_tools(
                    "Status question while the same operation remains running: briefly confirm whether "
                    "an event continuation is already armed. Do not duplicate it or advance the protocol; "
                    "there is no new completion event. Preserve the active goal.", [], tools, call,
                    pinned_context=pinned, current_state_provider=lambda: current,
                    response_session_key=identity["session_key"], response_session_profile_id=config.active_profile,
                    max_tool_rounds=2, on_model_response=metrics, on_retry=retry, on_context_capture=capture,
                    on_context_compacted=compact), 120)
                record.setdefault("followup_results", []).append(answer)
            record["passed"] = bool(current["ACTIVE_EVENT_WAITS"].get("count") == 1
                and len(record["calls"]) == 1 and record["calls"][0]["tool"] == "dashboard_wait_for_event"
                and not result.get("pending_tool_calls")
                and all(not answer.get("pending_tool_calls") for answer in record.get("followup_results", [])))
        except Exception as exc:
            record.update({"passed": False, "error": str(exc)})
        report["trials"].append(record)
        report["passed"] = len(report["trials"]) == args.trials and all(t["passed"] for t in report["trials"])
        args.output.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(json.dumps({"trial": trial, "passed": record["passed"], "calls": record["calls"], "error": record.get("error")}), flush=True)
    return report["passed"]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", required=True)
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--trials", type=int, choices=range(1, 6), default=3)
    p.add_argument("--context-limit", type=int)
    p.add_argument("--followups", type=int, choices=range(0, 6), default=0)
    raise SystemExit(0 if asyncio.run(run(p.parse_args())) else 2)
